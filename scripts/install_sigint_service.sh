#!/usr/bin/env bash
# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Install the PortaPack (Sigint) receive-only serial console service. SPDX-License-Identifier: MIT

set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${PREPPERCACHE_ENV_FILE:-$REPO_ROOT/config/preppercache.env}"

if [[ $EUID -ne 0 ]]; then
  echo "Please run as root: sudo $0"
  exit 1
fi

source "$REPO_ROOT/scripts/load_env.sh"
load_preppercache_env "$ENV_FILE"

SIGINT_PORT="${SIGINT_PORT:-8096}"
SIGINT_SIMULATE="${SIGINT_SIMULATE:-0}"
SIGINT_DIR="$PREPPERCACHE_DATA_ROOT/sigint"

if ! /usr/bin/python3 -c 'import serial' 2>/dev/null; then
  apt-get install -y python3-serial
fi

if ! id -u pipboy-sigint >/dev/null 2>&1; then
  useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --user-group pipboy-sigint
fi
usermod -aG dialout pipboy-sigint

install -d -m 0755 "$PREPPERCACHE_ROOT/app" "$PREPPERCACHE_DATA_ROOT"
install -m 0755 "$REPO_ROOT/app/pipboy_sigint.py" "$PREPPERCACHE_ROOT/app/pipboy_sigint.py"
install -d -m 0700 -o pipboy-sigint -g pipboy-sigint "$SIGINT_DIR"
chown -R pipboy-sigint:pipboy-sigint "$SIGINT_DIR"

simulate_arg=""
if [[ "$SIGINT_SIMULATE" == "1" ]]; then
  simulate_arg=" --simulate"
fi

cat > /etc/systemd/system/pipboy-sigint.service <<EOF
[Unit]
Description=PipBoy-Cache PortaPack (Sigint)
After=network-online.target
Wants=network-online.target

[Service]
User=pipboy-sigint
Group=pipboy-sigint
SupplementaryGroups=dialout
ExecStart=/usr/bin/python3 "$PREPPERCACHE_ROOT/app/pipboy_sigint.py" --data-dir "$PREPPERCACHE_DATA_ROOT" --listen 127.0.0.1 --port "$SIGINT_PORT"$simulate_arg
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths="$PREPPERCACHE_DATA_ROOT/sigint"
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
systemctl enable pipboy-sigint.service
systemctl restart pipboy-sigint.service
echo "PortaPack (Sigint) service installed; connect the PortaPack under Settings > Sigint > PortaPack."
