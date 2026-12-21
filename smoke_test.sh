#!/usr/bin/env bash
# Smoke test for tpdown-api.
# Usage: KEY=your-key BASE=http://localhost:8000 bash smoke_test.sh
set -u

BASE="${BASE:-http://localhost:8000}"
KEY="${KEY:-}"
SLUG="${SLUG:-kiss-of-fortune-2_v1}"
AUTH=()
if [ -n "$KEY" ]; then
  AUTH=(-H "X-API-Key: $KEY")
fi

fail=0
check() {  # check <name> <expected-substring> <actual>
  if printf '%s' "$3" | grep -q "$2"; then
    echo "PASS  $1"
  else
    echo "FAIL  $1  (expected '$2' in: $(printf '%s' "$3" | head -c 200))"
    fail=1
  fi
}

echo "[1/6] GET /health"
out=$(curl -sS --max-time 15 "$BASE/health") || { echo "FAIL  /health unreachable"; exit 1; }
check "health ok" '"ok": true' "$out"

echo "[2/6] auth check (expect 401 when KEY is set, else skip)"
if [ -n "$KEY" ]; then
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "$BASE/api/v1/info?url=$SLUG")
  if [ "$code" = "401" ]; then echo "PASS  no-key rejected (401)"; else echo "FAIL  no-key returned $code"; fail=1; fi
fi

echo "[3/6] GET /api/v1/info"
out=$(curl -sS --max-time 30 "${AUTH[@]}" "$BASE/api/v1/info?url=$SLUG") || { echo "FAIL  info request"; fail=1; }
check "info has formats" '"formats"' "$out"

echo "[3b] GET /api/v1/info with a site-relative path"
out=$(curl -sS --max-time 30 "${AUTH[@]}" "$BASE/api/v1/info?url=/video/$SLUG/") || { echo "FAIL  relative info request"; fail=1; }
check "relative path normalizes" "\"slug\": \"$SLUG\"" "$out"


echo "[4/6] GET /api/v1/search"
out=$(curl -sS --max-time 30 "${AUTH[@]}" "$BASE/api/v1/search?q=test&page=1") || { echo "FAIL  search request"; fail=1; }
check "search has results" '"results"' "$out"

echo "[5/6] GET /api/v1/resolve (720)"
out=$(curl -sS --max-time 30 "${AUTH[@]}" "$BASE/api/v1/resolve?url=$SLUG&quality=720&fallback=1") || { echo "FAIL  resolve request"; fail=1; }
check "resolve returns url" '"url": "https://' "$out"

echo "[6/6] GET /api/v1/download (Range 0-1023)"
hdr=$(mktemp); body=$(mktemp)
code=$(curl -sS --max-time 60 "${AUTH[@]}" -H "Range: bytes=0-1023" -D "$hdr" -o "$body" -w '%{http_code}' "$BASE/api/v1/download?url=$SLUG&quality=480") || true
size=$(wc -c < "$body" | tr -d ' ')
if { [ "$code" = "206" ] && [ "$size" = "1024" ]; } || [ "$code" = "429" ]; then
  echo "PASS  download range (HTTP $code, $size bytes)"
else
  echo "FAIL  download range (HTTP $code, $size bytes)"; fail=1
fi
rm -f "$hdr" "$body"

echo
if [ "$fail" = "0" ]; then echo "ALL PASS"; else echo "SOME CHECKS FAILED"; fi
exit $fail
