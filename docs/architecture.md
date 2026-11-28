# PipBoy-Cache Architecture Notes

## Goals

- Run on a fresh Raspberry Pi OS Lite install
- Expose an emergency-focused landing page
- Provide quick access to offline knowledge, maps, and system tools
- Keep the install reproducible with shell automation

## Planned Major Components

### 1. Base Operating System

- Raspberry Pi OS Lite
- Regular package updates through `apt`
- Avahi for local hostname discovery
- Optional wireless access point mode for direct client connectivity

### 2. Offline Knowledge

- Kiwix content served from `/library/zims/content`
- `kiwix-serve` as the content server
- Curated ZIM list generated from `catalog/kiwix-categories.yaml`
- Install profiles that scale from essential to comprehensive
- A user-selectable Wikipedia package sourced from `catalog/wikipedia.yaml`

### 3. Offline Maps

PipBoy-Cache extracts offline maps from Protomaps and serves them locally as PMTiles.

Likely implementation options:

- Static map assets with a lightweight browser viewer
- A local tile or vector-map service if we decide regional coverage is worth the storage cost

### 4. Web Experience

- The home page uses the PipBoy-Cache wordmark and five appearances: Terminal / Green (default), Terminal / Amber, Field / Olive, Charcoal / Blue, and Light
- First startup should present a basic configuration page before the normal dashboard experience
- First-start choices should map directly to install-profile flags consumed by the shell installer
- Once setup is marked complete, `/` should show the dashboard instead of the setup flow
- The dashboard stacks cards vertically. Kiwix topic cards cover Gutenberg, Medical & First Aid, Food and Water, Survival & Shelter, Repair, Communication, and Power and Energy. Settings sits at the bottom.
- Top-level quick links: `/kiwix`, `/maps`, `/admin`
- A separate system status section at the bottom for disk usage, temperature, and future battery state
- The settings/admin area should include AP configuration and enablement controls
- The UI should favor plain language for non-technical users and avoid internal terms where a simpler label will work
- Each screen should present one clear decision at a time with one obvious next action
- Technical detail belongs in secondary views, status panels, or documentation rather than the main setup flow
- User-facing PipBoy-Cache screens should keep PipBoy-Cache branding primary. Upstream projects, catalogs, and source ecosystems can be credited in documentation or quiet attribution notes, but section titles and main interaction labels should remain PipBoy-Cache-specific and generic for end users

### 5. Local Portal API

- A lightweight local API persists setup state and exposes live Raspberry Pi status
- The homepage and admin pages use that API to reopen setup preferences and display system metrics
- The same API now exposes a background apply workflow so the web UI can trigger backend scripts directly

### 6. Service Routing

- Nginx serves the main site and static sections
- `/kiwix/` proxies to the local Kiwix service. Library rebuilds apply PipBoy-Cache topic tags so dashboard links open filtered views.
- `/api` proxies to the local portal API
- `/admin` and `/maps` are served as static app sections
- The dedicated Kiwix port serves either the real Kiwix library or a placeholder page if no library is available yet

## Security

Reading content, maps, and first-run setup need no password. Power, storage, Wi-Fi, service, file, and delete actions remain locked until an admin password is set in Settings. The hotspot has no default passphrase and cannot be enabled until a passphrase of 12 to 63 characters is chosen. The root-sourced `config/preppercache.env` is owned by root with mode 600.

MapLibre, PMTiles, and basemaps JavaScript/CSS downloads are verified with SHA-256 before installation. Basemap fonts and sprites are pinned to assets commit `028c18f713baecad011301ff7a69acc39bcc2ae7`; the commit pin controls their source because GitHub zip archives are not byte-stable. Nginx sends `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`, including locations with their own headers.

## Secure connection

The device creates its own certificate authority and a server certificate using
`scripts/manage_tls.sh`. Install the authority certificate on each phone once;
server certificates can then be renewed without updating the phones. Replacing
the authority with `renew-authority` requires installing the new authority on clients.

Private keys (`authority.key`, `server.key`) and certificates (`authority.crt`,
`server.crt`) live in `/etc/preppercache/tls` by default. The public authority
certificate and `authority.json` status live in `/srv/preppercache/tls-public`.
These paths can be changed with `PREPPERCACHE_TLS_DIR` and
`PREPPERCACHE_TLS_PUBLIC_DIR`.

Nginx serves the portal on HTTPS port 443. Port 80 serves only the trust page,
its theme assets, and public authority downloads; other requests redirect to HTTPS.
The `preppercache-tls-renew.timer` runs daily and shortly after boot, checking
certificates and reloading active nginx when renewal changes them. Private keys
are created on the device and never belong in the repository or a backup shared
with others.

## Suggested Install Phases

### Phase 1

- Prepare Raspberry Pi OS
- Install common packages
- Create directories
- Install project placeholders
- Download ZIM content

### Phase 2

- Configure `kiwix-serve` as a systemd service
- Stand up the landing page and reverse proxy
- Build the custom `/admin` and `/maps` experiences

### Phase 3

- Theme admin pages to match the landing page
- Add live system status widgets
- Add maintenance/update scripts

## Assumptions In This Initial Scaffold

- Target device is a Raspberry Pi 4 or Pi 5 with enough storage for large ZIM and map assets
- Install is performed as `root` or with `sudo`
- Internet is available during initial provisioning

## Upstream References

These informed the scaffold and should guide the next integration steps:

- Kiwix `kiwix-serve` documentation
- Raspberry Pi OS package-management guidance

## Terrain companions

Optional raster PMTiles terrain companions use the base map filename under
`<maps_root>/terrain/` and are served at `/pmtiles/terrain/<filename>`. External
installations store the file in the install directory's `terrain` subdirectory
and link it into the maps root. The default source is Mapterhorn's public
`https://download.mapterhorn.com/planet.pmtiles` archive;
`PREPPERCACHE_MAP_TERRAIN_SOURCE` can select a local archive or HTTPS source.
Terrarium-encoded WebP elevation tiles are extracted through zoom 12. Hillshade
and contour lines are drawn in the browser. Credits: Mapterhorn; USGS 3DEP is
public domain, while data for other countries is mostly CC BY.

`GET /api/maps/terrain` lists installed base maps and terrain availability.
`POST /api/maps/terrain` queues companions for the requested `filenames` using
the shared map job, cancellation, and progress state.
`POST /api/maps/terrain/remove` removes selected companions and requires an
admin password. Removing a base map also removes its terrain companion.

## Towers and obstacles companions

Optional GeoJSON companions contain towers and obstacles filtered to each map's
PMTiles header bounds. For `state-arizona.pmtiles`, the companion is
`<maps_root>/overlays/state-arizona.obstacles.geojson`, served at
`/pmtiles/overlays/state-arizona.obstacles.geojson`. The source is the FAA Digital Obstacle File, public domain and refreshed daily by the FAA. The default is
`https://aeronav.faa.gov/Obst_Data/DAILY_DOF_CSV.ZIP`;
`PREPPERCACHE_MAP_OBSTACLES_SOURCE` can override it with an HTTPS URL.
Downloads are capped at 200 MiB and the uncompressed CSV at 1 GiB.

`GET /api/maps/obstacles` lists companions; `POST /api/maps/obstacles` queues
selected base map `filenames` through the shared map job and cancellation state.
`POST /api/maps/obstacles/remove` removes companions and requires an admin
password. Removing a map also removes its obstacles companion. Runtime
`state.json` includes `obstacle_files` and `obstacles_source` from `maps_status()`.


## Power lines companions

For `state-arizona.pmtiles`, power lines are stored in
`<maps_root>/overlays/state-arizona.powerlines.geojson`. The source is U.S.
Electric Power Transmission Lines, U.S. Government / HIFLD, archived with data
as of September 30, 2024, hosted by Esri's U.S. Federal Datasets service.
Only the map's bounding box is requested, in pages. Removing a map also removes
its power lines file. `PREPPERCACHE_MAP_POWERLINES_SOURCE` overrides the HTTPS
source. The `/api/maps/powerlines` catalog and job routes share map job state;
`/api/maps/powerlines/remove` requires an admin password.


## Flood zones companions

For `state-arizona.pmtiles`, flood zones live in
`<maps_root>/overlays/state-arizona.floodzones.geojson`. Files are streamed as
`{"type":"FeatureCollection","features":[...],"count":N}` with a trailing count
so status requests can inspect just the file ends. The source is FEMA's
National Flood Hazard Layer, layer 28 Flood Hazard Zones (U.S. Government).
Only high-risk zones (1% annual chance, including floodways) and moderate-risk
zones (0.2% annual chance) inside the map's bounding box are requested, in pages,
with shapes simplified to about 30 meters. FEMA has not mapped every area; a
place with no zone is not necessarily safe. Removing a map removes its flood
zone file. `PREPPERCACHE_MAP_FLOODZONES_SOURCE` overrides the HTTPS source.
The `/api/maps/floodzones` catalog and job routes share map job state;
`/api/maps/floodzones/remove` requires an admin password.

## Key vault

The portal stores `key-vault.json` and `key-vault-audit.log` in its data directory.
Radio keys and the device's ECDSA P-256 private key use AES-256-GCM encryption
under a random master key. Separate scrypt-derived keys wrap that master key
for the admin password and a one-time recovery code. Recovery rotates the code;
keep the returned code somewhere safe outside the device. Password changes
rewrap the master key. The vault is locked after every restart.

The JSON file and audit log use mode 0600. Public key information and radio key
metadata remain readable while locked. The audit log records actions without
secret values and retains the newest 1,000 entries. This protects keys at rest
against SD card theft, subject to password strength; it cannot erase a key
already loaded into a radio or protect secrets on a compromised running device.
