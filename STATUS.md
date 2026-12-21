# STATUS — tpdown-api

## Current version: 1.0.0

Video downloader API for https://www.thepornbang.com/ — zero-dependency Python 3.8+
(standard library only).

## What it does

| Endpoint | Purpose |
|---|---|
| `GET /health` | Liveness + auth flag |
| `GET /api/v1/search?q=&page=` | Site search |
| `GET /api/v1/info?url=` | Video metadata + available formats |
| `GET /api/v1/resolve?url=&quality=` | Direct signed stream URL (no proxying) |
| `GET /api/v1/download?url=&quality=` | Proxy-stream the MP4, supports `Range` |
| `GET /api/v1/redirect?url=&quality=` | 302 to the stream URL |

`url` accepts a bare slug, a site path (`/video/<slug>/`, with or without the
leading slash), or a full URL with query/hash.

## How the site was reverse engineered

1. Homepage + video pages are plain PHP HTML behind Cloudflare.
2. Each video page embeds a player config containing signed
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

1. **Site-relative paths returned 400.**
   `/api/v1/info?url=/video/<slug>/` was mangled into `https://video/<slug>/`
   by the `"https://" + raw.lstrip("/")` fallback, so the host check rejected
   it. `normalize_video_target()` now resolves bare slugs, `/video/…`,
   `video/…`, protocol-relative `//host/…`, and full URLs (query/hash
   stripped), and still rejects foreign hosts.

2. **`Range` was not forwarded upstream**, so a seek deep into a file made the
   proxy discard bytes serially (a 190 MB offset meant 190 MB over the wire
   before the first byte reached the client). Now:
   - the client's `Range` is forwarded to the upstream stream;
   - shallow seeks use the site stream and pass a `206` straight through;
   - deep seeks (≥ `LARGE_SEEK_BYTES`, default 8 MiB) prefer the OK.ru mirror,
     which honours `Range`, so seeking is a jump instead of a re-download;
   - an upstream `416` is now propagated as `416` instead of being masked into
     a misleading `429 rate_limited`.

## Verification status

- `python3 -m py_compile` — OK.
- Offline end-to-end test with a mocked upstream, run twice (site stream that
  ignores `Range` → skip path, and mirror that honours it → fast-seek path).
  All cases pass in both modes: full GET, `bytes=0-1023`, `bytes=1000-`,
  suffix `bytes=-500`, single byte, out-of-range → `416`, default quality,
  relative URL.
- Deep-seek routing confirmed: shallow → site stream, deep → mirror first.
- Clean-extract boot: `unzip` → compile → `/health` returns
  `{"ok": true, "auth": …}`.
- Local endpoint behaviour: `401` without key, `400` on missing `url`, `404`
  on unknown path, `204` CORS preflight, docs page renders.

**Not verified live this round:** the sandbox's outbound proxy is returning
`502 Bad Gateway`, so no request to thepornbang.com can be made. The previous
round's live smoke test passed; re-run `smoke_test.sh` against a machine with
outbound access to confirm the site still serves the same player config.

## Files

- `tpdown_api.py` — the whole service (single file)
- `README.md` — API reference, install, deploy, systemd/Docker
- `smoke_test.sh` — live smoke test
- `Dockerfile`, `docker-compose.yml`, `tpdown-api.service`, `.env.example` — deployment
