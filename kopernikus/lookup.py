"""Write repeated text faster: prompt lookup decoding.

A coding agent often writes text that is already in its context: the old_text of an edit
comes from the file it just read, new_text repeats most of old_text, a rewrite repeats
most of a file. When the last few tokens written also occur earlier in the context, the
tokens that followed them there are a good guess for what comes next. One forward pass
checks a guess of up to 15 tokens for about the price of two normal steps (memory
bandwidth, not arithmetic, limits a pass on Apple silicon), and every accepted token is
free.

The output stays the model's own. With greedy decoding the tokens are the same (up to
floating point noise between a batched and a single-token pass). With sampling the
distribution is the same: a guessed token is accepted with the probability the model
gives it, and a rejected one is replaced by a draw from the rest of the distribution
(speculative sampling with a draft that is certain of its guess).

Layers that keep a running state instead of a list of keys and values (the linear
attention of Qwen3.5 and Qwen3-Next) cannot drop tokens again. For them the state from
before the check is kept; after a partly accepted guess the accepted tokens simply go
into the next pass, which has to run anyway.

Without a good guess the stream runs one token per pass and keeps the next pass queued
while the current token is read, like mlx-lm's own stream, so plain text is not slower.
"""
from __future__ import annotations

from collections import namedtuple

Response = namedtuple("Response", "text token finish_reason")

ROWS = 16           # a pass over up to this many tokens costs about as much as one over 4
SIZES = (4, 3, 2)   # n-gram lengths tried, longest first
STRONG = 3          # a match this long is worth a check; a shorter one only while copying


class NgramIndex:
    """Where each short run of tokens last occurred, to guess what follows the end."""

    def __init__(self, tokens=(), sizes=SIZES):
        self.sizes = sorted(sizes, reverse=True)
        toks = list(tokens)
        end = len(toks)
        # as append() would build it, in one go: each run that has a token after it maps to
        # the position of that token, a later run replacing an earlier one
        self.maps = {n: dict(zip(zip(*[toks[i:end - n + i] for i in range(n)]), range(n, end)))
                     for n in self.sizes}
        self.toks: list = toks

    def append(self, t: int):
        toks, end = self.toks, len(self.toks)
        for n in self.sizes:            # the runs ending at the old end are history now
            if end >= n:
                self.maps[n][tuple(toks[end - n:end])] = end
        toks.append(t)

    def draft(self, k: int, min_n: int = 2) -> tuple:
        """Up to k tokens that followed the latest earlier occurrence of the longest
        matching end, and the length of that match (0 when nothing matches)."""
        toks, end = self.toks, len(self.toks)
        for n in self.sizes:
            if n < min_n or end < n:
                continue
            at = self.maps[n].get(tuple(toks[end - n:]))
            if at is not None:
                return toks[at:at + k], n
        return [], 0


def cache_kind(cache) -> str | None:
    """'trim' when every layer can drop its last tokens, 'snap' when some layers replace a
    running state on every step (restored from a copy instead), None when a layer is of
    another kind (sliding windows, quantized caches, batches): then no guessing."""
    try:
        from mlx_lm.models.cache import ArraysCache, KVCache
    except ImportError:
        return None
    kinds = set()
    for c in cache or ():
        if type(c) is KVCache:
            kinds.add("trim")
        elif type(c) is ArraysCache and c.lengths is None and c.left_padding is None:
            kinds.add("snap")
        else:
            return None
    if not kinds:
        return None
    return "snap" if "snap" in kinds else "trim"


def _filters(params: dict) -> list:
    """The same filters, in the same order, as mlx_lm.sample_utils.make_sampler."""
    from mlx_lm.sample_utils import apply_min_p, apply_top_k, apply_top_p
    out = []
    top_p, min_p, top_k = params.get("top_p") or 0, params.get("min_p") or 0, params.get("top_k") or 0
    if 0 < top_p < 1.0:
        out.append(lambda x: apply_top_p(x, top_p))
    if min_p:
        out.append(lambda x: apply_min_p(x, min_p, 1))
    if top_k > 0:
        out.append(lambda x: apply_top_k(x, top_k))
    return out


class LookupStream:
    """Like mlx_lm.stream_generate for `context`, of which all but the last `pending`
    tokens are already in `cache`. Yields Response(text, token, finish_reason) with the
    same rules: the end-of-turn token and the token that reaches max_tokens come in a
    last response with finish_reason "stop" or "length".

    Call sync() when done (also after stopping early): the cache then holds the context
    and every token handed out, exactly as mlx-lm's stream leaves it."""

    def __init__(self, model, tokenizer, context, pending, cache, max_tokens, params, sampler,
                 kind=None):
        self.model, self.tok, self.cache = model, tokenizer, cache
        self.max_tokens, self.params, self.sampler = max_tokens, params, sampler
        self.kind = kind or cache_kind(cache)
        self.index = NgramIndex(context)
        self.p = max(1, pending)
        self.seq = list(context[-self.p:])  # tokens from the first one not in the cache on
        self.m = 0                          # how many of seq the cache holds (or will)
        self.yielded = 0
        self.snap = None                    # (layer states, m) from before the last check
        self.hot = False                    # the last check accepted a run: still copying
        self.greedy = not params.get("temp")
        self.filters = [] if self.greedy else _filters(params)
        self.stats = {"checks": 0, "guessed": 0, "accepted": 0}
        self._gen = None

    # ---------------------------------------------------------------- cache states
    def _take(self):
        from mlx_lm.models.cache import KVCache
        return [c.offset if type(c) is KVCache else list(c.cache) for c in self.cache]

    def _restore(self, snap):
        from mlx_lm.models.cache import KVCache
        for c, v in zip(self.cache, snap):
            if type(c) is KVCache:
                c.offset = v
            else:
                c.cache = list(v)

    def _trim(self, n: int):
        for c in self.cache:
            c.trim(n)

    # ---------------------------------------------------------------- model steps
    def _logprobs(self, x):
        import mlx.core as mx
        logits = self.model(x, cache=self.cache)[:, -1, :]
        return logits - mx.logsumexp(logits, axis=-1, keepdims=True)

    def _feed(self, tokens):
        """Queue a pass over known tokens; returns the next token, not yet computed."""
        import mlx.core as mx
        self.m += len(tokens)
        y = self.sampler(self._logprobs(mx.array(tokens)[None]))
        mx.async_eval(y)
        return y

    def _feed_lazy(self, y):
        """Queue a pass over a token that is still being computed (keeps the GPU busy
        while Python reads the token before it)."""
        import mlx.core as mx
        self.m += 1
        nxt = self.sampler(self._logprobs(y.reshape(1, 1)))
        mx.async_eval(nxt)
        return nxt

    def _guess(self, room: int) -> list:
        if room < 2:
            return []
        draft, n = self.index.draft(room, 2 if self.hot else STRONG)
        return draft

    def _check(self, draft: list) -> list:
        """One pass over the pending tokens and the guess. Returns the accepted part of
        the guess and the model's next token after it."""
        import mlx.core as mx
        pending = self.seq[self.m:]
        x = pending + draft
        self.snap = (self._take(), self.m)
        logits = self.model(mx.array(x)[None], cache=self.cache)
        rows = logits[0, len(pending) - 1:, :]
        if self.greedy:
            preds = mx.argmax(rows, axis=-1).tolist()
            a = 0
            while a < len(draft) and preds[a] == draft[a]:
                a += 1
            y = preds[a]
        else:
            lp = rows - mx.logsumexp(rows, axis=-1, keepdims=True)
            for f in self.filters:
                lp = f(lp)
            probs = mx.softmax(lp * (1.0 / self.params["temp"]), axis=-1)
            chance = probs[mx.arange(len(draft)), mx.array(draft)]
            accepted = (mx.random.uniform(shape=(len(draft),)) < chance).tolist()
            a = 0
            while a < len(draft) and accepted[a]:
                a += 1
            row = probs[a]
            if a < len(draft):          # the rest of the distribution, without the guess
                row = mx.where(mx.arange(row.shape[-1]) == draft[a], 0.0, row)
            y = mx.random.categorical(mx.log(row)).item()
        self.stats["checks"] += 1
        self.stats["guessed"] += len(draft)
        self.stats["accepted"] += a
        self.hot = a >= 2
        extra = len(draft) - a
        if not extra:
            self.m += len(pending) + a
        elif self.kind == "trim":
            self._trim(extra)
            self.m += len(pending) + a
        else:
            self._restore(self.snap[0])     # pending and the accepted part go in next pass
        return draft[:a] + [y]

    def _tokens(self):
        """Every generated token, in order."""
        while True:
            pending = len(self.seq) - self.m
            room = min(ROWS - pending, self.max_tokens - self.yielded - 1)
            draft = self._guess(room)
            if draft:
                yield from self._check(draft)
                continue
            y = self._feed(self.seq[self.m:])
            plain = 0
            while True:
                nxt = self._feed_lazy(y)        # queued before y is read
                t = y.item()
                yield t
                plain += 1
                if plain > 3:
                    self.hot = False            # no longer in the middle of a copy
                if self.max_tokens - self.yielded >= 3 and self._guess(ROWS - 1):
                    u = nxt.item()              # the model's token after t: check from there
                    yield u
                    break
                y = nxt

    def _run(self):
        import mlx.core as mx
        from mlx_lm.generate import generation_stream, wired_limit
        detok = self.tok.detokenizer
        eos = self.tok.eos_token_ids
        with wired_limit(self.model, [generation_stream]), mx.stream(generation_stream):
            for t in self._tokens():
                self.seq.append(t)
                self.index.append(t)
                self.yielded += 1
                if t in eos:
                    detok.finalize()
                    yield Response(detok.last_segment, t, "stop")
                    return
                detok.add_token(t)
                if self.yielded >= self.max_tokens:
                    detok.finalize()
                    yield Response(detok.last_segment, t, "length")
                    return
                yield Response(detok.last_segment, t, None)

    def __iter__(self):
        self._gen = self._run()
        return self._gen

    def sync(self):
        """Leave the cache holding the context and every token handed out."""
        import mlx.core as mx
        if self._gen is not None:
            self._gen.close()
            self._gen = None
        want = self.p + self.yielded
        if self.m > want:                   # a check accepted more than was read
            if self.kind == "trim":
                self._trim(self.m - want)
                self.m = want
            else:
                snap, m0 = self.snap
                self._restore(snap)
                self.m = m0
        if self.m < want:
            self.model(mx.array(self.seq[self.m:want])[None], cache=self.cache)
            self.m = want
        mx.eval([c.state for c in self.cache])
