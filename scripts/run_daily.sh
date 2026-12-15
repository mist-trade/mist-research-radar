#!/usr/bin/env bash
# macOS / Linux daily zero-residency orchestration for mist-research-radar.
# Starts we-mp-rss -> waits for readiness & feed refresh -> runs mist-radar --rm -> always downs stack.

set -euo pipefail

READY_TIMEOUT_SECONDS="${READY_TIMEOUT_SECONDS:-90}"
FETCH_WARMUP_SECONDS="${FETCH_WARMUP_SECONDS:-20}"
EXTRA_ARGS=("$@")

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

cleanup() {
  echo "[mist-radar] Tearing down all containers (zero-residency cleanup)..."
  (cd "${PROJECT_ROOT}" && docker compose --profile radar down --remove-orphans) || true
}
trap cleanup EXIT

cd "${PROJECT_ROOT}"

echo "[mist-radar] Starting we-mp-rss..."
docker compose up -d we-mp-rss

echo "[mist-radar] Waiting for we-mp-rss on http://127.0.0.1:8001 (timeout: ${READY_TIMEOUT_SECONDS}s)..."
elapsed=0
ready=0
while [ "${elapsed}" -lt "${READY_TIMEOUT_SECONDS}" ]; do
  if curl -fsS --max-time 5 "http://127.0.0.1:8001/" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 3
  elapsed=$((elapsed + 3))
done

if [ "${ready}" -ne 1 ]; then
  echo "[mist-radar] ERROR: Timed out waiting for we-mp-rss." >&2
  exit 1
fi

if [ "${FETCH_WARMUP_SECONDS}" -gt 0 ]; then
  echo "[mist-radar] Waiting ${FETCH_WARMUP_SECONDS}s for we-mp-rss feed refresh..."
  sleep "${FETCH_WARMUP_SECONDS}"
fi

echo "[mist-radar] Running one-shot pipeline..."
docker compose --profile radar run --rm mist-radar run-once "${EXTRA_ARGS[@]}"

echo "[mist-radar] Daily run completed successfully."
