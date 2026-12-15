#!/usr/bin/env bash
# DM logical restore (dimp). Use with care: overwrites target schema objects.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
ARCHIVE="${1:?usage: restore.sh <backup.tar.gz>}"
DIMP="${DM_HOME:-/opt/dmdbms}/bin/dimp"
TMP="app-data/restore-tmp"
mkdir -p "$TMP"
tar -xzf "$ARCHIVE" -C "$TMP"
DMP=$(find "$TMP" -name 'dm.dmp' | head -1)
"$DIMP" USERID="AIASSISTANT/${DM_PASSWORD:?set DM_PASSWORD}" FILE="$DMP" LOG="$TMP/restore.log" OWNER=AIASSISTANT
echo "Restore done; verify with: cd server && ../.venv/bin/python -m alembic current"
