#!/usr/bin/env bash
# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Install the Meshtastic mesh radio service. SPDX-License-Identifier: MIT

set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${FIELDCACHE_ENV_FILE:-$REPO_ROOT/config/fieldcache.env}"

if [[ $EUID -ne 0 ]]; then
  echo "Please run as root: sudo $0"
  exit 1
fi

source "$REPO_ROOT/scripts/load_env.sh"
load_fieldcache_env "$ENV_FILE"

MESH_PORT="${MESH_PORT:-8095}"
MESH_SIMULATE="${MESH_SIMULATE:-0}"
MESH_DIR="$FIELDCACHE_DATA_ROOT/mesh"

if ! /usr/bin/python3 -c 'import meshtastic' 2>/dev/null; then
  apt-get install -y python3-meshtastic
fi

if ! id -u fieldcache-mesh >/dev/null 2>&1; then
  useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --user-group fieldcache-mesh
fi
usermod -aG dialout fieldcache-mesh

install -d -m 0755 "$FIELDCACHE_ROOT/app" "$FIELDCACHE_DATA_ROOT"
install -m 0755 "$REPO_ROOT/app/fieldcache_mesh.py" "$FIELDCACHE_ROOT/app/fieldcache_mesh.py"
install -d -m 0700 -o fieldcache-mesh -g fieldcache-mesh "$MESH_DIR"
chown -R fieldcache-mesh:fieldcache-mesh "$MESH_DIR"

simulate_arg=""
if [[ "$MESH_SIMULATE" == "1" ]]; then
  simulate_arg=" --simulate"
fi

cat > /etc/systemd/system/fieldcache-mesh.service <<EOF
[Unit]
Description=Field Cache mesh radio (Meshtastic)
After=network-online.target
Wants=network-online.target

[Service]
User=fieldcache-mesh
Group=fieldcache-mesh
SupplementaryGroups=dialout
ExecStart=/usr/bin/python3 "$FIELDCACHE_ROOT/app/fieldcache_mesh.py" --data-dir "$FIELDCACHE_DATA_ROOT" --listen 127.0.0.1 --port "$MESH_PORT"$simulate_arg
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths="$FIELDCACHE_DATA_ROOT/mesh"
ProtectKernelTunables=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes
DevicePolicy=closed
DeviceAllow=char-ttyUSB rw
DeviceAllow=char-ttyACM rw

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable fieldcache-mesh.service
systemctl restart fieldcache-mesh.service
echo "Mesh radio service installed; configure the radio on the Mesh radio page."
