#!/usr/bin/env bash
# 把项目打成可以直接丢进 HA /addons 的干净目录（离线/本地调试用）。
# 主路径是在 HA 里添加本仓库 URL（仓库根目录有 repository.yaml），不需要这个脚本。
# 这里只拷 Dockerfile 构建上下文需要的东西：HA 上仍会现构建前端（见 Dockerfile 的 Node 阶段）。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/.build/addon"

rm -rf "$OUT"
mkdir -p "$OUT"
cp "$ROOT/config.yaml" "$ROOT/Dockerfile" "$ROOT/.dockerignore" "$OUT/"

cp -r "$ROOT/backend" "$OUT/backend"
rm -rf "$OUT/backend/.venv" "$OUT/backend/data" "$OUT/backend/__pycache__"

mkdir -p "$OUT/frontend"
# 前端要源码和 lock，不要本机的 node_modules / dist
(cd "$ROOT/frontend" && tar cf - \
  --exclude=node_modules --exclude=dist --exclude=.vscode .) | (cd "$OUT/frontend" && tar xf -)

echo "打包完成：$OUT"
echo "把它复制到 HA 的 /addons/tuntunshu（或任意目录名，slug 才是身份）即可"
