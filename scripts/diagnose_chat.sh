#!/usr/bin/env bash
# 对话知识链路诊断（Linux 服务器一键脚本，从宿主机执行）。
# 解决"知识库检索测试 0.99，但对话里同样问题没资料"——对比两条链路的差异。
#
# 用法（项目根目录）：
#   bash scripts/diagnose_chat.sh "出差住宿费能报多少钱"
#   bash scripts/diagnose_chat.sh "问题" --route      # 额外跑通用对话路由诊断
#   bash scripts/diagnose_chat.sh "问题" --rag         # 额外跑向量/BM25 分布诊断
#
# 只读诊断，不改数据、不重建索引。脚本在 api 容器内执行（工作目录 /app）。
set -euo pipefail
QUERY="${1:-出差住宿费能报多少钱}"
EXTRA="${2:-}"

# 容器里脚本可能没随镜像打包进去；先把宿主机版本拷进去（不改镜像）。
SCRIPT="diagnose_chat.py"
API="$(docker compose ps -q api 2>/dev/null | head -1)"
if [ -z "$API" ]; then
  echo "找不到运行中的 api 容器。确认 docker compose ps 中 api 状态为 Up。"
  exit 1
fi
echo "api 容器: ${API:0:12} | 诊断问句: $QUERY"
docker cp "server/scripts/$SCRIPT" "$API:/tmp/$SCRIPT" >/dev/null

case "$EXTRA" in
  --route)
    docker cp server/scripts/diagnose_route.py "$API:/tmp/diagnose_route.py" >/dev/null
    docker exec -w /app "$API" python /tmp/diagnose_route.py --query "$QUERY" --try
    ;;
  --rag)
    docker cp server/scripts/diagnose_rag.py "$API:/tmp/diagnose_rag.py" >/dev/null
    docker exec -w /app "$API" python /tmp/diagnose_rag.py --kb "" --queries "$QUERY"
    ;;
  *)
    docker exec -w /app "$API" python /tmp/$SCRIPT --query "$QUERY"
    ;;
esac
