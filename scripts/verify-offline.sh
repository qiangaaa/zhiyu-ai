#!/usr/bin/env bash
# Verify offline bundle integrity and runtime dependencies.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
BUNDLE="${1:-$(find offline-assets -maxdepth 1 -type d -name 'bundle-*' 2>/dev/null | tail -1)}"
[ -n "$BUNDLE" ] || { echo "no bundle found"; exit 1; }
echo "[1/3] SHA256"
(cd "$BUNDLE" && sha256sum -c SHA256SUMS)
echo "[2/3] DB + Redis"
cd server && ../.venv/Scripts/python.exe -m scripts.wait_for_db && ../.venv/Scripts/python.exe -c "from app.core.cache import redis_client; redis_client.ping(); print('redis ok')"
echo "[3/3] /health"
curl -fsS http://127.0.0.1:8080/health
