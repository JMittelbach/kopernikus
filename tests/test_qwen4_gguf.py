import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from kopernikus import cli, qwen4_gguf as gguf


class BundleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        files = []
        for f in gguf.MANIFEST["files"]:
            data = f["name"].encode()
            (self.folder / f["name"]).write_bytes(data)
            files.append(dict(name=f["name"], bytes=len(data), sha256=hashlib.sha256(data).hexdigest()))
        mock = patch.dict(gguf.MANIFEST, files=files)
        mock.start()
        self.addCleanup(mock.stop)
        self.command = ["qwen4-gguf", "--model-dir", str(self.folder)]

    def test_verify_only(self):
        with patch.object(gguf, "local_server") as server, redirect_stdout(io.StringIO()):
            cli.main(self.command + ["--verify"])
            server.assert_not_called()
        path = self.folder / "code.gguf"
        path.write_bytes(b"x" * path.stat().st_size)
        with self.assertRaisesRegex(SystemExit, "SHA-256"):
            cli.main(self.command + ["--verify"])
        path.unlink()
        with self.assertRaisesRegex(SystemExit, "missing"):
            cli.main(self.command + ["--verify"])

    def test_adapter_routing(self):
        cases = [("Explain CSS", [0.25, 0]), ("Swift: __MISSING__", [1, 0]),
                 ("sql: SELECT x __MISSING__ y", [0, 1]),
                 ("CSS: __MISSING__ __MISSING__", [1, 0]),
                 ("HTML: <|__MISSING__", [1, 0])]
        for text, scales in cases:
            body = gguf.request_body(text)
            self.assertEqual(body["lora"], [dict(id=i, scale=s) for i, s in enumerate(scales)])
            self.assertEqual("grammar" in body, bool(scales[1]))

    def test_one_request(self):
        with patch.object(gguf, "local_server") as server, redirect_stdout(io.StringIO()) as out:
            api = server.return_value.__enter__.return_value
            api.return_value = {"choices": [{"message": {"content": "grid"}, "finish_reason": "stop"}]}
            cli.main(self.command + ["--server", "sh", "--ask", "CSS: display: __MISSING__;"])
            self.assertEqual(out.getvalue(), "grid\n")
            self.assertEqual(api.call_args.args[1]["max_tokens"], 12)

    def test_cleanup_when_adapter_is_missing(self):
        with patch.object(gguf.socket, "socket"), patch.object(gguf.subprocess, "Popen") as start, \
                patch.object(gguf.urllib.request, "build_opener") as client:
            start.return_value.poll.return_value = None
            client.return_value.open.return_value.__enter__.side_effect = [
                io.BytesIO(json.dumps(result).encode()) for result in [{"status": "ok"}, []]]
            with self.assertRaisesRegex(RuntimeError, "both coding and web"):
                with gguf.local_server(self.folder, "server"):
                    self.fail("unexpectedly started")
            args = start.call_args.args[0]
            self.assertEqual(args[args.index("--host") + 1], "127.0.0.1")
            self.assertEqual(args[args.index("--lora") + 1], "code.gguf,web.gguf")
            self.assertFalse(Path(args[args.index("--api-key-file") + 1]).exists())
            start.return_value.terminate.assert_called_once()
