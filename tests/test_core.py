"""Offline unit tests for pure functions in tpdown_api."""
import os
import tempfile
import unittest

os.environ.setdefault("TPDOWN_DATABASE_PATH", os.path.join(tempfile.gettempdir(), "tpdown-unittest.sqlite3"))

import tpdown_api as api  # noqa: E402


class NormalizeTargetTests(unittest.TestCase):
    def test_bare_slug(self):
        self.assertEqual(api.normalize_video_target("kiss-of-fortune-2_v1"),
                         "https://www.thepornbang.com/video/kiss-of-fortune-2_v1/")

    def test_site_relative_path(self):
        self.assertEqual(api.normalize_video_target("/video/abc/"),
                         "https://www.thepornbang.com/video/abc/")
        self.assertEqual(api.normalize_video_target("video/abc/"),
                         "https://www.thepornbang.com/video/abc/")

    def test_full_url_with_query_and_hash(self):
        self.assertEqual(
            api.normalize_video_target("https://www.thepornbang.com/video/abc/?x=1#y"),
            "https://www.thepornbang.com/video/abc/",
        )

    def test_numeric_id(self):
        self.assertEqual(api.normalize_video_target("11581"),
                         "https://www.thepornbang.com/video/11581/")

    def test_foreign_host_rejected(self):
        with self.assertRaises(api.ApiError) as ctx:
            api.normalize_video_target("https://example.com/video/abc/")
        self.assertEqual(ctx.exception.status, 400)

    def test_empty_rejected(self):
        with self.assertRaises(api.ApiError):
            api.normalize_video_target("  ")


class RangeTests(unittest.TestCase):
    def test_common_ranges(self):
        self.assertEqual(api._parse_range("bytes=0-1023", 5000), (0, 1023))
        self.assertEqual(api._parse_range("bytes=1000-", 5000), (1000, 4999))
        self.assertEqual(api._parse_range("bytes=-500", 5000), (4500, 4999))
        self.assertIsNone(api._parse_range("bytes=abc", 5000))
        self.assertIsNone(api._parse_range("bytes=10-5", 5000))
        # open-ended range at or past the total stays a range so callers send 416
        self.assertEqual(api._parse_range("bytes=99999999999-", 5000), (99999999999, 4999))
        self.assertEqual(api._parse_range("bytes=5000-", 5000), (5000, 4999))

    def test_duration_to_seconds(self):
        self.assertEqual(api.duration_to_seconds("42:36"), 2556)
        self.assertEqual(api.duration_to_seconds("1:02:03"), 3723)
        self.assertEqual(api.duration_to_seconds("90"), 90)
        self.assertIsNone(api.duration_to_seconds("n/a"))


SAMPLE_LISTING = """
<div class="row item">
<a  class="thumb " href="https://www.thepornbang.com/video/first_video/" title="First Video" >
 <div class="box-img"><img data-original="/images/thumb/1.webp" class="lazy-load thumb-img"><span class="hd-icon qhd">4K</span></div>
 <span class="duration"><span class="value">42:36</span></span>
</a></div>
<div class="row item">
<a  class="thumb " href="https://www.thepornbang.com/video/second_video/" title="Second Video" >
 <div class="box-img"><img data-original="/images/thumb/2.webp" class="lazy-load thumb-img"></div>
 <span class="duration"><span class="value">10:00</span></span>
</a></div>
"""


class ListingTests(unittest.TestCase):
    def test_parse_listing(self):
        items = api.parse_search_page(SAMPLE_LISTING)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["title"], "First Video")
        self.assertEqual(items[0]["duration_seconds"], 2556)
        self.assertEqual(items[0]["badge"], "4K")
        self.assertTrue(items[0]["thumbnail"].startswith("https://www.thepornbang.com/"))

    def test_filter_duration_and_sort(self):
        items = api.parse_search_page(SAMPLE_LISTING)
        base = {"category": None, "tag": None, "duration_min": None, "duration_max": None,
                "uploaded_after": None, "uploaded_before": None, "sort": "duration", "limit": 20}
        res = api.filter_listing(items, base)
        self.assertEqual([i["slug"] for i in res["items"]], ["second_video", "first_video"])
        res = api.filter_listing(items, dict(base, duration_min=1800, sort="newest"))
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["items"][0]["slug"], "first_video")
        res = api.filter_listing(items, dict(base, title_sort=None, sort="title", limit=1))
        self.assertEqual(res["returned"], 1)
        self.assertEqual(res["items"][0]["title"], "First Video")

    def test_filter_params_validation(self):
        self.assertEqual(api._filter_params({"limit": ["5"], "sort": ["oldest"]})["limit"], 5)
        with self.assertRaises(api.ApiError):
            api._filter_params({"sort": ["bogus"]})
        with self.assertRaises(api.ApiError):
            api._filter_params({"limit": ["999"]})
        with self.assertRaises(api.ApiError):
            api._filter_params({"uploaded_after": ["21-12-2026"]})


PAGE = """
<h1 class="title-name">Kiss Of Fortune 2</h1>
<script>
video_id: '11581',
video_url: 'https://www.thepornbang.com/get_stream/11581-480.mp4?md5=abc&timestamp=1',
video_url_text: '480p',
video_alt_url: 'https://www.thepornbang.com/get_stream/11581-720.mp4?md5=def&timestamp=1',
video_alt_url_text: '720p',
video_tags: 'Strap-on, Lesbian',
video_categories: 'Lesbian',
generate_mp4('AAAA', 'passphrase', '1,2', '11581')
</script>
<meta property="video:duration" content="2275">
"""


class VideoPageTests(unittest.TestCase):
    def test_parse_video_page(self):
        info = api.parse_video_page(PAGE, "https://www.thepornbang.com/video/kiss-of-fortune-2_v1/")
        self.assertEqual(info["id"], 11581)
        self.assertEqual(info["slug"], "kiss-of-fortune-2_v1")
        self.assertEqual(info["title"], "Kiss Of Fortune 2")
        self.assertEqual(info["duration_seconds"], 2275)
        self.assertEqual([f["quality"] for f in info["formats"]], [480, 720])
        self.assertEqual(info["categories"], ["Lesbian"])
        self.assertEqual(info["tags"], ["Strap-on", "Lesbian"])
        self.assertIsNotNone(info["_okru"])
        self.assertEqual(api.parse_quality("best", info["formats"]), 720)
        self.assertEqual(api.available_qualities(info["formats"]), [480, 720])


class ProxyWarningTests(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(api.proxy_warnings(""), [])

    def test_bad_scheme(self):
        self.assertTrue(any("scheme" in w for w in api.proxy_warnings("socks5://host:1080")))

    def test_rotating_username(self):
        ws = api.proxy_warnings("http://user-rotate-1:pass@127.0.0.1:1")
        self.assertTrue(any("rotating" in w for w in ws))

    def test_missing_sticky_marker(self):
        ws = api.proxy_warnings("http://user:pass@127.0.0.1:1")
        self.assertTrue(any("sticky session marker" in w for w in ws))


class AuthModeTests(unittest.TestCase):
    def test_admin_key_alone_keeps_api_auth_off(self):
        old_keys, old_admin = api.API_KEYS[:], api.ADMIN_KEY
        try:
            api.API_KEYS[:] = []
            api.ADMIN_KEY = "admin-only"
            self.assertFalse(api.auth_enabled())
        finally:
            api.API_KEYS[:] = old_keys
            api.ADMIN_KEY = old_admin

    def test_any_api_key_turns_auth_on(self):
        old_keys, old_admin = api.API_KEYS[:], api.ADMIN_KEY
        try:
            api.API_KEYS[:] = ["k1"]
            api.ADMIN_KEY = "admin-only"
            self.assertTrue(api.auth_enabled())
        finally:
            api.API_KEYS[:] = old_keys
            api.ADMIN_KEY = old_admin


class CacheTests(unittest.TestCase):
    def test_ttl(self):
        c = api.TTLCache(1)
        c.put("a", 1)
        self.assertEqual(c.get("a"), 1)
        c._data["a"] = (0, 1)
        self.assertIsNone(c.get("a"))


if __name__ == "__main__":
    unittest.main()
