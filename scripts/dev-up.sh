#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
if [[ ! -f .env ]]; then cp .env.example .env; echo "Created .env; replace all secrets before starting."; exit 1; fi
docker compose up -d --build
