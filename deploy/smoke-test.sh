#!/usr/bin/env bash
# External smoke test through the public reverse proxy.
#   smoke-test.sh <base-url> [expected-sha]
# Verifies both backend services (health incl. DB, version = expected SHA) and real API endpoints.
set -euo pipefail
base="${1%/}"; sha="${2:-}"

check_health() {
  local path="$1" body
  body=$(curl -fsS --max-time 10 "$base$path") || return 1
  echo "$path -> $body"
  echo "$body" | grep -q '"status":"ok"' || return 1
  echo "$body" | grep -q '"database":"ok"' || return 1
  [ -z "$sha" ] || echo "$body" | grep -q "\"version\":\"$sha\""
}

ok=0
for _ in $(seq 1 20); do
  if check_health /health && check_health /health/alert-manager; then ok=1; break; fi
  echo "not healthy yet, retrying..."; sleep 6
done
[ "$ok" = 1 ] || { echo "FAIL: services unhealthy or wrong version"; exit 1; }

curl -fsS --max-time 10 "$base/api/v1/rules" | grep -q '"rule_id"' || { echo "FAIL: rules API"; exit 1; }
curl -fsS --max-time 10 -o /dev/null "$base/api/v1/alerts?limit=1" || { echo "FAIL: alerts API"; exit 1; }
curl -fsS --max-time 10 -o /dev/null "$base/api/v1/sensors" || { echo "FAIL: sensors API"; exit 1; }
# write path: an out-of-band observation (no rule matches 5 MHz) proves ingest + DB writes work
ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)
code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 -H 'content-type: application/json' \
  -d "{\"sensor_id\":\"smoke-test\",\"timestamp\":\"$ts\",\"frequency_mhz\":5.0,\"bandwidth_khz\":10,\"power_dbm\":-100,\"location\":{\"lat\":0,\"lon\":0}}" \
  "$base/api/v1/observations")
[ "$code" = 201 ] || { echo "FAIL: ingest returned $code"; exit 1; }
curl -fsS --max-time 10 -o /dev/null "$base/metrics" || { echo "FAIL: metrics"; exit 1; }
echo "SMOKE TEST PASSED (${sha:-any version})"
