#!/usr/bin/env python3
"""
tpdown-api -- Video downloader API for https://www.thepornbang.com/

Zero dependencies (Python 3.8+ standard library only).

Endpoints
---------
GET /health
GET /api/v1/search?q=...&page=1
GET /api/v1/info?url=<video url | slug>
GET /api/v1/resolve?url=...&quality=720[&fallback=1]
GET /api/v1/download?url=...&quality=720[&filename=...]
GET /api/v1/redirect?url=...&quality=720

Auth: send your API key as `X-API-Key: <key>` header or `?api_key=<key>`.
Set the key with env TPDOWN_API_KEY (or API_KEY). If neither is set, auth is disabled.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html as html_mod
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.0.0"
SERVICE = "tpdown-api"

SITE = "https://www.thepornbang.com"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


API_KEY = (os.environ.get("TPDOWN_API_KEY") or os.environ.get("API_KEY") or "").strip()
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = _env_int("PORT", 8000)
CACHE_TTL = _env_int("CACHE_TTL", 15)            # seconds: parsed video page cache
FALLBACK_TTL = _env_int("FALLBACK_TTL", 600)     # seconds: ok.ru mirror URL cache
UPSTREAM_TIMEOUT = _env_int("UPSTREAM_TIMEOUT", 30)
PAGE_MAX_PAGE = 500
# A seek past this offset is worth asking the Range-capable mirror for,
# instead of discarding that many bytes from a fresh upstream connection.
LARGE_SEEK_BYTES = _env_int("LARGE_SEEK_BYTES", 8 * 1024 * 1024)


# --------------------------------------------------------------------------
# Pure-python AES-256-CBC decrypt (used to read the player's OK.ru session)
# --------------------------------------------------------------------------

_SBOX = (
    0x63,0x7c,0x77,0x7b,0xf2,0x6b,0x6f,0xc5,0x30,0x01,0x67,0x2b,0xfe,0xd7,0xab,0x76,
    0xca,0x82,0xc9,0x7d,0xfa,0x59,0x47,0xf0,0xad,0xd4,0xa2,0xaf,0x9c,0xa4,0x72,0xc0,
    0xb7,0xfd,0x93,0x26,0x36,0x3f,0xf7,0xcc,0x34,0xa5,0xe5,0xf1,0x71,0xd8,0x31,0x15,
    0x04,0xc7,0x23,0xc3,0x18,0x96,0x05,0x9a,0x07,0x12,0x80,0xe2,0xeb,0x27,0xb2,0x75,
    0x09,0x83,0x2c,0x1a,0x1b,0x6e,0x5a,0xa0,0x52,0x3b,0xd6,0xb3,0x29,0xe3,0x2f,0x84,
    0x53,0xd1,0x00,0xed,0x20,0xfc,0xb1,0x5b,0x6a,0xcb,0xbe,0x39,0x4a,0x4c,0x58,0xcf,
    0xd0,0xef,0xaa,0xfb,0x43,0x4d,0x33,0x85,0x45,0xf9,0x02,0x7f,0x50,0x3c,0x9f,0xa8,
    0x51,0xa3,0x40,0x8f,0x92,0x9d,0x38,0xf5,0xbc,0xb6,0xda,0x21,0x10,0xff,0xf3,0xd2,
    0xcd,0x0c,0x13,0xec,0x5f,0x97,0x44,0x17,0xc4,0xa7,0x7e,0x3d,0x64,0x5d,0x19,0x73,
    0x60,0x81,0x4f,0xdc,0x22,0x2a,0x90,0x88,0x46,0xee,0xb8,0x14,0xde,0x5e,0x0b,0xdb,
    0xe0,0x32,0x3a,0x0a,0x49,0x06,0x24,0x5c,0xc2,0xd3,0xac,0x62,0x91,0x95,0xe4,0x79,
    0xe7,0xc8,0x37,0x6d,0x8d,0xd5,0x4e,0xa9,0x6c,0x56,0xf4,0xea,0x65,0x7a,0xae,0x08,
    0xba,0x78,0x25,0x2e,0x1c,0xa6,0xb4,0xc6,0xe8,0xdd,0x74,0x1f,0x4b,0xbd,0x8b,0x8a,
    0x70,0x3e,0xb5,0x66,0x48,0x03,0xf6,0x0e,0x61,0x35,0x57,0xb9,0x86,0xc1,0x1d,0x9e,
    0xe1,0xf8,0x98,0x11,0x69,0xd9,0x8e,0x94,0x9b,0x1e,0x87,0xe9,0xce,0x55,0x28,0xdf,
    0x8c,0xa1,0x89,0x0d,0xbf,0xe6,0x42,0x68,0x41,0x99,0x2d,0x0f,0xb0,0x54,0xbb,0x16,
)
_INV_SBOX = [0] * 256
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i
_INV_SBOX = tuple(_INV_SBOX)
_RCON = (0x00, 0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36, 0x6C, 0xD8, 0xAB, 0x4D)


def _gmul(a: int, b: int) -> int:
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


def _key_expansion(key: bytes):
    nk = len(key) // 4
    nr = nk + 6
    w = [list(key[i * 4:(i + 1) * 4]) for i in range(nk)]
    for i in range(nk, 4 * (nr + 1)):
        temp = list(w[i - 1])
        if i % nk == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[b] for b in temp]
            temp[0] ^= _RCON[i // nk]
        elif nk > 6 and i % nk == 4:
            temp = [_SBOX[b] for b in temp]
        w.append([w[i - nk][j] ^ temp[j] for j in range(4)])
    return w, nr


def _aes_decrypt_block(block: bytes, w, nr: int) -> bytes:
    s = [[block[r + 4 * c] for c in range(4)] for r in range(4)]

    def add_rk(rk):
        for c in range(4):
            for r in range(4):
                s[r][c] ^= rk[c][r]

    add_rk(w[4 * nr:4 * nr + 4])
    for rnd in range(nr - 1, 0, -1):
        for r in range(1, 4):                      # InvShiftRows
            row = s[r]
            s[r] = row[-r:] + row[:-r]
        for r in range(4):                         # InvSubBytes
            for c in range(4):
                s[r][c] = _INV_SBOX[s[r][c]]
        add_rk(w[4 * rnd:4 * rnd + 4])
        for c in range(4):                         # InvMixColumns
            a0, a1, a2, a3 = s[0][c], s[1][c], s[2][c], s[3][c]
            s[0][c] = _gmul(a0, 14) ^ _gmul(a1, 11) ^ _gmul(a2, 13) ^ _gmul(a3, 9)
            s[1][c] = _gmul(a0, 9) ^ _gmul(a1, 14) ^ _gmul(a2, 11) ^ _gmul(a3, 13)
            s[2][c] = _gmul(a0, 13) ^ _gmul(a1, 9) ^ _gmul(a2, 14) ^ _gmul(a3, 11)
            s[3][c] = _gmul(a0, 11) ^ _gmul(a1, 13) ^ _gmul(a2, 9) ^ _gmul(a3, 14)
    for r in range(1, 4):
        row = s[r]
        s[r] = row[-r:] + row[:-r]
    for r in range(4):
        for c in range(4):
            s[r][c] = _INV_SBOX[s[r][c]]
    add_rk(w[0:4])
    return bytes(s[r][c] for c in range(4) for r in range(4))


def aes_256_cbc_decrypt(key: bytes, iv: bytes, ct: bytes) -> bytes:
    w, nr = _key_expansion(key)
    out = bytearray()
    prev = iv
    for i in range(0, len(ct), 16):
        blk = ct[i:i + 16]
        dec = _aes_decrypt_block(blk, w, nr)
        out += bytes(a ^ b for a, b in zip(dec, prev))
        prev = blk
    pad = out[-1] if out else 0
    if 1 <= pad <= 16 and out[-pad:] == bytes([pad]) * pad:
        del out[-pad:]
    return bytes(out)


# --------------------------------------------------------------------------
# Errors / helpers
# --------------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class TTLCache:
    def __init__(self, ttl: int):
        self.ttl = ttl
        self._data = {}
        self._lock = threading.Lock()

    def get(self, key):
        now = time.time()
        with self._lock:
            item = self._data.get(key)
            if not item:
                return None
            ts, val = item
            if now - ts > self.ttl:
                self._data.pop(key, None)
                return None
            return val

    def put(self, key, val):
        with self._lock:
            self._data[key] = (time.time(), val)
            if len(self._data) > 4096:  # keep memory bounded
                cutoff = time.time() - max(self.ttl, 60) * 4
                for k in [k for k, (ts, _) in self._data.items() if ts < cutoff]:
                    self._data.pop(k, None)


_page_cache = TTLCache(CACHE_TTL)
_okru_cache = TTLCache(FALLBACK_TTL)


class UpstreamResponse:
    """Thin holder around an urllib response (works for HTTPError too)."""

    def __init__(self, resp):
        self._resp = resp
        self.status = getattr(resp, "status", None) or getattr(resp, "code", 200)
        self.headers = resp.headers
        self._closed = False

    def read(self, n: int = 65536) -> bytes:
        try:
            return self._resp.read(n)
        except Exception:
            return b""

    def close(self):
        if not self._closed:
            self._closed = True
            try:
                self._resp.close()
            except Exception:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def http_open(url: str, headers: dict | None = None, timeout: int | None = None) -> UpstreamResponse:
    """Open a GET request; returns a response object even for 4xx/5xx."""
    hdrs = {"User-Agent": UA, "Accept-Encoding": "identity"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    try:
        resp = urllib.request.urlopen(req, timeout=timeout or UPSTREAM_TIMEOUT)
        return UpstreamResponse(resp)
    except urllib.error.HTTPError as e:
        return UpstreamResponse(e)
    except (socket.timeout, TimeoutError) as e:
        raise ApiError(504, "upstream_timeout", f"Upstream timeout: {e}")
    except urllib.error.URLError as e:
        raise ApiError(502, "upstream_error", f"Upstream unreachable: {e.reason}")
    except OSError as e:
        raise ApiError(502, "upstream_error", f"Upstream error: {e}")


def http_body(url: str, headers: dict | None = None, timeout: int | None = None, limit: int | None = None):
    with http_open(url, headers=headers, timeout=timeout) as r:
        parts, total = [], 0
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            parts.append(chunk)
            total += len(chunk)
            if limit is not None and total >= limit:
                break
        raw = b"".join(parts)
        if limit is not None:
            raw = raw[:limit]
        return r.status, r.headers, raw


# --------------------------------------------------------------------------
# Parsing: video page, search results
# --------------------------------------------------------------------------

def normalize_video_target(raw: str) -> str:
    """Accept full URL, site-relative URL, or bare slug -> canonical video page URL."""
    raw = (raw or "").strip()
    if not raw:
        raise ApiError(400, "bad_request", "Missing 'url' (video page URL or slug)")
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}", raw):
        return f"{SITE}/video/{raw}/"
    # Site-relative forms: "/video/<slug>/", "video/<slug>/", "//host/video/<slug>/"
    low = raw.lower()
    if re.match(r"^/?video/[^/?#]+", low):
        m = re.search(r"video/([^/?#]+)", raw)
        return f"{SITE}/video/{m.group(1)}/"
    if raw.startswith("//"):
        candidate = "https:" + raw
    elif "://" in raw:
        candidate = raw
    elif raw.startswith("/"):
        candidate = SITE + raw
    else:
        candidate = "https://" + raw
    p = urllib.parse.urlsplit(candidate)
    host = (p.hostname or "").lower()
    if host not in ("thepornbang.com", "www.thepornbang.com"):
        raise ApiError(400, "bad_request", "Only thepornbang.com video URLs are supported")
    m = re.search(r"/video/([^/?#]+)", p.path)
    if not m:
        raise ApiError(400, "bad_request", "URL must point to a /video/<slug>/ page")
    return f"{SITE}/video/{m.group(1)}/"


def _unescape(s: str) -> str:
    return html_mod.unescape(s).strip()


def _parse_formats(html_text: str) -> list:
    pairs = [
        ("video_url", "video_url_text", None),
        ("video_alt_url", "video_alt_url_text", "video_alt_url_hd"),
        ("video_alt_url2", "video_alt_url2_text", "video_alt_url2_hd"),
        ("video_alt_url3", "video_alt_url3_text", "video_alt_url3_4k"),
    ]
    out = []
    for key, text_key, _flag_key in pairs:
        m = re.search(rf"\b{key}\s*:\s*'([^']+)'", html_text)
        if not m:
            continue
        url = m.group(1).replace("\\/", "/")
        lm = re.search(rf"\b{text_key}\s*:\s*'([^']*)'", html_text)
        label = lm.group(1).strip() if lm else ""
        digits = re.search(r"\d+", label)
        if digits:
            quality = int(digits.group(0))
        else:
            qm = re.search(r"-(\d+)\.mp4", url)
            quality = int(qm.group(1)) if qm else None
        if quality is None:
            continue
        out.append({
            "quality": quality,
            "label": f"{quality}p" + (" (4K)" if quality >= 2160 else ""),
            "url": url,
        })
    # de-dup by quality, keep first
    seen, uniq = set(), []
    for f in sorted(out, key=lambda x: x["quality"]):
        if f["quality"] not in seen:
            seen.add(f["quality"])
            uniq.append(f)
    return uniq


def _fmt_duration(seconds: int | None) -> str | None:
    if seconds is None:
        return None
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def parse_video_page(html_text: str, page_url: str) -> dict:
    slug = urllib.parse.urlsplit(page_url).path.rstrip("/").split("/")[-1]

    title_m = re.search(r'<h1[^>]*class="[^"]*title-name[^"]*"[^>]*>(.*?)</h1>', html_text, re.S)
    title = _unescape(re.sub(r"<[^>]+>", "", title_m.group(1))) if title_m else None
    if not title:
        title = _unescape(_meta(html_text, "og:title") or slug)

    vid_m = re.search(r"\bvideo_id\s*:\s*'(\d+)'", html_text)
    vid = int(vid_m.group(1)) if vid_m else None

    duration = None
    dur_m = re.search(r'<meta[^>]*property="video:duration"[^>]*content="(\d+)"', html_text)
    if not dur_m:
        dur_m = re.search(r'<meta[^>]*content="(\d+)"[^>]*property="video:duration"', html_text)
    if dur_m:
        duration = int(dur_m.group(1))

    formats = _parse_formats(html_text)
    if not formats:
        raise ApiError(404, "not_found", "No video streams found on that page (video may be removed)")

    blob_m = re.search(
        r"generate_mp4\('([A-Za-z0-9+/=]+)',\s*'([^']*)',\s*'([^']*)',\s*'(\d+)'", html_text
    )
    okru = None
    if blob_m:
        okru = {
            "blob": blob_m.group(1),
            "passphrase": blob_m.group(2),
            "vids": blob_m.group(3),
        }

    tags_m = re.search(r"\bvideo_tags\s*:\s*'([^']*)'", html_text)
    cats_m = re.search(r"\bvideo_categories\s*:\s*'([^']*)'", html_text)

    def split_csv(s: str | None) -> list:
        if not s:
            return []
        return [x.strip() for x in s.split(",") if x.strip()]

    return {
        "id": vid,
        "slug": slug,
        "title": title,
        "url": page_url,
        "description": _unescape(_meta(html_text, "og:description") or ""),
        "duration_seconds": duration,
        "duration": _fmt_duration(duration),
        "upload_date": _meta(html_text, "ya:ovs:upload_date"),
        "thumbnail": _meta(html_text, "og:image"),
        "categories": split_csv(cats_m.group(1) if cats_m else None),
        "tags": split_csv(tags_m.group(1) if tags_m else None),
        "formats": formats,
        "_okru": okru,
    }


def _meta(html_text: str, prop: str) -> str | None:
    m = re.search(
        rf'<meta[^>]*(?:property|name)="{re.escape(prop)}"[^>]*content="([^"]*)"', html_text
    )
    if not m:
        m = re.search(
            rf'<meta[^>]*content="([^"]*)"[^>]*(?:property|name)="{re.escape(prop)}"', html_text
        )
    return _unescape(m.group(1)) if m else None


def fetch_video_info(raw_target: str, use_cache: bool = True) -> dict:
    page_url = normalize_video_target(raw_target)
    if use_cache:
        hit = _page_cache.get(page_url)
        if hit:
            return hit
    status, _headers, body = http_body(page_url, headers={"Referer": SITE + "/"}, timeout=UPSTREAM_TIMEOUT)
    if status != 200:
        raise ApiError(404 if status == 404 else 502, "upstream_error",
                       f"Could not load video page (upstream HTTP {status})")
    text = body.decode("utf-8", "replace")
    info = parse_video_page(text, page_url)
    _page_cache.put(page_url, info)
    return info


# --------------------------------------------------------------------------
# OK.ru mirror (fallback source: used when the site's stream token is cooling down)
# --------------------------------------------------------------------------

OKRU_APP_KEY = "CBAFJIICABABABABA"
OKRU_FIELDS = (
    "video.url_tiny,video.url_low,video.url_high,video.url_medium,"
    "video.url_quadhd,video.url_mobile,video.url_ultrahd,video.url_fullhd"
)
OKRU_QUALITY = {
    "url_tiny": 240,
    "url_low": 360,
    "url_medium": 480,
    "url_high": 720,
    "url_fullhd": 1080,
    "url_quadhd": 1440,
    "url_ultrahd": 2160,
    "url_mobile": 240,
}


def decrypt_okru_session(blob_b64: str, passphrase: str) -> str:
    payload = json.loads(base64.b64decode(blob_b64).decode("utf-8", "replace"))
    salt = bytes.fromhex(payload["salt"])
    iv = bytes.fromhex(payload["iv"])
    ct = base64.b64decode(payload["ciphertext"])
    iterations = int(payload.get("iterations") or 999)
    key = hashlib.pbkdf2_hmac("sha512", passphrase.encode(), salt, iterations, dklen=32)
    return aes_256_cbc_decrypt(key, iv, ct).decode("utf-8", "replace")


def fetch_okru_fallbacks(info: dict) -> dict:
    okru = info.get("_okru")
    if not okru:
        return {}
    cache_key = f"okru:{info.get('id')}:{okru.get('vids')}"
    hit = _okru_cache.get(cache_key)
    if hit is not None:
        return hit

    out = {}
    try:
        session_key = decrypt_okru_session(okru["blob"], okru["passphrase"])
        qs = urllib.parse.urlencode({
            "application_key": OKRU_APP_KEY,
            "fields": OKRU_FIELDS,
            "method": "video.get",
            "session_key": session_key,
            "vids": okru["vids"],
        })
        api_url = f"https://api.ok.ru/fb.do?{qs}"
        status, _h, body = http_body(api_url, timeout=20)
        if status == 200:
            data = json.loads(body.decode("utf-8", "replace"))
            for v in data.get("videos", []) or []:
                if not isinstance(v, dict):
                    continue
                for field, url in v.items():
                    q = OKRU_QUALITY.get(field)
                    if q and isinstance(url, str) and url.startswith("http"):
                        out.setdefault(q, url)
    except Exception:
        out = {}
    _okru_cache.put(cache_key, out)
    return out


# --------------------------------------------------------------------------
# Format selection
# --------------------------------------------------------------------------

def parse_quality(raw: str | None, formats: list) -> int:
    if not raw or raw.lower() in ("best", "max", "highest"):
        return max(f["quality"] for f in formats)
    m = re.search(r"\d+", str(raw))
    if not m:
        raise ApiError(400, "bad_request", "Invalid 'quality' (use e.g. 480, 720, 1080, 2160 or best)")
    return int(m.group(0))


def pick_format(formats: list, quality: int) -> dict | None:
    for f in formats:
        if f["quality"] == quality:
            return f
    return None


def available_qualities(formats: list) -> list:
    return [f["quality"] for f in formats]


# --------------------------------------------------------------------------
# Search
# --------------------------------------------------------------------------

def parse_search_page(html_text: str) -> list:
    results = []
    seen = set()
    anchor_re = re.compile(
        r'<a\b[^>]*\bclass="[^"]*\bthumb\b[^"]*"[^>]*\bhref="(https://www\.thepornbang\.com/video/[^"]+)"[^>]*\btitle="([^"]*)"[^>]*>',
        re.I,
    )
    matches = list(anchor_re.finditer(html_text))
    for i, m in enumerate(matches):
        url = _unescape(m.group(1))
        if url in seen:
            continue
        seen.add(url)
        block_end = matches[i + 1].start() if i + 1 < len(matches) else len(html_text)
        block = html_text[m.end():block_end]
        thumb_m = re.search(r'data-original="([^"]+)"', block)
        dur_m = re.search(r'class="duration"[\s\S]{0,400}?>\s*([0-9]{1,3}:[0-9]{2}(?::[0-9]{2})?)\s*<', block)
        slug = url.rstrip("/").split("/")[-1]
        results.append({
            "title": _unescape(m.group(2)),
            "slug": slug,
            "url": url,
            "thumbnail": (SITE + thumb_m.group(1)) if thumb_m and thumb_m.group(1).startswith("/") else (
                thumb_m.group(1) if thumb_m else None),
            "duration": dur_m.group(1) if dur_m else None,
        })
    return results


def search_videos(query: str, page: int) -> dict:
    query = (query or "").strip()
    if not query:
        raise ApiError(400, "bad_request", "Missing 'q' (search query)")
    if page < 1 or page > PAGE_MAX_PAGE:
        raise ApiError(400, "bad_request", f"'page' must be 1..{PAGE_MAX_PAGE}")
    q = urllib.parse.quote(query, safe="")
    path = f"{SITE}/search/{q}/" if page == 1 else f"{SITE}/search/{q}/{page}/"
    status, _h, body = http_body(path, headers={"Referer": SITE + "/"}, timeout=UPSTREAM_TIMEOUT)
    if status != 200:
        raise ApiError(502, "upstream_error", f"Search request failed (upstream HTTP {status})")
    results = parse_search_page(body.decode("utf-8", "replace"))
    return {
        "query": query,
        "page": page,
        "results": results,
        "next_page": (page + 1) if results else None,
    }


# --------------------------------------------------------------------------
# Response shaping
# --------------------------------------------------------------------------

def public_video(info: dict) -> dict:
    out = {k: v for k, v in info.items() if not k.startswith("_")}
    return out


def build_formats_for_api(info: dict) -> list:
    out = []
    for f in info["formats"]:
        out.append({
            "quality": f["quality"],
            "label": f["label"],
            "url": f["url"],
            "download_path": "/api/v1/download?" + urllib.parse.urlencode(
                {"url": info["slug"], "quality": f["quality"]}
            ),
        })
    return out


# --------------------------------------------------------------------------
# HTTP server
# --------------------------------------------------------------------------

def _clean_filename(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._-")
    return name[:120] or "video"


def _parse_range(header: str | None, total: int | None):
    """Parse 'bytes=start-end' -> (start, end) or None. Only single ranges supported."""
    if not header:
        return None
    m = re.match(r"\s*bytes=(\d*)-(\d*)\s*$", header)
    if not m:
        return None
    a, b = m.group(1), m.group(2)
    if a == "" and b == "":
        return None
    if a == "":
        # suffix range: last N bytes
        n = int(b)
        if total is None or n <= 0:
            return None
        start = max(0, total - n)
        return start, total - 1
    start = int(a)
    end = int(b) if b else (total - 1 if total is not None else None)
    if end is not None and end < start:
        return None
    return start, end


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"{SERVICE}/{VERSION}"

    # -- infra ---------------------------------------------------------------

    def log_message(self, fmt, *args):  # quiet default logging
        sys.stderr.write("[%s] %s - %s\n" % (
            time.strftime("%Y-%m-%d %H:%M:%S"), self.address_string(), fmt % args))

    def _send_json(self, status: int, obj: dict, head_only: bool = False):
        body = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _send_error_json(self, err: ApiError, head_only: bool = False):
        self._send_json(err.status, {
            "ok": False,
            "error": {"code": err.code, "message": err.message},
        }, head_only=head_only)

    def _check_auth(self, q: dict):
        if not API_KEY:
            return
        supplied = (self.headers.get("X-API-Key")
                    or (q.get("api_key") or [""])[0]
                    or "")
        if not hmac.compare_digest(supplied, API_KEY):
            raise ApiError(401, "unauthorized",
                           "Missing or invalid API key. Send 'X-API-Key: <key>' header or ?api_key=<key>.")

    # -- routing -------------------------------------------------------------

    def do_HEAD(self):
        self._dispatch(head_only=True)

    def do_GET(self):
        self._dispatch(head_only=False)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "X-API-Key, Content-Type, Range")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _dispatch(self, head_only: bool = False):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        q = urllib.parse.parse_qs(parsed.query)
        t0 = time.time()
        try:
            if path == "/":
                self._send_docs(head_only)
            elif path == "/health":
                self._send_json(200, {
                    "ok": True,
                    "service": SERVICE,
                    "version": VERSION,
                    "auth": bool(API_KEY),
                }, head_only)
            elif path == "/api/v1/search":
                self._check_auth(q)
                res = search_videos(_q1(q, "q"), _int_arg(q, "page", 1))
                self._send_json(200, {"ok": True, **res}, head_only)
            elif path == "/api/v1/info":
                self._check_auth(q)
                info = fetch_video_info(_q1(q, "url"))
                payload = public_video(info)
                payload["formats"] = build_formats_for_api(info)
                self._send_json(200, {"ok": True, "video": payload}, head_only)
            elif path == "/api/v1/resolve":
                self._check_auth(q)
                self._handle_resolve(q, head_only)
            elif path == "/api/v1/download":
                self._check_auth(q)
                self._handle_download(q, head_only)
            elif path == "/api/v1/redirect":
                self._check_auth(q)
                self._handle_redirect(q, head_only)
            else:
                raise ApiError(404, "not_found", f"Unknown endpoint: {path}")
        except ApiError as e:
            try:
                self._send_error_json(e, head_only)
            except Exception:
                pass
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] internal error on {self.path}: {e!r}\n")
            try:
                self._send_error_json(ApiError(500, "internal_error", "Internal server error"), head_only)
            except Exception:
                pass
        finally:
            elapsed = time.time() - t0
            if path.startswith("/api/v1/download") or path.startswith("/api/v1/redirect"):
                sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {self.command} {path} done in {elapsed:.2f}s\n")

    # -- handlers ------------------------------------------------------------

    def _handle_resolve(self, q: dict, head_only: bool):
        raw = _q1(q, "url")
        info = fetch_video_info(raw)
        quality = parse_quality(_q1(q, "quality"), info["formats"])
        fmt = pick_format(info["formats"], quality)
        if not fmt:
            raise ApiError(400, "bad_quality",
                           f"No {quality}p stream. Available: {available_qualities(info['formats'])}")

        payload = {
            "ok": True,
            "id": info.get("id"),
            "slug": info.get("slug"),
            "title": info.get("title"),
            "quality": quality,
            "url": fmt["url"],
            "referer": info["url"],
            "headers": {"Referer": info["url"], "User-Agent": UA},
            "download_path": "/api/v1/download?" + urllib.parse.urlencode(
                {"url": info["slug"], "quality": quality}),
        }

        wants_fb = (_q1(q, "fallback") or "0").lower() in ("1", "true", "yes", "on")
        if wants_fb:
            fallbacks = fetch_okru_fallbacks(info)
            payload["fallback_url"] = fallbacks.get(quality)
            payload["fallback_qualities"] = sorted(fallbacks.keys())

        self._send_json(200, payload, head_only)

    def _handle_redirect(self, q: dict, head_only: bool):
        raw = _q1(q, "url")
        info = fetch_video_info(raw)
        quality = parse_quality(_q1(q, "quality"), info["formats"])
        fmt = pick_format(info["formats"], quality)
        if not fmt:
            raise ApiError(400, "bad_quality",
                           f"No {quality}p stream. Available: {available_qualities(info['formats'])}")
        self.send_response(302)
        self.send_header("Location", fmt["url"])
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _handle_download(self, q: dict, head_only: bool):
        raw = _q1(q, "url")
        info = fetch_video_info(raw)
        quality = parse_quality(_q1(q, "quality"), info["formats"])
        fmt = pick_format(info["formats"], quality)
        if not fmt:
            raise ApiError(400, "bad_quality",
                           f"No {quality}p stream. Available: {available_qualities(info['formats'])}")

        # Build output filename
        custom = _q1(q, "filename")
        if custom:
            base = _clean_filename(re.sub(r"\.mp4$", "", custom, flags=re.I))
        else:
            base = _clean_filename(info.get("title") or info.get("slug") or "video")
        filename = f"{base}-{quality}p.mp4"

        client_range = self.headers.get("Range")
        # Deep seeks: a Range-capable upstream avoids discarding megabytes.
        prefer_mirror = False
        if client_range:
            m = re.match(r"bytes=(\d+)-", client_range.strip())
            if m and int(m.group(1)) >= LARGE_SEEK_BYTES:
                prefer_mirror = True
        resp = self._open_stream_source(info, fmt, quality,
                                        range_header=client_range,
                                        prefer_mirror=prefer_mirror)

        if resp is None:
            raise ApiError(429, "rate_limited",
                           "The site's stream endpoint is temporarily rate-limiting this server. "
                           "Wait a bit and retry, or call /api/v1/resolve with fallback=1.")

        with resp:
            # Decide how to serve ranges.
            upstream_supports_range = (resp.status == 206)
            total = None
            cr = resp.headers.get("Content-Range")
            if cr and "/" in cr:
                try:
                    total = int(cr.split("/")[-1])
                except ValueError:
                    total = None
            if total is None:
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit():
                    total = int(cl)

            start, end = (None, None)
            if client_range and total is not None:
                rng = _parse_range(client_range, total)
                if rng:
                    start, end = rng
                    if end is None or end > total - 1:
                        end = total - 1
                    if start >= total or end < start:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{total}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return

            self.send_response(206 if (start is not None or upstream_supports_range) else 200)
            self.send_header("Content-Type", resp.headers.get("Content-Type", "video/mp4"))
            self.send_header("Accept-Ranges", "bytes")
            length_set = False
            if start is not None:
                length = (end - start + 1) if (end is not None) else (total - start)
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                self.send_header("Content-Length", str(length))
                length_set = True
            else:
                if upstream_supports_range:
                    cr = resp.headers.get("Content-Range")
                    if cr:
                        self.send_header("Content-Range", cr)
                if resp.headers.get("Content-Length"):
                    self.send_header("Content-Length", resp.headers.get("Content-Length"))
                    length_set = True
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{filename}"'
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            if not length_set:
                # unknown length: close the connection after the body
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()

            if head_only:
                return

            remaining = None
            if start is not None:
                if upstream_supports_range:
                    # upstream was asked for a range already — simply copy
                    pass
                else:
                    to_skip = start
                    while to_skip > 0:
                        chunk = resp.read(min(65536, to_skip))
                        if not chunk:
                            return
                        to_skip -= len(chunk)
                if end is not None:
                    remaining = end - start + 1
            try:
                while True:
                    n = 65536 if remaining is None else min(65536, remaining)
                    if n <= 0:
                        break
                    chunk = resp.read(n)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    if remaining is not None:
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _open_stream_source(self, info: dict, fmt: dict, quality: int,
                            range_header: str | None = None,
                            prefer_mirror: bool = False):
        """Open a readable video stream.

        ``Range`` is forwarded upstream when the client sent one, so a player
        seeking deep into the file doesn't force us to discard megabytes over
        the wire one chunk at a time. The site's signed get_stream endpoint
        usually ignores Range (answers plain 200); the OK.ru mirror honours it
        (206). For deep seeks we therefore try the mirror first and only fall
        back to skip-and-copy.
        """
        referer = info["url"]

        def _open(url: str):
            hdrs = {"Referer": referer}
            if range_header:
                hdrs["Range"] = range_header
            try:
                r = http_open(url, headers=hdrs, timeout=UPSTREAM_TIMEOUT)
            except ApiError:
                return None
            if r.status == 416:
                # range not satisfiable upstream: let the handler answer 416
                return r
            ct = (r.headers.get("Content-Type") or "").lower()
            if r.status in (200, 206) and ct.startswith("video/"):
                return r
            r.close()
            return None

        def _site():
            return _open(fmt["url"])

        def _mirror():
            try:
                fallbacks = fetch_okru_fallbacks(info)
            except Exception:
                fallbacks = {}
            fb_url = fallbacks.get(quality)
            return _open(fb_url) if fb_url else None

        if prefer_mirror:
            r = _mirror()
            if r is not None:
                return r
        r = _site()
        if r is not None:
            return r
        if prefer_mirror:
            return None
        return _mirror()

    # -- docs ----------------------------------------------------------------

    def _send_docs(self, head_only: bool):
        base = f"http://{self.headers.get('Host', 'localhost:' + str(PORT))}"
        page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{SERVICE} {VERSION} - ThePornBang downloader API</title>
<style>
 body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:860px;margin:2rem auto;padding:0 1rem;line-height:1.55;color:#1a1a1a}}
 code,pre{{background:#f4f4f5;border-radius:6px}}
 code{{padding:.1em .35em}}
 pre{{padding:.9rem 1rem;overflow:auto}}
 h1{{margin-bottom:.2rem}} .muted{{color:#666}}
 table{{border-collapse:collapse;width:100%}} td,th{{border-bottom:1px solid #e5e7eb;padding:.45rem .5rem;text-align:left;vertical-align:top}}
</style></head><body>
<h1>{SERVICE} <span class="muted">v{VERSION}</span></h1>
<p class="muted">Video downloader API for thepornbang.com &middot; zero-dependency Python server</p>
<p>Auth: send <code>X-API-Key: &lt;key&gt;</code> header or <code>?api_key=&lt;key&gt;</code>
&middot; <b>{"enabled" if API_KEY else "disabled (set TPDOWN_API_KEY to enable)"}</b></p>
<table>
<tr><th>Endpoint</th><th>Description</th></tr>
<tr><td><code>GET /health</code></td><td>Liveness check (no auth)</td></tr>
<tr><td><code>GET /api/v1/search?q=&amp;page=1</code></td><td>Search videos</td></tr>
<tr><td><code>GET /api/v1/info?url=</code></td><td>Video metadata + all stream formats (URL or slug)</td></tr>
<tr><td><code>GET /api/v1/resolve?url=&amp;quality=720&amp;fallback=1</code></td><td>Fresh direct stream URL (+ mirror fallback)</td></tr>
<tr><td><code>GET /api/v1/download?url=&amp;quality=720</code></td><td>Proxy stream the MP4 (supports <code>Range</code>)</td></tr>
<tr><td><code>GET /api/v1/redirect?url=&amp;quality=720</code></td><td>302 to the direct stream URL</td></tr>
</table>
<h3>Examples</h3>
<pre>curl -H "X-API-Key: $API_KEY" "{base}/api/v1/info?url=kiss-of-fortune-2_v1"

curl -H "X-API-Key: $API_KEY" "{base}/api/v1/resolve?url=kiss-of-fortune-2_v1&amp;quality=720&amp;fallback=1"

curl -H "X-API-Key: $API_KEY" -o video.mp4 "{base}/api/v1/download?url=kiss-of-fortune-2_v1&amp;quality=720"

curl -H "X-API-Key: $API_KEY" "{base}/api/v1/search?q=test&amp;page=1"</pre>
<p class="muted">Qualities usually available: 480 / 720 / 1080 / 2160. Omit <code>quality</code> for the best available.</p>
</body></html>"""
        body = page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head_only:
            self.wfile.write(body)


def _q1(q: dict, name: str):
    v = q.get(name)
    return v[0] if v else None


def _int_arg(q: dict, name: str, default: int) -> int:
    raw = _q1(q, name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        raise ApiError(400, "bad_request", f"'{name}' must be an integer")


def main():
    if not API_KEY:
        print("[warn] TPDOWN_API_KEY is not set -> API key auth is DISABLED", flush=True)
    else:
        print(f"[info] API key auth enabled ({len(API_KEY)} chars)", flush=True)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    print(f"[info] {SERVICE} v{VERSION} listening on http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[info] shutting down", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
