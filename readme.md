# Field Cache

Field Cache is an offline library, map server and radio hub for a Raspberry Pi 4. It serves emergency preparedness, medical, survival and general reference material to phones, tablets and laptops over its own Wi-Fi. Once set up, it needs no internet.

Field Cache is based on [PrepperCache v1.0.1 by A2ThreeD](https://github.com/A2ThreeD/PrepperCache/releases/tag/v1.0.1) and is MIT licensed.

> **New here?** Start with the [quick start](docs/quickstart.md).

> **Renaming in progress.** This project was called PipBoy-Cache, and before that it was PrepperCache. Some file names, service names, default network names and install paths still use the old names (for example `preppercache.local`, `/opt/preppercache` and the `PipBoy-Cache` hotspot). The docs show the values the software actually uses today.

## What it does

- **Offline library.** Kiwix serves Wikipedia, medical references, field manuals, Project Gutenberg and more. Curated sets come in three sizes, and you can add any `.zim` file.
- **Offline maps.** Country and U.S. state maps from Protomaps, with terrain, contours, an MGRS grid, trails, power lines, flood zones and FAA obstacles.
- **Its own Wi-Fi hotspot,** so devices can connect anywhere.
- **HTTPS with no internet,** using a certificate authority the device makes for itself. See the [security guide](docs/security.md).
- **Radios (all optional):**
  - [Meshtastic mesh radio](docs/mesh.md): mesh map, message log and compose box.
  - [HackRF One + PortaPack H4M](docs/sigint.md): status, SD card copies, clock and GPS sync, frequency lists and aircraft (ADS-B) on the map. Receive only.
  - [Baofeng UV-82](docs/handheld.md) and [DM-32UV](docs/dm32.md): read, back up and write channels.
  - [Repeater directory](docs/repeaters.md): your own lists plus free online sources, shown on the map.
  - A key vault for radio encryption keys.
- **Pi accessories:** a [shutdown button and a small OLED status display](docs/gpio.md).

Read [Radio use and the law](docs/radio-legal.md) before programming any radio.

## Documentation

| Guide | What it covers |
| --- | --- |
| [Quick start](docs/quickstart.md) | From a blank SD card to a working unit |
| [Radio use and the law](docs/radio-legal.md) | Licenses, receive-only features and encryption |
| [Security](docs/security.md) | HTTPS, trusting the device's certificate, the key vault |
| [Mesh](docs/mesh.md) | Meshtastic radio setup and the Check radio button |
| [Sigint](docs/sigint.md) | PortaPack setup, SD card browser, aircraft |
| [Handheld](docs/handheld.md) | Baofeng UV-82 read, backup, templates and writing |
| [DM-32UV](docs/dm32.md) | Baofeng DM-32UV codeplug read and analog writing |
| [Repeaters](docs/repeaters.md) | Importing lists, online sources and the map layer |
| [GPIO](docs/gpio.md) | Wiring the shutdown button and OLED |
| [Branding](docs/branding.md) | Appearances, colors and contrast rules |
| [Architecture](docs/architecture.md) | How the services fit together |
| [Release checklist](docs/release-checklist.md) | Validating a fresh install or a release |

## Tested hardware

| Part | Tested with |
| --- | --- |
| Computer | Raspberry Pi 4 on Raspberry Pi OS Lite (64-bit); Debian 13 for development |
| Mesh radio | M5Stack Cardputer ADV + Cap LoRa-1262, stock Meshtastic firmware |
| SDR | HackRF One + PortaPack H4M, Mayhem v2.4.0 |
| Handhelds | Baofeng UV-82 (firmware N822413), Baofeng DM-32UV (firmware DM32.NRFB.01.050), CH340 programming cable |

Other versions may work but haven't been tested. Reports are welcome; see [contributing](CONTRIBUTING.md).

## Install

The [quick start](docs/quickstart.md) covers the short version. The details follow.

### Prepare a Raspberry Pi 4

You need a Raspberry Pi 4, a reliable power supply, an Ethernet connection or Wi-Fi credentials, and a quality microSD card. Use a **128 GB or larger** card for the base system and starter library. Choose **256 GB or larger** if you plan to add larger Wikipedia editions, regional maps or comprehensive ZIM collections.

#### 1. Write the operating-system card

1. Install and open [Raspberry Pi Imager](https://www.raspberrypi.com/software/).
2. Select **Raspberry Pi 4**, then select **Raspberry Pi OS Lite (64-bit)** as the operating system.
3. Select the intended microSD card as storage. **Writing the image permanently erases all data on that card.** Confirm the selected capacity and name before continuing.
4. Open the Imager customization settings and set:
   - A username and strong password
   - Hostname: `preppercache`
   - Your Wi-Fi network, password and wireless country (if not using Ethernet)
   - **Enable SSH** so the Pi can be configured remotely
5. Write the card, eject it cleanly, insert it into the Pi, connect networking and power it on.

For the first installation, Ethernet is recommended: the installer downloads system packages and optional offline content.

#### 2. Connect to the Pi

Wait a few minutes for the first boot, then from another computer on the same network run:

```bash
ssh <your-username>@preppercache.local
```

If `preppercache.local` does not resolve, find the Pi's address in your router's connected-device list and use `ssh <your-username>@<pi-ip>` instead.

#### 3. Update the operating system

Update the new system and reboot so any kernel or firmware update is active:

```bash
sudo apt update
sudo apt full-upgrade -y
sudo apt install -y git
sudo reboot
```

Reconnect with SSH after the Pi has restarted.

#### 4. Clone and install

```bash
git clone https://github.com/emahnken/PipBoy-Cache.git PipBoy-Cache
cd PipBoy-Cache
sudo ./scripts/install_preppercache.sh
```

The installer sets up the web portal, Kiwix, maps, Nginx with HTTPS, and the services for the optional radios and GPIO accessories. Radios stay off until you turn them on in Settings. The install paths are `/opt/preppercache` and `/srv/preppercache`.

#### 5. Complete setup

Open `http://preppercache.local/` or use the Raspberry Pi's IP address. Select **Complete Setup** to download the offline library. After setup, open **Settings → Maps** to select and download maps.

The ZIM library is stored at `/library/zims/content`. Large libraries can take considerable time and storage; keep the Pi powered and connected to the network until the download finishes. If a download fails, Field Cache reports the failed file, continues with the remaining content and finishes the installation. Run the download again to retry; incomplete downloads are kept in `.preppercache-download-tmp` in the destination directory. Field Cache downloads up to three ZIM files at a time by default. Set `PREPPERCACHE_ZIM_DOWNLOAD_JOBS` to `1`, `2` or `3` in `config/preppercache.env`. Existing ZIM files remain available during a refresh, which downloads a fresh copy before replacing them and therefore needs extra time and free space.

While setup runs, **Settings → Content** shows the current step and download progress. A status panel at the bottom of each page follows active setup, content and map jobs as you navigate. It links to job details and hides when there is nothing to show.

Field Cache checks for interrupted content jobs at startup and once a minute. It resumes from the interrupted step and reuses partial downloads. Temporary network failures get up to three automatic retries. If a download still needs attention, use **Settings → Content → Resume Content Download**.

### Content

In **Settings → Content**, the highlighted button shows the current base set: **Essential**, **Standard** or **Comprehensive**. Select another to review its contents and space needs. Larger sets keep existing ZIMs. Switching to a smaller set needs explicit confirmation and permanently removes ZIMs outside that set from the local library and mounted library drives. Field Cache checks that the smaller set is complete first.

- **Update Content Now** checks the configured mirror and downloads newer editions alongside your existing files. **Update Schedule** turns on weekly updates; it's off by default.
- **Check Online Catalog** browses the selected ZIM mirror. Debian is the default; the official Kiwix mirror and Dotsrc are also offered.
- **Upload ZIM Files** (in **Content** or **Files**) copies your own `.zim` files to the selected content drive and rebuilds the library. Keep the page open until copying finishes. Existing files with the same name are kept.
- If Kiwix rejects a ZIM, open **Details** on the error to see the Content Log, which names the file. A rebuild indexes the readable archives and leaves rejected files on disk. If Kiwix can't index any archive, the previous library index is kept.

`catalog/kiwix-categories.yaml` is the source of truth for the curated sets. The manifest in `config/kiwix-zim-urls.txt` is built from it using `PREPPERCACHE_ZIM_PROFILE`, and the Wikipedia edition comes from `PREPPERCACHE_WIKIPEDIA_OPTION` and `catalog/wikipedia.yaml`. Set `PREPPERCACHE_ZIM_MODE=quick-test` for a small validation download.

### Maps

Field Cache extracts regions from a larger Protomaps basemap and installs them for offline use. MapLibre renders the local archives through Nginx. In the viewer, **Choose a map** opens a region or individual map, and **Go to coordinates** jumps to a latitude, longitude and zoom level.

1. The base installer installs the Protomaps `pmtiles` CLI on 64-bit Raspberry Pi OS and Debian AMD64 and checks its checksum. For a manual install, download the [Protomaps `pmtiles` CLI](https://github.com/protomaps/go-pmtiles/releases) for your OS and architecture and run `sudo install -m 0755 pmtiles /usr/local/bin/pmtiles`.
2. Field Cache finds a recent [Protomaps daily build](https://maps.protomaps.com/builds/) automatically. To use your own source or pin a build, set `PREPPERCACHE_MAP_BUILD_SOURCE` in `config/preppercache.env` to an absolute path to a local archive (for example `/library/sources/planet.pmtiles`) or a dated HTTPS URL from Protomaps Builds. Keep a local source outside the installed maps folder so it stays out of the map picker. The source must be a clustered PMTiles v3 MVT archive with Protomaps basemap layers. A remote source needs an internet connection and an HTTPS server that supports byte-range requests.

For country maps, open **Settings → Maps → Available Countries**. Filter by country name or ISO code, or use a quick-pick bundle. The picker shows the estimated download size and free space. **Install Selected** extracts one country at a time through zoom 15, skips countries already installed, and leaves existing maps in place. **Map Jobs** shows progress and can cancel the current extract and the rest of the queue. Country coverage uses bounding boxes, which can include neighboring areas.

For U.S. state bundles, open **Settings → Maps → U.S. Regions**. Field Cache extracts each state in the selected regions with `pmtiles extract --region`, using bundled [2025 Census Bureau cartographic state boundaries](https://www.census.gov/geographies/mapping-files/2025/geo/carto-boundary-file.html) at 1:5,000,000 scale. Selecting a region in the viewer fits its combined bounds and shows every installed state in it. Size figures are rough planning estimates. Remove maps from **Manage Installed Maps**.

This workflow extracts existing vector tiles. Generating tiles from raw OSM extracts, GeoJSON or imagery needs a separate tile-building tool and a compatible map style.

### Wi-Fi hotspot

Under **Settings → Wi-Fi**, edit the network name and passphrase, then use **Save Config** to store the settings or **Apply Config** to apply them. Network and DHCP options are under **Advanced Settings**. The default network name is `PipBoy-Cache`. The hotspot has no default passphrase and can't be turned on until you choose one of 12 to 63 characters, in Settings or `config/preppercache.env`. Once connected, open `http://10.10.10.10`. The hotspot uses `10.10.10.0/24` and assigns addresses from `10.10.10.50` through `10.10.10.150`.

### Admin password and HTTPS

Reading content, viewing maps and first-run setup need no password. Power, storage, Wi-Fi, service, file, radio and delete actions are locked until an admin password is set in **Settings → System → Admin Access**. Settings asks for the password without a username. **Admin Access** also changes the password or signs out.

Set and enter the password over HTTPS. Field Cache creates its own certificate authority; trust it on each device as described in the [security guide](docs/security.md).

If you forget the password, an administrator with shell access can delete `admin-password.json` from the data directory (by default `/srv/preppercache/data`) and restart `preppercache-portal.service`. Administrative actions stay locked until a new password is set.

### Updating and troubleshooting

- To apply interface updates without restarting services, run `sudo bash scripts/install_web_pages.sh` from the checkout. After active content or map jobs finish, run `sudo ./scripts/install_portal_service.sh` to apply backend changes.
- **Settings → System → Export Troubleshooting Logs** downloads recent setup, content and map logs. Review the file before sharing it.
- Settings tabs have direct links such as `/admin/#content` and `/admin/#maps`.
- **Settings → About** shows the installed version, web update date, license and project credits.

### Moving an existing offline library

For an in-place cutover, back up the current configuration, library index and service definitions first. Existing ZIM and PMTiles archives can be reused without downloading them again: set their locations in `config/preppercache.env` before starting the new services. Rebuild the Kiwix index to regenerate category tags, and check that all map archives appear in Settings. The old stack and Field Cache can't serve the same ports at once, so cut over after all active jobs finish.

## Appearance

Field Cache defaults to **Terminal / Green**. Choose **Terminal / Green**, **Terminal / Amber**, **Field / Olive**, **Charcoal / Blue** or **Light** under **Appearance** at the top right of **Settings**. See the [branding guide](docs/branding.md) for the palette and styling rules.

## Repository layout

| Path | Contents |
| --- | --- |
| `app/` | Python services: the portal API (`preppercache_portal.py`), key vault, GPIO, and the mesh, sigint, handheld (UV-82 and DM-32UV) and repeater services |
| `scripts/` | Installers and maintenance scripts. `install_preppercache.sh` is the top-level installer; `bootstrap_pi.sh` prepares a clean Pi; `check.sh` runs the checks |
| `web/` | The home page, Settings (`web/admin/`), the map viewer (`web/maps/`), the mesh page, the certificate trust page and the Kiwix skin |
| `catalog/` | Curated ZIM catalog, Wikipedia options and map region data |
| `config/` | `preppercache.env.example` and other settings templates |
| `tests/` | Unit tests for the portal and every service |
| `docs/` | The guides listed above |
| `instructions.md` | The original project's design brief |

The project develops in a Debian 13 container before moving to the Raspberry Pi. The default data drive label is `PIPBOY-DATA`.

## Validation

Run `scripts/check.sh` before sending changes; GitHub runs the same checks on every pull request. Use the [release checklist](docs/release-checklist.md) when validating a fresh install or preparing a release.

## Third-party credits

- Original project: [PrepperCache by A2ThreeD](https://github.com/A2ThreeD/PrepperCache), MIT License.
- Country bounds, bundles and size estimates are based on the [PrepperPi catalog](https://github.com/jmarler/prepperpi/blob/998a8f1c0beed00975b539c16acfeddd90f61c3a/services/prepperpi-tiles/regions.json), published under [MIT-0](https://github.com/jmarler/prepperpi/blob/998a8f1c0beed00975b539c16acfeddd90f61c3a/LICENSE). Field Cache bundles it for offline use, clips Antarctica's south bound to Web Mercator's limit, and extends United States coverage beyond the continental archive.
- Map data: [Protomaps](https://protomaps.com/) and OpenStreetMap contributors. Repeater search results: "Data courtesy of RepeaterBook.com" when used with your own token.
- Library content comes from [Kiwix](https://kiwix.org/) and each ZIM's publisher, under their own licenses.

## License

Field Cache's original code and documentation are available under the [MIT License](LICENSE). Third-party software, datasets and downloaded content keep their own licenses.

Field Cache is an independent project. It isn't affiliated with or endorsed by A2ThreeD, Kiwix, Meshtastic, Great Scott Gadgets, the Mayhem firmware project, Baofeng or RepeaterBook.
