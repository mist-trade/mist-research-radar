#!/usr/bin/env bash
# On-demand WeChat QR login renewal for we-mp-rss on macOS / Linux.
# Starts we-mp-rss, waits for user confirmation after QR scan, then tears down automatically.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

cleanup() {
  echo "[mist-radar] Stopping and removing we-mp-rss..."
  (cd "${PROJECT_ROOT}" && docker compose down --remove-orphans) || true
}
trap cleanup EXIT

cd "${PROJECT_ROOT}"

echo "[mist-radar] Starting we-mp-rss for WeChat QR login renewal..."
docker compose up -d we-mp-rss

cat <<'EOF'

============================================================
  we-mp-rss Web UI: http://127.0.0.1:8001
  请打开浏览器扫码登录/续期公众号会话，确认抓取正常。
============================================================

EOF

read -r -p "完成后请按回车键 (Enter) 自动关闭并清理容器..." _
