#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SRC_DIR="$REPO_ROOT/docs/wiki"
DST_DIR="$REPO_ROOT/docs-site"
BACKEND_DOCS="${BACKEND_DOCS:-$REPO_ROOT/backend/docs}"

mkdir -p "$DST_DIR"

find "$DST_DIR" -maxdepth 1 -name '*.md' ! -name 'README.md' -exec rm -f {} +

find "$SRC_DIR" -maxdepth 1 -name '*.md' ! -name '_Sidebar.md' -exec cp {} "$DST_DIR/" \;

cp "$BACKEND_DOCS/API.md" "$DST_DIR/API.md" 2>/dev/null || true
cp "$BACKEND_DOCS/DEVELOPMENT.md" "$DST_DIR/Development.md" 2>/dev/null || true

cp "$SRC_DIR/Home.md" "$DST_DIR/index.md"

python3 "$REPO_ROOT/docs-site/scripts/wiki-links-to-md.py" "$DST_DIR"

python3 "$REPO_ROOT/docs-site/scripts/escape-bare-html.py" "$DST_DIR"

echo "docs-site synced: $(ls "$DST_DIR"/*.md | wc -l) pages"
