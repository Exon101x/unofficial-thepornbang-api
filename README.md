# tpdown-api

Video downloader API for **https://www.thepornbang.com/**.

Single file, **zero dependencies** — Python 3.8+ standard library only. Runs on a small VPS/container (a few MB of RAM, no pip install, no build step).

## Features

- **Search** videos, get **video info**, **resolve** fresh direct MP4 URLs, **download** (proxied stream with `Range` support), or **redirect** to the stream
- Re-resolves the site's signed stream token on every call (short page cache, `CACHE_TTL` seconds)
- **Automatic fallback**: when the site's `get_stream` endpoint answers `error 1` (temporary per-IP rate-limit), the API transparently switches to the OK.ru CDN mirror (480p / 720p) for the same request
- API-key auth (`X-API-Key` header or `?api_key=` query param)
- Threaded HTTP server, CORS enabled, JSON errors, Range/206 support, `Content-Disposition` filenames

## Quick start

```bash
# no auth (internal/testing only)
python3 tpdown_api.py

# production: with API key
TPDOWN_API_KEY=your-secret-key PORT=8000 python3 tpdown_api.py
```

Open `http://localhost:8000/` for the built-in docs page.

## Configuration (environment variables)

| Variable | Default | Description |
|---|---|---|
| `TPDOWN_API_KEY` (or `API_KEY`) | *(empty)* | API key. If unset, auth is **disabled** (server logs a warning). |
| `HOST` | `0.0.0.0` | Bind address |
| `PORT` | `8000` | Bind port |
| `CACHE_TTL` | `15` | Seconds a parsed video page is cached |
| `FALLBACK_TTL` | `600` | Seconds OK.ru mirror URLs are cached |
| `UPSTREAM_TIMEOUT` | `30` | Upstream request timeout (seconds) |

## API reference

### Auth

Send the key in a header:

```
X-API-Key: your-secret-key
```

…or in the query string: `?api_key=your-secret-key`.

`/` and `/health` never require auth.

### Error format

```json
{
  "ok": false,
  "error": {"code": "bad_quality", "message": "No 9999p stream. Available: [480, 720, 1080]"}
}
```

Codes: `bad_request`, `unauthorized`, `not_found`, `bad_quality`, `rate_limited`, `upstream_timeout`, `upstream_error`, `internal_error`.

---

### `GET /health`

```json
{"ok": true, "service": "tpdown-api", "version": "1.0.0", "auth": true}
```

---

### `GET /api/v1/search?q=<query>&page=<n>`

Search the site. `page` defaults to `1` (25 results per page).

```json
{
  "ok": true,
  "query": "test",
  "page": 1,
  "results": [
    {
      "title": "MYLF Fantasy: Lessons from the School's Three Hottest Teachers",
      "slug": "mylf-fantasy-lessons-from-the-school-s-three-hottest-teachers_v1",
      "url": "https://www.thepornbang.com/video/mylf-fantasy-lessons-from-the-school-s-three-hottest-teachers_v1/",
      "thumbnail": "https://www.thepornbang.com/images/thumb/7184.webp",
      "duration": "42:36"
    }
  ],
  "next_page": 2
}
```

---

### `GET /api/v1/info?url=<video url | slug>`

`url` accepts any of these forms — all of them resolve to the same video:

| Input | Example |
|---|---|
| Bare slug | `kiss-of-fortune-2_v1` |
| Site path | `/video/kiss-of-fortune-2_v1/` |
| Site path, no leading slash | `video/kiss-of-fortune-2_v1/` |
| Full URL | `https://www.thepornbang.com/video/kiss-of-fortune-2_v1/` |
| Full URL with query/hash | `https://www.thepornbang.com/video/kiss-of-fortune-2_v1/?x=1#y` |

Anything that does not point at a `/video/<slug>/` page on `thepornbang.com` is rejected with `400 bad_request`.

```json
{
  "ok": true,
  "video": {
    "id": 11581,
    "slug": "kiss-of-fortune-2_v1",
    "title": "Kiss Of Fortune 2",
    "url": "https://www.thepornbang.com/video/kiss-of-fortune-2_v1/",
    "description": "…",
    "duration_seconds": 2275,
    "duration": "37:55",
    "upload_date": "2026-12-04",
    "thumbnail": "https://www.thepornbang.com/images/thumb/11581.webp",
    "categories": ["Lesbian"],
    "tags": ["Strap-on"],
    "formats": [
      {"quality": 480, "label": "480p", "url": "https://…/get_stream/11581-480.mp4?md5=…&timestamp=…",
       "download_path": "/api/v1/download?url=kiss-of-fortune-2_v1&quality=480"},
      {"quality": 720, "label": "720p", "url": "…", "download_path": "…"},
      {"quality": 1080, "label": "1080p", "url": "…", "download_path": "…"}
    ]
  }
}
```

Qualities vary per video (usually 480 / 720 / 1080, some have 2160 = 4K).

---

### `GET /api/v1/resolve?url=<…>&quality=<480|720|1080|2160|best>&fallback=<0|1>`

Returns a freshly signed direct stream URL (plus the headers the CDN expects).

```json
{
  "ok": true,
  "id": 11581,
  "slug": "kiss-of-fortune-2_v1",
  "title": "Kiss Of Fortune 2",
  "quality": 720,
  "url": "https://www.thepornbang.com/get_stream/11581-720.mp4?md5=…&timestamp=…",
  "referer": "https://www.thepornbang.com/video/kiss-of-fortune-2_v1/",
  "headers": {"Referer": "https://www.thepornbang.com/video/kiss-of-fortune-2_v1/", "User-Agent": "Mozilla/5.0 …"},
  "download_path": "/api/v1/download?url=kiss-of-fortune-2_v1&quality=720",
  "fallback_url": "https://vd624.okcdn.ru/?expires=…&srcIp=…&sig=…",
  "fallback_qualities": [480, 720]
}
```

- `quality` omitted → best available.
- `fallback=1` adds `fallback_url` (OK.ru CDN mirror; only 480/720) — note the mirror URL is bound to the **calling server's IP** and expires in ~24h.
- Signed URLs are short-lived and tied to the requesting IP: re-resolve instead of storing them.

---

### `GET /api/v1/download?url=<…>&quality=<n>[&filename=<name>]`

Streams the MP4 through the API (recommended for clients — no need to deal with signed tokens, Referer headers or IP binding, and it falls back to the mirror automatically).

- Supports `Range` requests (returns `206 Partial Content` + `Content-Range`)
- `Content-Disposition: attachment; filename="<Title>-<quality>p.mp4"` (override with `filename=`)
- Returns `HTTP 429 rate_limited` if the upstream is cooling down and no mirror exists for that quality

```bash
curl -H "X-API-Key: $KEY" -o video.mp4 \
  "http://localhost:8000/api/v1/download?url=kiss-of-fortune-2_v1&quality=720"
```

---

### `GET /api/v1/redirect?url=<…>&quality=<n>`

`302 Found` → `Location: <signed stream URL>`. Useful if you want the player/client to pull bytes directly.

---

## curl cheat sheet

```bash
KEY=your-secret-key
BASE=http://localhost:8000

curl -H "X-API-Key: $KEY" "$BASE/api/v1/search?q=test&page=1"
curl -H "X-API-Key: $KEY" "$BASE/api/v1/info?url=kiss-of-fortune-2_v1"
curl -H "X-API-Key: $KEY" "$BASE/api/v1/resolve?url=kiss-of-fortune-2_v1&quality=720&fallback=1"
curl -H "X-API-Key: $KEY" -o video.mp4 "$BASE/api/v1/download?url=kiss-of-fortune-2_v1&quality=720"
curl -H "X-API-Key: $KEY" -H "Range: bytes=0-999999" -o part.bin "$BASE/api/v1/download?url=kiss-of-fortune-2_v1&quality=480"
curl -sI -H "X-API-Key: $KEY" "$BASE/api/v1/redirect?url=kiss-of-fortune-2_v1&quality=480"
```

## Python client example

```python
import requests   # only for the client; the server itself has zero deps

BASE = "http://localhost:8000"
KEY = "your-secret-key"
H = {"X-API-Key": KEY}

info = requests.get(f"{BASE}/api/v1/info", params={"url": "kiss-of-fortune-2_v1"}, headers=H).json()
print(info["video"]["title"], [f["quality"] for f in info["video"]["formats"]])

# download 720p straight to disk
with requests.get(f"{BASE}/api/v1/download", params={"url": "kiss-of-fortune-2_v1", "quality": 720},
                  headers=H, stream=True) as r:
    r.raise_for_status()
    with open("video.mp4", "wb") as f:
        for chunk in r.iter_content(1 << 16):
            f.write(chunk)
```

## Deployment

### systemd (recommended)

```bash
sudo mkdir -p /opt/tpdown-api
sudo cp tpdown_api.py /opt/tpdown-api/
sudo cp tpdown-api.service /etc/systemd/system/
sudo nano /etc/systemd/system/tpdown-api.service      # set TPDOWN_API_KEY
sudo systemctl daemon-reload
sudo systemctl enable --now tpdown-api
journalctl -u tpdown-api -f
```

### Docker

```bash
docker compose up -d --build          # edit TPDOWN_API_KEY in docker-compose.yml first
docker compose logs -f
```

### nginx in front (optional, for HTTPS / large downloads)

```nginx
server {
    listen 443 ssl;
    server_name api.example.com;
    client_max_body_size 1m;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_buffering off;            # stream, don't buffer whole videos
        proxy_read_timeout 600s;
        proxy_request_buffering off;
    }
}
```

## Smoke test

```bash
KEY=your-secret-key BASE=http://localhost:8000 bash smoke_test.sh
```

## Notes / limits

- The site **rate-limits `get_stream` per IP** (it answers `error 1` for a few minutes after a burst). The API then uses the **OK.ru CDN mirror** for 480p/720p automatically. For 1080p/2160p the mirror is not available — the API answers `429 rate_limited` with a hint to retry.
- Stream tokens are signed per page load and short-lived: don't cache `/resolve` output; the API refreshes them.
- The OK.ru mirror URLs are tied to the API server's IP and expire ~24h — use `/download` (proxy) if you don't want to handle that.
- `get_stream` responses can be large (hundreds of MB). `/download` streams in 64 KB chunks without loading the file into memory.
