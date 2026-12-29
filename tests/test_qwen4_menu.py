"""The web model menu, GGUF downloader and engine contract, with no network or GPU."""
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from kopernikus import config, dialects, models, qwen4_bundle as bundle, qwen4_gguf as gguf, server
from kopernikus.engine import Cancelled, Engine, NeedsCompaction


class ModelMenuTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = patch.object(config, "HOME", Path(tmp.name))
        home.start()
        self.addCleanup(home.stop)
        files = [dict(name=f["name"], bytes=4, sha256=hashlib.sha256(b"test").hexdigest())
                 for f in bundle.MANIFEST["files"]]
        manifest = patch.dict(bundle.MANIFEST, files=files)
        manifest.start()
        self.addCleanup(manifest.stop)
        self.cfg = dict(config.DEFAULTS, model=bundle.REPO, disk_cache_gb=0)

    def test_explicit_choice(self):
        for short, variant in (("qwen4", "standard"), ("qwen4 uncensored", "huihui"),
                               ("qwen4 uncensored mittelbach", "mittelbach")):
            self.assertEqual(models.entry(models.resolve(short, 48))["variant"], variant)
        self.assertEqual(models.context_limit(self.cfg), 8192)
        self.assertEqual(models.context_limit(config.DEFAULTS), config.DEFAULTS["max_context"])

    @patch("kopernikus.qwen4_bundle.runtime")
    @patch("requests.get")
    def test_download_resume_discover_and_remove(self, get, runtime):
        path = bundle.folder()
        path.mkdir(parents=True)
        (path / "notes").write_text("keep")
        first = bundle.MANIFEST["files"][0]["name"]
        (path / (first + ".part")).write_bytes(b"te")
        self.assertTrue(models.partial(bundle.REPO))

        def response(url, headers, **options):
            self.assertIn(bundle.REVISION, url)
            resumed = url.endswith(first)
            self.assertEqual(headers, {"Range": "bytes=2-"} if resumed else {})
            r = Mock(status_code=206 if resumed else 200, headers={"Content-Range": "bytes 2-3/4"})
            r.iter_content.return_value = [b"st" if resumed else b"test"]
            from contextlib import nullcontext
            return nullcontext(r)

        get.side_effect = response
        events = []
        models.download(bundle.REPO, events.append)
        runtime.assert_called_once_with(install=True)
        self.assertEqual(events[-1]["done"], 16)
        self.assertEqual(models.local_path(bundle.REPO), path)
        with patch.object(server, "_scan_models", return_value=[]), patch.object(server, "_models_cache", {"at": 0}):
            self.assertEqual(server.local_models()[0]["id"], bundle.REPO)
        models.delete(bundle.REPO)
        self.assertIsNone(models.local_path(bundle.REPO))
        self.assertEqual((path / "notes").read_text(), "keep")

    def test_invalid_download(self):
        entry = bundle.MANIFEST["files"][0]
        dest = config.HOME / entry["name"]
        with patch("requests.get") as get:
            r = get.return_value.__enter__.return_value
            r.status_code = 200
            r.iter_content.return_value = [b"oops"]
            with self.assertRaisesRegex(ValueError, "Checksum"):
                bundle.fetch(entry, dest, lambda n: None)
        self.assertFalse(dest.exists())

    def test_chat_tools_and_infill(self):
        chat = gguf.Chat.__new__(gguf.Chat)
        chat.render = Mock(return_value=[1, 2, 3])
        def stream(deltas):
            packets = [{"choices": [{"delta": part}]} for part in deltas]
            packets.append({"choices": [{"delta": {}, "finish_reason": "stop"}],
                            "usage": {"completion_tokens": 3}})
            return io.BytesIO(b"".join(b"data: " + json.dumps(p).encode() + b"\n\n" for p in packets))
        chat.api = Mock(return_value=stream([
            {"tool_calls": [{"index": 0, "function": {"name": "read_file", "arguments": '{"path":'}}]},
            {"tool_calls": [{"index": 0, "function": {"arguments": '"x"}'}}]}]))
        messages = [{"role": "user", "content": "Read x"}]
        parts = []
        result = chat.generate(messages, [], {}, parts.append, lambda: False, self.cfg)
        self.assertEqual(result["text"], "".join(parts))
        self.assertEqual(dialects.QWEN.parse(result["text"])[0]["arguments"], {"path": "x"})
        self.assertEqual(chat.api.call_args.args[1]["lora"][0]["scale"], 0.25)
        chat.api.return_value = stream([{"content": "FROM"}])
        messages[0]["content"] = "SQL: SELECT x __MISSING__ y"
        chat.generate(messages, [], {}, parts.append, lambda: False, self.cfg)
        self.assertEqual(chat.api.call_args.args[1]["lora"][1]["scale"], 1.)
        with self.assertRaises(Cancelled):
            chat.generate(messages, [], {}, parts.append, lambda: True, self.cfg)
        with self.assertRaises(NeedsCompaction):
            chat.generate(messages, [], {"compact_at": 2}, parts.append, lambda: False, self.cfg)

    @patch("kopernikus.qwen4_gguf.Chat")
    def test_engine_lifecycle(self, chat):
        engine = Engine(self.cfg)
        with patch.object(models, "local_path", return_value=config.HOME):
            engine.load()
            self.assertEqual(engine.status()["context_limit"], 8192)
            self.assertFalse(engine.can_think)
            engine.generate("chat", [], [], {}, lambda s: None, lambda: False)
            chat.return_value.generate.assert_called_once()
            engine.unload()
            chat.return_value.close.assert_called_once()
            self.assertEqual(engine.state, "idle")
