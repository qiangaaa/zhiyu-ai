#!/usr/bin/env bash
# Single entrypoint for containerized API: wait for DB, migrate, then serve.
# Both Dockerfile CMD and docker-compose call this so uvicorn flags never drift.
set -euo pipefail

python -m scripts.wait_for_db
python -m alembic upgrade head

# --workers 1: the vector cache is per-process; multiple workers would each keep
# a stale copy until TTL. Scale out only after adding cross-process invalidation.
exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port "${API_PORT:-8000}" \
  --workers 1 \
  --proxy-headers \
  --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-10.0.0.0/8,172.16.0.0/12,192.168.0.0/16}"
