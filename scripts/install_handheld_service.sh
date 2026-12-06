#!/usr/bin/env bash
# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Install the handheld radio (Baofeng UV-82) read-only programming cable service. SPDX-License-Identifier: MIT

set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${PREPPERCACHE_ENV_FILE:-$REPO_ROOT/config/preppercache.env}"

if [[ $EUID -ne 0 ]]; then
  echo "Please run as root: sudo $0"
  exit 1
fi

source "$REPO_ROOT/scripts/load_env.sh"
load_preppercache_env "$ENV_FILE"

HANDHELD_PORT="${HANDHELD_PORT:-8098}"
HANDHELD_SIMULATE="${HANDHELD_SIMULATE:-0}"
HANDHELD_DIR="$PREPPERCACHE_DATA_ROOT/handheld"

if ! /usr/bin/python3 -c 'import serial' 2>/dev/null; then
  apt-get install -y python3-serial
fi

if ! id -u pipboy-handheld >/dev/null 2>&1; then
  useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --user-group pipboy-handheld
fi
usermod -aG dialout pipboy-handheld

install -d -m 0755 "$PREPPERCACHE_ROOT/app" "$PREPPERCACHE_DATA_ROOT"
install -m 0755 "$REPO_ROOT/app/pipboy_handheld.py" "$PREPPERCACHE_ROOT/app/pipboy_handheld.py"
install -m 0644 "$REPO_ROOT/app/pipboy_dm32.py" "$PREPPERCACHE_ROOT/app/pipboy_dm32.py"
install -m 0644 "$REPO_ROOT/app/pipboy_uv82_settings.py" "$PREPPERCACHE_ROOT/app/pipboy_uv82_settings.py"
install -d -m 0700 -o pipboy-handheld -g pipboy-handheld "$HANDHELD_DIR"
chown -R pipboy-handheld:pipboy-handheld "$HANDHELD_DIR"

simulate_arg=""
if [[ "$HANDHELD_SIMULATE" == "1" ]]; then
  simulate_arg=" --simulate"
fi

cat > /etc/systemd/system/pipboy-handheld.service <<EOF
[Unit]
Description=PipBoy-Cache handheld radio (Baofeng UV-82)
After=network-online.target
Wants=network-online.target

[Service]
User=pipboy-handheld
Group=pipboy-handheld
SupplementaryGroups=dialout
ExecStart=/usr/bin/python3 "$PREPPERCACHE_ROOT/app/pipboy_handheld.py" --data-dir "$PREPPERCACHE_DATA_ROOT" --listen 127.0.0.1 --port "$HANDHELD_PORT"$simulate_arg
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths="$PREPPERCACHE_DATA_ROOT/handheld"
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
systemctl enable pipboy-handheld.service
systemctl restart pipboy-handheld.service
echo "Handheld radio service installed; read your radio under Comms > Handheld."
