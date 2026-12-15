#!/usr/bin/env bash
# DM logical backup (dexp) + file artifacts. Set DM_HOME and credentials in env/.env.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
OUT="app-data/backup-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$OUT"
DEXP="${DM_HOME:-/opt/dmdbms}/bin/dexp"
"$DEXP" USERID="AIASSISTANT/${DM_PASSWORD:?set DM_PASSWORD}" FILE="$OUT/dm.dmp" LOG="$OUT/dm.log" OWNER=AIASSISTANT
[ -d app-data/uploads ] && cp -r app-data/uploads "$OUT/uploads"
cp .env "$OUT/env.backup"
tar -czf "$OUT.tar.gz" -C app-data "$(basename "$OUT")"
echo "Backup: $OUT.tar.gz"
