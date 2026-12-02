#!/usr/bin/env bash
# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Install the offline repeater directory service. SPDX-License-Identifier: MIT

set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${PREPPERCACHE_ENV_FILE:-$REPO_ROOT/config/preppercache.env}"

if [[ $EUID -ne 0 ]]; then
  echo "Please run as root: sudo $0"
  exit 1
fi

source "$REPO_ROOT/scripts/load_env.sh"
load_preppercache_env "$ENV_FILE"

REPEATERS_PORT="${REPEATERS_PORT:-8097}"
REPEATERS_DIR="$PREPPERCACHE_DATA_ROOT/repeaters"

if ! id -u pipboy-repeaters >/dev/null 2>&1; then
  useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --user-group pipboy-repeaters
fi

install -d -m 0755 "$PREPPERCACHE_ROOT/app" "$PREPPERCACHE_DATA_ROOT"
install -m 0755 "$REPO_ROOT/app/pipboy_repeaters.py" "$PREPPERCACHE_ROOT/app/pipboy_repeaters.py"
install -d -m 0700 -o pipboy-repeaters -g pipboy-repeaters "$REPEATERS_DIR"
install -d -m 0700 -o pipboy-repeaters -g pipboy-repeaters "$REPEATERS_DIR/fetch-requests"
chown -R pipboy-repeaters:pipboy-repeaters "$REPEATERS_DIR"

cat > /etc/systemd/system/pipboy-repeaters.service <<EOF
[Unit]
Description=PipBoy-Cache repeater directory
After=network.target

[Service]
User=pipboy-repeaters
Group=pipboy-repeaters
ExecStart=/usr/bin/python3 "$PREPPERCACHE_ROOT/app/pipboy_repeaters.py" --data-dir "$PREPPERCACHE_DATA_ROOT" --listen 127.0.0.1 --port "$REPEATERS_PORT"
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths="$REPEATERS_DIR"
PrivateDevices=yes
IPAddressAllow=localhost
IPAddressDeny=any
ProtectKernelTunables=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes

[Install]
WantedBy=multi-user.target
EOF

# Online source updates run in a separate oneshot unit that may reach the internet (not this machine's
# local services). It starts when the web service drops a request file, or hourly for daily sources that are due.
cat > /etc/systemd/system/pipboy-repeaters-fetch.service <<EOF
[Unit]
Description=PipBoy-Cache repeater online source update
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=pipboy-repeaters
Group=pipboy-repeaters
ExecStart=/usr/bin/python3 "$PREPPERCACHE_ROOT/app/pipboy_repeaters.py" fetch --data-dir "$PREPPERCACHE_DATA_ROOT" --requested --due
TimeoutStartSec=15min
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths="$REPEATERS_DIR"
PrivateDevices=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
IPAddressDeny=localhost 169.254.0.0/16
ProtectKernelTunables=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes
EOF

cat > /etc/systemd/system/pipboy-repeaters-fetch.path <<EOF
[Unit]
Description=PipBoy-Cache repeater update requests

[Path]
PathExistsGlob=$REPEATERS_DIR/fetch-requests/*
Unit=pipboy-repeaters-fetch.service

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/pipboy-repeaters-fetch.timer <<EOF
[Unit]
Description=PipBoy-Cache daily repeater source updates (only sources set to Once a day)

[Timer]
OnCalendar=hourly
RandomizedDelaySec=900
Persistent=true
Unit=pipboy-repeaters-fetch.service

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable pipboy-repeaters.service
systemctl restart pipboy-repeaters.service
systemctl enable --now pipboy-repeaters-fetch.path pipboy-repeaters-fetch.timer
echo "Repeater service installed; import repeater lists under Settings > Comms > Repeaters."
