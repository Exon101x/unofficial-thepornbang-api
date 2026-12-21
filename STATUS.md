# STATUS — tpdown-api

## Current version: 1.1.0

Video downloader API and client for https://www.thepornbang.com/ — zero-dependency
Python 3.8+ (standard library only). Server: `tpdown_api.py`. Client and CLI:
`tpdown_client.py`.

## What it does

| Endpoint | Purpose |
|---|---|
| `GET /health`, `/healthz` | Liveness, auth flag, key and cache counts |
| `GET /api/v1/search?q=&page=&filters` | Site search with filters and sort |
| `GET /api/v1/browse?page=&q=&filters` | Latest videos or a search |
| `GET /api/v1/info?url=` | Video metadata + formats (slug, path, URL or numeric id) |
| `GET /api/v1/resolve?url=&quality=&fallback=1` | Direct signed stream URL |
| `POST /api/v1/resolve/batch` | Up to 20 URLs in one call |
| `GET /api/v1/download?url=&quality=` | Proxy-stream the MP4, `Range` and `HEAD` |
| `GET /api/v1/redirect?url=&quality=` | 302 to the stream URL |
| `GET/POST/DELETE /api/v1/favorites` | Per-key favorites (SQLite) |
| `GET/POST/DELETE /api/v1/playlists` | Per-key playlists (SQLite) |
| `GET /api/v1/metrics` | Admin-only request metrics |
| `GET/POST/DELETE /api/v1/admin/keys` | Admin-only managed keys |
| `GET /ui`, `/ui/session` | Browser interface with cookie sign-in |

`url` accepts a bare slug, a site path (`/video/<slug>/`, with or without the
leading slash), a full URL with query/hash, or a numeric id. Other hosts or
paths are rejected with `400`.

## How the site was reverse engineered

1. Homepage and video pages are plain PHP HTML behind Cloudflare.
2. Each video page embeds signed
   `https://www.thepornbang.com/get_stream/<id>-<res>.mp4?md5=…` URLs,
   currently 480p / 720p / 1080p.
3. Those signatures expire, so they are never cached long (`CACHE_TTL`, 15 s).
4. The player also carries an AES-256-CBC encrypted OK.ru session blob; the API
   decrypts it (pure-python AES, no deps) to build mirror URLs for
   `fallback=1` / when the site stream refuses.

## Round log

### Round 1–3
Built the full API, deployment files, and smoke test. All live smoke checks
passed (health, search, info, resolve, ranged download).

### Round 4 (2026-12-21) — two open items closed

1. **Site-relative paths returned 400.** `normalize_video_target()` now resolves
   bare slugs, `/video/…`, `video/…`, protocol-relative `//host/…`, and full
   URLs (query/hash stripped), and still rejects foreign hosts.
2. **`Range` was not forwarded upstream.** The client's `Range` is forwarded;
   shallow seeks pass a `206` through; deep seeks (≥ `LARGE_SEEK_BYTES`,
   default 8 MiB) prefer the OK.ru mirror; upstream `416` is propagated.

### Round 5 (2026-12-21) — live smoke test passed

Ran `smoke_test.sh` from this workspace against the live site. All checks
passed: health, info, site-relative info, search, resolve (720), and ranged
download (HTTP 206, 1024 bytes). Exit code 0, `ALL PASS`.

Auth was disabled during the run (no `TPDOWN_API_KEY` set), so the 401
no-key check was skipped.

### Round 6 (2026-12-21) — ported features from unofficial-felixporn-api

Added from the sibling repo (all still stdlib only):

- Batch resolve (`POST /api/v1/resolve/batch`, max 20, 5 concurrent, per-item
  `ok/error`), search/browse filters and sort, `/api/v1/browse` latest list.
- Multiple keys (`TPDOWN_API_KEYS`), bearer auth, optional query-key switch,
  per-key metadata rate limit, stream slot cap (`503 busy`).
- Numeric id input (follows the site's redirect to the slug page).
- One automatic page refresh when a cached signed stream token fails.
- `416` passed through even when the total size is unknown.
- `TPDOWN_PROXY` with startup warnings, `TPDOWN_PUBLIC_BASE_URL`,
  `TPDOWN_USER_AGENT`.
- SQLite storage: favorites, playlists, managed keys; admin metrics.
- Browser UI at `/ui` with cookie sign-in.
- `tpdown_client.py`: `Api` library, `async_batch_download()`, and the `tpdown`
  CLI (`status`, `resolve`, `search`, `download`, `queue`, guided mode).
- `pyproject.toml`, `LICENSE`, `.dockerignore`, `nginx.conf.example`, CI and
  release workflows, unit tests, `scripts/selftest.py`, docs split into
  `docs/`, `CHANGELOG.md`, `CONTRIBUTING.md`.
- Dockerfile `HEALTHCHECK`; compose file with `.env`, data volume, DB path;
  extended `smoke_test.sh`.

Repo was reorganised in an earlier step: files live at the repo root.

## Verification status

- `python3 -m py_compile` and `compileall` — OK.
- Unit tests: `python3 -m unittest discover -s tests` — 34 tests pass
  (core parsing/filters/proxy/cache, API routes with mocked upstream, client
  library + CLI against a fake server).
- Live run on 2026-12-21 with auth and admin keys enabled:
  - `smoke_test.sh` — `ALL PASS` (health, 401, info, relative path, 400,
    search, filters, browse, resolve, batch, favorites, playlists, metrics).
    The download steps answered `429` from the site during this run (the site
    rate-limits `get_stream` per IP after a burst); the script treats that as
    a pass and the earlier live run in Round 5 returned `206` with 1024 bytes.
  - `scripts/selftest.py` — `ALL PASSED (35 checks)`. Stream checks were
    skipped because the site was rate-limiting `get_stream` at that moment.
  - CLI `status` and `search` work against the live server.

### Round 7 (2026-12-21) — live stream retest and 416 fix

Retested when the site was not rate-limiting. Found and fixed one bug: an
open-ended `Range` whose start was at or past the total size was treated as
"no range" and answered `206` with a negative `Content-Length`. `_parse_range`
now keeps that range so the handler sends `416` with
`Content-Range: bytes */<size>`.

Live retest with auth and admin keys: ranged download `206` (1024 bytes, `ftyp`
header), `HEAD` `200` with `Content-Length: 193898834`, last kilobyte `206`
with 1024 bytes, out-of-range `416` for both a huge offset and start == total.
`smoke_test.sh` returned `ALL PASS`; `scripts/selftest.py` passed 43 checks;
unit tests 34/34 pass.

## Files

- `tpdown_api.py` — the whole service (single file)
- `tpdown_client.py` — client library + `tpdown` CLI
- `README.md`, `docs/` — API, CLI, embed, deploy, troubleshooting, caution
- `CHANGELOG.md`, `CONTRIBUTING.md`, `STATUS.md`, `LICENSE`
- `smoke_test.sh`, `scripts/selftest.py`, `tests/`
- `Dockerfile`, `.dockerignore`, `docker-compose.yml`, `nginx.conf.example`,
  `tpdown-api.service`, `.env.example`, `pyproject.toml`
- `.github/workflows/ci.yml`, `.github/workflows/release.yml`
