#!/usr/bin/env bash
# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.


set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${PREPPERCACHE_ENV_FILE:-$REPO_ROOT/config/preppercache.env}"
# Update the checksums together with these versions.
MAPLIBRE_GL_VERSION="5.17.0"
PMTILES_JS_VERSION="3.2.0"
BASEMAPS_JS_VERSION="5.2.0"
MAPLIBRE_CONTOUR_VERSION="0.2.0"
MAPLIBRE_CONTOUR_URL="https://unpkg.com/maplibre-contour@${MAPLIBRE_CONTOUR_VERSION}/dist/index.min.js"
MAPLIBRE_GL_CSS_URL="https://unpkg.com/maplibre-gl@${MAPLIBRE_GL_VERSION}/dist/maplibre-gl.css"
MAPLIBRE_GL_JS_URL="https://unpkg.com/maplibre-gl@${MAPLIBRE_GL_VERSION}/dist/maplibre-gl.js"
PMTILES_JS_URL="https://unpkg.com/pmtiles@${PMTILES_JS_VERSION}/dist/pmtiles.js"
BASEMAPS_JS_URL="https://unpkg.com/@protomaps/basemaps@${BASEMAPS_JS_VERSION}/dist/basemaps.js"
# The commit pin is the control; GitHub zip archives are not byte-stable.
BASEMAPS_ASSETS_COMMIT="028c18f713baecad011301ff7a69acc39bcc2ae7"
BASEMAPS_ASSETS_ZIP_URL="https://codeload.github.com/protomaps/basemaps-assets/zip/${BASEMAPS_ASSETS_COMMIT}"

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
load_preppercache_env "$ENV_FILE"

install -d -m 0755 "$PREPPERCACHE_MAPS_ROOT"
install -d -m 0755 "$PREPPERCACHE_MAPS_ROOT/vendor"
install -d -m 0755 "$PREPPERCACHE_MAPS_ROOT/vendor/maplibre-contour"
install -d -m 0755 "$PREPPERCACHE_MAPS_ROOT/vendor/maplibre-gl"
install -d -m 0755 "$PREPPERCACHE_MAPS_ROOT/vendor/pmtiles"
install -d -m 0755 "$PREPPERCACHE_MAPS_ROOT/vendor/basemaps"
install -d -m 0755 "$PREPPERCACHE_MAPS_ROOT/assets"
install -d -m 0755 "$PREPPERCACHE_MAP_PMTILES_ROOT"

download_verified_asset() {
  local url="$1"
  local checksum="$2"
  local destination="$3"
  local tmp_file
  tmp_file="$(mktemp)"
  if ! curl -fsSL "$url" -o "$tmp_file"; then
    rm -f "$tmp_file"
    echo "Failed to download map asset from $url" >&2
    exit 1
  fi
  if ! printf '%s  %s\n' "$checksum" "$tmp_file" | sha256sum --check --status; then
    rm -f "$tmp_file"
    echo "SHA-256 checksum mismatch for map asset from $url; installation aborted." >&2
    exit 1
  fi
  if ! install -m 0644 "$tmp_file" "$destination"; then
    rm -f "$tmp_file"
    echo "Failed to install map asset to $destination" >&2
    exit 1
  fi
  rm -f "$tmp_file"
}

download_verified_asset "$MAPLIBRE_GL_CSS_URL" "1dae8925ee5906e442f0fd7028dded2884381b9acd7a780e5270025e09fc7c5e" \
  "$PREPPERCACHE_MAPS_ROOT/vendor/maplibre-gl/maplibre-gl.css"
download_verified_asset "$MAPLIBRE_GL_JS_URL" "fa867333d3d7c2493cba9f3601b2b6b918732e70f39510906acbc0c663d7cdee" \
  "$PREPPERCACHE_MAPS_ROOT/vendor/maplibre-gl/maplibre-gl.js"
download_verified_asset "$PMTILES_JS_URL" "367c19f8936d1d6c1b1820b0dee053f793fc29277655c3e471f5ed4d37b5f045" \
  "$PREPPERCACHE_MAPS_ROOT/vendor/pmtiles/pmtiles.js"
download_verified_asset "$BASEMAPS_JS_URL" "af2cb31f9bd634e3e2719b5619578b769993f6b883cc8974d589ffbfff3bda77" \
  "$PREPPERCACHE_MAPS_ROOT/vendor/basemaps/basemaps.js"

download_verified_asset "$MAPLIBRE_CONTOUR_URL" "1d033eb2af0a08da379126c6c7c0b8f3cf56f21eb4a6d85e3551549e4055f407" \
  "$PREPPERCACHE_MAPS_ROOT/vendor/maplibre-contour/index.min.js"

assets_tmp_dir="$(mktemp -d)"
assets_zip="$(mktemp)"
if ! curl -fsSL "$BASEMAPS_ASSETS_ZIP_URL" -o "$assets_zip"; then
  rm -rf "$assets_tmp_dir"
  rm -f "$assets_zip"
  echo "Failed to download basemaps assets archive from $BASEMAPS_ASSETS_ZIP_URL"
  exit 1
fi

unzip -oq "$assets_zip" -d "$assets_tmp_dir"
rm -f "$assets_zip"
rm -rf "$PREPPERCACHE_MAPS_ROOT/assets/fonts" "$PREPPERCACHE_MAPS_ROOT/assets/sprites"
cp -R "$assets_tmp_dir/basemaps-assets-${BASEMAPS_ASSETS_COMMIT}/fonts" "$PREPPERCACHE_MAPS_ROOT/assets/fonts"
cp -R "$assets_tmp_dir/basemaps-assets-${BASEMAPS_ASSETS_COMMIT}/sprites" "$PREPPERCACHE_MAPS_ROOT/assets/sprites"
rm -rf "$assets_tmp_dir"

cat > "$PREPPERCACHE_MAPS_ROOT/config.json" <<EOF
{
  "pmtilesUrl": "/pmtiles/${PREPPERCACHE_MAP_PMTILES_FILE}",
  "pmtilesFile": "${PREPPERCACHE_MAP_PMTILES_FILE}",
  "flavor": "${PREPPERCACHE_MAP_STYLE_FLAVOR:-light}",
  "language": "${PREPPERCACHE_MAP_LANGUAGE:-en}",
  "defaultLat": ${PREPPERCACHE_MAP_DEFAULT_LAT:-39.8283},
  "defaultLon": ${PREPPERCACHE_MAP_DEFAULT_LON:--98.5795},
  "defaultZoom": ${PREPPERCACHE_MAP_DEFAULT_ZOOM:-4},
  "minZoom": ${PREPPERCACHE_MAP_MIN_ZOOM:-2},
  "maxZoom": ${PREPPERCACHE_MAP_MAX_ZOOM:-20},
  "glyphsUrl": "/maps/assets/fonts/{fontstack}/{range}.pbf",
  "spriteBaseUrl": "/maps/assets/sprites/v4/${PREPPERCACHE_MAP_STYLE_FLAVOR:-light}"
}
EOF

cat > "$PREPPERCACHE_MAPS_ROOT/state.json" <<EOF
{
  "root": "${PREPPERCACHE_MAP_PMTILES_ROOT}",
  "active_file": "${PREPPERCACHE_MAP_PMTILES_FILE}",
  "active_url": "/pmtiles/${PREPPERCACHE_MAP_PMTILES_FILE}",
  "active_exists": false,
  "active_valid": false,
  "active_error": "Local state has not been refreshed by the portal yet.",
  "active_size_bytes": 0,
  "available_files": [],
  "invalid_files": [],
  "flavor": "${PREPPERCACHE_MAP_STYLE_FLAVOR:-light}",
  "language": "${PREPPERCACHE_MAP_LANGUAGE:-en}"
}
EOF

echo "MapLibre assets installed to $PREPPERCACHE_MAPS_ROOT/vendor/maplibre-gl"
echo "PMTiles assets installed to $PREPPERCACHE_MAPS_ROOT/vendor/pmtiles"
echo "Protomaps basemap assets installed to $PREPPERCACHE_MAPS_ROOT/assets"
echo "Offline PMTiles archives should be placed under $PREPPERCACHE_MAP_PMTILES_ROOT"
echo "Current default archive: $PREPPERCACHE_MAP_PMTILES_ROOT/${PREPPERCACHE_MAP_PMTILES_FILE}"
