#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
docker compose config --quiet
docker compose ps
docker compose exec -T nginx nginx -t
docker compose exec -T api alembic current
docker compose exec -T api pytest
# DM is an external dependency; verify connectivity from inside the api container.
docker compose exec -T api python -m scripts.wait_for_db
