#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if ! command -v uv >/dev/null; then
  echo "请先安装 uv：https://docs.astral.sh/uv/getting-started/installation/"
  exit 1
fi
if ! command -v gphoto2 >/dev/null && [ ! -x /opt/homebrew/bin/gphoto2 ]; then
  if command -v brew >/dev/null; then
    HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_CLEANUP=1 brew install gphoto2
  else
    echo "请安装 gphoto2（macOS: brew install gphoto2；Debian/Ubuntu: apt install gphoto2）。"
  fi
fi
uv sync --extra dev
npm ci --no-audit --no-fund
echo "安装完成。运行 ./scripts/start.sh 打开摄影工作台。"
