"""Local text requests with the pinned Kopernikus GGUF and two adapters."""
import hashlib
import json
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

MANIFEST = json.loads(Path(__file__).with_name("qwen4-gguf.json").read_text())
LANGUAGES = ("HTML", "CSS", "JavaScript", "SQL")
MARK = "__MISSING__"


def verify(folder):
    for entry in MANIFEST["files"]:
        path = folder / entry["name"]
        if not path.is_file() or path.stat().st_size != entry["bytes"]:
            raise ValueError(f"{path} missing or wrong size")
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != entry["sha256"]:
                raise ValueError(f"SHA-256 mismatch for {path}")


def request_body(text):
    code, web = (1.0 if MARK in text else 0.25), 0.0
    body = dict(temperature=0, seed=42, stream=False, cache_prompt=False, max_tokens=1024)
    prefix, _, source = text.partition(":")
    language = next((lang for lang in LANGUAGES if lang.lower() == prefix.lower()), None)
    if language and len(text) <= 1200 and source.count(MARK) == 1 and "<|" not in source:
        text = (f"{language} code completion. Return only the missing name or keyword, no Markdown.\n"
                f"{source.strip()}\nAnswer:")
        code, web = 0.0, 1.0
        body.update(max_tokens=12, grammar="root ::= [a-zA-Z] [a-zA-Z0-9_-]*")
    body["messages"] = [dict(role="user", content=text)]
    body["lora"] = [dict(id=0, scale=code), dict(id=1, scale=web)]
    return body


@contextmanager
def local_server(folder, binary):
    # Keep adapter paths relative to support directories containing commas.
    base, _, code, web = (item["name"] for item in MANIFEST["files"])
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    token = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory() as tmp:
        key = Path(tmp) / "key"
        key.write_text(token + "\n")
        cmd = [binary, "-m", base, "--host", "127.0.0.1", "--port", str(port),
               "--api-key-file", str(key), "--offline", "--no-webui", "-ngl", "99",
               "-c", "8192", "-np", "1", "--reasoning", "off", "-t", "4",
               "--lazy-mode", "on", "--cache-ram", "0", "--no-cache-prompt",
               "--lora", f"{code},{web}", "--spec-type", "draft-mtp", "--spec-draft-n-max", "3"]
        proc = subprocess.Popen(cmd, cwd=folder, stdout=subprocess.DEVNULL)

        def api(endpoint, data=None, timeout=120):
            if proc.poll() is not None:
                raise RuntimeError(f"llama-server exited with status {proc.returncode}")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/{endpoint}",
                data=json.dumps(data).encode() if data is not None else None,
                headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
            if data and data.get("stream"):
                return client.open(req, timeout=timeout)
            with client.open(req, timeout=timeout) as response:
                return json.load(response)

        try:
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline:
                try:
                    if api("health", timeout=2).get("status") == "ok":
                        break
                except urllib.error.HTTPError as error:
                    if error.code != 503:
                        raise
                except (urllib.error.URLError, TimeoutError):
                    pass
                time.sleep(0.25)
            else:
                raise TimeoutError("llama-server did not become ready")
            if len(api("lora-adapters")) != 2:
                raise RuntimeError("expected both coding and web adapters")
            yield api
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


class Chat:
    """One local server owned by the engine worker, shared by its serialized requests."""

    def __init__(self, path):
        from . import qwen4_bundle
        verify(path)
        self.server = local_server(path, qwen4_bundle.runtime(install=True))
        self.api = self.server.__enter__()

    def close(self):
        self.server.__exit__(None, None, None)

    def tokens(self, text, special=False):
        return self.api("tokenize", dict(content=text, parse_special=special, add_special=False))["tokens"]

    @staticmethod
    def formatted(messages, tools):
        from .dialects import QWEN
        items, definitions = QWEN.to_template(messages, tools)
        return dict(messages=items, **({"tools": definitions} if definitions else {}))

    def render(self, messages, tools):
        prompt = self.api("apply-template", self.formatted(messages, tools))["prompt"]
        return self.tokens(prompt, special=True)

    def generate(self, messages, tools, opts, on_text, should_stop, cfg):
        from .engine import Cancelled, ContextFull, NeedsCompaction
        from .models import context_limit
        if should_stop():
            raise Cancelled()
        query = next((m.get("text") or m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        body = request_body(query if isinstance(query, str) else "")
        if "grammar" in body and messages[-1]["role"] == "user":
            tokens = self.render(body["messages"], None)
        else:
            body.pop("grammar", None)
            if body["lora"][1]["scale"]:
                body["lora"] = [{"id": 0, "scale": 1.0}, {"id": 1, "scale": 0.0}]
            body.update(self.formatted(messages, tools))
            tokens = self.render(messages, tools)
        n, limit = len(tokens), context_limit(cfg)
        if opts.get("compact_at") and n > opts["compact_at"]:
            raise NeedsCompaction(n)
        if n >= limit - 32:
            raise ContextFull(n, limit)
        maximum = opts.get("max_tokens") or cfg["max_tokens_per_step"]
        if "grammar" in body:
            maximum = min(maximum, 12)
        body.update(stream=True, stream_options={"include_usage": True}, max_tokens=min(limit - n - 32, maximum))
        parts, calls, usage = [], {}, {}
        finish = None
        start = time.monotonic()
        first = None
        with self.api("v1/chat/completions", body, timeout=180) as stream:
            for raw in stream:
                if should_stop():
                    raise Cancelled()
                if not raw.startswith(b"data:"):
                    continue
                payload = raw[5:].strip()
                if payload == b"[DONE]":
                    break
                event = json.loads(payload)
                if event.get("error"):
                    raise RuntimeError(str(event["error"]))
                usage = event.get("usage") or usage
                for choice in event.get("choices", []):
                    delta = choice.get("delta") or {}
                    finish = choice.get("finish_reason") or finish
                    text = delta.get("content") or ""
                    if text or delta.get("tool_calls"):
                        first = first or time.monotonic()
                    if text:
                        parts.append(text)
                        on_text(text)
                    for call in delta.get("tool_calls") or []:
                        item = calls.setdefault(call.get("index", 0), {"name": "", "arguments": ""})
                        fn = call.get("function") or {}
                        item["name"] += fn.get("name") or ""
                        item["arguments"] += fn.get("arguments") or ""
        if should_stop():
            raise Cancelled()
        if not finish:
            raise RuntimeError("The local Qwen4 stream ended early.")
        if finish != "length":
            for item in calls.values():
                item["arguments"] = json.loads(item["arguments"] or "{}")
                text = "<tool_call>" + json.dumps(item) + "</tool_call>"
                parts.append(text)
                on_text(text)
        result = "".join(parts)
        count = usage.get("completion_tokens")
        if count is None:
            count = len(self.tokens(result))
        first = first or start
        elapsed = time.monotonic() - first
        return dict(text=result, stopped=False, opened=False, finish_reason=finish, dialect="qwen",
                    stats=dict(prompt_tokens=n, cached_tokens=0, new_tokens=n, ttft_s=first-start,
                               prefill_s=first-start, gen_tokens=count,
                               gen_tps=round((count-1)/elapsed, 1) if elapsed and count > 1 else 0,
                               context_tokens=n + count, context_limit=limit))


def run(args):
    folder = args.model_dir.expanduser().resolve()
    try:
        if not args.verify:
            if not args.ask.strip():
                raise ValueError("empty prompt")
            binary = shutil.which(args.server)
            if not binary:
                raise ValueError("provide a compatible llama-server with --server")
            binary = str(Path(binary).resolve())
        verify(folder)
        if args.verify:
            print(MANIFEST["name"], "verified")
            return
        with local_server(folder, binary) as api:
            response = api("v1/chat/completions", request_body(args.ask))
            choice = response["choices"][0]
            print(choice["message"]["content"] or "")
            if choice["finish_reason"] == "length":
                raise RuntimeError("output truncated at the token limit")
    except (OSError, ValueError, RuntimeError, KeyError, IndexError, TypeError) as error:
        raise SystemExit(f"qwen4-gguf: {error}") from error
