# Changelog

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## 1.1.0

### Added

- Batch resolve endpoint `POST /api/v1/resolve/batch` (up to `TPDOWN_MAX_BATCH`
  URLs, 5 at a time, per-item `ok/error`).
- Search and browse filters: `category`, `tag`, `duration_min`,
  `duration_max`, `uploaded_after`, `uploaded_before`, `sort`, `limit`, plus
  `GET /api/v1/browse` for latest videos.
- Multiple API keys (`TPDOWN_API_KEYS`), `Authorization: Bearer` auth, and an
  option to disable query-string keys (`TPDOWN_ALLOW_QUERY_KEY`).
- Per-key metadata rate limit (`TPDOWN_RATE_LIMIT`); stream calls are exempt.
- Concurrent stream slot limit (`TPDOWN_MAX_STREAMS`) with `503 busy`.
- One automatic page refresh when a cached signed stream token fails.
- Numeric video ids accepted as `url` input (the API follows the site's
  redirect to the slug page).
- Optional outbound proxy (`TPDOWN_PROXY`) with startup warnings.
- `TPDOWN_PUBLIC_BASE_URL` for absolute response links; `TPDOWN_USER_AGENT`.
- SQLite storage (`TPDOWN_DATABASE_PATH`): per-key favorites and playlists
  endpoints, managed API keys, and admin endpoints.
- `GET /api/v1/metrics` (admin key): request counts, status counts, average
  latency.
- Browser interface at `/ui` with cookie sign-in (`/ui/session`).
- Client library and CLI (`tpdown_client.py`): `Api` object, `stream()`,
  `download()` with limit, resume and progress, `async_batch_download()`, and
  `tpdown status|resolve|search|download|queue`.
- `pyproject.toml` packaging and console scripts; `scripts/selftest.py` live
  selftest; unit tests in `tests/`; GitHub Actions CI and release workflows.
- Docs split into `docs/` (API, CLI, EMBED, DEPLOY, TROUBLESHOOTING, CAUTION),
  `CHANGELOG.md`, `CONTRIBUTING.md`, `LICENSE`, `.dockerignore`,
  `nginx.conf.example`.
- Dockerfile `HEALTHCHECK`; compose file with `.env`, data volume and database
  path.

### Changed

- `GET /health` also returns `status`, `keys` count and cache entry count;
  `/healthz` is an alias.
- Upstream `416` is passed through with `Content-Range` even when the total
  size is unknown.
- `GET /api/v1/search` results now include `duration_seconds`, `badge`,
  `categories`, `tags`, `uploaded_at` and `count`/`returned`.
- `TPDOWN_API_KEY` / `API_KEY` are still supported and are merged into the key
  list.

### Fixed

- `416` responses from an upstream range request are no longer turned into
  `429`.

## 1.0.0

### Added

- Single-file standard-library API: health, search, info, resolve, download
  (Range aware) and redirect, with OK.ru mirror fallback.
- Site-relative path handling and deep-seek routing to the Range-capable
  mirror; upstream `Range` forwarding.
- Dockerfile, compose file, systemd unit, readme, status notes and live smoke
  test.
