#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
mkdir -p backups
stamp="$(date +%Y%m%d_%H%M%S)"

docker compose exec -T db pg_dump -U galleryvault -d galleryvault -Fc \
  > "backups/galleryvault_${stamp}.dump"

ls -1t backups/galleryvault_*.dump 2>/dev/null | tail -n +15 | xargs -r rm -f

echo "backup written: backups/galleryvault_${stamp}.dump"
