#!/usr/bin/env python3
"""
tpdown-client -- library and command-line client for tpdown-api.

Zero dependencies (Python 3.8+ standard library only).

Library use:
    from tpdown_client import Api
    api = Api("http://localhost:8000", "your-key")
    info = api.resolve("kiss-of-fortune-2_v1")
    api.download("kiss-of-fortune-2_v1", "video.mp4", quality="720")

CLI use:
    export TPDOWN_API_URL=http://localhost:8000 TPDOWN_API_KEY=your-key
    tpdown status
    tpdown resolve kiss-of-fortune-2_v1
    tpdown search "search words" --limit 10
    tpdown download kiss-of-fortune-2_v1 -q 720 -o video.mp4
    tpdown queue slug1 slug2 -q 720 -d downloads --concurrency 2 --retries 2
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

VERSION = "1.1.0"
DEFAULT_URL = "http://127.0.0.1:8000"
CHUNK = 64 * 1024


class TpdownError(Exception):
    """Base error for client calls."""


class ApiError(TpdownError):
    """The server answered with an error status."""

    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message


class NotFound(ApiError):
    pass


class UpstreamError(ApiError):
    pass


def _is_tty() -> bool:
    return sys.stdout.isatty()


def use_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return _is_tty()


def _c(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if use_color() else text


class Api:
    """Blocking client for a running tpdown-api server."""

    def __init__(self, base_url: str | None = None, api_key: str | None = None, timeout: int = 120):
        self.base_url = (base_url or os.environ.get("TPDOWN_API_URL") or DEFAULT_URL).rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("TPDOWN_API_KEY", "")
        self.timeout = timeout

    # -- internals -----------------------------------------------------------

    def _headers(self, extra: dict | None = None) -> dict:
        h = {"Accept": "application/json", "User-Agent": f"tpdown-client/{VERSION}"}
        if self.api_key:
            h["X-API-Key"] = self.api_key
        if extra:
            h.update(extra)
        return h

    def _url(self, path: str, params: dict | None = None) -> str:
        url = self.base_url + path
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            url += "?" + urllib.parse.urlencode(clean)
        return url

    def _request(self, path: str, params: dict | None = None, method: str = "GET",
                 body: dict | None = None, timeout: int | None = None):
        data = None
        headers = self._headers()
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self._url(path, params), data=data, headers=headers, method=method)
        try:
            resp = urllib.request.urlopen(req, timeout=timeout or self.timeout)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            message = raw
            try:
                obj = json.loads(raw)
                message = (obj.get("error") or {}).get("message") or message
            except Exception:
                pass
            error_cls = NotFound if exc.code == 404 else UpstreamError if exc.code >= 500 else ApiError
            raise error_cls(exc.code, message)
        except urllib.error.URLError as exc:
            raise TpdownError(f"Cannot reach the API at {self.base_url}: {exc.reason}")
        return resp

    def _json(self, path: str, params: dict | None = None, **kw) -> dict:
        with self._request(path, params, **kw) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    def close(self) -> None:
        """Present for API symmetry; the stdlib client keeps no open sockets."""
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # -- API methods ---------------------------------------------------------

    def status(self) -> dict:
        return self._json("/health")

    def resolve(self, target: str, quality: str | int | None = None, fallback: bool = False) -> dict:
        return self._json("/api/v1/resolve", {
            "url": target, "quality": quality, "fallback": "1" if fallback else None,
        })

    resolve_sync = resolve

    def info(self, target: str) -> dict:
        return self._json("/api/v1/info", {"url": target})

    def search(self, query: str, page: int = 1, **filters) -> dict:
        params = {"q": query, "page": page, **filters}
        return self._json("/api/v1/search", params)

    def browse(self, page: int = 1, query: str | None = None, **filters) -> dict:
        params = {"page": page, "q": query, **filters}
        return self._json("/api/v1/browse", params)

    def batch(self, targets: list, quality: str | int | None = None) -> dict:
        body = {"urls": list(targets)}
        if quality is not None:
            body["quality"] = str(quality)
        return self._json("/api/v1/resolve/batch", method="POST", body=body)

    def stream(self, target: str, quality: str | int | None = None, start: int | None = None,
               end: int | None = None):
        """Yield byte chunks of the proxied stream."""
        extra = {}
        if start is not None or end is not None:
            extra["Range"] = f"bytes={start if start is not None else 0}-{end if end is not None else ''}"
        req = urllib.request.Request(
            self._url("/api/v1/download", {"url": target, "quality": quality}),
            headers=self._headers(extra),
        )
        try:
            resp = urllib.request.urlopen(req, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            raise ApiError(exc.code, raw or "download failed")
        except urllib.error.URLError as exc:
            raise TpdownError(f"Cannot reach the API at {self.base_url}: {exc.reason}")
        with resp:
            while True:
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                yield chunk

    def download(self, target: str, out_path: str, quality: str | int | None = None,
                 limit: int = 0, progress=None, resume: bool = False) -> dict:
        """Download one video to out_path. Returns {'path', 'bytes', 'partial'}."""
        if limit is not None and limit < 0:
            raise ValueError("limit must be zero or positive")
        out_path = os.path.abspath(out_path)
        out_dir = os.path.dirname(out_path)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        start = None
        partial = False
        if resume and os.path.exists(out_path) and os.path.getsize(out_path) > 0:
            start = os.path.getsize(out_path)
        end = None
        if limit:
            end = (start or 0) + limit - 1
            partial = True
        tmp_path = out_path + ".part"
        if start:
            # Keep the bytes already on disk when resuming.
            with open(out_path, "rb") as src, open(tmp_path, "wb") as dst:
                while True:
                    buf = src.read(CHUNK)
                    if not buf:
                        break
                    dst.write(buf)
        extra = {}
        if start is not None or end is not None:
            extra["Range"] = f"bytes={start if start is not None else 0}-{end if end is not None else ''}"
        req = urllib.request.Request(
            self._url("/api/v1/download", {"url": target, "quality": quality}),
            headers=self._headers(extra),
        )
        try:
            resp = urllib.request.urlopen(req, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            raise ApiError(exc.code, raw or "download failed")
        except urllib.error.URLError as exc:
            raise TpdownError(f"Cannot reach the API at {self.base_url}: {exc.reason}")
        total = None
        with resp:
            cr = resp.headers.get("Content-Range") or ""
            if "/" in cr and cr.rsplit("/", 1)[-1].isdigit():
                total = int(cr.rsplit("/", 1)[-1])
            elif (resp.headers.get("Content-Length") or "").isdigit() and start is None:
                total = int(resp.headers["Content-Length"])
            done = start or 0
            t0 = time.time()
            mode = "ab" if start else "wb"
            with open(tmp_path, mode) as fh:
                while True:
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total, time.time() - t0)
                    if limit and done >= (start or 0) + limit:
                        break
        os.replace(tmp_path, out_path)
        written = done - (start or 0)
        return {"path": out_path, "bytes": written, "total": total, "partial": partial or (total is not None and done < total)}


def async_batch_download(targets: list, api_url: str | None = None, api_key: str | None = None,
                         output_dir: str = ".", concurrency: int = 2, retries: int = 2,
                         quality: str | int | None = None, limit: int = 0) -> list:
    """Download several targets through a running API. Returns one result per input, in order."""
    async def _one(api: Api, target: str):  # pragma: no cover - exercised by users
        name = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in str(target))[:100] or "video"
        out = os.path.join(output_dir, name + ".mp4")
        last_err = "unknown error"
        loop = asyncio.get_event_loop()
        for attempt in range(1, max(1, retries + 1) + 1):
            try:
                res = await loop.run_in_executor(None, lambda: api.download(target, out, quality=quality, limit=limit))
                return {"target": target, "ok": True, "attempts": attempt, **res}
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
                await asyncio.sleep(min(2 * attempt, 5))
        return {"target": target, "ok": False, "attempts": max(1, retries + 1), "error": last_err}

    async def _run():
        api = Api(api_url, api_key)
        sem = asyncio.Semaphore(max(1, concurrency))
        results = [None] * len(targets)

        async def limited(idx, target):
            async with sem:
                results[idx] = await _one(api, target)

        await asyncio.gather(*(limited(i, t) for i, t in enumerate(targets)))
        return results

    return asyncio.run(_run())


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _bar(done: int, total: int | None, elapsed: float) -> str:
    speed = (done / elapsed / (1024 * 1024)) if elapsed > 0 else 0.0
    if total:
        pct = min(100, int(done * 100 / total))
        width = 24
        filled = int(width * pct / 100)
        bar = "#" * filled + "-" * (width - filled)
        return f"\r[{bar}] {pct:3d}%  {done / 1048576:6.1f}/{total / 1048576:.1f} MiB  {speed:5.2f} MiB/s"
    return f"\r{done / 1048576:6.1f} MiB  {speed:5.2f} MiB/s"


def _print_json(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _cmd_status(api: Api, args) -> int:
    s = api.status()
    print(f"{_c(s.get('service', 'tpdown-api'), '1')} v{s.get('version', '?')}  {_c('UP', '32')}")
    print(f"  auth enabled: {s.get('auth')}   keys: {s.get('keys')}   cache entries: {s.get('cache_entries')}")
    return 0


def _cmd_resolve(api: Api, args) -> int:
    info = api.resolve(args.target, quality=args.quality, fallback=args.fallback)
    if args.json:
        _print_json(info)
        return 0
    print(_c(info.get("title") or info.get("slug") or "", "1"))
    print(f"  id: {info.get('id')}   quality: {info.get('quality')}p")
    print(f"  url: {info.get('url')}")
    if info.get("fallback_url"):
        print(f"  mirror: {info['fallback_url']}")
    return 0


def _cmd_search(api: Api, args) -> int:
    if args.query:
        res = api.search(" ".join(args.query), page=args.page, limit=args.limit,
                         sort=args.sort, duration_min=args.duration_min, duration_max=args.duration_max)
        items = res.get("results", [])
    else:
        res = api.browse(page=args.page, limit=args.limit, sort=args.sort,
                         duration_min=args.duration_min, duration_max=args.duration_max)
        items = res.get("items", [])
    if args.json:
        _print_json(res)
        return 0
    if not items:
        print("No results.")
        return 0
    for it in items:
        print(f"{it.get('duration') or '?':>8}  {it.get('title')}  [{it.get('slug')}]")
    print(f"{len(items)} shown")
    return 0


def _cmd_download(api: Api, args) -> int:
    out = args.output or (str(args.target) + ".mp4")
    try:
        res = api.download(
            args.target, out, quality=args.quality, limit=args.limit,
            progress=(lambda d, t, e: sys.stdout.write(_bar(d, t, e)) or sys.stdout.flush()),
            resume=args.resume,
        )
    finally:
        if _is_tty():
            sys.stdout.write("\n")
    note = " (partial)" if res.get("partial") else ""
    print(f"Saved {res['bytes']} bytes to {res['path']}{note}")
    return 0


def _cmd_queue(api: Api, args) -> int:
    results = async_batch_download(
        args.targets, api_url=args.url, api_key=api.api_key,
        output_dir=args.dir, concurrency=args.concurrency, retries=args.retries,
        quality=args.quality, limit=args.limit,
    )
    failed = 0
    for r in results:
        if r.get("ok"):
            print(f"OK    {r['target']} -> {r['path']} ({r['bytes']} bytes, attempt {r['attempts']})")
        else:
            failed += 1
            print(f"FAIL  {r['target']} ({r.get('error')})")
    print(f"{len(results) - failed}/{len(results)} downloaded")
    return 1 if failed else 0


def _guided(api: Api, args) -> int:
    try:
        target = input("Video URL, slug or id: ").strip()
    except EOFError:
        return 1
    if not target:
        print("Nothing to do.")
        return 1
    quality = input("Quality (blank for best): ").strip() or None
    out = input("Output file (blank for <target>.mp4): ").strip() or None
    ns = argparse.Namespace(target=target, quality=quality, output=out, limit=0, resume=False)
    return _cmd_download(api, ns)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="tpdown", description="Client for tpdown-api",
                                 epilog="Run with no command for a guided download.")
    ap.add_argument("--url", default=os.environ.get("TPDOWN_API_URL") or DEFAULT_URL, help="API base URL")
    ap.add_argument("--key", default=None, help="API key (default: TPDOWN_API_KEY)")
    ap.add_argument("--no-color", action="store_true", help="Disable colours")
    ap.add_argument("--version", action="version", version=f"tpdown {VERSION}")
    sub = ap.add_subparsers(dest="command")

    p = sub.add_parser("status", help="Check the API health")
    p.set_defaults(func=_cmd_status)

    p = sub.add_parser("resolve", help="Resolve a video to a direct link")
    p.add_argument("target")
    p.add_argument("-q", "--quality", default=None)
    p.add_argument("--fallback", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_resolve)

    p = sub.add_parser("search", help="Search videos (no query = latest)")
    p.add_argument("query", nargs="*")
    p.add_argument("--page", type=int, default=1)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--sort", default="newest")
    p.add_argument("--duration-min", type=int, default=None, dest="duration_min")
    p.add_argument("--duration-max", type=int, default=None, dest="duration_max")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_search)

    p = sub.add_parser("download", help="Download one video")
    p.add_argument("target")
    p.add_argument("-q", "--quality", default=None)
    p.add_argument("-o", "--output", default=None)
    p.add_argument("--limit", type=int, default=0, help="Stop after at most N bytes")
    p.add_argument("--resume", action="store_true")
    p.set_defaults(func=_cmd_download)

    p = sub.add_parser("queue", help="Download several videos with retries")
    p.add_argument("targets", nargs="+")
    p.add_argument("-q", "--quality", default=None)
    p.add_argument("-d", "--dir", default="downloads")
    p.add_argument("--concurrency", type=int, default=1)
    p.add_argument("--retries", type=int, default=2)
    p.add_argument("--limit", type=int, default=0)
    p.set_defaults(func=_cmd_queue)
    return ap


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(errors="replace")
        except Exception:
            pass
    ap = build_parser()
    args = ap.parse_args(argv)
    if getattr(args, "no_color", False):
        os.environ["NO_COLOR"] = "1"
    api = Api(args.url, args.key)
    if not getattr(args, "func", None):
        return _guided(api, args)
    try:
        return args.func(api, args)
    except TpdownError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
