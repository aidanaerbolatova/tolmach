#!/bin/sh
# Downloads pinned frontend libraries into frontend/vendor/ (needs node/npm).
# The app never loads code from a CDN at runtime: it must work offline.
set -eu

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$ROOT/frontend/vendor"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

cd "$TMP"
npm init -y >/dev/null
npm install --silent --ignore-scripts \
  @xterm/xterm@6.0.0 \
  @xterm/addon-fit@0.11.0 \
  @xterm/addon-search@0.16.0 \
  @xterm/addon-web-links@0.12.0 \
  marked@18.2.0 \
  dompurify@3.4.17

mkdir -p "$DEST"
cp node_modules/@xterm/xterm/lib/xterm.js "$DEST/xterm.js"
cp node_modules/@xterm/xterm/css/xterm.css "$DEST/xterm.css"
cp node_modules/@xterm/addon-fit/lib/addon-fit.js "$DEST/addon-fit.js"
cp node_modules/@xterm/addon-search/lib/addon-search.js "$DEST/addon-search.js"
cp node_modules/@xterm/addon-web-links/lib/addon-web-links.js "$DEST/addon-web-links.js"
cp node_modules/marked/lib/marked.umd.js "$DEST/marked.js"
cp node_modules/dompurify/dist/purify.min.js "$DEST/purify.js"
echo "vendor files written to $DEST"
