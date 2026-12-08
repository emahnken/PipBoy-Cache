# Changelog

Field Cache is based on [PrepperCache v1.0.1](https://github.com/A2ThreeD/PrepperCache/releases/tag/v1.0.1). This file lists what Field Cache adds on top of it.

## Unreleased

### Library
- The Essential library now includes the Ham Radio Technician Exam study guide: lessons, all 409 pool questions, and a practice exam. It downloads from the Field Cache manuals release on GitHub.

## v2.0.0 (December 7, 2026)

The first Field Cache release. Existing PrepperCache and PipBoy-Cache devices must run the migration script to move to the new names; see the [migration guide](docs/migrating.md).

### Renamed to Field Cache

- Updated product text, install paths, service and account names, settings, modules, and download names. New installs use `fieldcache.local`, the `Field-Cache` hotspot, and the `FIELD-CACHE` drive label.
- Added `scripts/migrate_to_fieldcache.sh` to move existing devices to the new names with a backup and dry-run option. See the [migration guide](docs/migrating.md).
- Copyright notices now name Field Cache contributors. Files that come from PrepperCache, and the license, still carry the original A2ThreeD notice.

### Library
- Field manuals sorted into the library's topics and home page categories.
- Kiwix pages follow the selected appearance. PDFs blocked by Chrome now open.

### Maps
- Terrain: hillshade, contour lines and an MGRS grid.
- Towers, river direction arrows, clearer buildings, trails, power lines and FEMA flood zones.
- Aircraft (ADS-B from the PortaPack), mesh nodes and repeaters as map layers. Layers gray out with a note when their radio is off or not connected.

### Security
- Power, storage, Wi-Fi, file, radio and delete actions are locked until an admin password is set.
- The hotspot no longer has a default passphrase.
- HTTPS with a certificate authority the device makes for itself, and a `/trust/` page for installing it on phones and computers.
- An encrypted key vault for radio encryption keys, with a recovery code and a device key pair.

### Radios
- **Comms tab** in Settings with Radio, Mesh, Repeaters, Handheld and Security views.
- **Mesh:** Meshtastic radio support (tested with an M5Stack Cardputer ADV): mesh map, message log, compose box, node filters and Dashboard status. A Check radio button and an automatic check catch a radio link that has silently died.
- **Sigint:** PortaPack H4M support (receive only): status, SD card browser, clock and GPS sync, frequency lists and ADS-B import.
- **Repeaters:** a directory from your own files, free online sources (OpenStreetMap, BrandMeister, RadioID.net), RepeaterBook search with your own token, and CHIRP export.
- **Baofeng UV-82:** read, back up, channel templates, writing, radio settings and a U.S. rules check for transmit channels.
- **Baofeng DM-32UV:** codeplug read and backup, writing analog channels and zones, radio settings, and export from UV-82 templates.

### Appearance
- Five appearances: Terminal / Green (default), Terminal / Amber, Field / Olive, Charcoal / Blue and Light.

### Documentation
- Quick start, radio legal notice, contributing guide, security policy and this changelog.
- Guides for mesh, sigint, handheld, DM-32UV, repeaters, security and GPIO.
