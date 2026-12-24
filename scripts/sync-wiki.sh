#!/usr/bin/env bash
set -euo pipefail

DRY_RUN=0
if [[ "${1:-}" == "--dry-run" ]]; then DRY_RUN=1; fi

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WIKI_DIR="${GV_WIKI_DIR:-/mnt/GalleryVault/wiki}"
SRC_DIR="$REPO_ROOT/docs/wiki"
REMOTE="https://github.com/ResidualBlood/galleryvault.wiki.git"
TOKEN="${GH_TOKEN:-$(cat /root/gh_token 2>/dev/null || true)}"
TOKEN="$(printf '%s' "$TOKEN" | tr -d '\r\n')"

if [[ -z "$TOKEN" ]]; then
  echo "error: no GitHub token found (set GH_TOKEN or /root/gh_token)" >&2
  exit 1
fi
if [[ ! -d "$SRC_DIR" ]]; then
  echo "error: canonical source not found: $SRC_DIR" >&2
  exit 1
fi

git -C "$WIKI_DIR" pull -q origin master

rsync -a --delete \
  --exclude='.git' \
  --exclude='API.md' --exclude='Development.md' --exclude='openapi.json' \
  "$SRC_DIR/" "$WIKI_DIR/"

if ! git -C "$WIKI_DIR" status --porcelain | grep -q .; then
  echo "wiki: no changes"
  exit 0
fi

echo "wiki: pending changes:"
git -C "$WIKI_DIR" status --short

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "wiki: dry-run, skipping commit/push"
  exit 0
fi

git -C "$WIKI_DIR" add -A
git -C "$WIKI_DIR" commit -q -m "docs: sync wiki from galleryvault/docs/wiki"
PUSH_URL="https://ResidualBlood:${TOKEN}@${REMOTE#https://}"
git -C "$WIKI_DIR" push -q "$PUSH_URL" HEAD:master

echo "wiki: synced"
