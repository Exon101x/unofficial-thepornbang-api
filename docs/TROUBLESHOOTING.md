# Troubleshooting

## `401 unauthorized` on every call

- API auth is on when at least one API key is set. `TPDOWN_ADMIN_KEY` alone
  does not turn it on, but an API key does require a key on every call.
- No `X-API-Key` header, bearer token, query key or session cookie was sent.
  If `TPDOWN_API_KEYS` / `TPDOWN_API_KEY` is set, a key is required.
- The key does not match any configured or managed key.
- A managed key was revoked with `DELETE /api/v1/admin/keys/<name>`.
- `TPDOWN_ALLOW_QUERY_KEY=0` disables `?key=` and `?api_key=`; use the header.

## `403` from a redirect or direct link

Direct `get_stream` links carry a signed token and may be tied to the IP that
resolved them. Resolve again, or use `/api/v1/download` which proxies bytes
and refreshes the token on failure.

## `429 rate_limit`

The metadata rate limit for your key was reached (`TPDOWN_RATE_LIMIT`, default
120 per minute). Wait a minute. Stream/download calls do not count against it.
A managed key can carry its own `rate_limit`.

## `429 rate_limited` from download

The site's `get_stream` endpoint refused (often per-IP rate limiting) and no
OK.ru mirror exists for that quality. Wait and retry, lower the quality
(480/720 have mirrors), or call `/api/v1/resolve?fallback=1`.

## `503 busy`

All stream slots (`TPDOWN_MAX_STREAMS`, default 32) are in use. Retry shortly
or raise the limit.

## `503 admin_disabled`

`TPDOWN_ADMIN_KEY` is not set, or it equals one of the API keys. Set a
different admin key and restart.

## `502 upstream_error` / `504 upstream_timeout`

- The site changed markup or is down. Run `scripts/selftest.py` to see which
  step fails.
- A proxy is required but not configured. Check the `TPDOWN_PROXY` startup
  warnings; the last one is a live TCP test.
- Outbound HTTPS to `thepornbang.com`, `api.ok.ru` and the CDN is blocked.

## `416` on a Range request

The requested range starts past the end of the file. Check the total size from
a `HEAD` request or from `Content-Range`. The upstream `416` is passed through
with `Content-Range: bytes */<size>`.

## Seek is slow at a large offset

The site stream ignores `Range` for small offsets, so the server discards the
earlier bytes. Offsets at or above `LARGE_SEEK_BYTES` (default 8 MiB) use the
OK.ru mirror first because it honours `Range`.

## `400 bad_request` on `url`

Only `thepornbang.com` video pages are accepted: a slug, `/video/<slug>/`, a
full URL, or a numeric id. Other hosts or paths are rejected.

## Favorites or playlists are missing

They are stored per API key in SQLite at `TPDOWN_DATABASE_PATH`. A different
key sees its own data. In Docker, check the `tpdown-data` volume is mounted so
the file survives container replacement.

## `404` on `/api/v1/browse?page=2` items

The site's latest-updates page only serves page 1; later pages redirect back
to it, so the API returns an empty list for `page > 1`.

## Search filters return nothing

Filters are page-local. The site search listing has title, duration and
badge only, so `category`, `tag` and date filters return no items until the
site includes that metadata. Duration and sort filters work today.

## Diagnose with the selftest

```bash
KEY=your-key python3 scripts/selftest.py
```

It checks health, auth, resolve, info, search, browse, batch, HEAD, a range
round trip, last bytes, `416`, favorites, playlists, and (with an admin key)
metrics.
