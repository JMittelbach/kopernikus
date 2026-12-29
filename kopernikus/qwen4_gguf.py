"""Opt-in local text requests with the pinned Kopernikus GGUF and two adapters."""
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
