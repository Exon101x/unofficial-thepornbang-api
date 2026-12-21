# Contributing

## Setup

No dependencies are needed for the server or the tests (Python 3.8+). For an
optional editable install:

```bash
python -m pip install -e .
```

## Checks

Run these before a pull request:

```bash
python -m compileall -q tpdown_api.py tpdown_client.py scripts
TPDOWN_DATABASE_PATH=/tmp/tpdown-test.sqlite3 python -m unittest discover -s tests -v
```

The unit tests use mocked upstream data and make no network calls. For a live
check against the site (needs outbound access):

```bash
KEY=your-key python3 scripts/selftest.py
```

With a running server, use the smoke test instead:

```bash
KEY=your-key BASE=http://localhost:8000 bash smoke_test.sh
```

## Code rules

- Keep the server and the client on the Python standard library only.
- Keep `tpdown_api.py` runnable as a single file: `python3 tpdown_api.py`.
- Keep error answers in the `{"ok": false, "error": {"code", "message"}}` shape.
- Add or update tests for logic changes in `tests/`.
- Update `docs/API.md` and `CHANGELOG.md` for endpoint or behaviour changes.
- Do not commit `.env`, `*.sqlite3` or keys.

## Release

1. Bump the version in `tpdown_api.py`, `tpdown_client.py` and
   `pyproject.toml`, and add a `CHANGELOG.md` entry.
2. Commit, then push a tag that matches the version: `git tag v1.1.0 && git push origin v1.1.0`.
3. The `release` workflow checks the tag against `pyproject.toml` and publishes
   to PyPI using the `PYPI_API_TOKEN` repository secret.
