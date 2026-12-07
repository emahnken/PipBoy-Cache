#!/usr/bin/env bash
# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Install the handheld radio (Baofeng UV-82) read-only programming cable service. SPDX-License-Identifier: MIT

set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${FIELDCACHE_ENV_FILE:-$REPO_ROOT/config/fieldcache.env}"

if [[ $EUID -ne 0 ]]; then
  echo "Please run as root: sudo $0"
  exit 1
fi

source "$REPO_ROOT/scripts/load_env.sh"
load_fieldcache_env "$ENV_FILE"

HANDHELD_PORT="${HANDHELD_PORT:-8098}"
HANDHELD_SIMULATE="${HANDHELD_SIMULATE:-0}"
HANDHELD_DIR="$FIELDCACHE_DATA_ROOT/handheld"

if ! /usr/bin/python3 -c 'import serial' 2>/dev/null; then
  apt-get install -y python3-serial
fi

if ! id -u fieldcache-handheld >/dev/null 2>&1; then
  useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --user-group fieldcache-handheld
fi
usermod -aG dialout fieldcache-handheld

install -d -m 0755 "$FIELDCACHE_ROOT/app" "$FIELDCACHE_DATA_ROOT"
install -m 0755 "$REPO_ROOT/app/fieldcache_handheld.py" "$FIELDCACHE_ROOT/app/fieldcache_handheld.py"
install -m 0644 "$REPO_ROOT/app/fieldcache_dm32.py" "$FIELDCACHE_ROOT/app/fieldcache_dm32.py"
install -m 0644 "$REPO_ROOT/app/fieldcache_uv82_settings.py" "$FIELDCACHE_ROOT/app/fieldcache_uv82_settings.py"
install -d -m 0700 -o fieldcache-handheld -g fieldcache-handheld "$HANDHELD_DIR"
chown -R fieldcache-handheld:fieldcache-handheld "$HANDHELD_DIR"

simulate_arg=""
if [[ "$HANDHELD_SIMULATE" == "1" ]]; then
  simulate_arg=" --simulate"
fi

cat > /etc/systemd/system/fieldcache-handheld.service <<EOF
[Unit]
Description=Field Cache handheld radio (Baofeng UV-82)
After=network-online.target
Wants=network-online.target

[Service]
User=fieldcache-handheld
Group=fieldcache-handheld
SupplementaryGroups=dialout
ExecStart=/usr/bin/python3 "$FIELDCACHE_ROOT/app/fieldcache_handheld.py" --data-dir "$FIELDCACHE_DATA_ROOT" --listen 127.0.0.1 --port "$HANDHELD_PORT"$simulate_arg
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths="$FIELDCACHE_DATA_ROOT/handheld"
ProtectKernelTunables=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes
DevicePolicy=closed
DeviceAllow=char-ttyUSB rw

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable fieldcache-handheld.service
systemctl restart fieldcache-handheld.service
echo "Handheld radio service installed; read your radio under Comms > Handheld."
