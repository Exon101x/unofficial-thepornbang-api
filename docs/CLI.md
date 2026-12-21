# Command-line client

`tpdown` (in `tpdown_client.py`) talks to a running tpdown-api server. It uses
only the Python standard library.

Set the URL and key:

```bash
export TPDOWN_API_URL=http://127.0.0.1:8000
export TPDOWN_API_KEY=YOUR_SERVER_KEY
```

The client reads these from the environment; it does not load `.env`. Pass
`--url` / `--key` to override.

Run `tpdown` with no command for a guided download. Use `tpdown --help` or
`tpdown <command> --help` for all options.

## Commands

```bash
tpdown status
tpdown resolve kiss-of-fortune-2_v1
tpdown resolve kiss-of-fortune-2_v1 --json
tpdown resolve kiss-of-fortune-2_v1 -q 720 --fallback
tpdown search "search words" --page 1 --limit 10
tpdown search                        # latest videos
tpdown search test --duration-min 600 --duration-max 3600 --sort duration
tpdown download kiss-of-fortune-2_v1 -q 1080 -o video.mp4
tpdown download kiss-of-fortune-2_v1 --limit 1048576 -o sample.mp4
tpdown queue slug1 slug2 -q 720 -d downloads --concurrency 2 --retries 2
```

- `status` checks `/health` and needs no key.
- `resolve` prints title, id, quality, link and optional mirror. `--json`
  prints the raw response.
- `search` lists latest videos when no query is given.
- `download` picks the best quality when `-q` is omitted and shows a live bar
  with size and speed on a terminal. `--limit N` stops after at most `N` bytes
  and marks the result partial. `--resume` continues an existing file.
  Negative limits are rejected.
- `queue` downloads each target with per-file retries, continues after a
  failed target, and returns a failing exit code if any item failed.

Global options `--no-color`, `--url`, `--key` go before or after a subcommand.

## Async Python download queue

```python
import asyncio
from tpdown_client import async_batch_download

results = asyncio.run(
    async_batch_download(
        ["kiss-of-fortune-2_v1", "11581"],
        api_url="http://localhost:8000",
        api_key="YOUR_KEY",
        output_dir="downloads",
        concurrency=2,
        retries=2,
        quality=720,
    )
)
for r in results:
    print(r)
```

It returns one result per input, in input order. Failed targets include an
error string; successful results include `path`, `bytes` and `attempts`.
