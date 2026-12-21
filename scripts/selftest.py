#!/usr/bin/env python3
"""Live selftest: runs the whole API against the real upstream.

    KEY=your-key python3 scripts/selftest.py [--base http://127.0.0.1:8000]
    [--url kiss-of-fortune-2_v1] [--admin your-admin-key]

Checks: health, auth, resolve, info, search, browse, batch, HEAD, a Range round
trip, last bytes, an out-of-range 416, favorites, playlists and (with --admin)
metrics and a managed key round trip. Exits non-zero on the first failure.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

PASSED = 0


def ok(label: str, condition: bool, detail: str = "") -> None:
    global PASSED
    if not condition:
        print(f"  FAIL  {label} {detail}")
        raise SystemExit(1)
    PASSED += 1
    print(f"  ok    {label}{(' - ' + detail) if detail else ''}")


class Client:
    def __init__(self, base: str, key: str):
        self.base = base.rstrip("/")
        self.key = key

    def request(self, path: str, method: str = "GET", body: dict | None = None,
                headers: dict | None = None):
        h = {}
        if self.key:
            h["X-API-Key"] = self.key
        if headers:
            h.update(headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    def json(self, path: str, **kw):
        status, raw, _h = self.request(path, **kw)
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            data = {"raw": raw[:200].decode("utf-8", "replace")}
        return status, data


def run(base: str, key: str, target: str, admin: str = "") -> None:
    c = Client(base, key)

    print("health")
    status, data = c.json("/health")
    ok("health is 200", status == 200 and data.get("ok") is True, str(status))
    status, data = c.json("/healthz")
    ok("healthz is 200", status == 200, str(status))

    if key:
        print("auth")
        c_no_key = Client(base, "")
        status, _ = c_no_key.json(f"/api/v1/info?url={urllib.parse.quote(target)}")
        ok("missing key rejected", status == 401, str(status))
        c2 = Client(base, "wrong-key")
        status, _ = c2.json(f"/api/v1/info?url={urllib.parse.quote(target)}")
        ok("wrong key rejected", status == 401, str(status))

    print("info")
    status, data = c.json(f"/api/v1/info?url={urllib.parse.quote(target)}")
    ok("info is 200", status == 200, str(status))
    video = data.get("video", {})
    ok("has title", bool(video.get("title")), str(video.get("title")))
    ok("has formats", len(video.get("formats", [])) > 0, str([f["quality"] for f in video.get("formats", [])]))
    slug = video.get("slug") or target
    status, data = c.json(f"/api/v1/info?url=/video/{slug}/")
    ok("site-relative path normalizes", status == 200 and data.get("video", {}).get("slug") == slug)
    if video.get("id"):
        status, data = c.json(f"/api/v1/info?url={video['id']}")
        ok("numeric id resolves to the same slug", status == 200 and data.get("video", {}).get("slug") == slug)
    status, _ = c.json("/api/v1/info?url=" + urllib.parse.quote("https://example.com/video/x/"))
    ok("foreign host -> 400", status == 400, str(status))
    status, _ = c.json("/api/v1/info?url=this-does-not-exist-zzz9")
    ok("unknown video -> 404", status == 404, str(status))

    print("search and browse")
    status, data = c.json("/api/v1/search?q=test&page=1")
    ok("search is 200", status == 200 and len(data.get("results", [])) > 0, str(status))
    status, data = c.json("/api/v1/search?q=test&duration_min=60&sort=duration&limit=3")
    ok("filtered search returns items", status == 200 and data.get("returned", 0) <= 3 and "count" in data,
       str(data.get("count")))
    status, data = c.json("/api/v1/browse?limit=2")
    ok("browse is 200", status == 200 and len(data.get("items", [])) > 0, str(status))
    status, _ = c.json("/api/v1/search?q=test&sort=bogus")
    ok("bad sort -> 400", status == 400, str(status))

    print("resolve and batch")
    status, data = c.json(f"/api/v1/resolve?url={urllib.parse.quote(slug)}&quality=720&fallback=1")
    ok("resolve is 200", status == 200 and str(data.get("url", "")).startswith("https://"), str(status))
    ok("resolve has download_path", str(data.get("download_path", "")).startswith("/api/v1/download"), data.get("download_path", ""))
    qualities = [f["quality"] for f in video.get("formats", [])]
    best = max(qualities)
    status, data = c.json("/api/v1/resolve/batch", method="POST",
                          body={"urls": [slug, "not-a-real-video-zzz9"], "quality": str(best)})
    results = data.get("results", [])
    ok("batch returns 2 results", status == 200 and data.get("count") == 2, str(status))
    ok("batch item ok", bool(results) and results[0].get("ok") is True)
    ok("batch item error", len(results) > 1 and results[1].get("ok") is False and results[1].get("error", {}).get("code") == "not_found")
    status, _ = c.json("/api/v1/resolve/batch", method="POST", body={"urls": []})
    ok("empty batch -> 400", status == 400, str(status))

    print("stream")
    q = 480 if 480 in qualities else min(qualities)
    dl = f"/api/v1/download?url={urllib.parse.quote(slug)}&quality={q}"
    status, raw, hdrs = c.request(dl, headers={"Range": "bytes=0-131071"})
    if status == 429:
        print("  skip  site is rate-limiting get_stream right now (429)")
    else:
        ok("range request -> 206 or 200", status in (200, 206), str(status))
        if status == 206:
            ok("body length matches range", len(raw) == 131072, str(len(raw)))
            ok("mp4 magic bytes", raw[4:8] == b"ftyp", str(raw[:12]))
            cr = hdrs.get("Content-Range") or hdrs.get("content-range") or ""
            ok("content-range set", cr.startswith("bytes 0-131071/"), cr)
            total = int(cr.rsplit("/", 1)[-1])
        else:
            total = len(raw)
        status, raw, hdrs = c.request(dl, method="HEAD")
        ok("HEAD ok", status in (200, 206), str(status))
        cl = int(hdrs.get("Content-Length") or hdrs.get("content-length") or 0)
        ok("HEAD size matches", cl == total, f"{cl} vs {total}")
        tail = max(0, total - 1024)
        status, raw, hdrs = c.request(dl, headers={"Range": f"bytes={tail}-{total - 1}"})
        ok("last kilobyte served", status == 206 and len(raw) == 1024, f"{status}/{len(raw)}")
        status, raw, _ = c.request(dl, headers={"Range": "bytes=99999999999-"})
        ok("out-of-range -> 416", status == 416, str(status))

    print("favorites and playlists")
    status, data = c.json("/api/v1/favorites", method="POST", body={"target": slug})
    ok("favorite added", status in (200, 201), str(status))
    status, data = c.json("/api/v1/favorites")
    items = data.get("items", [])
    ok("favorite listed", any(i.get("slug") == slug for i in items), str(len(items)))
    vid = next((i.get("video_id") for i in items if i.get("slug") == slug), None)
    if vid:
        status, _ = c.json(f"/api/v1/favorites/{urllib.parse.quote(str(vid))}", method="DELETE")
        ok("favorite removed", status == 200, str(status))
    name = "selftest-playlist"
    status, data = c.json("/api/v1/playlists", method="POST", body={"name": name})
    if status == 409:
        status, data = c.json("/api/v1/playlists")
        pid = next((p["id"] for p in data.get("playlists", []) if p.get("name") == name), None)
    else:
        pid = data.get("playlist", {}).get("id")
    ok("playlist created", status in (200, 201) and bool(pid), str(status))
    status, _ = c.json(f"/api/v1/playlists/{pid}/items", method="POST", body={"target": slug})
    ok("playlist item added", status in (200, 201), str(status))
    status, data = c.json(f"/api/v1/playlists/{pid}")
    ok("playlist has the item", len(data.get("playlist", {}).get("items", [])) >= 1)
    status, _ = c.json(f"/api/v1/playlists/{pid}", method="DELETE")
    ok("playlist deleted", status == 200, str(status))

    print("ui")
    status, raw, hdrs = c.request("/ui")
    ok("ui renders", status == 200 and b"<html" in raw.lower())
    status, raw, _ = c.request("/ui/session", method="POST", body={"key": key or "any"})
    ok("ui session signs in", status == 200, str(status))

    if admin:
        print("admin")
        ah = {"X-Admin-Key": admin}
        status, data, _ = c.request("/api/v1/metrics", headers=ah)
        ok("metrics is 200", status == 200 and b"requests" in data, str(status))
        status, data, _ = c.request("/api/v1/admin/keys", method="POST", headers=ah,
                                    body={"name": "selftest-key", "rate_limit": 30})
        if status == 409:
            c.request("/api/v1/admin/keys/selftest-key", method="DELETE", headers=ah)
            status, data, _ = c.request("/api/v1/admin/keys", method="POST", headers=ah,
                                        body={"name": "selftest-key", "rate_limit": 30})
        ok("managed key created", status == 201, str(status))
        created = json.loads(data).get("key", {})
        new_key = created.get("key", "")
        ok("managed key returned once", new_key.startswith("tdk_"))
        c3 = Client(base, new_key)
        status, _ = c3.json(f"/api/v1/info?url={urllib.parse.quote(slug)}")
        ok("managed key works", status == 200, str(status))
        status, _, _h = c.request("/api/v1/admin/keys/selftest-key", method="DELETE", headers=ah)
        ok("managed key revoked", status == 200, str(status))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.environ.get("BASE", "http://127.0.0.1:8000"))
    ap.add_argument("--key", default=os.environ.get("KEY", ""))
    ap.add_argument("--admin", default=os.environ.get("ADMIN", ""))
    ap.add_argument("--url", default=os.environ.get("SLUG", "kiss-of-fortune-2_v1"))
    args = ap.parse_args()
    print(f"selftest against {args.base}, target={args.url}")
    run(args.base, args.key, args.url, args.admin)
    print(f"\nALL PASSED ({PASSED} checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
