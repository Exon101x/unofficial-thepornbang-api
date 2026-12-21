# Deploy

The service needs outbound HTTPS to `thepornbang.com`, `api.ok.ru` and the CDN.
Parsed video pages are cached in memory.

## Docker

```bash
cp .env.example .env
sed -i "s/^TPDOWN_API_KEY=.*/TPDOWN_API_KEY=$(openssl rand -hex 24)/" .env
chmod 600 .env
docker compose up -d --build
curl --fail --silent http://localhost:8000/health
```

The image runs as an unprivileged user (uid 65534) and has a `HEALTHCHECK`
that calls `/health`. Compose mounts the named volume `tpdown-data` at `/data`
and sets `TPDOWN_DATABASE_PATH=/data/tpdown.sqlite3`, so managed keys,
favorites and playlists survive container replacement. Back up that volume.

Changing an environment variable needs a recreated container:
`docker compose up -d --force-recreate`.

Set `TPDOWN_PUBLIC_BASE_URL` to a trusted public URL (for example
`https://api.example.com`) when response links must be absolute. Without it,
links like `download_path` are relative and the server does not trust the
`Host` header.

## systemd

```bash
sudo mkdir -p /opt/tpdown-api
sudo cp tpdown_api.py /opt/tpdown-api/
sudo cp tpdown-api.service /etc/systemd/system/
sudo nano /etc/systemd/system/tpdown-api.service     # set keys
sudo systemctl daemon-reload
sudo systemctl enable --now tpdown-api
journalctl -u tpdown-api -f
```

## nginx

Copy `nginx.conf.example` to `/etc/nginx/sites-available/tpdown-api`, set the
server name, then link and reload:

```bash
sudo ln -s /etc/nginx/sites-available/tpdown-api /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo apt install certbot python3-certbot-nginx -y
sudo certbot --nginx -d api.example.com
```

The sample vhost turns proxy buffering off and forwards `Range`. Without that,
seeks stall and large downloads crawl.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `TPDOWN_API_KEYS` | empty | Comma-separated API keys |
| `TPDOWN_API_KEY` (or `API_KEY`) | empty | Single API key (added to the list above) |
| `TPDOWN_ADMIN_KEY` | disabled | Separate secret for metrics and managed keys |
| `TPDOWN_DATABASE_PATH` | `tpdown.sqlite3` | SQLite file for managed keys, favorites, playlists |
| `TPDOWN_PUBLIC_BASE_URL` | empty | Trusted public URL for absolute response links |
| `TPDOWN_USER_AGENT` | browser UA | User-Agent sent upstream |
| `TPDOWN_RATE_LIMIT` | `120` | Metadata requests per key per minute; `0` = off |
| `TPDOWN_MAX_STREAMS` | `32` | Concurrent stream/download requests |
| `TPDOWN_MAX_BATCH` | `20` | Max URLs in one batch request |
| `TPDOWN_ALLOW_QUERY_KEY` | `1` | Accept `?key=` and `?api_key=` |
| `TPDOWN_PROXY` | none | Optional outbound HTTP(S) proxy |
| `TPDOWN_DATABASE_PATH` | `tpdown.sqlite3` | SQLite file |
| `HOST` / `PORT` | `0.0.0.0` / `8000` | Bind address |
| `CACHE_TTL` | `15` | Seconds a parsed video page is cached |
| `FALLBACK_TTL` | `600` | Seconds OK.ru mirror URLs are cached |
| `UPSTREAM_TIMEOUT` | `30` | Upstream timeout in seconds |
| `LARGE_SEEK_BYTES` | `8388608` | Seek offset that switches to the mirror first |

API key auth is on only when at least one API key is set. When no API key is
set, auth is disabled, all `/api/...` calls are open, and the server logs a
warning. `TPDOWN_ADMIN_KEY` alone does not turn API auth on; it only protects
the admin endpoints. The admin key must differ from every API key.

## Outbound proxy

If your deployment is permitted to use an outbound proxy, set `TPDOWN_PROXY`:

```
TPDOWN_PROXY=http://USER-session-NAME:PASS@gw.example.com:8080
```

Guidance:

- Keep the username stable. The server looks for `-session-`.
- Resolved links can be tied to the egress IP. Use the same sticky session for
  resolving and streaming.

Startup checks print warnings; they do not stop the server. The password is
never printed.

| warning | meaning |
|---|---|
| `is not a valid URL` | cannot parse the value |
| `scheme is '...'` | not `http` or `https` |
| `has no host name` | empty host |
| `has no port (expected host:port)` | missing port |
| `port is not a valid TCP port (1-65535)` | text or out of range |
| `username looks like a rotating proxy` | username has `rotate` |
| `username has no sticky session marker` | no `-session-` |
| `is not reachable as an HTTP proxy` | TCP test failed within 3 s |

## Sizing

Streaming is I/O-bound. Keep memory and egress limits in mind. Direct CDN
links avoid relaying bytes through the server, but they expire and may be tied
to the resolving IP.

## Health

`GET /health` and `GET /healthz` return `200` with a small JSON body. They do
not call the site, so a healthy response does not guarantee upstream access.
