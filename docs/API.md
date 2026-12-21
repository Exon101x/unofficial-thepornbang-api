# API reference

Base URL: your server, for example `http://localhost:8000`.

## Auth

Every `/api/...` endpoint needs a key when at least one API key is configured.
If no API key is set, API auth is off and all `/api/...` endpoints are open.
`TPDOWN_ADMIN_KEY` alone does not turn API auth on: it only protects
`/api/v1/metrics` and `/api/v1/admin/keys`.

Send the key one of these ways:

| way | example |
|---|---|
| header (preferred) | `X-API-Key: YOUR_KEY` |
| bearer | `Authorization: Bearer YOUR_KEY` |
| query string | `?api_key=YOUR_KEY` or `?key=YOUR_KEY` |
| browser session | sign in at `/ui`; the UI uses an HttpOnly session cookie |

`/`, `/health`, `/healthz`, `/ui` and `POST /ui/session` need no key.
Query-string keys can be turned off with `TPDOWN_ALLOW_QUERY_KEY=0`.

Static keys come from `TPDOWN_API_KEYS` (comma separated) or the single
`TPDOWN_API_KEY` / `API_KEY`. Optional managed keys are created through
`/api/v1/admin/keys` and stored in SQLite.

## Errors

All errors look like:

```json
{"ok": false, "error": {"code": "not_found", "message": "..."}}
```

| status | code | meaning |
|---|---|---|
| 400 | `bad_request`, `bad_quality` | bad identifier, filter or quality |
| 401 | `unauthorized` | missing or wrong API key |
| 404 | `not_found` | unknown endpoint, video, playlist or item |
| 405 | `method_not_allowed` | wrong HTTP method for the route |
| 409 | `conflict` | duplicate managed-key or playlist name |
| 413 | `too_many_urls`, `too_large` | batch over `TPDOWN_MAX_BATCH`, or body too large |
| 416 | — | byte range not satisfiable |
| 429 | `rate_limit`, `rate_limited` | metadata rate limit hit, or the site is cooling down |
| 502/504 | `upstream_error`, `upstream_timeout` | upstream site/CDN problem |
| 503 | `busy`, `admin_disabled` | stream slots full, or `TPDOWN_ADMIN_KEY` not set |

The metadata rate limit (`TPDOWN_RATE_LIMIT`, default 120 per key per minute)
applies to JSON endpoints. Stream/download requests are authenticated but not
counted against that limit. They use the separate `TPDOWN_MAX_STREAMS` slot
limit (default 32).

## `GET /health` and `GET /healthz`

No auth. Returns:

```json
{"ok": true, "status": "ok", "service": "tpdown-api", "version": "1.1.0",
 "auth": true, "keys": 2, "cache_entries": 5}
```

`keys` counts configured plus managed keys. It never shows key values.

## `GET /api/v1/search`

| param | default | meaning |
|---|---|---|
| `q` | required | search words |
| `page` | `1` | 1..500 |
| `category` | none | exact, case-insensitive category filter |
| `tag` | none | exact, case-insensitive tag filter |
| `duration_min` / `duration_max` | none | inclusive bounds in seconds |
| `uploaded_after` / `uploaded_before` | none | inclusive ISO dates (`YYYY-MM-DD`) |
| `sort` | `newest` | `newest`, `oldest`, `title`, `duration` |
| `limit` | `20` | 1..50 |

Returns `{ok, query, page, results[], count, returned, next_page}`.

Filters are page-local: they apply to the results on the requested upstream
page, not the whole catalogue. Items without the metadata a filter needs are
omitted. The site search listing currently carries title, duration, thumbnail
and an HD/4K badge; categories, tags and upload dates are not in that markup,
so `category`/`tag`/date filters return no items today and exist for when the
site adds that metadata.

## `GET /api/v1/browse`

Same filters as search. With `q` it behaves like search and returns
`{ok, page, query, count, returned, limit, next_page, items[]}`. Without `q` it
returns the latest videos from the site (`/latest-updates/`). The site only
serves that page once; `page > 1` returns an empty list.

Each item has `title`, `slug`, `url`, `thumbnail`, `duration`,
`duration_seconds`, `badge`, `categories`, `tags`, `uploaded_at`.

## `GET /api/v1/info?url=`

`url` accepts a bare slug, a site path (`/video/<slug>/`), a full URL with
query/hash, or a bare numeric id (the site redirects `/video/<id>/` to the
slug page, and the API follows that redirect).

Returns `{ok, video}` with metadata and `formats[]`. Each format has
`quality`, `label`, `url`, and `download_path`.

Invalid hosts or paths return `400`. Unknown videos return `404`.

## `GET /api/v1/resolve?url=&quality=&fallback=1`

Returns a fresh signed link:

```json
{
  "ok": true, "id": 11581, "slug": "kiss-of-fortune-2_v1", "title": "Kiss Of Fortune 2",
  "quality": 720, "url": "https://www.thepornbang.com/get_stream/11581-720.mp4?...",
  "referer": "https://www.thepornbang.com/video/kiss-of-fortune-2_v1/",
  "headers": {"Referer": "...", "User-Agent": "..."},
  "download_path": "/api/v1/download?url=kiss-of-fortune-2_v1&quality=720",
  "fallback_url": "https://vd624.okcdn.ru/?...", "fallback_qualities": [480, 720]
}
```

`quality` omitted or `best` picks the highest available. `fallback=1` adds the
OK.ru mirror (bound to this server's IP, expires in about a day).
`download_path` is relative unless `TPDOWN_PUBLIC_BASE_URL` is set.

## `POST /api/v1/resolve/batch`

Body: `{"urls": ["slug-or-url", "11581"], "quality": "720", "fallback": false}`.

Up to `TPDOWN_MAX_BATCH` (default 20) non-empty strings; up to 5 resolved at a
time. A batch over the limit returns `413`, never a silent drop. Response:

```json
{"ok": true, "count": 2, "results": [
  {"url": "slug", "ok": true, "id": 11581, "slug": "...", "quality": 720, "url": "..."},
  {"url": "bad", "ok": false, "error": {"code": "not_found", "message": "..."}}
]}
```

## `GET /api/v1/download?url=&quality=[&filename=]`

Streams the MP4 through the API. Supports `GET` and `HEAD`.

- Forwards `Range` upstream; returns `206` with `Content-Range`.
- Deep seeks (>= `LARGE_SEEK_BYTES`, default 8 MiB) try the OK.ru mirror first.
- Forwards upstream `416` with `Content-Range: bytes */<size>`.
- If the cached signed token fails, refreshes the page once automatically,
  then falls back to the mirror.
- `Content-Disposition: attachment; filename="<Title>-<quality>p.mp4"`.
- Returns `429 rate_limited` if the site refuses and no mirror exists for that
  quality, or `503 busy` when all stream slots are in use.

## `GET /api/v1/redirect?url=&quality=`

`302` to the signed stream URL.

## Favorites and playlists

Stored in SQLite (`TPDOWN_DATABASE_PATH`, default `tpdown.sqlite3`) and scoped
to the authenticated API key. A built-in `Favorites` playlist is created on
first access.

```bash
curl -H "X-API-Key: $KEY" http://localhost:8000/api/v1/favorites
curl -X POST -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"target":"kiss-of-fortune-2_v1"}' http://localhost:8000/api/v1/favorites
curl -H "X-API-Key: $KEY" http://localhost:8000/api/v1/playlists
curl -X POST -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"name":"Watch later"}' http://localhost:8000/api/v1/playlists
```

| route | methods | job |
|---|---|---|
| `/api/v1/favorites` | GET, POST | list favorites / add `{"target": "..."}` |
| `/api/v1/favorites/{video_id}` | DELETE | remove one |
| `/api/v1/playlists` | GET, POST | list / create `{"name": "..."}` |
| `/api/v1/playlists/{id}` | GET, DELETE | show with items / delete (not Favorites) |
| `/api/v1/playlists/{id}/items` | POST | add `{"target": "..."}` |
| `/api/v1/playlists/{id}/items/{video_id}` | DELETE | remove one |

Adding a target fetches the video page to store its id, slug, title and
thumbnail. Favorites support `DELETE /api/v1/favorites/{video_id}`.

## Admin: metrics and managed keys

Set `TPDOWN_ADMIN_KEY` (different from every API key). Send it only in the
`X-Admin-Key` header. The admin key does not count as an API key and does not
make API auth required. If no API key is set, normal API calls stay open and
only these admin endpoints need the admin key.

`GET /api/v1/metrics` returns uptime, request count, average latency in ms,
per-route counts and status counts. Stored in memory; reset on restart.

```bash
curl -H "X-Admin-Key: $ADMIN" http://localhost:8000/api/v1/metrics

curl -X POST -H "X-Admin-Key: $ADMIN" -H "Content-Type: application/json" \
  -d '{"name":"my-client","rate_limit":60}' http://localhost:8000/api/v1/admin/keys
curl -H "X-Admin-Key: $ADMIN" http://localhost:8000/api/v1/admin/keys
curl -X DELETE -H "X-Admin-Key: $ADMIN" http://localhost:8000/api/v1/admin/keys/my-client
```

The create response includes the generated key once (`tdk_...`). Only the
prefix and metadata are stored. `rate_limit` is metadata requests per minute;
`0` uses the global `TPDOWN_RATE_LIMIT`.

## Browser interface

Open `/ui`, sign in with an API key, then paste a URL, slug or id to resolve
and play it. The page also supports search, favorites and adding favorites.
The key is stored in an HttpOnly, SameSite=Strict cookie (`tpdown_api_key`).
`POST /ui/session` with `{"key": "..."}` signs in; `DELETE /ui/session` signs
out. Use HTTPS when the UI is reachable beyond localhost.

## Client examples

Python:

```python
import requests
from urllib.parse import urljoin

BASE, KEY = "http://localhost:8000", "YOUR_KEY"
info = requests.get(f"{BASE}/api/v1/resolve", params={"url": "kiss-of-fortune-2_v1"},
                    headers={"X-API-Key": KEY}).json()
with requests.get(BASE + info["download_path"], headers={"X-API-Key": KEY}, stream=True) as r:
    r.raise_for_status()
    with open("out.mp4", "wb") as fh:
        for chunk in r.iter_content(1 << 20):
            fh.write(chunk)
```

curl:

```bash
curl -H "X-API-Key: $KEY" "localhost:8000/api/v1/search?q=test&duration_min=1800&sort=duration&limit=5"
curl -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"urls":["kiss-of-fortune-2_v1","11581"],"quality":"720"}' localhost:8000/api/v1/resolve/batch
curl -I -H "X-API-Key: $KEY" "localhost:8000/api/v1/download?url=kiss-of-fortune-2_v1&quality=720"
curl -H "X-API-Key: $KEY" -H "Range: bytes=0-1023" -o head.bin \
  "localhost:8000/api/v1/download?url=kiss-of-fortune-2_v1&quality=720"
```
