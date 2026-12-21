#!/usr/bin/env bash
# Smoke test for tpdown-api.
# Usage: KEY=your-key BASE=http://localhost:8000 bash smoke_test.sh
# Optional: SLUG=..., ADMIN=your-admin-key (enables the admin/metrics checks)
set -u

BASE="${BASE:-http://localhost:8000}"
KEY="${KEY:-}"
ADMIN="${ADMIN:-}"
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

echo "[1/12] GET /health"
out=$(curl -sS --max-time 15 "$BASE/health") || { echo "FAIL  /health unreachable"; exit 1; }
check "health ok" '"ok": true' "$out"
out=$(curl -sS --max-time 15 "$BASE/healthz") || { echo "FAIL  /healthz unreachable"; exit 1; }
check "healthz ok" '"ok": true' "$out"

echo "[2/12] auth check (expect 401 when KEY is set, else skip)"
if [ -n "$KEY" ]; then
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "$BASE/api/v1/info?url=$SLUG")
  if [ "$code" = "401" ]; then echo "PASS  no-key rejected (401)"; else echo "FAIL  no-key returned $code"; fail=1; fi
fi

echo "[3/12] GET /api/v1/info"
out=$(curl -sS --max-time 30 "${AUTH[@]}" "$BASE/api/v1/info?url=$SLUG") || { echo "FAIL  info request"; fail=1; }
check "info has formats" '"formats"' "$out"

echo "[3b] GET /api/v1/info with a site-relative path"
out=$(curl -sS --max-time 30 "${AUTH[@]}" "$BASE/api/v1/info?url=/video/$SLUG/") || { echo "FAIL  relative info request"; fail=1; }
check "relative path normalizes" "\"slug\": \"$SLUG\"" "$out"

echo "[3c] GET /api/v1/info with a bad input"
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "${AUTH[@]}" "$BASE/api/v1/info?url=https://example.com/video/x/")
if [ "$code" = "400" ]; then echo "PASS  foreign host rejected (400)"; else echo "FAIL  foreign host returned $code"; fail=1; fi

echo "[4/12] GET /api/v1/search"
out=$(curl -sS --max-time 30 "${AUTH[@]}" "$BASE/api/v1/search?q=test&page=1") || { echo "FAIL  search request"; fail=1; }
check "search has results" '"results"' "$out"

echo "[4b] GET /api/v1/search with filters"
out=$(curl -sS --max-time 30 "${AUTH[@]}" "$BASE/api/v1/search?q=test&duration_min=300&sort=duration&limit=3") || { echo "FAIL  filtered search"; fail=1; }
check "filtered search has items" '"items"\|"results"' "$out"
check "filtered search reports count" '"count"' "$out"

echo "[4c] GET /api/v1/browse (latest)"
out=$(curl -sS --max-time 30 "${AUTH[@]}" "$BASE/api/v1/browse?limit=2") || { echo "FAIL  browse request"; fail=1; }
check "browse has items" '"items"' "$out"

echo "[5/12] GET /api/v1/resolve (720)"
out=$(curl -sS --max-time 30 "${AUTH[@]}" "$BASE/api/v1/resolve?url=$SLUG&quality=720&fallback=1") || { echo "FAIL  resolve request"; fail=1; }
check "resolve returns url" '"url": "https://' "$out"

echo "[5b] POST /api/v1/resolve/batch"
out=$(curl -sS --max-time 60 "${AUTH[@]}" -H "Content-Type: application/json" \
  -d "{\"urls\":[\"$SLUG\",\"not-a-real-video-zzz9\"],\"quality\":\"720\"}" \
  "$BASE/api/v1/resolve/batch") || { echo "FAIL  batch request"; fail=1; }
check "batch has count" '"count": 2' "$out"
check "batch reports ok item" '"ok": true' "$out"
check "batch reports failed item" '"ok": false' "$out"

echo "[6/12] GET /api/v1/download (Range 0-1023)"
hdr=$(mktemp); body=$(mktemp)
code=$(curl -sS --max-time 60 "${AUTH[@]}" -H "Range: bytes=0-1023" -D "$hdr" -o "$body" -w '%{http_code}' "$BASE/api/v1/download?url=$SLUG&quality=480") || true
size=$(wc -c < "$body" | tr -d ' ')
if { [ "$code" = "206" ] && [ "$size" = "1024" ]; } || [ "$code" = "429" ]; then
  echo "PASS  download range (HTTP $code, $size bytes)"
else
  echo "FAIL  download range (HTTP $code, $size bytes)"; fail=1
fi

echo "[6b] HEAD /api/v1/download"
code=$(curl -sS --max-time 30 -I -o /dev/null -w '%{http_code}' "${AUTH[@]}" "$BASE/api/v1/download?url=$SLUG&quality=480") || true
if [ "$code" = "200" ] || [ "$code" = "206" ] || [ "$code" = "429" ]; then
  echo "PASS  HEAD download (HTTP $code)"
else
  echo "FAIL  HEAD download (HTTP $code)"; fail=1
fi

echo "[6c] out-of-range request returns 416 (or 429 if site cooling down)"
code=$(curl -sS --max-time 30 "${AUTH[@]}" -H "Range: bytes=99999999999-" -o /dev/null -w '%{http_code}' "$BASE/api/v1/download?url=$SLUG&quality=480") || true
if [ "$code" = "416" ] || [ "$code" = "429" ]; then
  echo "PASS  out-of-range request (HTTP $code)"
else
  echo "FAIL  out-of-range request (HTTP $code)"; fail=1
fi
rm -f "$hdr" "$body"

echo "[7/12] favorites add/list/remove"
if curl -sS --max-time 30 "${AUTH[@]}" -X POST -H "Content-Type: application/json" \
    -d "{\"target\":\"$SLUG\"}" "$BASE/api/v1/favorites" >/dev/null 2>&1; then
  out=$(curl -sS --max-time 15 "${AUTH[@]}" "$BASE/api/v1/favorites")
  check "favorites holds the item" "\"slug\": \"$SLUG\"" "$out"
else
  echo "FAIL  favorites add"; fail=1
fi

echo "[7b] playlists create/list/delete"
out=$(curl -sS --max-time 15 "${AUTH[@]}" -X POST -H "Content-Type: application/json" \
  -d '{"name":"smoke-test-playlist"}' "$BASE/api/v1/playlists")
pid=$(printf '%s' "$out" | sed -n 's/.*"id": "\(pl_[a-z0-9]*\)".*/\1/p' | head -1)
if [ -n "$pid" ]; then
  echo "PASS  playlist created ($pid)"
  out=$(curl -sS --max-time 15 "${AUTH[@]}" -X DELETE "$BASE/api/v1/playlists/$pid")
  check "playlist deleted" '"ok": true' "$out"
else
  echo "FAIL  playlist create (duplicate name is fine on re-run): $(printf '%s' "$out" | head -c 120)"; fail=1
fi

echo "[8/12] metrics (admin key)"
if [ -n "$ADMIN" ]; then
  out=$(curl -sS --max-time 15 -H "X-Admin-Key: $ADMIN" "$BASE/api/v1/metrics") || { echo "FAIL  metrics request"; fail=1; }
  check "metrics has requests" '"requests"' "$out"
else
  echo "SKIP  ADMIN not set"
fi

echo
if [ "$fail" = "0" ]; then echo "ALL PASS"; else echo "SOME CHECKS FAILED"; fi
exit $fail
