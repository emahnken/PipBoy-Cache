#!/usr/bin/env bash
# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Based on PrepperCache, Copyright (c) 2026 Aaron Morris / A2ThreeD.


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

install -d -m 0755 "$FIELDCACHE_ROOT/app"
install -d -m 0755 "$FIELDCACHE_DATA_ROOT"
install -m 0755 "$REPO_ROOT/app/fieldcache_portal.py" "$FIELDCACHE_ROOT/app/fieldcache_portal.py"

install -m 0644 "$REPO_ROOT/app/fieldcache_vault.py" "$FIELDCACHE_ROOT/app/fieldcache_vault.py"
install -m 0644 "$REPO_ROOT/app/fieldcache_repeaterbook.py" "$FIELDCACHE_ROOT/app/fieldcache_repeaterbook.py"
install -m 0644 "$REPO_ROOT/app/fieldcache_repeaters.py" "$FIELDCACHE_ROOT/app/fieldcache_repeaters.py"
if ! python3 -c 'import cryptography' >/dev/null 2>&1; then
  if ! apt-get install -y python3-cryptography; then
    echo "Warning: the key vault is unavailable until python3-cryptography is installed."
  fi
fi

cat > /etc/systemd/system/fieldcache-portal.service <<EOF
[Unit]
Description=Field Cache portal API
After=network.target

[Service]
Type=simple
Environment="FIELDCACHE_ENV_FILE=$ENV_FILE"
ExecStart=/usr/bin/env python3 $FIELDCACHE_ROOT/app/fieldcache_portal.py --host 127.0.0.1 --repo-root "$REPO_ROOT" --data-dir "$FIELDCACHE_DATA_ROOT" --port "$ADMIN_PORT"
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable fieldcache-portal.service
systemctl restart fieldcache-portal.service || systemctl start fieldcache-portal.service

echo "Field Cache portal API installed on port $ADMIN_PORT"
