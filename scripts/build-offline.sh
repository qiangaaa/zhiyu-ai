#!/usr/bin/env bash
# Prepare offline bundle on a network-connected machine. Run from project root.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
BUNDLE="offline-assets/bundle-$(date +%Y%m%d)"
mkdir -p "$BUNDLE/wheels" "$BUNDLE/npm" "$BUNDLE/images"

echo "[1/4] Python wheels"
# 目标镜像是 python:3.11-slim (Linux)。若本机是 Windows/macOS，直接 pip download
# 会下到 win_amd64/macOS 的 psycopg_binary 等平台 wheel，OFFLINE 构建时装不上。
# 优先用 Linux 容器下载 manylinux wheel；无 Docker 时回退本机下载并提示平台风险。
if docker info >/dev/null 2>&1; then
  echo "  使用 python:3.11-slim 容器下载 manylinux wheel（匹配目标镜像）"
  docker run --rm -v "$ROOT/server:/src:ro" -v "$ROOT/$BUNDLE/wheels:/wheels" \
    -w /src python:3.11-slim sh -c \
    "pip download -r requirements.txt -d /wheels"
else
  echo "  警告：Docker 不可用，使用本机 Python 下载 wheel；"
  echo "  若本机非 Linux x86_64，请在联网 Linux 机重跑本脚本，否则 psycopg_binary 平台不匹配。"
  python -m pip download -r server/requirements.txt -d "$BUNDLE/wheels"
fi

echo "[2/4] npm cache"
npm_config_cache="$BUNDLE/npm" npm --prefix web ci --ignore-scripts || true

echo "[3/4] Docker images (requires Docker + real digests, see docs/06)"
# 主 compose + 部署覆盖层 + PG 覆盖层，三层的镜像都要打进离线包。
# 若目标机不用容器化 PG，可去掉 postgres 镜像以省体积。
grep -hE '^[[:space:]]*image:' docker-compose.yml docker-compose.deploy.yml docker-compose.pg.yml \
  | awk '{print $2}' | sort -u | while read -r img; do
  docker pull "$img" && docker save "$img" -o "$BUNDLE/images/$(echo "$img" | tr '/:' '__').tar"
done

echo "[4/4] SHA256 manifest"
find "$BUNDLE" -type f -print0 | xargs -0 sha256sum > "$BUNDLE/SHA256SUMS"
echo "Bundle ready: $BUNDLE"
