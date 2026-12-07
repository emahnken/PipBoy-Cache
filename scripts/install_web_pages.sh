#!/usr/bin/env bash
# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Based on PrepperCache, Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Publish the Field Cache interface without restarting services.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${FIELDCACHE_ENV_FILE:-$REPO_ROOT/config/fieldcache.env}"

source "$REPO_ROOT/scripts/load_env.sh"
load_fieldcache_env "$ENV_FILE"

install -d -m 0755 "$FIELDCACHE_WEB_ROOT" "$FIELDCACHE_ADMIN_ROOT" "$FIELDCACHE_MAPS_ROOT" "$FIELDCACHE_WEB_ROOT/kiwix-skin"
install -m 0644 "$REPO_ROOT/web/theme.css" "$REPO_ROOT/web/theme.js" "$FIELDCACHE_WEB_ROOT/"
install -m 0644 "$REPO_ROOT/web/job-status.js" "$FIELDCACHE_WEB_ROOT/job-status.js"
install -m 0644 "$REPO_ROOT/web/index.html" "$FIELDCACHE_WEB_ROOT/index.html"
install -m 0644 "$REPO_ROOT/web/admin/index.html" "$FIELDCACHE_ADMIN_ROOT/index.html"
install -m 0644 "$REPO_ROOT/web/admin/security.html" "$FIELDCACHE_ADMIN_ROOT/security.html"
install -m 0644 "$REPO_ROOT/web/admin/comms-mesh.js" "$FIELDCACHE_ADMIN_ROOT/comms-mesh.js"
install -m 0644 "$REPO_ROOT/web/admin/comms-vault.js" "$FIELDCACHE_ADMIN_ROOT/comms-vault.js"
install -m 0644 "$REPO_ROOT/web/admin/comms-repeaters.js" "$FIELDCACHE_ADMIN_ROOT/comms-repeaters.js"
install -m 0644 "$REPO_ROOT/web/admin/comms-handheld.js" "$FIELDCACHE_ADMIN_ROOT/comms-handheld.js"
install -m 0644 "$REPO_ROOT/web/admin/sigint-portapack.js" "$FIELDCACHE_ADMIN_ROOT/sigint-portapack.js"
install -m 0644 "$REPO_ROOT/web/admin/sigint-frequencies.js" "$FIELDCACHE_ADMIN_ROOT/sigint-frequencies.js"
install -m 0644 "$REPO_ROOT/web/admin/sigint-frequencies.json" "$FIELDCACHE_ADMIN_ROOT/sigint-frequencies.json"
install -d -m 0755 "$FIELDCACHE_WEB_ROOT/trust"
install -m 0644 "$REPO_ROOT/web/trust/index.html" "$FIELDCACHE_WEB_ROOT/trust/index.html"
install -d -m 0755 "$FIELDCACHE_WEB_ROOT/mesh"
install -m 0644 "$REPO_ROOT/web/mesh/index.html" "$FIELDCACHE_WEB_ROOT/mesh/index.html"
version=""
if [[ -e "$REPO_ROOT/.git" ]]; then
  version="$(git -c safe.directory="$REPO_ROOT" -C "$REPO_ROOT" describe --tags --always --dirty=-local 2>/dev/null || true)"
fi
if [[ -z "$version" && -r "$REPO_ROOT/VERSION" ]]; then
  version="$(< "$REPO_ROOT/VERSION")"
fi
build_info="$(mktemp)"
trap 'rm -f "$build_info"' EXIT
python3 - "$version" > "$build_info" <<'PYCODE'
from datetime import datetime, timezone
import json
import sys

print(json.dumps({
    "version": sys.argv[1] or None,
    "published_at": datetime.now(timezone.utc).isoformat(),
}))
PYCODE
install -m 0644 "$build_info" "$FIELDCACHE_WEB_ROOT/build-info.json"
install -m 0644 "$REPO_ROOT/web/maps/grid.js" "$FIELDCACHE_MAPS_ROOT/grid.js"
install -m 0644 "$REPO_ROOT/web/maps/index.html" "$FIELDCACHE_MAPS_ROOT/index.html"
install -m 0644 "$REPO_ROOT/web/kiwix-skin/viewer.js" "$FIELDCACHE_WEB_ROOT/kiwix-skin/viewer.js"
install -m 0644 "$REPO_ROOT/web/kiwix-skin/fieldcache-kiwix.css" "$FIELDCACHE_WEB_ROOT/kiwix-skin/fieldcache-kiwix.css"
install -d -m 0755 "$FIELDCACHE_WEB_ROOT/images"
install -d -m 0755 "$FIELDCACHE_WEB_ROOT/kiwix-placeholder/images"
install -m 0644 "$REPO_ROOT/web/kiwix-placeholder/index.html" "$FIELDCACHE_WEB_ROOT/kiwix-placeholder/index.html"
for image in "$REPO_ROOT"/images/field-cache-*.svg; do
  install -m 0644 "$image" "$FIELDCACHE_WEB_ROOT/images/"
  install -m 0644 "$image" "$FIELDCACHE_WEB_ROOT/kiwix-placeholder/images/"
done
install -m 0644 "$REPO_ROOT/web/theme.css" "$REPO_ROOT/web/theme.js" "$FIELDCACHE_WEB_ROOT/kiwix-placeholder/"
install -m 0644 "$REPO_ROOT/LICENSE" "$FIELDCACHE_WEB_ROOT/license.txt"
echo "Field Cache web pages installed."
