"""HTTP tests against the real handler with a mocked upstream."""
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

import tpdown_api as api


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class FakeUpstream:
    """Minimal UpstreamResponse stand-in for stream tests."""

    def __init__(self, data: bytes, status: int = 200, content_type: str = "video/mp4"):
        self._buf = io.BytesIO(data)
        self.status = status
        self.headers = {"Content-Type": content_type, "Content-Length": str(len(data))}
        self.url = ""

    def read(self, n=65536):
        return self._buf.read(n)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


VIDEO = {
    "id": 11581, "slug": "kiss-of-fortune-2_v1", "title": "Kiss Of Fortune 2",
    "url": "https://www.thepornbang.com/video/kiss-of-fortune-2_v1/",
    "description": "", "duration_seconds": 2275, "duration": "37:55",
    "upload_date": "2026-12-04", "thumbnail": "https://www.thepornbang.com/images/thumb/11581.webp",
    "categories": [], "tags": [],
    "formats": [
        {"quality": 480, "label": "480p", "url": "https://www.thepornbang.com/get_stream/11581-480.mp4?md5=a"},
        {"quality": 720, "label": "720p", "url": "https://www.thepornbang.com/get_stream/11581-720.mp4?md5=b"},
    ],
    "_okru": None,
}

STREAM_BYTES = bytes(range(256)) * 64  # 16 KiB


class ServerCase(unittest.TestCase):
    api_key = "test-key"
    admin_key = "admin-key"
    rate_limit = 0

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="tpdown-test-")
        cls._old = (api.API_KEYS[:], api.API_KEY, api.ADMIN_KEY, api.RATE_LIMIT_PER_MIN,
                    api.DATABASE_PATH, api._db_ready, api.fetch_video_info, api.Handler._open_stream_source)

        api.API_KEYS[:] = [cls.api_key]
        api.API_KEY = cls.api_key
        api.ADMIN_KEY = cls.admin_key
        api.RATE_LIMIT_PER_MIN = cls.rate_limit
        api.DATABASE_PATH = os.path.join(cls._tmp, "test.sqlite3")
        api._db_ready = False
        api._page_cache._data.clear()
        api._hits.clear()

        def fake_video_info(raw, use_cache=True):
            target = api.normalize_video_target(raw)
            if "bad-slug" in target:
                raise api.ApiError(404, "not_found", "No video streams found on that page")
            info = dict(VIDEO)
            info["url"] = target
            return info

        def fake_open(self, info, fmt, quality, range_header=None, prefer_mirror=False):
            if range_header:
                group = range_header.strip()[6:]
                a, _, b = group.partition("-")
                start = int(a) if a else 0
                end = int(b) if b else len(STREAM_BYTES) - 1
                end = min(end, len(STREAM_BYTES) - 1)
                if start >= len(STREAM_BYTES) or end < start:
                    r = FakeUpstream(b"", status=416)
                    r.headers["Content-Range"] = f"bytes */{len(STREAM_BYTES)}"
                    return r
                data = STREAM_BYTES[start:end + 1]
                r = FakeUpstream(data, status=206)
                r.headers["Content-Range"] = f"bytes {start}-{end}/{len(STREAM_BYTES)}"
                r.headers["Content-Length"] = str(len(data))
                return r
            return FakeUpstream(STREAM_BYTES)

        api.fetch_video_info = fake_video_info
        api.Handler._open_stream_source = fake_open

        cls.server = api.ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        (api.API_KEYS[:], api.API_KEY, api.ADMIN_KEY, api.RATE_LIMIT_PER_MIN,
         api.DATABASE_PATH, api._db_ready, api.fetch_video_info, api.Handler._open_stream_source) = cls._old
        api._hits.clear()

    def request(self, path, method="GET", data=None, headers=None, raw=False):
        h = dict(headers or {})
        body = None
        if data is not None:
            body = json.dumps(data).encode()
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=body,
                                     headers=h, method=method)
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(req, timeout=10) as resp:
                content = resp.read()
                status = resp.status
                hdrs = dict(resp.headers)
        except urllib.error.HTTPError as exc:
            content = exc.read()
            status = exc.code
            hdrs = dict(exc.headers)
        if raw:
            return status, content, hdrs
        try:
            return status, json.loads(content.decode())
        except Exception:
            return status, content.decode("utf-8", "replace")

    def auth(self, extra=None):
        h = {"X-API-Key": self.api_key}
        if extra:
            h.update(extra)
        return h


class ApiTests(ServerCase):
    def test_health_and_docs(self):
        status, body = self.request("/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(body["auth"])
        self.assertEqual(self.request("/healthz")[0], 200)
        self.assertEqual(self.request("/")[0], 200)
        self.assertEqual(self.request("/ui")[0], 200)

    def test_auth_methods(self):
        self.assertEqual(self.request("/api/v1/info?url=kiss-of-fortune-2_v1")[0], 401)
        self.assertEqual(self.request("/api/v1/info?url=kiss-of-fortune-2_v1",
                                      headers={"X-API-Key": "wrong"})[0], 401)
        self.assertEqual(self.request("/api/v1/info?url=kiss-of-fortune-2_v1", headers=self.auth())[0], 200)
        self.assertEqual(self.request("/api/v1/info?url=kiss-of-fortune-2_v1",
                                      headers={"Authorization": f"Bearer {self.api_key}"})[0], 200)
        self.assertEqual(self.request(f"/api/v1/info?url=kiss-of-fortune-2_v1&api_key={self.api_key}")[0], 200)

    def test_relative_path_and_batch(self):
        status, body = self.request("/api/v1/info?url=/video/kiss-of-fortune-2_v1/", headers=self.auth())
        self.assertEqual(status, 200)
        self.assertEqual(body["video"]["slug"], "kiss-of-fortune-2_v1")
        status, body = self.request("/api/v1/resolve/batch", method="POST",
                                    headers=self.auth(),
                                    data={"urls": ["kiss-of-fortune-2_v1", "bad-slug_1"], "quality": "720"})
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 2)
        self.assertTrue(body["results"][0]["ok"])
        self.assertEqual(body["results"][0]["quality"], 720)
        self.assertFalse(body["results"][1]["ok"])
        self.assertEqual(body["results"][1]["error"]["code"], "not_found")
        # empty and oversized batches
        self.assertEqual(self.request("/api/v1/resolve/batch", method="POST", headers=self.auth(),
                                      data={"urls": []})[0], 400)
        self.assertEqual(self.request("/api/v1/resolve/batch", method="POST", headers=self.auth(),
                                      data={"urls": ["a"] * (api.MAX_BATCH + 1)})[0], 413)

    def test_search_and_browse_filters(self):
        old_search, old_browse = api.search_videos, api.browse_videos
        items = api.parse_search_page(
            '<div class="row item"><a class="thumb " href="https://www.thepornbang.com/video/a/" title="A">'
            '<span class="duration"><span class="value">40:00</span></span></a></div>'
        )
        api.search_videos = lambda q, page, filters=None: {
            "query": q, "page": page, "next_page": 2,
            "results": items if not filters else api.filter_listing(items, filters)["items"],
            **({} if not filters else {"count": api.filter_listing(items, filters)["count"],
                                       "returned": api.filter_listing(items, filters)["returned"]}),
        }
        try:
            status, body = self.request("/api/v1/search?q=test&duration_min=1800&limit=1", headers=self.auth())
            self.assertEqual(status, 200)
            self.assertEqual(body["count"], 1)
            self.assertEqual(body["results"][0]["slug"], "a")
            status, body = self.request("/api/v1/search?q=test&sort=bogus", headers=self.auth())
            self.assertEqual(status, 400)
        finally:
            api.search_videos = old_search
            api.browse_videos = old_browse

    def test_stream_range_head_and_416(self):
        status, content, hdrs = self.request(
            "/api/v1/download?url=kiss-of-fortune-2_v1&quality=480", headers=self.auth(extra={"Range": "bytes=0-1023"}), raw=True)
        self.assertEqual(status, 206)
        self.assertEqual(len(content), 1024)
        self.assertEqual(content, STREAM_BYTES[:1024])
        self.assertIn("bytes 0-1023/", hdrs.get("Content-Range", ""))
        status, content, hdrs = self.request("/api/v1/download?url=kiss-of-fortune-2_v1&quality=480",
                                             headers=self.auth(extra={"Range": "bytes=99999999-"}), raw=True)
        self.assertEqual(status, 416)
        status, content, hdrs = self.request("/api/v1/download?url=kiss-of-fortune-2_v1&quality=480",
                                             headers=self.auth(), raw=True)
        self.assertEqual(status, 200)
        self.assertEqual(len(content), len(STREAM_BYTES))

    def test_redirect(self):
        status, content, hdrs = self.request("/api/v1/redirect?url=kiss-of-fortune-2_v1&quality=720",
                                             headers=self.auth(), raw=True)
        self.assertEqual(status, 302)
        self.assertIn("get_stream/11581-720.mp4", hdrs.get("Location", ""))

    def test_favorites_and_playlists(self):
        status, body = self.request("/api/v1/favorites", headers=self.auth())
        self.assertEqual(status, 200)
        status, body = self.request("/api/v1/favorites", method="POST", headers=self.auth(),
                                    data={"target": "kiss-of-fortune-2_v1"})
        self.assertEqual(status, 201)
        self.assertEqual(body["slug"], "kiss-of-fortune-2_v1")
        status, body = self.request("/api/v1/favorites", headers=self.auth())
        self.assertEqual(len(body["items"]), 1)
        vid = body["items"][0]["video_id"]
        self.assertEqual(self.request(f"/api/v1/favorites/{vid}", method="DELETE", headers=self.auth())[0], 200)
        self.assertEqual(self.request("/api/v1/favorites", headers=self.auth())[1]["items"], [])

        status, body = self.request("/api/v1/playlists", method="POST", headers=self.auth(), data={"name": "Later"})
        self.assertEqual(status, 201)
        pid = body["playlist"]["id"]
        self.assertEqual(self.request("/api/v1/playlists", method="POST", headers=self.auth(),
                                      data={"name": "Later"})[0], 409)
        status, body = self.request(f"/api/v1/playlists/{pid}/items", method="POST", headers=self.auth(),
                                    data={"target": "kiss-of-fortune-2_v1"})
        self.assertEqual(status, 201)
        status, body = self.request(f"/api/v1/playlists/{pid}", headers=self.auth())
        self.assertEqual(len(body["playlist"]["items"]), 1)
        status, body = self.request("/api/v1/playlists", headers=self.auth())
        builtin = next(p["id"] for p in body["playlists"] if p["builtin"])
        self.assertEqual(self.request(f"/api/v1/playlists/{builtin}", method="DELETE", headers=self.auth())[0], 400)
        self.assertEqual(self.request(f"/api/v1/playlists/{pid}", method="DELETE", headers=self.auth())[0], 200)

    def test_bad_filter_values(self):
        for name in ("duration_min", "duration_max"):
            status, body = self.request(f"/api/v1/search?q=test&{name}=abc", headers=self.auth())
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "bad_request")
        status, body = self.request("/api/v1/search?q=test&duration_min=-5", headers=self.auth())
        self.assertEqual(status, 400)

    def test_favorites_per_key_do_not_collide(self):
        api.API_KEYS.append("second-key")
        try:
            self.assertEqual(self.request("/api/v1/favorites", headers=self.auth())[0], 200)
            status, body = self.request("/api/v1/favorites", headers={"X-API-Key": "second-key"})
            self.assertEqual(status, 200)
            self.assertEqual(body["items"], [])
        finally:
            api.API_KEYS.remove("second-key")

    def test_admin_key_alone_leaves_api_open(self):
        old_keys = api.API_KEYS[:]
        try:
            api.API_KEYS[:] = []
            status, body = self.request("/api/v1/favorites")
            self.assertEqual(status, 200)
            status, body = self.request("/health")
            self.assertFalse(body["auth"])
            # admin endpoints still need the admin key
            self.assertEqual(self.request("/api/v1/metrics")[0], 401)
            status, _ = self.request("/api/v1/metrics", headers={"X-Admin-Key": self.admin_key})
            self.assertEqual(status, 200)
        finally:
            api.API_KEYS[:] = old_keys

    def test_admin_keys_and_metrics(self):
        self.assertEqual(self.request("/api/v1/metrics")[0], 401)
        status, body = self.request("/api/v1/admin/keys", method="POST",
                                    headers={"X-Admin-Key": self.admin_key},
                                    data={"name": "client-1", "rate_limit": 30})
        self.assertEqual(status, 201)
        new_key = body["key"]["key"]
        self.assertTrue(new_key.startswith("tdk_"))
        # the managed key works for normal calls
        self.assertEqual(self.request("/api/v1/info?url=kiss-of-fortune-2_v1",
                                      headers={"X-API-Key": new_key})[0], 200)
        status, body = self.request("/api/v1/admin/keys", headers={"X-Admin-Key": self.admin_key})
        self.assertEqual(len(body["keys"]), 1)
        # duplicate name
        self.assertEqual(self.request("/api/v1/admin/keys", method="POST",
                                      headers={"X-Admin-Key": self.admin_key},
                                      data={"name": "client-1"})[0], 409)
        self.assertEqual(self.request("/api/v1/admin/keys/client-1", method="DELETE",
                                      headers={"X-Admin-Key": self.admin_key})[0], 200)
        self.assertEqual(self.request("/api/v1/info?url=kiss-of-fortune-2_v1",
                                      headers={"X-API-Key": new_key})[0], 401)
        status, body = self.request("/api/v1/metrics", headers={"X-Admin-Key": self.admin_key})
        self.assertEqual(status, 200)
        self.assertGreater(body["requests"], 0)

    def test_ui_session_cookie(self):
        status, body, hdrs = self.request("/ui/session", method="POST",
                                          data={"key": self.api_key}, raw=True)
        self.assertEqual(status, 200)
        cookie = hdrs.get("Set-Cookie", "")
        self.assertIn("tpdown_api_key=", cookie)
        self.assertIn("HttpOnly", cookie)
        status, body = self.request("/api/v1/info?url=kiss-of-fortune-2_v1",
                                    headers={"Cookie": cookie.split(";")[0]})
        self.assertEqual(status, 200)
        status, body = self.request("/ui/session", method="POST", data={"key": "nope"})
        self.assertEqual(status, 401)
        status, body = self.request("/ui/session")
        self.assertEqual(status, 200)
        self.assertFalse(body["signed_in"])
        status, body = self.request("/ui/session", headers={"Cookie": cookie.split(";")[0]})
        self.assertEqual(status, 200)
        self.assertTrue(body["signed_in"])


class RateLimitCase(ServerCase):
    api_key = "rl-key"
    admin_key = ""
    rate_limit = 2

    def test_rate_limit_metadata_not_stream(self):
        h = {"X-API-Key": self.api_key}
        self.assertEqual(self.request("/api/v1/info?url=kiss-of-fortune-2_v1", headers=h)[0], 200)
        self.assertEqual(self.request("/api/v1/info?url=kiss-of-fortune-2_v1", headers=h)[0], 200)
        status, body = self.request("/api/v1/info?url=kiss-of-fortune-2_v1", headers=h)
        self.assertEqual(status, 429)
        self.assertEqual(body["error"]["code"], "rate_limit")
        # stream endpoints are not rate limited
        self.assertEqual(self.request("/api/v1/download?url=kiss-of-fortune-2_v1&quality=480", headers=h)[0], 200)

    def test_admin_disabled_without_key(self):
        self.assertEqual(self.request("/api/v1/metrics")[0], 503)


if __name__ == "__main__":
    unittest.main()
