# Sigint (PortaPack H4M + Mayhem)

Status: in development, built against the simulator; first tested on a real
PortaPack H4M (Mayhem v2.4.0) on December 1, 2026.

Field Cache will work with a HackRF One + PortaPack H4M running the Mayhem
firmware, connected to the server by USB. The PortaPack stays a normal handheld:
everything it does on its own keeps working. Field Cache adds a status view,
an SD card browser that copies captures and recordings into Field Cache, clock
and GPS sync, and frequency list management.

**Receive only.** Field Cache never makes the PortaPack transmit. It only
sends commands from a fixed allowlist (below); anything that could start a
transmitter, change firmware, or write device memory is refused by the service,
not just hidden in the page.

## Link: Mayhem USB serial console

With the PortaPack in normal mode (not HackRF mode) and plugged into the server,
Mayhem exposes a ChibiOS shell over USB serial (CDC). On Linux it is expected to
appear as `/dev/ttyACM*` (to confirm on real hardware). Commands are text lines;
output ends with the `ch>` prompt. Commands vary by firmware version, so the
service runs `help` after connecting and only offers features the device lists.

Reference: [Mayhem wiki, USB Serial Console](https://github.com/portapack-mayhem/mayhem-firmware/wiki/USB-Serial-Console).

### Console dialect (from the Mayhem `next` branch source)

The service keeps all of this in one class, so differences found on hardware
are fixed in one place. The simulator speaks exactly this dialect.

- Send `command args\r\n`; output lines end in `\r\n`; the reply is complete
  when the prompt `ch> ` appears (confirmed on Mayhem v2.4.0).
- **Lines are at most 56 characters** (`MAX_LINE_LENGTH`, the line ending not
  counted). A longer line can freeze the PortaPack (see "Line length and
  writing files" below), so `check_command` refuses it. Paths the service sends
  are therefore at most 47 characters (56 minus `filesize `).
- Paths are absolute (`/CAPTURES/x.C16`); spaces are allowed (the shell joins
  arguments with single spaces).
- `ls <dir>` prints one line per entry: `name/` for a folder, `name` for a file.
  No sizes, no `ok`. `filesize <path>` prints the size then `ok`.
- `fopen <path>` prints `ok` (or `file already open`). **It creates the file if
  missing**, so the service checks `filesize` first when reading. `fopen` cannot
  create folders. **fopen leaves the position at the end of the file** (`ftell`
  right after it prints the file size, and `frb` returns no data), so every
  reader and writer must `fseek` first: copies use `fseek 0`, the ADS-B import
  `fseek <offset>`, frequency list uploads `fseek 0` then `ftruncate`.
  `fseek <n>`, `fclose`, `ftruncate` print `ok`; without an open file:
  `no open file`.
- `frb <n>` writes exactly n raw bytes, then `\r\nok\r\n` (no `ok` on a short
  read). `fread <n>` is the hex fallback (62-byte chunks, one per line, then `ok`).
- `fwrite <HEX>` writes bytes at the current position: one argument of
  uppercase hex digits (`0-9`, `A-F`) of even length, then `ok`; odd length or
  any other character prints `usage: fwrite 0123456789ABCDEF`, no open file
  prints `no open file` (Mayhem v2.4.0 `cmd_sd_write`). The service sends 24
  bytes per line (`FWRITE_CHUNK`: `fwrite ` plus 48 hex digits, 55 characters).
- `fwb <n>` prints `send <n> bytes\r\n` and then **freezes the PortaPack** as
  soon as the raw data arrives. It is not on the allowlist and is never sent.
- `crc32 <path>` prints `CRC32: 0x%08X`. It is **CRC-32/BZIP2** (polynomial
  0x04C11DB7, init 0xFFFFFFFF, not reflected, final XOR 0xFFFFFFFF; check value
  of `123456789` is 0xFC891918), **not** the zlib CRC-32. The service computes it
  with `mayhem_crc32`. Before asking for `crc32`, a copy checks `filesize` again:
  if the file grew (an app such as ADS-B is still appending to it), the job
  fails with "The file changed while it was being copied ..." instead of a CRC
  mismatch, and the partial copy is deleted.
- `rtcget` prints `Current time: YYYY-MM-DD HH:MM:SS`; `rtcset Y M D h m s`
  prints `ok`.
- `sysinfo` prints lines including `uptime: ...`. The firmware version is read
  from `info` only if `help` lists it, else reported as null.
- `screenshot` prints `generated <path>`.
- `mkdir <path>` creates a folder. Its reply is not yet observed on hardware:
  the service treats a line `ok` as success and an `Error calling ...` line as
  failure, and confirms either way with `ls /`. The simulator prints `ok`, or
  `Error calling f_mkdir: 8 Exist` / `5 No path`.
- `gotgps <lat> <lon> [alt] [speed] [satinuse]` prints `ok`.
- File errors print `Error calling ...: <code> <text>`.

Confirmed on a real PortaPack H4M running Mayhem v2.4.0 on December 1, 2026:

- The `fopen` position (end of the file, `fseek` first), the `frb` framing
  (exactly n raw bytes, then `\r\nok\r\nch> `) and the `crc32` variant
  (CRC-32/BZIP2) above.
- `help` lists: help exit info systime reboot dfu hackrf sd_over_usb flash
  screenshot screenframe screenframeshort write_memory read_memory button touch
  keyboard ls unlink mkdir filesize fopen fseek fclose ftruncate fsync ftell
  fread frb fwrite fwb crc32 rtcget rtcset cpld_info cpld_read cpld_write
  accessibility_readall accessibility_readcurr applist appstart gotgps
  gotorientation gotenv gotlight sysinfo radioinfo pmemreset settingsreset
  sendpocsag asyncmsg setfreq getres getflash getdevtype notif. So `info`,
  `systime`, `fread`, `ftell` and `mkdir` exist (the service still uses only
  its allowlist). `info` reports the firmware version as v2.4.0.
- `rtcset` works.
- A fresh SD card may have no `/FREQMAN` folder, and `fopen` cannot create
  it, so the service creates it with `mkdir /FREQMAN` before the first upload
  (see `POST /freqman`).

### Line length and writing files (measured December 1, 2026)

On a real PortaPack H4M running Mayhem v2.4.0:

- `fwb N` replied `send N bytes`; as soon as the raw data was sent, the
  PortaPack locked up completely (screen frozen, the USB console stopped
  reading, a power cycle was needed). This happened 3 times, with `\r\n` and
  with bare `\r` line endings. The service never sends `fwb`.
- `fwrite <HEX>` works: 79 bytes written as 24-byte chunks (lines of 55
  characters: `fwrite ` plus 48 hex digits) read back identical, and `crc32`
  matched.
- A longer `fwrite` line (87 characters or more) locked the PortaPack up the
  same way. So any console line that is too long is dangerous; lines of up to
  55 characters are known good. The service refuses every line longer than 56
  characters (`MAX_LINE_LENGTH`), whatever the command.

The simulator behaves the same way: `fwb` data, or any received line longer
than 64 characters, locks it up (it stops answering until it is recreated), so
a test catches a service that sends either.

## Service API (127.0.0.1:8096, JSON)

The portal exposes the same paths under `/api/sigint` for a signed-in admin.
Errors are `{"error": "<plain sentence>"}`. Request bodies above 128 KB get 413.

- `GET /status` -> `{"enabled", "simulate", "connected", "serial_port"
  (setting), "device" (path in use or null), "firmware_version" | null,
  "uptime" (text or null), "device_time" ("YYYY-MM-DD HH:MM:SS" or null),
  "server_time" (same format, server local time), "commands" (allowlisted
  commands the device reported in `help`), "last_error", "last_connect" (epoch
  or null), "busy" (a copy or upload is running)}`
- `GET /settings` -> `{"enabled": false, "serial_port": "auto"}` (defaults).
  `POST /settings` with any subset -> full settings; 400 for unknown keys or bad
  values (`serial_port` is `auto` or a path starting with `/dev/`). A change
  to `enabled` or `serial_port` reconnects. `auto` picks the first `/dev/ttyACM*` whose USB vendor is
  `1d50` (HackRF / OpenMoko), else the first `/dev/ttyACM*`.
- `POST /clock/sync` -> sets the device clock to the server's local time, then
  returns the status. 503 when not connected.
- `GET /files?path=/CAPTURES` -> `{"path", "entries": [{"name", "type":
  "dir"|"file", "size": int|null}]}`, folders first, then names A-Z; sizes
  from `filesize` for at most 200 files. `path` must be `/` or start with `/`,
  no `..`, no control characters, at most 200 characters; else 400. Default `/`.
- `POST /copy` with `{"path"}` (a file) -> `{"job": {...}}` and starts a
  background copy into `$FIELDCACHE_DATA_ROOT/sigint/copies/<same path>`.
  409 when another job runs; 404 when the file does not exist; 503 when not
  connected. Read with `fseek 0` and `frb` in 4,096-byte blocks, check that
  `filesize` did not change, then compare `crc32` (CRC-32/BZIP2) with the local
  file; a changed file or a mismatch fails the job and deletes the partial copy.
- `GET /job` -> `{"job": {"id", "kind": "copy"|"upload", "path", "state":
  "running"|"done"|"failed"|"canceled", "bytes_done", "bytes_total", "error",
  "started", "finished"} | null}` (the latest job).
- `POST /job/cancel` -> `{"job": {...}}`; 409 when nothing is running.
- `GET /copies` -> `{"copies": [{"path", "size", "time"}]}` (newest first).
- `GET /copies/download?path=<copy path>` -> the file as
  `application/octet-stream` with `Content-Disposition: attachment`.
- `POST /copies/delete` with `{"path"}` -> `{"copies": [...]}` (deletes the local
  copy only, never anything on the PortaPack).
- `GET /freqman` -> `{"files": [{"name", "size"}]}` (from `/FREQMAN`;
  `{"files": []}` when the folder does not exist).
- `POST /freqman` with `{"name", "text"}` -> `{"files": [...]}`. `name` is 1-32
  letters, digits, `_` or `-` (saved as `/FREQMAN/<name>.TXT`); `text` is at
  most 64 KB of printable ASCII lines. First `ls /`: if it does not list a
  `FREQMAN` folder, the service sends `mkdir /FREQMAN` once and runs `ls /`
  again; if the folder is still missing the upload fails with 502 "The
  PortaPack could not create the FREQMAN folder." (503 if the firmware does not
  list `mkdir` in `help`). Then written with `fopen`, `fseek 0`, `ftruncate`,
  `fwrite` (24 bytes per line), `fclose`, then checked: `filesize` must equal
  the list's length and `crc32` must match it; otherwise the upload fails with
  502 "The frequency list did not save correctly on the PortaPack. Try
  again." Later uploads find the folder and never send `mkdir`.
- Paths longer than 47 characters (`/files`, `/copy`) get 400 "That path is
  too long for the PortaPack console (at most 47 characters)." Listings still
  work; a file whose full path is too long is listed with `size: null`.
- `POST /gps` with `{"source": "mesh"|"manual", "lat", "lon", "alt"?}`
  -> `{"sent": {"lat", "lon", "alt"}}`. `mesh` reads the mesh radio's own
  position from the mesh service (`GET http://127.0.0.1:8095/nodes`, the node
  with `is_local`; 409 when it has no position, 502 when the mesh service is
  down); `manual` uses the given numbers (lat -90..90, lon -180..180).
- `POST /screenshot` -> `{"path": "/SCREENSHOTS/SCR_0001.PNG"}`.

## Parts

```
 PortaPack H4M (Mayhem) --USB serial--> fieldcache-sigint service
                                         |  allowlisted commands only
                                         |  HTTP on 127.0.0.1:8096 (local only)
 browser --HTTPS--> nginx --/api/--> portal --admin check--> /api/sigint/* proxied
```

1. **`app/fieldcache_sigint.py`** (new service, `fieldcache-sigint.service`): holds the
   one serial connection (Debian `python3-serial`), reconnects with backoff,
   serializes commands, and enforces the allowlist. Own unprivileged user in the
   `dialout` group. `--simulate` fakes a PortaPack for development;
   `--simulate-no-freqman` (only with `--simulate`) gives the simulated SD card
   no `/FREQMAN` folder, like a fresh card.
2. **Portal routes**: `/api/sigint/*` forwarded only for a signed-in admin, the
   same way as `/api/mesh/*`.
3. **Settings → Sigint → PortaPack** (`web/admin/sigint-portapack.js`), using the
   same module contract as the Comms views (`window.FieldCacheSigint.portapack =
   { show, hide }`).
4. **Installer** `scripts/install_sigint_service.sh`.

## First version features

| Feature | Console commands used |
|---|---|
| Status: connected, firmware, uptime, device clock | `help`, `sysinfo`, `rtcget` |
| Set the PortaPack clock from the server | `rtcset` |
| SD card browser for `CAPTURES`, `AUDIO`, `LOGS`, `SCREENSHOTS`, `FREQMAN`, `APRS`, `ADSB` | `ls`, `filesize` |
| Copy a file from the SD card into Field Cache, verified by CRC32 | `filesize`, `fopen`, `fseek`, `frb`, `fclose`, `crc32` |
| Upload frequency lists (`FREQMAN/*.TXT`), verified by size and CRC32 | `ls`, `mkdir /FREQMAN` (only when the folder is missing), `fopen`, `fseek`, `ftruncate`, `fwrite`, `fclose`, `filesize`, `crc32` |
| Send the mesh radio's GPS position (or typed coordinates) to the PortaPack | `gotgps` |
| Take a screenshot (saved to the SD card, then copied) | `screenshot` |

## Refused commands

The allowlist is: `help`, `info`, `sysinfo`, `rtcget`, `rtcset`, `ls`,
`filesize`, `fopen`, `fseek`, `fclose`, `frb`, `fwrite`, `ftruncate`, `crc32`,
`gotgps`, `screenshot`, `mkdir` (only as `mkdir /FREQMAN`). Every line must be
at most 56 characters. `fwrite` must be followed by exactly one even-length
argument of uppercase hex digits; `fwrite` and `ftruncate` run only while the
open file is under `/FREQMAN/`.

The service rejects these no matter what the page sends:

- Raw binary writes: `fwb` (it freezes the PortaPack).

- Transmit: `sendpocsag`; `appstart` (any app could be a transmitter); `touch`,
  `button`, `keyboard` (they can drive the screen into a transmit app).
- Firmware and memory: `flash`, `dfu`, `hackrf`, `sd_over_usb`, `cpld_write`,
  `write_memory`, `read_memory`.
- Resets: `pmemreset`, `settingsreset`, `reboot`.
- Deleting or truncating anything outside `FREQMAN` uploads: `unlink`,
  `ftruncate` (used only internally when replacing a frequency list).
- Creating folders: `mkdir` is allowed only as the exact line `mkdir /FREQMAN`
  (no other path, no extra spaces), sent only by a frequency list upload when
  the folder is missing.

Remote screen control (live screen and buttons) may come later as a separate,
off-by-default feature with its own warning; it is not part of the first version.

## Stored data

- `$FIELDCACHE_DATA_ROOT/sigint/settings.json` (mode 0600): `enabled`
  (default false), `serial_port` (default `auto`).
- Copied files: `$FIELDCACHE_DATA_ROOT/sigint/copies/`, mirroring the SD card
  paths, downloadable from the PortaPack page.

## Legal notes (United States)

- Receiving is generally lawful, but the Electronic Communications Privacy Act
  forbids intercepting certain communications (for example cellular calls) and
  disclosing or using intercepted contents. Decrypting encrypted traffic is not
  allowed. Users are responsible for what they record.
- Transmitting requires the right license for the frequency; Field Cache does
  not transmit.

## Testing

- The Proxmox test container has no USB passthrough. Either pass the
  PortaPack's USB device through to the container (done by hand on the Proxmox
  host), or test on the Raspberry Pi.
- The simulator covers the page, portal and allowlist without hardware.

## Open questions

- Exact device node on the H4M: confirm on hardware (the `frb` framing, the
  `ch> ` prompt and `fwrite` were confirmed on Mayhem v2.4.0; `fwb` freezes it).
- The exact line length between 56 and 87 characters at which the console
  breaks is unknown; the service sends at most 55 itself.

## Frequency reference (Settings → Sigint → Frequencies)

Data: `web/admin/sigint-frequencies.json` (United States). Each entry has the
frequency, mode, bandwidth, use case, the Mayhem app that receives it, the map
layer it can feed, and a status (`active`, `inactive` for retired satellites,
`varies`). The page draws a spectrum chart (log scale for the full 1 MHz to
6 GHz range, linear zooms for crowded bands), lists use cases by map layer, and
saves chosen frequencies to the PortaPack as a FREQMAN list
(`f=<Hz>,d=<name up to 30 characters>`).

Facts checked on December 1, 2026:

- NOAA-15, -18 and -19 were decommissioned between June and August 2025, so
  there are no more NOAA APT weather pictures on 137 MHz. They stay in the data
  as retired entries.
- Meteor-M N2-3 and N2-4 still send LRPT images on 137.1 or 137.9 MHz (the
  operator switches channels without notice).
- Mayhem receive apps: ADS-B, ACARS, AIS Boats, APRS RX, Radiosonde, NOAA,
  Meteor, WeFax, Weather, Looking Glass.

### Antennas

The same file lists the antenna kit in `antennas`: each entry has `id`, `name`,
`kind` (`antenna` or `amplifier`), `picture` (`blade`, `whip-coil`,
`mag-tall`, `telescopic`, `lna`; drawn as inline SVG), `ranges`
(`[[low_mhz, high_mhz], ...]`), `gain_dbi` or `gain_db` (as advertised),
`connector`, `prefer`, `looks_like`, `best_for` and `tips`. Frequencies can add
`lna: true` (weak signal) and `antenna_note`.

`antennaFor(entry, data)` (exported on `window.FieldCacheSigint.frequencies`) picks
the antenna for a frequency: among `kind: "antenna"` entries whose ranges cover
it, the lowest `prefer` wins; if none covers it, `antenna_fallback` is used and
marked below its rated range. The details panel shows the result with a picture (for a band, the pick for its middle frequency, noted when it covers only part of the band), and the
Antennas card (below the spectrum chart) lists each antenna with its picture and the frequencies it is
suggested for.

Kit as of December 1, 2026: 2.4/5/5.8 GHz blade, 5 dBi 40-860 MHz whip,
35 dBi and 12 dBi 700-2700 MHz antennas, 40 MHz-6 GHz telescopic, and a 20 dB
50 MHz-6 GHz LNA. The large dBi figures are advertising; antennas that size
give roughly 3 to 6 dBi.

## Aircraft overlay (ADS-B, built against the simulator)

Source A from the table below: Mayhem's ADS-B app (built-in external app
`adsbrx`) always appends to `/LOGS/ADSB.TXT` while it runs. Line format, from
`firmware/application/external/adsbrx/ui_adsb_rx.cpp` (`ADSBLogger::log`) on
the `next` branch:

```
[YYYYMMDDHHMMSS ]<raw hex> ICAO:<hex6> [Squawk:<4 digits>] [<CALLSIGN>] [Alt:<feet>]
  [Lat:<deg, 7 decimals> Lon:<deg, 7 decimals>] [Type:<n> Hdg:<deg> <Spd:|IAS:|TAS:><knots> Vrate:<ft/min>] [Sil:<n>]
```

Fields appear only when known; the raw hex is 28 characters, or 14 followed by
14 spaces for short frames. The timestamp prefix comes from Mayhem's log writer
and is not confirmed from source, so the importer accepts lines with or without
it (without it, the import time is used). `Alt:0` can mean an undecoded
altitude and is stored as unknown.

### Import

When `aircraft_import` is on and the PortaPack is connected, the service checks
`filesize /LOGS/ADSB.TXT` every 5 seconds (skipped while a copy or upload job
runs), reads only the new bytes with `fopen`, `fseek <offset>`, `frb`, `fclose`
(at most 64 KB per check), and parses complete lines. On the first check, and
whenever the file got smaller, it starts from `max(0, size - 64 KB)`.

After a gap (the PortaPack was disconnected or hung, or the service was
stopped), the log can be far ahead of the import. Reading it 64 KB at a time
would replay hours of old reports before any live aircraft show, and old
reports never show on the map (it shows aircraft seen in the last few
minutes). So when more than 256 KB is unread (`size - offset >
ADSB_MAX_BACKLOG`, `ADSB_MAX_BACKLOG = 262144`), the check skips the old part
the same way as the first check: it starts from `max(0, size - 64 KB)` and
drops the first partial line. It adds the skipped bytes (the new start minus
the old offset) to `skipped_bytes` and logs at info level `Skipped <n> KB of
old ADS-B log.` (n = skipped bytes // 1024). Aircraft in the skipped part are
not stored. A backlog of 256 KB or less is read in full, 64 KB per check, as
before. The first check and a smaller file do not count as skipped. The
`filesize` check never creates the file (`fopen` is only used when the file
exists). Each aircraft keeps its latest callsign, squawk, altitude, position,
heading, speed and vertical rate; positions are stored as track points and
pruned after `aircraft_retention_hours`.

Storage: `$FIELDCACHE_DATA_ROOT/sigint/aircraft.db` (SQLite):
`aircraft(icao PRIMARY KEY, callsign, squawk, alt_ft, lat, lon, heading,
speed_kt, speed_type, vrate, last_seen, position_time)` and
`positions(icao, time, lat, lon, alt_ft)`.

### API additions

- Settings gain `aircraft_import` (default false) and
  `aircraft_retention_hours` (default 24, 1-168).
- `GET /aircraft?max_age=<seconds>` (default 300, 10-86400) -> `{"aircraft":
  [{"icao", "callsign", "squawk", "alt_ft", "lat", "lon", "heading",
  "speed_kt", "speed_type": "ground"|"ias"|"tas"|null, "vrate", "last_seen",
  "position_time"}], "import": {"enabled", "last_check", "last_import",
  "offset", "log_size", "lines_imported", "skipped_bytes", "error"}}`
  (`skipped_bytes`: bytes skipped after gaps since the service started, 0 at
  start, not saved); aircraft seen within
  `max_age`, newest first; unknown values are null; times are epoch seconds.
- `GET /aircraft/tracks?icao=<hex6>&since=<epoch>` -> `{"tracks": {"<icao>":
  [[time, lat, lon, alt_ft], ...]}}`; `icao` optional; `since` defaults to one
  hour ago; at most 2,000 points per aircraft, oldest first.
- `POST /aircraft/import` -> runs one check now and returns the `import`
  object; 503 when not connected.
- The portal forwards `aircraft`, `aircraft/tracks` and `aircraft/import` like
  the other `/api/sigint/` paths.

### Simulator

The simulated PortaPack appends realistic lines to `/LOGS/ADSB.TXT` about once
a second, with the timestamp prefix, for five aircraft flying straight legs and
turns near the simulator's demo center (38.8977, -77.0365): two airliners with
callsigns and full data, a general aviation aircraft without a callsign, one
that never reports position, and one with `Alt:0`.

### Map

`web/maps/index.html` gets an "Aircraft" overlay (admin only, like "Mesh
radios"): plane icons rotated by heading, callsign or ICAO label, color by
altitude band, dimmed after 60 seconds without an update, gone after 5
minutes; a "Flight paths" switch for tracks; click for callsign, ICAO, squawk,
altitude, speed, heading, vertical rate and last seen. Refresh every 5 seconds
while visible. While the PortaPack is turned off or not connected, or aircraft import
is off, the "Aircraft" switches are grayed out, the layer is hidden, and a note says
why. When no aircraft has been heard for 5 minutes, a note asks whether ADS-B is
running on the PortaPack (a quiet sky looks the same, so the layer stays on).
Settings → Sigint → PortaPack gets an "Aircraft" card: the
import switch, import status, aircraft count, "Import now" and a "View on map"
link.

## Map overlays (design)

All overlays appear on the offline map only for a signed-in admin, like the
mesh radio layer, and come from radios, never the internet.

| Layer | Source | How it reaches the map |
|---|---|---|
| Aircraft | ADS-B 1090 MHz | **A:** Mayhem's ADS-B app logs decoded aircraft (ICAO, callsign, altitude, latitude, longitude) to `LOGS` on the SD card; the service reads new log lines while the app runs and stores positions. **B (live, better coverage):** the HackRF in HackRF mode with the Debian `readsb` decoder on the server. A and B cannot run at the same time. |
| Weather balloons | Radiosondes 400-406 MHz | Mayhem's Radiosonde app writes `LOGS/SONDE_<time>.TXT`; import the GPS fixes as flight tracks. |
| APRS stations | 144.390 MHz | Mayhem's APRS RX app logs to the `APRS` folder; import position reports. |
| Ships | AIS 161.975 / 162.025 MHz | AIS Boats app; whether it logs to the SD card is not confirmed yet. |
| Weather satellite images | Meteor-M LRPT 137.1 / 137.9 MHz | Record the pass with the PortaPack, copy it to the server, decode it with SatDump, and project the image onto the map using the satellite's orbit (TLE) and pass time. Hardest layer; orbit data goes stale after a few weeks without a refresh. |

Log line formats for ADS-B, AIS and APRS could not be confirmed from the
firmware source and must be checked on the real device before the importers are
written.
