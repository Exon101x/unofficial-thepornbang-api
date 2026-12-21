# tpdown-api

Video downloader API for **https://www.thepornbang.com/**.

Two single files, **zero dependencies** (Python 3.8+ standard library only):

- `tpdown_api.py` — the HTTP API server
- `tpdown_client.py` — the client library and `tpdown` command-line client

> **Caution:** this is an unofficial project. The site serves adult material.
> Use it only where that is lawful for you. Read [docs/CAUTION.md](docs/CAUTION.md).

## Features

| Category | Details |
|---|---|
| **Resolve** | Page URL, site path, bare slug or numeric id to stream and download links |
| **Formats** | Available qualities (480 / 720 / 1080 / 2160), best picked by default |
| **Fallback** | Automatic OK.ru CDN mirror when the site stream refuses |
| **Byte pipe** | `Range`, `HEAD`, `206`, forwarded `416`, deep-seek routing to the mirror |
| **Batch and browse** | Batch resolve, search and latest videos, filters, sorting, limits |
| **Browser UI** | `/ui`: cookie sign-in, resolve, play, search, favorites |
| **Auth and limits** | Static keys, bearer tokens, optional managed keys, per-key rate limits |
| **Metrics** | Admin-only request counts, status counts and average latency |
| **Storage** | SQLite favorites, playlists and managed keys (per API key) |
| **CLI** | `status`, `resolve`, `search`, `download`, retrying `queue`, guided flow |
| **Async helper** | `async_batch_download()` for concurrent, retrying downloads |
| **Deploy** | Docker, docker compose, systemd and nginx example |
| **Tests** | Unit tests in CI, `scripts/selftest.py` live check, `smoke_test.sh` |

## Quick start

```bash
# no auth (internal/testing only)
python3 tpdown_api.py

# production: with API key
TPDOWN_API_KEYS=your-secret-key PORT=8000 python3 tpdown_api.py
```

Open `http://localhost:8000/` for API docs and `http://localhost:8000/ui` for
the browser interface. Or use Docker:

```bash
cp .env.example .env
sed -i "s/^TPDOWN_API_KEY=.*/TPDOWN_API_KEY=$(openssl rand -hex 24)/" .env
chmod 600 .env
docker compose up -d --build
curl --fail --silent http://localhost:8000/health
```

## Client quickstart

```bash
export TPDOWN_API_URL=http://localhost:8000 TPDOWN_API_KEY=YOUR_KEY
tpdown status
tpdown resolve kiss-of-fortune-2_v1 -q 720
tpdown search test --duration-min 600 --limit 5
tpdown download kiss-of-fortune-2_v1 -q 720 -o video.mp4
tpdown queue slug1 slug2 -q 480 -d downloads --concurrency 2 --retries 2
```

Or use it from Python:

```python
from tpdown_client import Api

api = Api("http://localhost:8000", "YOUR_KEY")
info = api.resolve("kiss-of-fortune-2_v1", quality=720)
print(info["title"], info["url"])
api.download("kiss-of-fortune-2_v1", "video.mp4", quality="720")
```

## Configuration (environment variables)

| Variable | Default | Description |
|---|---|---|
| `TPDOWN_API_KEYS` | *(empty)* | Comma-separated API keys |
| `TPDOWN_API_KEY` (or `API_KEY`) | *(empty)* | Single API key |
| `TPDOWN_ADMIN_KEY` | *(empty)* | Separate secret for metrics and managed keys |
| `TPDOWN_DATABASE_PATH` | `tpdown.sqlite3` | SQLite file for managed keys, favorites, playlists |
| `TPDOWN_PUBLIC_BASE_URL` | *(empty)* | Trusted public URL for absolute links |
| `TPDOWN_USER_AGENT` | browser UA | User-Agent sent upstream |
| `TPDOWN_RATE_LIMIT` | `120` | Metadata requests per key per minute; `0` disables |
| `TPDOWN_MAX_STREAMS` | `32` | Concurrent stream/download requests |
| `TPDOWN_MAX_BATCH` | `20` | Max URLs per batch request |
| `TPDOWN_ALLOW_QUERY_KEY` | `1` | Accept `?key=` and `?api_key=` |
| `TPDOWN_PROXY` | *(none)* | Optional outbound HTTP(S) proxy |
| `HOST` | `0.0.0.0` | Bind address |
| `PORT` | `8000` | Bind port |
| `CACHE_TTL` | `15` | Seconds a parsed video page is cached |
| `FALLBACK_TTL` | `600` | Seconds OK.ru mirror URLs are cached |
| `UPSTREAM_TIMEOUT` | `30` | Upstream request timeout (seconds) |
| `LARGE_SEEK_BYTES` | `8388608` | Seek offset that uses the mirror first |

API key auth is on only when at least one API key is set. Without an API key,
auth is off, all `/api/...` calls are open, and the server logs a warning.
`TPDOWN_ADMIN_KEY` does not turn API auth on by itself; it only protects the
admin endpoints.

## Auth

Send the key in a header:

```
X-API-Key: your-secret-key
```

…or as `Authorization: Bearer your-secret-key`, or in the query string
`?api_key=your-secret-key` (can be disabled). `/`, `/health`, `/healthz`,
`/ui` and `POST /ui/session` never require auth.

## Endpoints

| Method | Path | Job |
|---|---|---|
| `GET` | `/health`, `/healthz` | Status, auth flag, key and cache counts |
| `GET` | `/api/v1/search?q=&page=` | Search with filters and sorting |
| `GET` | `/api/v1/browse?page=&q=` | Latest videos or a search |
| `GET` | `/api/v1/info?url=` | Metadata and formats |
| `GET` | `/api/v1/resolve?url=&quality=&fallback=1` | Direct signed stream link |
| `POST` | `/api/v1/resolve/batch` | Up to 20 URLs in one call |
| `GET` | `/api/v1/download?url=&quality=` | Proxy stream (Range, HEAD) |
| `GET` | `/api/v1/redirect?url=&quality=` | 302 to the stream link |
| `GET/POST/DELETE` | `/api/v1/favorites` | Per-key favorites |
| `GET/POST/DELETE` | `/api/v1/playlists` | Per-key playlists |
| `GET` | `/api/v1/metrics` | Admin-only request metrics |
| `GET/POST/DELETE` | `/api/v1/admin/keys` | Admin-only managed keys |
| `GET` | `/ui` | Browser interface |
| `GET/POST/DELETE` | `/ui/session` | Cookie sign-in / sign-out |

Filters for search and browse: `category`, `tag`, `duration_min`,
`duration_max`, `uploaded_after`, `uploaded_before`, `sort` (`newest`,
`oldest`, `title`, `duration`), `limit` (1..50). Filters apply to the requested
page. The site search listing has title, duration and badge only, so
category/tag/date filters return no items until the site adds that metadata.

`url` accepts a bare slug, a site path (`/video/<slug>/`, with or without the
leading slash), a full URL with query/hash, or a numeric id. Other hosts or
paths return `400`.

## Errors

```json
{"ok": false, "error": {"code": "not_found", "message": "..."}}
```

Codes: `bad_request`, `bad_quality`, `unauthorized`, `not_found`,
`method_not_allowed`, `conflict`, `too_many_urls`, `too_large`, `rate_limit`,
`rate_limited`, `busy`, `admin_disabled`, `upstream_timeout`,
`upstream_error`, `internal_error`.

## How it works

1. Homepage and video pages are plain PHP HTML behind Cloudflare.
2. Each video page embeds signed `get_stream/<id>-<res>.mp4?md5=…` links and an
   AES-256-CBC encrypted OK.ru session blob.
3. The API parses the page, keeps a short cache, and forwards byte ranges.
4. The blob is decrypted (pure-python AES, no deps) to build OK.ru mirror URLs
   for `fallback=1`, for deep seeks, or when the site stream refuses.

## Documentation

- [docs/API.md](docs/API.md) — endpoints, auth, filters, errors, examples
- [docs/CLI.md](docs/CLI.md) — `tpdown` commands and the async batch helper
- [docs/EMBED.md](docs/EMBED.md) — use the client or server in your own code
- [docs/DEPLOY.md](docs/DEPLOY.md) — Docker, systemd, nginx, settings, proxy
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — common errors and fixes
- [docs/CAUTION.md](docs/CAUTION.md) — lawful use, keys, privacy, proxies
- [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [STATUS.md](STATUS.md)

## Smoke test and selftest

```bash
KEY=your-secret-key BASE=http://localhost:8000 bash smoke_test.sh
KEY=your-secret-key python3 scripts/selftest.py --base http://localhost:8000
```

Unit tests (offline):

```bash
python -m unittest discover -s tests -v
```

## Notes / limits

- The site rate-limits `get_stream` per IP; 480p and 720p have OK.ru mirrors,
  1080p/2160p may return `429 rate_limited` until the site cools down.
- Signed links are short-lived and tied to the requesting IP. Re-resolve
  instead of storing them.
- The `latest-updates` page only serves page 1.
- Docker image runs as an unprivileged user (uid 65534).
- [LICENSE](LICENSE) is MIT; it gives no right to the video content.
