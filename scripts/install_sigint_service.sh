#!/usr/bin/env bash
# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Install the PortaPack (Sigint) receive-only serial console service. SPDX-License-Identifier: MIT

set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${FIELDCACHE_ENV_FILE:-$REPO_ROOT/config/fieldcache.env}"

if [[ $EUID -ne 0 ]]; then
  echo "Please run as root: sudo $0"
  exit 1
fi

source "$REPO_ROOT/scripts/load_env.sh"
load_fieldcache_env "$ENV_FILE"

SIGINT_PORT="${SIGINT_PORT:-8096}"
SIGINT_SIMULATE="${SIGINT_SIMULATE:-0}"
SIGINT_DIR="$FIELDCACHE_DATA_ROOT/sigint"

if ! /usr/bin/python3 -c 'import serial' 2>/dev/null; then
  apt-get install -y python3-serial
fi

if ! id -u fieldcache-sigint >/dev/null 2>&1; then
  useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --user-group fieldcache-sigint
fi
usermod -aG dialout fieldcache-sigint

install -d -m 0755 "$FIELDCACHE_ROOT/app" "$FIELDCACHE_DATA_ROOT"
install -m 0755 "$REPO_ROOT/app/fieldcache_sigint.py" "$FIELDCACHE_ROOT/app/fieldcache_sigint.py"
install -d -m 0700 -o fieldcache-sigint -g fieldcache-sigint "$SIGINT_DIR"
chown -R fieldcache-sigint:fieldcache-sigint "$SIGINT_DIR"

simulate_arg=""
if [[ "$SIGINT_SIMULATE" == "1" ]]; then
  simulate_arg=" --simulate"
fi

cat > /etc/systemd/system/fieldcache-sigint.service <<EOF
[Unit]
Description=Field Cache PortaPack (Sigint)
After=network-online.target
Wants=network-online.target

[Service]
User=fieldcache-sigint
Group=fieldcache-sigint
SupplementaryGroups=dialout
ExecStart=/usr/bin/python3 "$FIELDCACHE_ROOT/app/fieldcache_sigint.py" --data-dir "$FIELDCACHE_DATA_ROOT" --listen 127.0.0.1 --port "$SIGINT_PORT"$simulate_arg
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths="$FIELDCACHE_DATA_ROOT/sigint"
ProtectKernelTunables=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes
DevicePolicy=closed
DeviceAllow=char-ttyACM rw

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable fieldcache-sigint.service
systemctl restart fieldcache-sigint.service
echo "PortaPack (Sigint) service installed; connect the PortaPack under Settings > Sigint > PortaPack."
