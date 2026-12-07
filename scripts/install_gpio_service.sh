#!/usr/bin/env bash
# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Based on PrepperCache, Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Install the Raspberry Pi front-panel service. SPDX-License-Identifier: MIT

set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${FIELDCACHE_ENV_FILE:-$REPO_ROOT/config/fieldcache.env}"
source "$REPO_ROOT/scripts/load_env.sh"
load_fieldcache_env "$ENV_FILE"

if ! grep -aq 'Raspberry Pi' /proc/device-tree/model 2>/dev/null; then
  echo "GPIO service requires a Raspberry Pi."
  exit 0
fi

if ! /usr/bin/python3 -c 'import gpiozero, lgpio, luma.oled.device' 2>/dev/null; then
  apt-get install -y python3-gpiozero python3-lgpio python3-luma.oled
fi
install -d -m 0755 "$FIELDCACHE_ROOT/app" "$FIELDCACHE_DATA_ROOT"
install -m 0755 "$REPO_ROOT/app/fieldcache_gpio.py" "$FIELDCACHE_ROOT/app/fieldcache_gpio.py"
cat > /etc/systemd/system/fieldcache-gpio.service <<EOF
[Unit]
Description=Field Cache shutdown button and OLED
After=local-fs.target

[Service]
ExecStart=/usr/bin/python3 "$FIELDCACHE_ROOT/app/fieldcache_gpio.py" --data-dir "$FIELDCACHE_DATA_ROOT"
Environment=GPIOZERO_PIN_FACTORY=lgpio
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable fieldcache-gpio.service
systemctl restart fieldcache-gpio.service
