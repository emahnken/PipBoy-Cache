#!/usr/bin/env bash
# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Based on PrepperCache, Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Install the Kiwix service and its runtime dependencies.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${FIELDCACHE_ENV_FILE:-$REPO_ROOT/config/fieldcache.env}"

if [[ $EUID -ne 0 ]]; then
  echo "Please run as root: sudo $0"
  exit 1
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing config file: $ENV_FILE"
  exit 1
fi

# shellcheck source=./load_env.sh
source "$REPO_ROOT/scripts/load_env.sh"
load_fieldcache_env "$ENV_FILE"

echo "Installing Kiwix tools..."
apt install -y kiwix-tools

install -d -m 0755 "$(dirname "$KIWIX_LIBRARY_XML")"
install -d -m 0755 "$FIELDCACHE_ROOT/app"
install -d -m 0755 "$FIELDCACHE_WEB_ROOT/kiwix-placeholder/images"
install -m 0755 "$REPO_ROOT/scripts/run_kiwix_service.sh" "$FIELDCACHE_ROOT/app/run_kiwix_service.sh"
install -d -m 0755 "$FIELDCACHE_ROOT/scripts"
install -m 0644 "$REPO_ROOT/scripts/load_env.sh" "$FIELDCACHE_ROOT/scripts/load_env.sh"
install -m 0644 "$REPO_ROOT/web/kiwix-placeholder/index.html" "$FIELDCACHE_WEB_ROOT/kiwix-placeholder/index.html"

for image in "$REPO_ROOT"/images/field-cache-*.svg; do
  install -m 0644 "$image" "$FIELDCACHE_WEB_ROOT/kiwix-placeholder/images/"
done

cat > /etc/systemd/system/fieldcache-kiwix.service <<EOF
[Unit]
Description=Field Cache Kiwix Service
After=network.target

[Service]
Type=simple
Environment=FIELDCACHE_ENV_FILE=$ENV_FILE
ExecStart=$FIELDCACHE_ROOT/app/run_kiwix_service.sh
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable fieldcache-kiwix.service

if [[ -d "$KIWIX_LIBRARY_DIR" ]]; then
  "$REPO_ROOT/scripts/rebuild_kiwix_library.sh" || true
fi

systemctl restart fieldcache-kiwix.service || systemctl start fieldcache-kiwix.service

echo "Kiwix service installed on port $KIWIX_PORT"
