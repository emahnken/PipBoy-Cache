#!/usr/bin/env bash
# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Verify the web installer stages the files it needs without touching a device.
set -euo pipefail

stage="$(mktemp -d)"
trap 'rm -rf -- "$stage"' EXIT
cat > "$stage/config.env" <<EOF
PREPPERCACHE_WEB_ROOT="$stage/www"
PREPPERCACHE_ADMIN_ROOT="$stage/www/admin"
PREPPERCACHE_MAPS_ROOT="$stage/www/maps"
EOF
PREPPERCACHE_ENV_FILE="$stage/config.env" bash scripts/install_web_pages.sh

for file in index.html admin/index.html admin/security.html admin/comms-mesh.js admin/comms-vault.js admin/comms-repeaters.js admin/comms-handheld.js admin/sigint-portapack.js admin/sigint-frequencies.js admin/sigint-frequencies.json trust/index.html mesh/index.html maps/index.html maps/grid.js theme.css theme.js job-status.js; do
  cmp "web/$file" "$stage/www/$file"
done
cmp web/kiwix-skin/pipboy-kiwix.css "$stage/www/kiwix-skin/pipboy-kiwix.css"
cmp images/preppercache-blue.png "$stage/www/images/preppercache-blue.png"
images=(images/pipboy-cache-*.svg)
if [[ ! -f "${images[0]}" ]]; then
  echo "Missing header artwork: no images/pipboy-cache-*.svg files found." >&2
  exit 1
fi
for image in "${images[@]}"; do
  name="${image##*/}"
  cmp "$image" "$stage/www/images/$name"
  cmp "$image" "$stage/www/kiwix-placeholder/images/$name"
done
echo "Web installer smoke check passed."
