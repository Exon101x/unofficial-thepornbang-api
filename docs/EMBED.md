# Embed the server or the client

The server is one file (`tpdown_api.py`) and the client is one file
(`tpdown_client.py`). Both use only the Python standard library (3.8+).

## Install as a package

```bash
python -m pip install .
# or install directly from the repository
python -m pip install git+https://github.com/Exon101x/unofficial-thepornbang-api
```

This adds two commands: `tpdown` (client) and `tpdown-server` (API server).
There are no dependencies to install.

## Use the client inside your code

```python
from tpdown_client import Api, NotFound, ApiError

api = Api("http://localhost:8000", "YOUR_KEY")
try:
    info = api.resolve("kiss-of-fortune-2_v1", quality=720)
    print(info["title"], info["url"])
    result = api.download("kiss-of-fortune-2_v1", "clip.mp4", quality="720")
    print(f"Saved {result['bytes']} bytes to {result['path']}")
except NotFound as exc:
    print("Video or quality not found:", exc)
except ApiError as exc:
    print("API error:", exc)
```

Other methods: `status()`, `info(target)`, `search(query, page=1, **filters)`,
`browse(page=1, query=None, **filters)`, `batch([...], quality=720)`,
`stream(target, quality=720, start=None, end=None)` (generator of bytes),
and `download(..., limit=0, resume=False, progress=None)`.

`download()` writes through a temporary `.part` file and renames when the
transfer completes. `limit` requests only the first N bytes with `Range`.
`resume` continues from the current file size.

## Run the server in-process (for tests)

```python
import threading
import tpdown_api

server = tpdown_api.ThreadingHTTPServer(("127.0.0.1", 0), tpdown_api.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
port = server.server_address[1]
```

In tests, patch `tpdown_api.fetch_video_info` and
`tpdown_api.Handler._open_stream_source` to avoid network access. See
`tests/test_api.py` for a complete example.

## Call the API from another service

Point any HTTP client at the server. Use the `/api/v1/download?...` link in
`formats[].download_path` (or `download_path` from `/resolve`) and send the
API key. For absolute links behind a proxy, set `TPDOWN_PUBLIC_BASE_URL`.

## Notes

- The server has no external dependencies, so it embeds in small images and
  minimal hosts.
- Favorites, playlists and managed keys live in SQLite at
  `TPDOWN_DATABASE_PATH`. If you run multiple workers, point them at one file or
  run one process.
- The API key stays on the server in the proxy flow. Direct links from
  `/resolve` are tied to the server's IP; use `/download` when clients must not
  handle that.
