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

if [[ "${FIELDCACHE_ALLOW_LEGACY_KA_LITE:-0}" != "1" ]]; then
  echo "KA Lite installation is blocked by default."
  echo "Set FIELDCACHE_ALLOW_LEGACY_KA_LITE=1 in config/fieldcache.env to acknowledge the legacy risk."
  exit 1
fi

echo "KA Lite is a legacy platform with outdated installation requirements."
echo "This script currently records the request but does not attempt a full unattended install on modern Raspberry Pi OS."
echo "Recommended path: use Kolibri unless you specifically need KA Lite compatibility."

install -d -m 0755 /opt/fieldcache/legacy
cat > /opt/fieldcache/legacy/ka-lite-requested.txt <<'EOF'
KA Lite was requested for this Field Cache deployment.
The install was intentionally not automated because KA Lite is no longer actively developed
and its supported Linux installation path depends on legacy tooling that is not reliable on
current Raspberry Pi OS releases.
EOF

echo "Legacy KA Lite request recorded at /opt/fieldcache/legacy/ka-lite-requested.txt"
