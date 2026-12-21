#!/usr/bin/env python3
"""
tpdown-api -- Video downloader API for https://www.thepornbang.com/

Zero dependencies (Python 3.8+ standard library only).

Endpoints
---------
GET  /health
GET  /healthz
GET  /api/v1/search?q=...&page=1[&category=&tag=&duration_min=&duration_max=&uploaded_after=&uploaded_before=&sort=&limit=]
GET  /api/v1/browse?page=1[&q=...&filters]
GET  /api/v1/info?url=<video url | slug | id>
GET  /api/v1/resolve?url=...&quality=720[&fallback=1]
POST /api/v1/resolve/batch   {"urls": [...], "quality": "720"}
GET  /api/v1/download?url=...&quality=720[&filename=...]
GET  /api/v1/redirect?url=...&quality=720
GET/POST/DELETE /api/v1/favorites[...]
GET/POST/DELETE /api/v1/playlists[...]
GET  /api/v1/metrics            (admin key)
GET/POST/DELETE /api/v1/admin/keys (admin key)
GET  /ui                        browser interface

Auth: send your API key as `X-API-Key: <key>` header, `Authorization: Bearer <key>`,
or `?api_key=<key>` / `?key=<key>` query (can be turned off). Set keys with env
TPDOWN_API_KEYS (comma separated) or TPDOWN_API_KEY (or API_KEY). API auth is on
only when at least one API key is set. TPDOWN_ADMIN_KEY does not turn it on; it
only protects /api/v1/metrics and /api/v1/admin/keys.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html as html_mod
import json
import os
import re
import secrets
import socket
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict, deque
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.1.0"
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


def _env_flag(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


API_KEYS = [k.strip() for k in os.environ.get("TPDOWN_API_KEYS", "").split(",") if k.strip()]
for _single in (os.environ.get("TPDOWN_API_KEY", "").strip(), os.environ.get("API_KEY", "").strip()):
    if _single and _single not in API_KEYS:
        API_KEYS.append(_single)
API_KEY = API_KEYS[0] if API_KEYS else ""
ADMIN_KEY = (os.environ.get("TPDOWN_ADMIN_KEY") or "").strip()
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = _env_int("PORT", 8000)
CACHE_TTL = _env_int("CACHE_TTL", 15)            # seconds: parsed video page cache
FALLBACK_TTL = _env_int("FALLBACK_TTL", 600)     # seconds: ok.ru mirror URL cache
UPSTREAM_TIMEOUT = _env_int("UPSTREAM_TIMEOUT", 30)
PAGE_MAX_PAGE = 500
# A seek past this offset is worth asking the Range-capable mirror for,
# instead of discarding that many bytes from a fresh upstream connection.
LARGE_SEEK_BYTES = _env_int("LARGE_SEEK_BYTES", 8 * 1024 * 1024)
ALLOW_QUERY_KEY = _env_flag("TPDOWN_ALLOW_QUERY_KEY", True)
RATE_LIMIT_PER_MIN = _env_int("TPDOWN_RATE_LIMIT", 120)   # metadata calls per key per minute; 0 = off
MAX_STREAMS = _env_int("TPDOWN_MAX_STREAMS", 32)          # concurrent stream/download requests
MAX_BATCH = _env_int("TPDOWN_MAX_BATCH", 20)              # max urls in one batch request
DATABASE_PATH = os.environ.get("TPDOWN_DATABASE_PATH") or "tpdown.sqlite3"
PUBLIC_BASE_URL = (os.environ.get("TPDOWN_PUBLIC_BASE_URL") or "").rstrip("/")
PROXY = (os.environ.get("TPDOWN_PROXY") or "").strip()
UA = os.environ.get("TPDOWN_USER_AGENT") or UA

_stream_slots = threading.BoundedSemaphore(max(1, MAX_STREAMS))


# --------------------------------------------------------------------------
# Outbound proxy (optional)
# --------------------------------------------------------------------------

def _build_opener():
    if not PROXY:
        return urllib.request.build_opener()
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": PROXY, "https": PROXY})
    )


_opener = _build_opener()


def proxy_warnings(raw: str | None = None) -> list:
    """Inspect TPDOWN_PROXY and return human-readable warnings (never the password)."""
    value = PROXY if raw is None else raw.strip()
    if not value:
        return []
    out = []
    try:
        p = urllib.parse.urlsplit(value)
    except Exception:
        return ["TPDOWN_PROXY is not a valid URL"]
    if p.scheme not in ("http", "https"):
        out.append(f"TPDOWN_PROXY scheme is '{p.scheme}' (use http or https)")
    if not p.hostname:
        out.append("TPDOWN_PROXY has no host name")
    try:
        port = p.port
    except ValueError:
        port = None
    if p.hostname and not port:
        out.append("TPDOWN_PROXY has no port (expected host:port)")
    elif port is not None and not (1 <= port <= 65535):
        out.append("TPDOWN_PROXY port is not a valid TCP port (1-65535)")
    user = urllib.parse.unquote(p.username or "")
    if user:
        if "rotate" in user.lower():
            out.append("TPDOWN_PROXY username looks like a rotating proxy; use a sticky session name")
        elif "-session-" not in user:
            out.append("TPDOWN_PROXY username has no sticky session marker (-session-)")
    if not out:
        try:
            with socket.create_connection((p.hostname, port or 80), timeout=3):
                pass
        except OSError as exc:
            out.append(f"TPDOWN_PROXY {p.hostname}:{port} is not reachable as an HTTP proxy ({exc})")
    return out


# --------------------------------------------------------------------------
# SQLite storage: managed keys, favorites, playlists
# --------------------------------------------------------------------------

_db_lock = threading.Lock()


class _DBConn(sqlite3.Connection):
    """Connection that also closes on context-manager exit."""

    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DATABASE_PATH, timeout=10, factory=_DBConn)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with _db_lock, _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS api_keys (
                name TEXT PRIMARY KEY,
                prefix TEXT NOT NULL,
                digest TEXT NOT NULL,
                rate_limit INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS playlists (
                id TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                name TEXT NOT NULL,
                builtin INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS playlist_items (
                playlist_id TEXT NOT NULL,
                video_id TEXT NOT NULL,
                slug TEXT,
                title TEXT,
                thumbnail TEXT,
                added_at INTEGER NOT NULL,
                PRIMARY KEY (playlist_id, video_id)
            );
            """
        )


_db_ready = False


def _ensure_db() -> None:
    global _db_ready
    if not _db_ready:
        init_db()
        _db_ready = True


def key_digest(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def key_owner(key: str) -> str:
    return key_digest(key)[:32]


def create_managed_key(name: str, rate_limit: int) -> dict:
    name = (name or "").strip()
    if not name or len(name) > 64:
        raise ApiError(400, "bad_request", "'name' must be 1..64 characters")
    secret = "tdk_" + secrets.token_urlsafe(24)
    prefix = secret[:8]
    try:
        with _db_lock, _connect() as conn:
            conn.execute(
                "INSERT INTO api_keys (name, prefix, digest, rate_limit, created_at) VALUES (?,?,?,?,?)",
                (name, prefix, key_digest(secret), max(0, int(rate_limit)), int(time.time())),
            )
    except sqlite3.IntegrityError:
        raise ApiError(409, "conflict", f"A managed key named '{name}' already exists")
    return {"name": name, "prefix": prefix, "rate_limit": max(0, int(rate_limit)), "key": secret}


def list_managed_keys() -> list:
    with _db_lock, _connect() as conn:
        rows = conn.execute(
            "SELECT name, prefix, rate_limit, created_at FROM api_keys ORDER BY created_at"
        ).fetchall()
    return [dict(r) for r in rows]


def get_managed_key(secret: str) -> dict | None:
    digest = key_digest(secret)
    with _db_lock, _connect() as conn:
        row = conn.execute(
            "SELECT name, prefix, rate_limit, created_at FROM api_keys WHERE digest = ?", (digest,)
        ).fetchone()
    return dict(row) if row else None


def delete_managed_key(name: str) -> bool:
    with _db_lock, _connect() as conn:
        cur = conn.execute("DELETE FROM api_keys WHERE name = ?", (name,))
    return cur.rowcount > 0


def managed_key_count() -> int:
    try:
        with _db_lock, _connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM api_keys").fetchone()[0]
    except sqlite3.Error:
        return 0


def _playlist_row(conn, owner: str, playlist_id: str):
    return conn.execute(
        "SELECT id, name, builtin, created_at FROM playlists WHERE id = ? AND owner = ?",
        (playlist_id, owner),
    ).fetchone()


def ensure_favorites(owner: str) -> dict:
    with _db_lock, _connect() as conn:
        row = conn.execute(
            "SELECT id, name, builtin, created_at FROM playlists WHERE owner = ? AND builtin = 1", (owner,)
        ).fetchone()
        if row is None:
            # The playlist id is the primary key, so only the first owner can
            # use the short "favorites" id. Other owners get an id from their
            # hashed key so their favorites never collide.
            pid = "favorites"
            taken = conn.execute("SELECT 1 FROM playlists WHERE id = ?", (pid,)).fetchone()
            if taken:
                pid = f"fav_{owner[:16]}"
            conn.execute(
                "INSERT INTO playlists (id, owner, name, builtin, created_at) VALUES (?,?,?,1,?)",
                (pid, owner, "Favorites", int(time.time())),
            )
            row = conn.execute(
                "SELECT id, name, builtin, created_at FROM playlists WHERE id = ? AND owner = ?",
                (pid, owner),
            ).fetchone()
        return dict(row)


def create_playlist(owner: str, name: str) -> dict:
    name = (name or "").strip()
    if not name or len(name) > 80:
        raise ApiError(400, "bad_request", "'name' must be 1..80 characters")
    with _db_lock, _connect() as conn:
        dup = conn.execute(
            "SELECT 1 FROM playlists WHERE owner = ? AND lower(name) = lower(?)", (owner, name)
        ).fetchone()
        if dup:
            raise ApiError(409, "conflict", f"A playlist named '{name}' already exists")
        pid = "pl_" + secrets.token_hex(6)
        conn.execute(
            "INSERT INTO playlists (id, owner, name, builtin, created_at) VALUES (?,?,?,0,?)",
            (pid, owner, name, int(time.time())),
        )
        row = conn.execute(
            "SELECT id, name, builtin, created_at FROM playlists WHERE id = ?", (pid,)
        ).fetchone()
    return dict(row)


def list_playlists(owner: str) -> list:
    ensure_favorites(owner)
    with _db_lock, _connect() as conn:
        rows = conn.execute(
            "SELECT p.id, p.name, p.builtin, p.created_at, "
            "(SELECT COUNT(*) FROM playlist_items i WHERE i.playlist_id = p.id) AS count "
            "FROM playlists p WHERE p.owner = ? ORDER BY p.builtin DESC, p.created_at",
            (owner,),
        ).fetchall()
    return [dict(r) for r in rows]


def playlist_detail(owner: str, playlist_id: str) -> dict:
    with _db_lock, _connect() as conn:
        row = _playlist_row(conn, owner, playlist_id)
        if row is None:
            raise ApiError(404, "not_found", "Playlist not found")
        items = conn.execute(
            "SELECT video_id, slug, title, thumbnail, added_at FROM playlist_items "
            "WHERE playlist_id = ? ORDER BY added_at",
            (playlist_id,),
        ).fetchall()
    out = dict(row)
    out["builtin"] = bool(out["builtin"])
    out["items"] = [dict(i) for i in items]
    return out


def add_playlist_item(owner: str, playlist_id: str, target: str) -> dict:
    target = (target or "").strip()
    if not target:
        raise ApiError(400, "bad_request", "Missing 'target' (video URL, slug or id)")
    info = fetch_video_info(target)
    with _db_lock, _connect() as conn:
        if _playlist_row(conn, owner, playlist_id) is None:
            raise ApiError(404, "not_found", "Playlist not found")
        conn.execute(
            "INSERT OR REPLACE INTO playlist_items (playlist_id, video_id, slug, title, thumbnail, added_at) "
            "VALUES (?,?,?,?,?,?)",
            (
                playlist_id,
                str(info.get("id") or info.get("slug")),
                info.get("slug"),
                info.get("title"),
                info.get("thumbnail"),
                int(time.time()),
            ),
        )
    return {"playlist": playlist_id, "video_id": str(info.get("id") or info.get("slug")),
            "slug": info.get("slug"), "title": info.get("title")}


def remove_playlist_item(owner: str, playlist_id: str, video_id: str) -> bool:
    with _db_lock, _connect() as conn:
        if _playlist_row(conn, owner, playlist_id) is None:
            raise ApiError(404, "not_found", "Playlist not found")
        cur = conn.execute(
            "DELETE FROM playlist_items WHERE playlist_id = ? AND video_id = ?",
            (playlist_id, video_id),
        )
    return cur.rowcount > 0


def delete_playlist(owner: str, playlist_id: str) -> bool:
    with _db_lock, _connect() as conn:
        row = _playlist_row(conn, owner, playlist_id)
        if row is None:
            raise ApiError(404, "not_found", "Playlist not found")
        if row["builtin"]:
            raise ApiError(400, "bad_request", "The built-in Favorites playlist cannot be deleted")
        conn.execute("DELETE FROM playlist_items WHERE playlist_id = ?", (playlist_id,))
        cur = conn.execute("DELETE FROM playlists WHERE id = ? AND owner = ?", (playlist_id, owner))
    return cur.rowcount > 0


# --------------------------------------------------------------------------
# Auth + rate limit + metrics
# --------------------------------------------------------------------------

_hits: dict[str, deque] = defaultdict(deque)
_hits_lock = threading.Lock()


def auth_enabled() -> bool:
    """API key auth is on only when at least one API key is configured.

    TPDOWN_ADMIN_KEY alone does not turn API auth on; it only guards the
    admin endpoints.
    """
    return bool(API_KEYS)


def match_api_key(candidate: str | None) -> str | None:
    if not candidate:
        return None
    for k in API_KEYS:
        if hmac.compare_digest(candidate, k):
            return k
    try:
        if get_managed_key(candidate):
            return candidate
    except sqlite3.Error:
        pass
    return None


def rate_limit_for(key: str) -> int:
    if key not in API_KEYS:
        try:
            row = get_managed_key(key)
        except sqlite3.Error:
            row = None
        if row:
            return int(row.get("rate_limit") or 0) or RATE_LIMIT_PER_MIN
    return RATE_LIMIT_PER_MIN


def rate_limited(key: str) -> bool:
    limit = rate_limit_for(key)
    if limit <= 0:
        return False
    now = time.time()
    with _hits_lock:
        if len(_hits) > 1024:
            for stale in [k for k, b in _hits.items() if not b or now - b[-1] > 120]:
                _hits.pop(stale, None)
        bucket = _hits[key]
        while bucket and now - bucket[0] >= 60:
            bucket.popleft()
        if len(bucket) >= limit:
            return True
        bucket.append(now)
    return False


_metrics_lock = threading.Lock()
_metrics = {"started": time.time(), "routes": {}, "statuses": {}, "count": 0, "total_seconds": 0.0}


def record_metric(path: str, status: int, elapsed: float) -> None:
    with _metrics_lock:
        _metrics["count"] += 1
        _metrics["total_seconds"] += elapsed
        routes = _metrics["routes"]
        routes[path] = routes.get(path, 0) + 1
        statuses = _metrics["statuses"]
        statuses[str(status)] = statuses.get(str(status), 0) + 1


def metrics_snapshot() -> dict:
    with _metrics_lock:
        count = _metrics["count"]
        return {
            "uptime_seconds": round(time.time() - _metrics["started"], 1),
            "requests": count,
            "average_latency_ms": round((_metrics["total_seconds"] / count) * 1000, 2) if count else 0.0,
            "routes": dict(_metrics["routes"]),
            "statuses": dict(_metrics["statuses"]),
        }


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
        self.url = resp.geturl() if hasattr(resp, "geturl") else ""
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
        resp = _opener.open(req, timeout=timeout or UPSTREAM_TIMEOUT)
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
    """Accept full URL, site-relative URL, bare slug, or numeric id -> canonical video page URL."""
    raw = (raw or "").strip()
    if not raw:
        raise ApiError(400, "bad_request", "Missing 'url' (video page URL, slug or numeric id)")
    if re.fullmatch(r"\d+", raw):
        # Numeric id: the site redirects /video/<id>/ to the slug page.
        return f"{SITE}/video/{raw}/"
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
    with http_open(page_url, headers={"Referer": SITE + "/"}, timeout=UPSTREAM_TIMEOUT) as r:
        if r.status != 200:
            raise ApiError(404 if r.status == 404 else 502, "upstream_error",
                           f"Could not load video page (upstream HTTP {r.status})")
        parts = []
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            parts.append(chunk)
        final_url = r.url or page_url
    text = b"".join(parts).decode("utf-8", "replace")
    # Follow redirects for numeric ids: use the slug URL the site landed on.
    if "/video/" in final_url:
        page_url = normalize_video_target(final_url)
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
        badge_m = re.search(r'class="hd-icon[^"]*"[^>]*>\s*([^<]{1,10}?)\s*<', block)
        cats = sorted(set(re.findall(r'/category/([^/"?#]+)/', block)))
        tags = sorted(set(re.findall(r'/tag/([^/"?#]+)/', block)))
        date_m = re.search(r'(\d{4}-\d{2}-\d{2})', block)
        slug = url.rstrip("/").split("/")[-1]
        duration = dur_m.group(1) if dur_m else None
        results.append({
            "title": _unescape(m.group(2)),
            "slug": slug,
            "url": url,
            "thumbnail": (SITE + thumb_m.group(1)) if thumb_m and thumb_m.group(1).startswith("/") else (
                thumb_m.group(1) if thumb_m else None),
            "duration": duration,
            "duration_seconds": duration_to_seconds(duration),
            "badge": badge_m.group(1).strip() if badge_m else None,
            "categories": cats,
            "tags": tags,
            "uploaded_at": date_m.group(1) if date_m else None,
        })
    return results


def duration_to_seconds(raw: str | None) -> int | None:
    if not raw:
        return None
    value = raw.strip()
    if value.isdigit():
        return int(value)
    if not re.fullmatch(r"\d{1,3}(?::\d{1,2}){1,2}", value):
        return None
    seconds = 0
    for part in value.split(":"):
        seconds = seconds * 60 + int(part)
    return seconds


def _filter_params(q: dict) -> dict:
    """Read browse/search filters from the query string and validate them."""
    def one(name):
        v = _q1(q, name)
        return v.strip() if isinstance(v, str) else None

    def opt_int(name):
        raw = one(name)
        if raw in (None, ""):
            return None
        try:
            return int(raw)
        except ValueError:
            raise ApiError(400, "bad_request", f"'{name}' must be an integer")

    sort = (one("sort") or "newest").lower()
    if sort not in ("newest", "oldest", "title", "duration"):
        raise ApiError(400, "bad_request", "'sort' must be one of: newest, oldest, title, duration")
    limit = _int_arg(q, "limit", 20)
    if limit < 1 or limit > 50:
        raise ApiError(400, "bad_request", "'limit' must be 1..50")
    params = {
        "category": one("category") or None,
        "tag": one("tag") or None,
        "duration_min": opt_int("duration_min"),
        "duration_max": opt_int("duration_max"),
        "uploaded_after": one("uploaded_after") or None,
        "uploaded_before": one("uploaded_before") or None,
        "sort": sort,
        "limit": limit,
    }
    for key in ("duration_min", "duration_max"):
        val = params[key]
        if val is not None and val < 0:
            raise ApiError(400, "bad_request", f"'{key}' must be zero or positive")
    for key in ("uploaded_after", "uploaded_before"):
        val = params[key]
        if val is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", val):
            raise ApiError(400, "bad_request", f"'{key}' must be an ISO date (YYYY-MM-DD)")
    return params


def filter_listing(items: list, params: dict) -> dict:
    """Apply page-local filters and sorting to one listing page (like the upstream site)."""
    out = list(items)
    if params.get("category"):
        want = params["category"].lower()
        out = [i for i in out if any(c.lower() == want for c in (i.get("categories") or []))]
    if params.get("tag"):
        want = params["tag"].lower()
        out = [i for i in out if any(t.lower() == want for t in (i.get("tags") or []))]
    if params.get("duration_min") is not None:
        out = [i for i in out if i.get("duration_seconds") is not None
               and i["duration_seconds"] >= params["duration_min"]]
    if params.get("duration_max") is not None:
        out = [i for i in out if i.get("duration_seconds") is not None
               and i["duration_seconds"] <= params["duration_max"]]
    if params.get("uploaded_after"):
        out = [i for i in out if i.get("uploaded_at") and i["uploaded_at"] >= params["uploaded_after"]]
    if params.get("uploaded_before"):
        out = [i for i in out if i.get("uploaded_at") and i["uploaded_at"] <= params["uploaded_before"]]
    sort = params.get("sort") or "newest"
    if sort == "oldest":
        out.reverse()
    elif sort == "title":
        out.sort(key=lambda i: (i.get("title") or "").lower())
    elif sort == "duration":
        out.sort(key=lambda i: i.get("duration_seconds") or 0)
    count = len(out)
    limit = params.get("limit") or 20
    return {"count": count, "returned": min(count, limit), "items": out[:limit]}


def search_videos(query: str, page: int, filters: dict | None = None) -> dict:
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
    out = {
        "query": query,
        "page": page,
        "results": results,
        "next_page": (page + 1) if results else None,
    }
    if filters:
        filtered = filter_listing(results, filters)
        out["count"] = filtered["count"]
        out["returned"] = filtered["returned"]
        out["results"] = filtered["items"]
    return out


def browse_videos(query: str, page: int, filters: dict) -> dict:
    """Latest videos (no q) or a search (q), with page-local filters and sorting."""
    query = (query or "").strip()
    if page < 1 or page > PAGE_MAX_PAGE:
        raise ApiError(400, "bad_request", f"'page' must be 1..{PAGE_MAX_PAGE}")
    if query:
        res = search_videos(query, page, filters)
        items = res.pop("results")
        count = res.pop("count", len(items))
        returned = res.pop("returned", len(items))
        return {
            "ok": True, "page": page, "query": query, "count": count, "returned": returned,
            "limit": filters["limit"], "next_page": res["next_page"], "items": items,
        }
    # The site's latest listing only serves page 1 reliably (later pages redirect back).
    if page != 1:
        return {"ok": True, "page": page, "query": None, "count": 0, "returned": 0,
                "limit": filters["limit"], "next_page": None, "items": []}
    status, _h, body = http_body(f"{SITE}/latest-updates/", headers={"Referer": SITE + "/"},
                                 timeout=UPSTREAM_TIMEOUT)
    if status != 200:
        raise ApiError(502, "upstream_error", f"Browse request failed (upstream HTTP {status})")
    results = parse_search_page(body.decode("utf-8", "replace"))
    filtered = filter_listing(results, filters)
    return {
        "ok": True, "page": page, "query": None, "count": filtered["count"],
        "returned": filtered["returned"], "limit": filters["limit"], "next_page": None,
        "items": filtered["items"],
    }


# --------------------------------------------------------------------------
# Response shaping
# --------------------------------------------------------------------------

def public_video(info: dict) -> dict:
    out = {k: v for k, v in info.items() if not k.startswith("_")}
    return out


def _public_link(path: str) -> str:
    return (PUBLIC_BASE_URL + path) if PUBLIC_BASE_URL else path


def build_formats_for_api(info: dict) -> list:
    out = []
    for f in info["formats"]:
        out.append({
            "quality": f["quality"],
            "label": f["label"],
            "url": f["url"],
            "download_path": _public_link("/api/v1/download?" + urllib.parse.urlencode(
                {"url": info["slug"], "quality": f["quality"]}
            )),
        })
    return out


def build_resolve_payload(raw: str, quality_raw: str | None, wants_fallback: bool) -> dict:
    info = fetch_video_info(raw)
    quality = parse_quality(quality_raw, info["formats"])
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
        "download_path": _public_link("/api/v1/download?" + urllib.parse.urlencode(
            {"url": info["slug"], "quality": quality})),
    }
    if wants_fallback:
        fallbacks = fetch_okru_fallbacks(info)
        payload["fallback_url"] = fallbacks.get(quality)
        payload["fallback_qualities"] = sorted(fallbacks.keys())
    return payload


def resolve_batch(urls: list, quality_raw: str | None, wants_fallback: bool) -> dict:
    from concurrent.futures import ThreadPoolExecutor

    if not isinstance(urls, list) or not urls:
        raise ApiError(400, "bad_request", "Body must be JSON with a non-empty 'urls' list")
    if len(urls) > MAX_BATCH:
        raise ApiError(413, "too_many_urls", f"Batch has {len(urls)} urls; the limit is {MAX_BATCH}")
    for u in urls:
        if not isinstance(u, str) or not u.strip():
            raise ApiError(400, "bad_request", "Every item in 'urls' must be a non-empty string")

    def one(u):
        try:
            payload = build_resolve_payload(u, quality_raw, wants_fallback)
            return {"url": u, **payload}
        except ApiError as exc:
            return {"url": u, "ok": False, "error": {"code": exc.code, "message": exc.message}}

    with ThreadPoolExecutor(max_workers=min(5, len(urls))) as pool:
        results = list(pool.map(one, urls))
    return {"ok": True, "count": len(results), "results": results}


# --------------------------------------------------------------------------
# HTTP server
# --------------------------------------------------------------------------

def _clean_filename(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._-")
    return name[:120] or "video"


def _parse_range(header: str | None, total: int | None):
    """Parse 'bytes=start-end' -> (start, end) or None. Only single ranges supported.

    A suffix range past the total is clamped to byte 0. An open-ended range whose
    start is at or past the total returns ``(start, total - 1)`` so the caller
    sends ``416`` instead of a negative ``Content-Length``.
    """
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
    if b:
        end = int(b)
        if end < start:
            return None
    else:
        # Open-ended range. A start at or past the total is kept so the
        # caller can answer 416 (it must not be treated as "no range").
        end = total - 1 if total is not None else None
    return start, end


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"{SERVICE}/{VERSION}"

    # -- infra ---------------------------------------------------------------

    def log_message(self, fmt, *args):  # quiet default logging
        sys.stderr.write("[%s] %s - %s\n" % (
            time.strftime("%Y-%m-%d %H:%M:%S"), self.address_string(), fmt % args))

    def send_response(self, code, message=None):
        self._last_status = code
        super().send_response(code, message)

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

    def _send_html(self, html_text: str, head_only: bool = False, status: int = 200, extra_headers=None):
        body = html_text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _read_json(self, limit: int = 1024 * 1024) -> dict:
        length_raw = self.headers.get("Content-Length") or "0"
        try:
            length = int(length_raw)
        except ValueError:
            raise ApiError(400, "bad_request", "Invalid Content-Length")
        if length < 0 or length > limit:
            raise ApiError(413, "too_large", "Request body too large")
        raw = self.rfile.read(length) if length else b""
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "application/x-www-form-urlencoded" in ctype:
            form = urllib.parse.parse_qs(raw.decode("utf-8", "replace"))
            return {k: (v[0] if v else "") for k, v in form.items()}
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except json.JSONDecodeError:
            raise ApiError(400, "bad_request", "Body must be valid JSON")
        if not isinstance(data, dict):
            raise ApiError(400, "bad_request", "Body must be a JSON object")
        return data

    def _client_key(self) -> str | None:
        candidate = self.headers.get("X-API-Key")
        if not candidate:
            auth = self.headers.get("Authorization", "")
            if auth.lower().startswith("bearer "):
                candidate = auth[7:].strip()
        if not candidate and ALLOW_QUERY_KEY:
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            candidate = (q.get("api_key") or q.get("key") or [""])[0] or None
        if not candidate:
            raw_cookie = self.headers.get("Cookie")
            if raw_cookie:
                jar = SimpleCookie()
                try:
                    jar.load(raw_cookie)
                except Exception:
                    jar = None
                if jar and "tpdown_api_key" in jar:
                    candidate = urllib.parse.unquote(jar["tpdown_api_key"].value)
        return candidate

    def _check_auth(self, q: dict | None = None, stream: bool = False) -> str | None:
        if not auth_enabled():
            return None
        key = match_api_key(self._client_key())
        if not key:
            raise ApiError(401, "unauthorized",
                           "Missing or invalid API key. Send 'X-API-Key: <key>' header, "
                           "'Authorization: Bearer <key>', or ?api_key=<key>.")
        if not stream and rate_limited(key):
            raise ApiError(429, "rate_limit",
                           "Rate limit exceeded for this key. Retry in a minute.")
        self._api_key = key
        return key

    def _owner(self) -> str:
        return key_owner(getattr(self, "_api_key", "") or "anonymous")

    def _check_admin(self) -> None:
        if not ADMIN_KEY:
            raise ApiError(503, "admin_disabled", "Admin endpoints are disabled; set TPDOWN_ADMIN_KEY")
        if any(hmac.compare_digest(ADMIN_KEY, k) for k in API_KEYS):
            raise ApiError(503, "admin_disabled", "TPDOWN_ADMIN_KEY must be different from every API key")
        supplied = self.headers.get("X-Admin-Key") or ""
        if not supplied or not hmac.compare_digest(supplied, ADMIN_KEY):
            raise ApiError(401, "unauthorized", "Missing or invalid admin key. Send 'X-Admin-Key: <key>'.")

    # -- routing -------------------------------------------------------------

    def do_HEAD(self):
        self._dispatch(head_only=True)

    def do_GET(self):
        self._dispatch(head_only=False)

    def do_POST(self):
        self._dispatch(head_only=False)

    def do_DELETE(self):
        self._dispatch(head_only=False)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "X-API-Key, Authorization, X-Admin-Key, Content-Type, Range")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _dispatch(self, head_only: bool = False):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        q = urllib.parse.parse_qs(parsed.query)
        method = self.command
        t0 = time.time()
        self._last_status = 500
        self._api_key = None
        try:
            _ensure_db()
            if path == "/":
                self._send_docs(head_only)
            elif path in ("/health", "/healthz"):
                self._send_json(200, {
                    "ok": True,
                    "status": "ok",
                    "service": SERVICE,
                    "version": VERSION,
                    "auth": auth_enabled(),
                    "keys": len(API_KEYS) + managed_key_count(),
                    "cache_entries": len(_page_cache._data),
                }, head_only)
            elif path == "/ui":
                self._send_ui(head_only)
            elif path == "/ui/session":
                self._handle_session(method, head_only)
            elif path == "/api/v1/search":
                self._check_auth(q)
                filters = _filter_params(q)
                res = search_videos(_q1(q, "q"), _int_arg(q, "page", 1), filters)
                self._send_json(200, {"ok": True, **res}, head_only)
            elif path == "/api/v1/browse":
                self._check_auth(q)
                filters = _filter_params(q)
                res = browse_videos(_q1(q, "q") or "", _int_arg(q, "page", 1), filters)
                self._send_json(200, res, head_only)
            elif path == "/api/v1/info":
                self._check_auth(q)
                info = fetch_video_info(_q1(q, "url"))
                payload = public_video(info)
                payload["formats"] = build_formats_for_api(info)
                self._send_json(200, {"ok": True, "video": payload}, head_only)
            elif path == "/api/v1/resolve":
                self._check_auth(q)
                self._handle_resolve(q, head_only)
            elif path == "/api/v1/resolve/batch":
                if method != "POST":
                    raise ApiError(405, "method_not_allowed", "Use POST for /api/v1/resolve/batch")
                self._check_auth(q)
                body = self._read_json()
                quality = body.get("quality")
                if quality is not None and not isinstance(quality, (str, int)):
                    raise ApiError(400, "bad_request", "'quality' must be a string or number")
                wants_fb = bool(body.get("fallback")) or str(_q1(q, "fallback") or "").lower() in ("1", "true", "yes", "on")
                res = resolve_batch(body.get("urls"), str(quality) if quality is not None else None, wants_fb)
                self._send_json(200, res, head_only)
            elif path == "/api/v1/download":
                self._check_auth(q, stream=True)
                self._handle_download(q, head_only)
            elif path == "/api/v1/redirect":
                self._check_auth(q)
                self._handle_redirect(q, head_only)
            elif path == "/api/v1/favorites":
                self._handle_favorites_root(method, head_only)
            elif path.startswith("/api/v1/favorites/"):
                self._handle_favorites_item(method, path, head_only)
            elif path == "/api/v1/playlists":
                self._handle_playlists_root(method, head_only)
            elif path.startswith("/api/v1/playlists/"):
                self._handle_playlist_path(method, path, head_only)
            elif path == "/api/v1/metrics":
                self._check_admin()
                self._send_json(200, {"ok": True, **metrics_snapshot()}, head_only)
            elif path == "/api/v1/admin/keys":
                self._handle_admin_keys(method, path, head_only)
            elif path.startswith("/api/v1/admin/keys/"):
                self._handle_admin_keys(method, path, head_only)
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
            record_metric(path, self._last_status, elapsed)
            if path.startswith("/api/v1/download") or path.startswith("/api/v1/redirect"):
                sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {self.command} {path} done in {elapsed:.2f}s\n")

    # -- auth-independent extras ----------------------------------------------

    def _handle_session(self, method: str, head_only: bool):
        if method == "POST":
            body = self._read_json()
            key = str(body.get("key") or body.get("api_key") or "").strip()
            if auth_enabled() and not match_api_key(key):
                raise ApiError(401, "unauthorized", "Invalid API key")
            cookie = f"tpdown_api_key={urllib.parse.quote(key)}; HttpOnly; SameSite=Strict; Path=/"
            if PUBLIC_BASE_URL.lower().startswith("https://"):
                cookie += "; Secure"
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Set-Cookie", cookie)
            self.send_header("Cache-Control", "no-store")
            body_out = json.dumps({"ok": True}).encode("utf-8")
            self.send_header("Content-Length", str(len(body_out)))
            self.end_headers()
            if not head_only:
                self.wfile.write(body_out)
        elif method == "DELETE":
            self.send_response(200)
            self.send_header("Set-Cookie", "tpdown_api_key=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            body_out = b'{"ok": true}'
            self.send_header("Content-Length", str(len(body_out)))
            self.end_headers()
            if not head_only:
                self.wfile.write(body_out)
        else:
            signed = (not auth_enabled()) or bool(match_api_key(self._client_key() or ""))
            self._send_json(200, {"ok": True, "auth": auth_enabled(), "signed_in": signed}, head_only)

    def _handle_favorites_root(self, method: str, head_only: bool):
        self._check_auth()
        owner = self._owner()
        fav = ensure_favorites(owner)
        if method == "GET":
            detail = playlist_detail(owner, fav["id"])
            self._send_json(200, {"ok": True, "items": detail["items"]}, head_only)
        elif method == "POST":
            body = self._read_json()
            res = add_playlist_item(owner, fav["id"], str(body.get("target") or body.get("url") or ""))
            self._send_json(201, {"ok": True, **res}, head_only)
        else:
            raise ApiError(405, "method_not_allowed", "Use GET or POST")

    def _handle_favorites_item(self, method: str, path: str, head_only: bool):
        self._check_auth()
        if method != "DELETE":
            raise ApiError(405, "method_not_allowed", "Use DELETE")
        owner = self._owner()
        fav = ensure_favorites(owner)
        video_id = urllib.parse.unquote(path[len("/api/v1/favorites/"):])
        removed = remove_playlist_item(owner, fav["id"], video_id)
        if not removed:
            raise ApiError(404, "not_found", "Video is not in favorites")
        self._send_json(200, {"ok": True, "removed": video_id}, head_only)

    def _handle_playlists_root(self, method: str, head_only: bool):
        self._check_auth()
        owner = self._owner()
        if method == "GET":
            self._send_json(200, {"ok": True, "playlists": list_playlists(owner)}, head_only)
        elif method == "POST":
            body = self._read_json()
            row = create_playlist(owner, str(body.get("name") or ""))
            self._send_json(201, {"ok": True, "playlist": row}, head_only)
        else:
            raise ApiError(405, "method_not_allowed", "Use GET or POST")

    def _handle_playlist_path(self, method: str, path: str, head_only: bool):
        self._check_auth()
        owner = self._owner()
        rest = path[len("/api/v1/playlists/"):]
        parts = rest.split("/")
        pid = urllib.parse.unquote(parts[0])
        if len(parts) == 1:
            if method == "GET":
                detail = playlist_detail(owner, pid)
                self._send_json(200, {"ok": True, "playlist": detail}, head_only)
            elif method == "DELETE":
                delete_playlist(owner, pid)
                self._send_json(200, {"ok": True, "deleted": pid}, head_only)
            else:
                raise ApiError(405, "method_not_allowed", "Use GET or DELETE")
        elif len(parts) == 2 and parts[1] == "items":
            if method != "POST":
                raise ApiError(405, "method_not_allowed", "Use POST")
            body = self._read_json()
            res = add_playlist_item(owner, pid, str(body.get("target") or body.get("url") or ""))
            self._send_json(201, {"ok": True, **res}, head_only)
        elif len(parts) == 3 and parts[1] == "items":
            if method != "DELETE":
                raise ApiError(405, "method_not_allowed", "Use DELETE")
            video_id = urllib.parse.unquote(parts[2])
            if not remove_playlist_item(owner, pid, video_id):
                raise ApiError(404, "not_found", "Video is not in that playlist")
            self._send_json(200, {"ok": True, "removed": video_id}, head_only)
        else:
            raise ApiError(404, "not_found", "Unknown playlist route")

    def _handle_admin_keys(self, method: str, path: str, head_only: bool):
        self._check_admin()
        if path == "/api/v1/admin/keys":
            if method == "GET":
                self._send_json(200, {"ok": True, "keys": list_managed_keys()}, head_only)
            elif method == "POST":
                body = self._read_json()
                try:
                    rl = int(body.get("rate_limit") if body.get("rate_limit") is not None else 0)
                except (TypeError, ValueError):
                    raise ApiError(400, "bad_request", "'rate_limit' must be an integer")
                row = create_managed_key(str(body.get("name") or ""), rl)
                self._send_json(201, {"ok": True, "key": row}, head_only)
            else:
                raise ApiError(405, "method_not_allowed", "Use GET or POST")
        else:
            if method != "DELETE":
                raise ApiError(405, "method_not_allowed", "Use DELETE")
            name = urllib.parse.unquote(path[len("/api/v1/admin/keys/"):])
            if not delete_managed_key(name):
                raise ApiError(404, "not_found", "Managed key not found")
            self._send_json(200, {"ok": True, "deleted": name}, head_only)

    # -- handlers ------------------------------------------------------------

    def _handle_resolve(self, q: dict, head_only: bool):
        wants_fb = (_q1(q, "fallback") or "0").lower() in ("1", "true", "yes", "on")
        payload = build_resolve_payload(_q1(q, "url"), _q1(q, "quality"), wants_fb)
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
        if not _stream_slots.acquire(blocking=False):
            raise ApiError(503, "busy",
                           f"Too many concurrent stream requests (limit {MAX_STREAMS}); retry shortly")
        try:
            self._stream_download(q, head_only)
        finally:
            _stream_slots.release()

    def _stream_download(self, q: dict, head_only: bool):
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
            # One automatic refresh: a cached signed token may have gone stale.
            try:
                fresh = fetch_video_info(raw, use_cache=False)
                fmt2 = pick_format(fresh["formats"], quality)
                if fmt2 is not None:
                    info, fmt = fresh, fmt2
                    resp = self._open_stream_source(info, fmt, quality,
                                                    range_header=client_range,
                                                    prefer_mirror=prefer_mirror)
            except ApiError:
                pass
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

            if resp.status == 416:
                # Upstream refused the byte range: pass 416 through unchanged.
                self.send_response(416)
                cr = resp.headers.get("Content-Range")
                if cr:
                    self.send_header("Content-Range", cr)
                elif total is not None:
                    self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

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
<p>Auth: send <code>X-API-Key: &lt;key&gt;</code> header, <code>Authorization: Bearer &lt;key&gt;</code>, or <code>?api_key=&lt;key&gt;</code>
&middot; <b>{"enabled" if auth_enabled() else "disabled (set TPDOWN_API_KEYS to enable)"}</b>
&middot; <a href="/ui">Browser UI</a></p>
<table>
<tr><th>Endpoint</th><th>Description</th></tr>
<tr><td><code>GET /health</code>, <code>GET /healthz</code></td><td>Liveness check (no auth)</td></tr>
<tr><td><code>GET /api/v1/search?q=&amp;page=1</code></td><td>Search videos (filters: category, tag, duration_min/max, uploaded_after/before, sort, limit)</td></tr>
<tr><td><code>GET /api/v1/browse?page=1</code></td><td>Latest videos or a search, with the same filters</td></tr>
<tr><td><code>GET /api/v1/info?url=</code></td><td>Video metadata + all stream formats (URL, slug or numeric id)</td></tr>
<tr><td><code>GET /api/v1/resolve?url=&amp;quality=720&amp;fallback=1</code></td><td>Fresh direct stream URL (+ mirror fallback)</td></tr>
<tr><td><code>POST /api/v1/resolve/batch</code></td><td>Resolve up to 20 videos: <code>{{"urls": [...]}}</code></td></tr>
<tr><td><code>GET /api/v1/download?url=&amp;quality=720</code></td><td>Proxy stream the MP4 (supports <code>Range</code>)</td></tr>
<tr><td><code>GET /api/v1/redirect?url=&amp;quality=720</code></td><td>302 to the direct stream URL</td></tr>
<tr><td><code>GET/POST/DELETE /api/v1/favorites</code></td><td>Per-key favorites stored in SQLite</td></tr>
<tr><td><code>GET/POST/DELETE /api/v1/playlists</code></td><td>Per-key playlists stored in SQLite</td></tr>
<tr><td><code>GET /api/v1/metrics</code></td><td>Request metrics (admin key)</td></tr>
<tr><td><code>GET/POST/DELETE /api/v1/admin/keys</code></td><td>Managed API keys (admin key)</td></tr>
<tr><td><code>GET /ui</code></td><td>Browser interface (cookie sign-in)</td></tr>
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

    def _send_ui(self, head_only: bool):
        page = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__SERVICE__ - browser UI</title>
<style>
 body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:900px;margin:2rem auto;padding:0 1rem;line-height:1.5;color:#1a1a1a}
 input,select,button{font:inherit;padding:.35rem .5rem}
 .row{display:flex;gap:.5rem;flex-wrap:wrap;align-items:center;margin:.5rem 0}
 .card{border:1px solid #e5e7eb;border-radius:8px;padding:.8rem;margin:.6rem 0}
 .muted{color:#666} video{max-width:100%;border-radius:8px;background:#000}
 .err{color:#b91c1c} code{background:#f4f4f5;border-radius:4px;padding:.1em .3em}
 .item{display:flex;gap:.5rem;align-items:center;flex-wrap:wrap;margin:.35rem 0}
</style></head><body>
<h1>__SERVICE__ <span class="muted">v__VERSION__</span></h1>
<p class="muted">Browser interface for thepornbang.com. <a href="/">API docs</a></p>
<div id="signin" class="card" style="display:none">
  <b>Sign in</b><div class="row"><input id="key" type="password" placeholder="API key"><button id="signinBtn">Sign in</button></div>
  <div id="signinErr" class="err"></div>
</div>
<div id="signedIn" class="card" style="display:none">
  <span class="muted">Signed in.</span> <button id="logoutBtn">Sign out</button>
</div>
<div class="card">
  <div class="row">
    <input id="url" placeholder="Page URL, slug or numeric id" style="min-width:320px">
    <select id="quality"><option value="best">best</option><option>480</option><option>720</option><option>1080</option><option>2160</option></select>
    <button id="resolveBtn">Resolve</button>
    <button id="favBtn">Favorite</button>
  </div>
  <div id="msg" class="muted"></div>
  <div id="result"></div>
</div>
<div class="card">
  <b>Search</b>
  <div class="row"><input id="q" placeholder="search words"><input id="dmin" type="number" placeholder="min sec" style="width:100px"><input id="dmax" type="number" placeholder="max sec" style="width:100px">
  <select id="sort"><option value="newest">newest</option><option value="oldest">oldest</option><option value="title">title</option><option value="duration">duration</option></select>
  <button id="searchBtn">Search</button></div>
  <div id="results"></div>
</div>
<div class="card"><b>Favorites</b> <button id="favRefreshBtn">Refresh</button><div id="favorites"></div></div>
<script>
let signedIn = false;
const $ = (id) => document.getElementById(id);
function esc(s){ return String(s ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]); }
async function api(path, opts){
  opts = opts || {};
  opts.credentials = 'same-origin';
  opts.headers = Object.assign({'Content-Type':'application/json'}, opts.headers || {});
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error((data.error && data.error.message) || ('HTTP ' + r.status));
  return data;
}
function setSignedIn(v){
  signedIn = v;
  $('signin').style.display = v ? 'none' : '';
  $('signedIn').style.display = v ? '' : 'none';
}
async function signin(){
  $('signinErr').textContent = '';
  try {
    await api('/ui/session', {method:'POST', body: JSON.stringify({key: $('key').value})});
    $('key').value = '';
    setSignedIn(true);
    loadFavorites();
  } catch (e) { $('signinErr').textContent = e.message; }
}
async function logout(){
  await fetch('/ui/session', {method:'DELETE', credentials:'same-origin'});
  location.reload();
}
function needAuth(){
  if (!signedIn) {
    $('signin').style.display = '';
    $('msg').textContent = 'Sign in with your API key first.';
    return true;
  }
  return false;
}
function play(slug, q){
  const src = '/api/v1/download?url=' + encodeURIComponent(slug) + '&quality=' + encodeURIComponent(q);
  const box = $('player');
  if (!box) return;
  box.innerHTML = '<video controls autoplay playsinline src="' + esc(src) + '"></video>';
}
async function resolve(){
  if (needAuth()) return;
  const target = $('url').value.trim();
  if (!target) { $('msg').textContent = 'Enter a URL, slug or id.'; return; }
  $('msg').textContent = 'Resolving...';
  try {
    const d = await api('/api/v1/info?url=' + encodeURIComponent(target));
    const v = d.video;
    const preferred = $('quality').value;
    let h = '<div class="card"><b>' + esc(v.title) + '</b><div class="muted">' + esc(v.slug) + ' &middot; ' + esc(v.duration || '') + '</div><div class="row">';
    for (const f of v.formats) {
      const q = String(f.quality);
      h += '<button data-action="play" data-slug="' + esc(v.slug) + '" data-q="' + esc(q) + '">Play ' + esc(q) + 'p</button>';
      h += '<a href="/api/v1/download?url=' + encodeURIComponent(v.slug) + '&quality=' + encodeURIComponent(q) + '">Download ' + esc(q) + 'p</a>';
    }
    h += '</div><div id="player"></div></div>';
    $('result').innerHTML = h;
    $('msg').textContent = '';
    const pick = v.formats.find((f) => String(f.quality) === preferred) || v.formats[0];
    if (pick) play(v.slug, pick.quality);
  } catch (e) { $('msg').textContent = e.message; }
}
async function addFavorite(){
  if (needAuth()) return;
  const target = $('url').value.trim();
  if (!target) { $('msg').textContent = 'Enter a URL, slug or id.'; return; }
  try {
    await api('/api/v1/favorites', {method:'POST', body: JSON.stringify({target: target})});
    $('msg').textContent = 'Added to favorites.';
    loadFavorites();
  } catch (e) { $('msg').textContent = e.message; }
}
async function loadFavorites(){
  if (!signedIn) return;
  try {
    const d = await api('/api/v1/favorites');
    const items = d.items || [];
    $('favorites').innerHTML = items.map((i) =>
      '<div class="item">' + esc(i.title || i.slug) +
      ' <button data-action="open" data-slug="' + esc(i.slug) + '">Open</button>' +
      ' <button data-action="unfav" data-id="' + esc(i.video_id) + '">Remove</button></div>'
    ).join('') || '<div class="muted">No favorites yet.</div>';
  } catch (e) { $('favorites').textContent = e.message; }
}
async function removeFavorite(id){
  try {
    await api('/api/v1/favorites/' + encodeURIComponent(id), {method:'DELETE'});
    loadFavorites();
  } catch (e) { $('msg').textContent = e.message; }
}
async function search(){
  if (needAuth()) return;
  $('results').textContent = 'Searching...';
  try {
    const p = new URLSearchParams({q: $('q').value, sort: $('sort').value});
    if ($('dmin').value) p.set('duration_min', $('dmin').value);
    if ($('dmax').value) p.set('duration_max', $('dmax').value);
    const d = await api('/api/v1/search?' + p.toString());
    const results = d.results || [];
    $('results').innerHTML = results.map((r) =>
      '<div class="item">' + esc(r.title) + ' <span class="muted">' + esc(r.duration || '') + '</span>' +
      ' <button data-action="open" data-slug="' + esc(r.slug) + '">Open</button></div>'
    ).join('') || '<div class="muted">No results.</div>';
  } catch (e) { $('results').textContent = e.message; }
}
document.addEventListener('click', (ev) => {
  const btn = ev.target.closest('[data-action]');
  if (!btn) return;
  const action = btn.getAttribute('data-action');
  if (action === 'play') play(btn.getAttribute('data-slug'), btn.getAttribute('data-q'));
  else if (action === 'open') { $('url').value = btn.getAttribute('data-slug'); resolve(); }
  else if (action === 'unfav') removeFavorite(btn.getAttribute('data-id'));
});
$('signinBtn').addEventListener('click', signin);
$('logoutBtn').addEventListener('click', logout);
$('resolveBtn').addEventListener('click', resolve);
$('favBtn').addEventListener('click', addFavorite);
$('searchBtn').addEventListener('click', search);
$('favRefreshBtn').addEventListener('click', loadFavorites);
$('key').addEventListener('keydown', (ev) => { if (ev.key === 'Enter') signin(); });
$('url').addEventListener('keydown', (ev) => { if (ev.key === 'Enter') resolve(); });
$('q').addEventListener('keydown', (ev) => { if (ev.key === 'Enter') search(); });
async function boot(){
  try {
    const s = await api('/ui/session');
    if (s.auth === false || s.signed_in) { setSignedIn(true); loadFavorites(); }
    else setSignedIn(false);
  } catch (e) { setSignedIn(false); }
}
boot();
</script>
</body></html>"""
        page = page.replace("__SERVICE__", SERVICE).replace("__VERSION__", VERSION)
        self._send_html(page, head_only=head_only)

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
    if not auth_enabled():
        print("[warn] TPDOWN_API_KEYS / TPDOWN_API_KEY is not set -> API key auth is DISABLED", flush=True)
    else:
        print(f"[info] API key auth enabled ({len(API_KEYS)} static key(s), {managed_key_count()} managed)", flush=True)
    if ADMIN_KEY:
        print("[info] Admin endpoints enabled on /api/v1/metrics and /api/v1/admin/keys", flush=True)
    for w in proxy_warnings():
        print(f"[warn] {w}", flush=True)
    try:
        _ensure_db()
    except sqlite3.Error as exc:
        print(f"[warn] Could not open database {DATABASE_PATH}: {exc}", flush=True)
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
