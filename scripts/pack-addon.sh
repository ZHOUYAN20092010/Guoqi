#!/usr/bin/env bash
# 把项目打成可以直接丢进 HA /addons 的干净目录
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/.build/addon"

if [ ! -d "$ROOT/frontend/dist" ]; then
  echo "缺少 frontend/dist，请先在 frontend 下执行 npm run build" >&2
  exit 1
fi

rm -rf "$OUT"
mkdir -p "$OUT"
cp "$ROOT/config.yaml" "$ROOT/Dockerfile" "$ROOT/.dockerignore" "$OUT/"

cp -r "$ROOT/backend" "$OUT/backend"
rm -rf "$OUT/backend/.venv" "$OUT/backend/data" "$OUT/backend/__pycache__"

mkdir -p "$OUT/frontend"
cp -r "$ROOT/frontend/dist" "$OUT/frontend/dist"

echo "打包完成：$OUT"
echo "把它复制到 HA 的 /addons/expiry_keeper_v2 即可"
