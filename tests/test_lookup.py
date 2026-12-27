"""Lookup decoding (lookup.py) must write exactly what the model would write.

A small fake model computes its next-token logits from the last three tokens with exact
arithmetic, so a batched pass gives the same numbers as single steps. One variant keeps
those three tokens as a running state in an ArraysCache (like the linear attention of
Qwen3.5), the other only uses KVCache layers. The fake checks on every call that its
running state agrees with the key/value history, so a wrong rollback fails loudly."""
import math
import random
import unittest

try:
    import mlx.core as mx
    from mlx_lm import stream_generate
    from mlx_lm.models.cache import ArraysCache, KVCache
    from mlx_lm.sample_utils import make_sampler
    from mlx_lm.tokenizer_utils import TokenizerWrapper
except ImportError:  # pragma: no cover - MLX is only on Apple silicon
    mx = None

from kopernikus import config, lookup
from kopernikus.engine import Engine

V = 40
EOS = 39
CYCLE = [3, 17, 8, 25, 11, 30, 5, 21, 14, 2, 27, 9]


class Detok:
    def __init__(self):
        self.reset()

    def reset(self):
        self.seg = ""

    def add_token(self, t):
        self.seg += f"<{t}>"

    def finalize(self):
        pass

    @property
    def last_segment(self):
        s, self.seg = self.seg, ""
        return s


if mx is not None:
    class FakeTok(TokenizerWrapper):
        def __init__(self):
            self._tokenizer = None

        @property
        def detokenizer(self):
            return Detok()

        @property
        def eos_token_ids(self):
            return {EOS}


class Fake:
    """Logits from the last three tokens. The most likely token follows CYCLE, except
    where the last three tokens add up to a multiple of 5 (the pattern breaks there, so
    guesses get rejected too). `stop_after` makes a given triple end the turn."""

    def __init__(self, snap=True, peak=6.0, stop_after=None):
        self.snap, self.peak, self.stop_after = snap, peak, stop_after
        self.rows = {}
        self.calls = 0

    def make_cache(self):
        return [KVCache(), ArraysCache(size=1)] if self.snap else [KVCache(), KVCache()]

    def favourite(self, last3):
        if self.stop_after is not None and tuple(last3) == tuple(self.stop_after):
            return EOS
        b = last3[-1]
        if sum(last3) % 5 == 0:
            return (b + 5) % (V - 1)
        return CYCLE[(CYCLE.index(b) + 1) % len(CYCLE)] if b in CYCLE else CYCLE[b % len(CYCLE)]

    def row(self, last3):
        key = tuple(last3)
        if key not in self.rows:
            r = random.Random(1000003 * len(key) + sum((i + 1) * 7919 * t for i, t in enumerate(key)))
            base = [r.uniform(-1.0, 1.0) for _ in range(V)]
            base[self.favourite(last3)] += self.peak
            self.rows[key] = base
        return self.rows[key]

    def __call__(self, inputs, cache=None):
        self.calls += 1
        toks = [int(t) for t in inputs.reshape(-1).tolist()]
        k = mx.array(toks, dtype=mx.float32).reshape(1, 1, -1, 1)
        keys, _ = cache[0].update_and_fetch(k, k)
        history = [int(round(x)) for x in keys[0, 0, :, 0].tolist()]
        before = history[:len(history) - len(toks)]
        if self.snap:
            st = cache[1][0]
            state = [int(x) for x in st.tolist()] if st is not None else []
            if state != before[-3:]:
                raise AssertionError(f"running state {state} != history {before[-3:]}")
        else:
            cache[1].update_and_fetch(k, k)
        rows, seen = [], list(before)
        for t in toks:
            seen.append(t)
            rows.append(self.row(seen[-3:]))
        if self.snap:
            cache[1][0] = mx.array(seen[-3:], dtype=mx.int32)
        return mx.array(rows, dtype=mx.float32)[None]


def context(n=30, start=0):
    return [CYCLE[(start + i) % len(CYCLE)] for i in range(n)]


@unittest.skipIf(mx is None, "needs MLX")
class LookupStreamTest(unittest.TestCase):
    def prefilled(self, model, ctx):
        cache = model.make_cache()
        model(mx.array(ctx[:-1])[None], cache=cache)
        return cache

    def lookup(self, model, ctx, n, params=None, take=None):
        params = params or {"temp": 0}
        cache = self.prefilled(model, ctx)
        sampler = make_sampler(temp=params.get("temp", 0), top_p=params.get("top_p", 0),
                               top_k=params.get("top_k", 0))
        s = lookup.LookupStream(model, FakeTok(), ctx, 1, cache, n, params, sampler)
        out = []
        for r in s:
            out.append(r)
            if take is not None and len(out) >= take:
                break
        s.sync()
        return out, s, cache

    def plain(self, model, ctx, n):
        cache = self.prefilled(model, ctx)
        out = list(stream_generate(model, FakeTok(), ctx[-1:], max_tokens=n,
                                   sampler=make_sampler(temp=0), prompt_cache=cache))
        return out, cache

    def test_greedy_output_is_exactly_the_models(self):
        for snap in (True, False):
            with self.subTest(snap=snap):
                model = Fake(snap=snap)
                ctx = context(30, start=3)
                want, _ = self.plain(model, ctx, 80)
                got, s, _ = self.lookup(model, ctx, 80)
                self.assertEqual([r.token for r in got], [r.token for r in want])
                self.assertEqual([r.finish_reason for r in got], [r.finish_reason for r in want])
                self.assertEqual("".join(r.text for r in got), "".join(r.text for r in want))
                self.assertGreater(s.stats["accepted"], 20)          # guesses were used...
                self.assertLess(s.stats["accepted"], s.stats["guessed"])  # ...and some rejected
                self.assertEqual(s.kind, "snap" if snap else "trim")

    def test_fewer_passes_than_tokens(self):
        model = Fake(snap=True)
        ctx = context(30)
        model.calls = 0
        got, s, _ = self.lookup(model, ctx, 80)
        self.assertLess(model.calls, 60)

    def test_the_cache_holds_exactly_what_was_handed_out(self):
        for snap in (True, False):
            model = Fake(snap=snap)
            ctx = context(30, start=5)
            full, _ = self.plain(model, ctx, 60)
            for take in (1, 2, 3, 7, 13, 25, 40):
                with self.subTest(snap=snap, take=take):
                    got, s, cache = self.lookup(model, ctx, 60, take=take)
                    seq = ctx + [r.token for r in got]
                    self.assertEqual([r.token for r in got], [r.token for r in full[:take]])
                    self.assertEqual(cache[0].offset, len(seq))
                    keys = [int(round(x)) for x in cache[0].keys[0, 0, :cache[0].offset, 0].tolist()]
                    self.assertEqual(keys, seq)
                    if snap:
                        self.assertEqual(cache[1][0].tolist(), seq[-3:])
                    # and the model can go on from there (the fake checks its state)
                    nxt = model(mx.array([[CYCLE[0]]]), cache=cache)
                    self.assertEqual(nxt.shape[-1], V)

    def test_the_end_of_the_turn_inside_a_guess(self):
        """The context holds an earlier reply that ended after the same tokens, so the
        guess runs right into the end-of-turn token."""
        seq = [r.token for r in self.plain(Fake(snap=True), [3, 17, 8], 40)[0]]
        ctx = seq[:20] + [EOS] + seq[:15]
        model = Fake(snap=True, stop_after=tuple(seq[17:20]))
        want, _ = self.plain(model, ctx, 100)
        got, s, cache = self.lookup(model, ctx, 100)
        self.assertEqual([r.token for r in got], [r.token for r in want])
        self.assertEqual(got[-1].token, EOS)
        self.assertEqual(got[-1].finish_reason, "stop")
        self.assertEqual(cache[0].offset, len(ctx) + len(got))   # like mlx-lm: EOS included

    def test_max_tokens(self):
        for n in (1, 2, 3, 5, 17, 33):
            with self.subTest(n=n):
                model = Fake(snap=True)
                want, _ = self.plain(model, context(), n)
                got, s, cache = self.lookup(model, context(), n)
                self.assertEqual([r.token for r in got], [r.token for r in want])
                self.assertEqual(len(got), n)
                self.assertEqual(got[-1].finish_reason, "length")
                self.assertEqual(cache[0].offset, len(context()) + n)

    def test_sampling_keeps_the_models_distribution(self):
        """The first token after the context comes from a check (the context ends in a
        run seen before), so it is accepted or replaced by the speculative rule. Its
        frequencies must match the model's filtered distribution."""
        mx.random.seed(7)
        model = Fake(snap=True, peak=1.2)
        ctx = context(30, start=1)
        last3 = ctx[-3:]
        logits = model.row(last3)
        for params in ({"temp": 1.0}, {"temp": 0.8, "top_k": 3}, {"temp": 0.7, "top_p": 0.6}):
            with self.subTest(params=params):
                want = self.filtered(logits, params)
                n, counts, checked = 1500, [0] * V, 0
                for _ in range(n):
                    got, s, _ = self.lookup(model, ctx, 4, params=params, take=1)
                    counts[got[0].token] += 1
                    checked += s.stats["checks"] > 0
                self.assertEqual(checked, n)
                for t in range(V):
                    p = want[t]
                    tol = 4.5 * math.sqrt(max(p * (1 - p), 1e-4) / n) + 0.004
                    self.assertAlmostEqual(counts[t] / n, p, delta=tol, msg=f"token {t}")

    @staticmethod
    def filtered(logits, params):
        lp = [x - math.log(sum(math.exp(y) for y in logits)) for x in logits]
        keep = set(range(V))
        if 0 < params.get("top_p", 0) < 1:
            order = sorted(range(V), key=lambda t: lp[t])            # ascending, like mlx-lm
            probs = [math.exp(lp[t]) for t in order]
            mass_above = [sum(probs[i + 1:]) for i in range(V)]
            total = mass_above[0] + probs[0]
            dropped = sum(1 for m in mass_above if m >= params["top_p"] * total)
            threshold = lp[order[dropped]]
            keep &= {t for t in range(V) if lp[t] >= threshold}
        if params.get("top_k"):
            keep &= set(sorted(range(V), key=lambda t: -lp[t])[:params["top_k"]])
        w = {t: math.exp(lp[t] / params["temp"]) for t in keep}
        z = sum(w.values())
        return [w.get(t, 0.0) / z for t in range(V)]


@unittest.skipIf(mx is None, "needs MLX")
class EngineChoiceTest(unittest.TestCase):
    def test_lookup_only_for_supported_caches_and_when_on(self):
        e = Engine(dict(config.DEFAULTS))
        e.model, e.tok = Fake(snap=True), FakeTok()
        s = e._stream([1, 2, 3], 1, Fake().make_cache(), 10, make_sampler(temp=0), {"temp": 0})
        self.assertIsInstance(s, lookup.LookupStream)
        self.assertEqual(lookup.cache_kind([]), None)
        self.assertEqual(lookup.cache_kind([KVCache(), object()]), None)
        e.cfg["lookup_decoding"] = False
        s = e._stream([1, 2, 3], 1, Fake().make_cache(), 10, make_sampler(temp=0), {"temp": 0})
        self.assertNotIsInstance(s, lookup.LookupStream)

    def test_the_setting_is_editable(self):
        self.assertTrue(config.DEFAULTS["lookup_decoding"])
        self.assertIs(config.validate("lookup_decoding", False), False)


class NgramIndexTest(unittest.TestCase):
    def test_longest_latest_match(self):
        idx = lookup.NgramIndex([1, 2, 3, 4, 5, 9, 2, 3, 4, 6, 7, 1, 2, 3])
        self.assertEqual(idx.draft(3), ([4, 5, 9], 3))        # "1 2 3" came before "4 5 9"
        idx = lookup.NgramIndex([7, 8, 9, 1, 7, 8, 9])
        self.assertEqual(idx.draft(2), ([1, 7], 3))
        self.assertEqual(lookup.NgramIndex([1, 2, 3]).draft(4), ([], 0))
        self.assertEqual(lookup.NgramIndex([5, 6, 1, 5, 6]).draft(4, min_n=3), ([], 0))
        self.assertEqual(lookup.NgramIndex([5, 6, 1, 5, 6]).draft(4, min_n=2), ([1, 5, 6], 2))

    def test_built_at_once_as_by_appending(self):
        rng = random.Random(3)
        for size in (0, 1, 2, 3, 4, 5, 9, 60, 500):
            toks = [rng.randrange(rng.choice((3, 12, 900))) for _ in range(size)]
            built, grown = lookup.NgramIndex(toks), lookup.NgramIndex()
            for t in toks:
                grown.append(t)
            self.assertEqual(built.maps, grown.maps, size)
            for t in (1, 2, 1):
                built.append(t)
                grown.append(t)
                self.assertEqual(built.maps, grown.maps, size)
                self.assertEqual(built.draft(8), grown.draft(8), size)


if __name__ == "__main__":
    unittest.main()
