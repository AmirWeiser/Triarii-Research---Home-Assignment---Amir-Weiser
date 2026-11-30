#!/usr/bin/env bash
# Runs ON THE VM (invoked by the SSM document after `git checkout <sha>`), so the compose file,
# Caddyfile and this script always come from the same commit as the image.
#
#   deploy.sh <sha>                    deploy, verify, auto-rollback to the last good SHA on failure
#   deploy.sh <sha> --rollback-of <x>  internal: redeploy last good SHA after <x> failed (exits 3)
#
# The whole body lives in main() so bash has parsed it completely before `git checkout`
# can replace this file on disk.
set -euo pipefail

main() {
  local sha="$1" rollback_of="${3:-}"
  local app=/opt/rfam repo=/opt/rfam/repo state=/opt/rfam/state
  mkdir -p "$state"
  local current previous
  current="$(cat "$state/current_sha" 2>/dev/null || true)"

  echo "==> deploying ${sha} (currently running: ${current:-none})"
  printf 'IMAGE_TAG=%s\n' "$sha" > "$state/deploy.env.next"
  local compose=(docker compose -p rfam --env-file "$app/.env" --env-file "$state/deploy.env.next"
                 -f "$repo/docker-compose.yml")

  if "${compose[@]}" pull --quiet && "${compose[@]}" up -d --remove-orphans --wait --wait-timeout 180 \
     && verify "$sha"; then
    mv "$state/deploy.env.next" "$state/deploy.env"   # used by rfam.service on reboot
    if [ -n "$rollback_of" ]; then
      echo "==> ROLLED BACK to ${sha} after ${rollback_of} failed verification"
      exit 3
    fi
    if [ "$current" != "$sha" ]; then
      [ -n "$current" ] && echo "$current" > "$state/previous_sha"
      echo "$sha" > "$state/current_sha"
    fi
    echo "$(date -u +%FT%TZ) $sha" >> "$state/history"
    echo "==> deployed ${sha}; previous=$(cat "$state/previous_sha" 2>/dev/null || echo none)"
    return 0
  fi

  echo "!! deployment of ${sha} failed verification"
  "${compose[@]}" ps || true
  "${compose[@]}" logs --tail 50 ingestion alert-manager || true
  if [ -z "$rollback_of" ] && [ -n "$current" ] && [ "$current" != "$sha" ]; then
    echo "==> automatic rollback to ${current}"
    git -C "$repo" checkout --quiet --force "$current"
    exec "$repo/deploy/deploy.sh" "$current" --rollback-of "$sha"
  fi
  exit 1
}

verify() {
  local sha="$1" i
  for i in $(seq 1 30); do
    if check "http://127.0.0.1/health" "$sha" && check "http://127.0.0.1/health/alert-manager" "$sha" \
       && curl -fsS -o /dev/null "http://127.0.0.1/api/v1/rules" \
       && curl -fsS -o /dev/null "http://127.0.0.1/api/v1/alerts?limit=1"; then
      echo "==> health + API checks passed for ${sha}"
      return 0
    fi
    sleep 3
  done
  return 1
}

check() {
  local body
  body="$(curl -fsS --max-time 5 "$1")" || return 1
  echo "$body" | grep -q '"status":"ok"' && echo "$body" | grep -q "\"version\":\"$2\""
}

main "$@"
exit $?
