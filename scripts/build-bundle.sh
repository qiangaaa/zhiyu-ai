#!/usr/bin/env bash
# 在「联网构建机」上生成离线部署包（含自建镜像与基础镜像）。
# 用法：
#   cd <项目根目录>
#   export COMPOSE_PROJECT_NAME=yiming
#   bash scripts/build-bundle.sh
set -euo pipefail

ROOT="${1:-$(pwd)}"
cd "$ROOT"
COMPOSE_BASE="-f docker-compose.yml"
PG_OVERLAY=""
if [ -f docker-compose.pg.yml ]; then
  PG_OVERLAY="-f docker-compose.pg.yml"
fi
COMPOSE_DEPLOY="$COMPOSE_BASE -f docker-compose.deploy.yml $PG_OVERLAY"

command -v docker >/dev/null || { echo "缺少 docker"; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker 守护进程未运行"; exit 1; }
[ -f .env ] || { echo "缺少 .env：先 cp .env.server.example .env 并填写（服务器用容器内网地址）"; exit 1; }
[ -f .env.server.example ] || { echo "缺少 .env.server.example（服务器 env 模板）"; exit 1; }
[ -f docker-compose.deploy.yml ] || {
  echo "缺少 docker-compose.deploy.yml（项目根应有该覆盖层）"; exit 1;
}

export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-yiming}"
# 构建期兜底：docker-compose.pg.yml 用 ${PG_PASSWORD:?} 强制必填，而构建机本机 .env
# 常是 SQLite 开发配置、没有这个变量。打包只构建/导出镜像，不连 PG，
# 所以给 shell 一个占位值即可；真实密码由服务器那份 .env 单独填。
export PG_PASSWORD="${PG_PASSWORD:-build-only-placeholder}"
BUNDLE="offline-assets/bundle-$(date +%Y%m%d-%H%M)"
mkdir -p "$BUNDLE"/{images,compose,config}

echo "[1/6] 拉基础镜像"
docker pull redis:7-alpine
docker pull nginx:1.27-alpine
if [ -f docker-compose.pg.yml ]; then
  docker pull postgres:16-alpine
fi

echo "[2/6] 构建自建镜像（不带开发依赖）"
# shellcheck disable=SC2086
docker compose $COMPOSE_DEPLOY build --build-arg INSTALL_DEV=false

echo "[3/6] 收集镜像清单"
IMAGES=$(docker compose $COMPOSE_DEPLOY config --images | sort -u)
echo "$IMAGES" | sed 's/^/  - /'

echo "[4/6] 导出镜像 tar"
while IFS= read -r img; do
  [ -n "$img" ] || continue
  name=$(echo "$img" | tr '/:@' '___')
  echo "  docker save $img -> images/$name.tar"
  docker save "$img" -o "$BUNDLE/images/$name.tar"
done <<< "$IMAGES"

echo "[5/6] 复制 compose / nginx / infra / scripts / 配置样例"
cp docker-compose.yml docker-compose.deploy.yml "$BUNDLE/compose/"
if [ -f docker-compose.pg.yml ]; then
  cp docker-compose.pg.yml "$BUNDLE/compose/"
fi
cp -r nginx infra scripts "$BUNDLE/compose/"
# 交付给服务器的是容器内网地址模板，不是本机的 .env.example（SQLite + 127.0.0.1 在容器里不可达）。
cp .env.server.example "$BUNDLE/config/.env.server.example"
cp .env.example "$BUNDLE/config/.env.example.local-only"
if [ -f server/scripts/verify_pg.py ]; then
  cp server/scripts/verify_pg.py "$BUNDLE/compose/"
fi
if [ -d server/dm-wheels ]; then
  cp -r server/dm-wheels "$BUNDLE/compose/"
fi
if [ -d server/dm-client ]; then
  cp -r server/dm-client "$BUNDLE/compose/"
fi
cat > "$BUNDLE/README.txt" <<'EOF'
离线包内容：
  images/   全部镜像 tar（含 yiming-server、yiming-web、postgres、redis、nginx）
  compose/  docker-compose.yml + docker-compose.deploy.yml + nginx/ + infra/ + scripts/
  config/   .env.server.example（服务器模板，容器内网地址）/ .env.example.local-only（本机参考）
            真实 .env 请走安全通道单独交付，不要拷开发机的 .env

服务器上：
  cd /opt/yiming
  sha256sum -c bundle-*/SHA256SUMS
  for f in bundle-*/images/*.tar; do docker load -i "$f"; done
  cp config/.env.server.example .env  # 再按目标单位填写密码/密钥/模型配置
  # 容器化 PG（推荐）：三层覆盖层
  docker compose -f docker-compose.yml -f docker-compose.deploy.yml -f docker-compose.pg.yml up -d --no-build
  # 外部 PG：去掉 -f docker-compose.pg.yml
  # 自检：
  docker cp compose/verify_pg.py $(docker compose ps -q api):/tmp/verify_pg.py
  docker compose exec api python /tmp/verify_pg.py
EOF

echo "[6/6] 生成 SHA256 清单"
(cd "$BUNDLE" && find . -type f ! -name SHA256SUMS -print0 | xargs -0 sha256sum > SHA256SUMS)
echo
echo "离线包已生成：$BUNDLE"
echo "下一步：拷到服务器 → 解压到 /opt/yiming → docker load → compose up -d --no-build"
