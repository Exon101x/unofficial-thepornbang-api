"""Offline tests for tpdown_client (library + CLI) against a tiny fake server."""
import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import tpdown_client as client

DATA = bytes(range(256)) * 64  # 16 KiB
KEY = "client-key"


class FakeApi(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        return self.headers.get("X-API-Key") == KEY

    def do_GET(self):
        p = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(p.query)
        if p.path == "/health":
            return self._json(200, {"ok": True, "service": "tpdown-api", "version": "1.1.0",
                                    "auth": True, "keys": 1, "cache_entries": 0})
        if not self._authorized():
            return self._json(401, {"ok": False, "error": {"code": "unauthorized", "message": "bad key"}})
        if p.path == "/api/v1/resolve":
            target = (q.get("url") or [""])[0]
            if target == "missing":
                return self._json(404, {"ok": False, "error": {"code": "not_found", "message": "no video"}})
            return self._json(200, {"ok": True, "id": 1, "slug": target, "title": "Test Video",
                                    "quality": 720, "url": "https://example/get_stream/1-720.mp4"})
        if p.path == "/api/v1/search":
            return self._json(200, {"ok": True, "results": [{"title": "Found", "slug": "found", "duration": "1:00"}]})
        if p.path == "/api/v1/download":
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes="):
                a, _, b = rng[6:].partition("-")
                start = int(a or 0)
                end = int(b) if b else len(DATA) - 1
                end = min(end, len(DATA) - 1)
                part = DATA[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(DATA)}")
                self.send_header("Content-Length", str(len(part)))
                self.end_headers()
                self.wfile.write(part)
                return
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(DATA)))
            self.end_headers()
            self.wfile.write(DATA)
            return
        return self._json(404, {"ok": False, "error": {"code": "not_found", "message": "nope"}})


class ClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_status_resolve_search(self):
        with client.Api(self.base, KEY) as api:
            self.assertTrue(api.status()["ok"])
            info = api.resolve("abc", quality=720)
            self.assertEqual(info["title"], "Test Video")
            self.assertEqual(api.search("test")["results"][0]["slug"], "found")
            with self.assertRaises(client.NotFound):
                api.resolve("missing")

    def test_bad_key_is_api_error(self):
        api = client.Api(self.base, "wrong")
        with self.assertRaises(client.ApiError) as ctx:
            api.resolve("abc")
        self.assertEqual(ctx.exception.status, 401)

    def test_download_full_and_stream(self):
        tmp = tempfile.mkdtemp()
        out = os.path.join(tmp, "v.mp4")
        api = client.Api(self.base, KEY)
        res = api.download("abc", out, quality=480)
        self.assertEqual(res["bytes"], len(DATA))
        self.assertFalse(res["partial"])
        with open(out, "rb") as fh:
            self.assertEqual(fh.read(), DATA)
        self.assertEqual(b"".join(api.stream("abc")), DATA)

    def test_download_limit_and_resume(self):
        tmp = tempfile.mkdtemp()
        out = os.path.join(tmp, "v.mp4")
        api = client.Api(self.base, KEY)
        res = api.download("abc", out, limit=1000)
        self.assertEqual(res["bytes"], 1000)
        self.assertTrue(res["partial"])
        with open(out, "rb") as fh:
            self.assertEqual(fh.read(), DATA[:1000])
        res = api.download("abc", out, resume=True)
        self.assertEqual(res["bytes"], len(DATA) - 1000)
        with open(out, "rb") as fh:
            self.assertEqual(fh.read(), DATA)
        with self.assertRaises(ValueError):
            api.download("abc", out, limit=-1)

    def test_async_batch_download(self):
        tmp = tempfile.mkdtemp()
        results = client.async_batch_download(["a", "b"], api_url=self.base, api_key=KEY,
                                              output_dir=tmp, concurrency=2, retries=0)
        self.assertEqual([r["ok"] for r in results], [True, True])
        self.assertTrue(all(os.path.exists(r["path"]) for r in results))

    def test_cli_status_and_download(self):
        tmp = tempfile.mkdtemp()
        out = os.path.join(tmp, "cli.mp4")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = client.main(["--url", self.base, "--key", KEY, "status"])
        self.assertEqual(rc, 0)
        self.assertIn("UP", buf.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            rc = client.main(["--url", self.base, "--key", KEY, "download", "abc", "-q", "720", "-o", out])
        self.assertEqual(rc, 0)
        self.assertEqual(os.path.getsize(out), len(DATA))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = client.main(["--url", self.base, "--key", KEY, "resolve", "abc", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())["slug"], "abc")
        with contextlib.redirect_stderr(io.StringIO()):
            rc = client.main(["--url", self.base, "--key", KEY, "resolve", "missing"])
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
