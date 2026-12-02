# Repeaters (your own lists, free online sources, map layer, PortaPack lists)

PipBoy-Cache keeps a directory of radio repeaters that the admin imports from
files they are allowed to use (for example their own RepeaterBook export for
personal use, a club's CSV, or a CHIRP file). Phase 1 works fully offline: no
internet access and no API keys. Phase 2 adds free online sources
(OpenStreetMap, BrandMeister, RadioID.net) that update only when the admin asks
or on an opt-in daily schedule; the map keeps the last good copy offline. Later
phases add RepeaterBook with the owner's personal token and DM-32 programming
files.

## Parts

| Part | File | Notes |
|---|---|---|
| Service | `app/pipboy_repeaters.py` | Python standard library only. 127.0.0.1:8097. User `pipboy-repeaters`. |
| Data | `<data-dir>/repeaters/repeaters.db` | SQLite. Folder 0700, file 0600, owned by the service user. |
| Installer | `scripts/install_repeaters_service.sh` | Called from `scripts/install_preppercache.sh`. `REPEATERS_PORT=8097` in the env file. |
| Portal | `app/preppercache_portal.py` | Forwards `/api/repeaters/*` (fixed list, see `REPEATERS_PATH`) for a signed-in admin only. |
| Settings | `web/admin/comms-repeaters.js` | Settings → Comms → Repeaters (`#comms/repeaters`), between Mesh and Security. |
| Map | `web/maps/index.html` | "Repeaters" overlay, admin only, like the Aircraft overlay. |

## Data

Table `lists`: `id` (integer), `name` (1-60 characters), `credit` (0-120,
for example "Data courtesy of RepeaterBook.com"), `format` (`chirp` or
`generic`), `imported_at` (epoch seconds), `entries` (count).

Table `repeaters` (one row per imported or added repeater):

| Field | Type | Rules |
|---|---|---|
| `id` | integer | |
| `list_id` | integer or null | null for repeaters added by hand |
| `callsign` | text or null | 1-16 characters, upper case |
| `location` | text or null | up to 80 characters (city, site or landmark) |
| `output_mhz` | real | required, 1 to 6000; what a receiver tunes to |
| `input_mhz` | real or null | what the user transmits on; null for simplex or unknown |
| `tone_up` | text or null | CTCSS like `"100.0"` (67.0-254.1) or DCS like `"D023N"`; needed to open the repeater |
| `tone_down` | text or null | same format; tone the repeater sends |
| `mode` | text | `FM`, `NFM`, `AM`, `DMR`, `DSTAR`, `FUSION`, `P25`, `NXDN` or `OTHER` |
| `color_code` | integer or null | 0-15, DMR only |
| `access` | text | `open`, `closed`, `members`, `permission` or `unknown` |
| `lat`, `lon` | real or null | both or neither; -90..90 and -180..180 |
| `notes` | text or null | up to 200 characters |
| `updated_at` | real | epoch seconds |

Analog modes are `FM`, `NFM` and `AM`; everything else is digital.

`offset_mhz` is never stored: it is `input_mhz - output_mhz` rounded to 4
decimals (null when `input_mhz` is null).

### Duplicates

Lists overlap, so the read APIs return merged entries. Two repeaters are the
same when their `output_mhz` differ by at most 0.0005 MHz and either both have
coordinates within 2 km of each other, or at least one has no coordinates and
both have the same non-empty `callsign`. The merged entry takes each field from
the first repeater that has it (lowest `list_id` first, hand-added last), keeps
`id` of that first repeater, and adds `ids` (all member ids) and `sources`
(`[{"list_id", "name", "credit"}]`, hand-added shows `{"list_id": null, "name":
"Added by you", "credit": ""}`).

## File import

Text up to 2 MB, up to 20,000 data rows. UTF-8 (a UTF-8 BOM is ignored);
fall back to Latin-1 when it is not valid UTF-8 (the browser sends text, the
service only sees a string). Comma separated with a header row; quoted fields
as in RFC 4180.

### CHIRP (`format: "chirp"`)

Detected when the header has `Location`, `Name`, `Frequency`, `Duplex` and
`Offset`. Per row:

- `output_mhz` = `Frequency`.
- `Duplex` `+` / `-`: `input_mhz` = Frequency ± `Offset`. `split`: `input_mhz` =
  `Offset` (CHIRP stores the transmit frequency there). Empty or `off`: null.
- `Tone` `Tone`: `tone_up` = `rToneFreq`. `TSQL`: `tone_up` = `tone_down` =
  `cToneFreq`. `DTCS`: both = `"D" + DtcsCode (3 digits) + "N"` (or `"I"` when
  the first letter of `DtcsPolarity` is `R`). Otherwise none.
- `Mode`: `FM`, `NFM`, `AM` as is; `DV` → `DSTAR`; `DMR` → `DMR`; anything else
  → `OTHER`. Empty → `FM`.
- `callsign` = `Name` when it looks like a call sign (letters and digits, at
  least one digit, 3-8 characters), else `location` = `Name`.
- `notes` = `Comment`. No coordinates (CHIRP has none).

### Other CSV (`format: "generic"`)

Columns are matched by header name, ignoring case, spaces, punctuation and a
trailing `(MHz)`:

| Field | Header names |
|---|---|
| `output_mhz` | frequency, freq, output, output freq, output frequency, rx, rx freq, rx frequency, downlink |
| `input_mhz` | input, input freq, input frequency, tx, tx freq, tx frequency, uplink |
| offset (used when the row has no input frequency) | offset, shift |
| `tone_up` | tone, pl, ctcss, uplink tone, tx tone, access tone, pl tone, encode |
| `tone_down` | tsq, rx tone, downlink tone, decode, ctcss decode |
| `callsign` | call, callsign, call sign |
| `location` | location, nearest city, city, site, landmark, name |
| `lat` | lat, latitude |
| `lon` | lon, long, lng, longitude |
| `mode` | mode, modes, type |
| `color_code` | color code, colour code, cc |
| `access` | use, access |
| `notes` | notes, comment, comments, remarks |

The first matching column wins. An explicit `mapping` (`{field: header or
null}`) overrides the guess for any field listed.

Values: frequencies as numbers in MHz (a value over 6000 is read as Hz or kHz
and converted when that gives 1-6000 MHz). Offset `+0.6`, `-5`, `600 kHz`, or
a bare `+` / `-` meaning the band's usual split (2 m 0.6 MHz, 1.25 m
1.6 MHz, 70 cm 5.0 MHz; on other bands a bare sign leaves `input_mhz` null).
Tones: `100`, `100.0`, `100.0 Hz`, `PL 100.0`, `D023`, `023 DCS`; `CSQ`,
`none`, `0` or empty → none. Mode words: `FM`, `Analog` → FM; `DMR`, `MotoTRBO`
→ DMR; `D-STAR`, `DSTAR`, `DV` → DSTAR; `Fusion`, `YSF`, `C4FM` → FUSION;
`P25` → P25; `NXDN` → NXDN; `AM` → AM; `NFM` → NFM; several modes (for example
`FM, DMR`) take the first. Access: `OPEN` → open; `CLOSED`, `PRIVATE` → closed;
`MEMBERS`, `MEMBERS ONLY` → members; `PERMISSION` → permission; else unknown.

A row is skipped (with its line number and a short reason) when it has no
valid output frequency, or when coordinates are out of range (then only the
coordinates are dropped, the row is kept). Blank rows are ignored.

## Service API (127.0.0.1:8097, JSON)

The portal maps `/api/repeaters/<path>` to `<path>` on the service. Errors are
`{"error": "<sentence>"}` with 400 (bad input), 404 (unknown id), 405, 413
(text over 2 MB) or 500.

- `GET /status` → `{"repeaters", "mapped", "lists"}` (merged repeater count,
  merged count with coordinates, list count).
- `GET /lists` → `{"lists": [{"id", "name", "credit", "format", "imported_at",
  "entries"}]}` (newest first).
- `POST /import/preview` `{"text", "format": "auto"|"chirp"|"generic",
  "mapping"?}` → `{"format", "headers": [...], "mapping": {field: header or
  null}, "rows": [first 20 parsed repeaters], "total", "skipped": [{"line",
  "reason"}] (first 50), "skipped_count"}`. Nothing is stored.
- `POST /import` `{"name", "credit"?, "text", "format", "mapping"?,
  "replace_list_id"?}` → `{"list": {...}, "imported", "skipped_count",
  "skipped": [...]}`. With `replace_list_id`, that list's rows are replaced in
  one transaction and its id is kept. A file where no row is valid is a 400.
- `POST /lists/delete` `{"id"}` → `{"lists": [...]}` (deletes the list and its
  repeaters).
- `GET /repeaters` with optional `mode` (`analog`, `digital` or one mode
  name), `band` (`10m`, `6m`, `2m`, `1.25m`, `70cm`, `33cm`, `23cm`, `other`),
  `q` (text in callsign, location or notes), `list` (list id), `limit`
  (1-5000, default 1000) → `{"repeaters": [merged entries with every field
  above plus "offset_mhz", "ids", "sources"], "total"}`, sorted by
  `output_mhz`. Bad values → 400.
- `GET /repeaters/map` → a GeoJSON `FeatureCollection` of merged repeaters
  with coordinates. Each feature has `id` and `properties`: `id`, `callsign`,
  `location`, `output_mhz`, `input_mhz`, `offset_mhz`, `tone_up`, `tone_down`,
  `mode`, `digital` (bool), `color_code`, `access`, `notes`, `credit` (the
  distinct non-empty credits of its sources joined with "; "). Top-level
  `"credits"`: the distinct non-empty credits of all lists.
- `POST /repeaters/save` `{"id"?, fields...}` → `{"repeater": {...}}`. Without
  `id` it adds a hand-entered repeater (`list_id` null); with `id` it updates
  that row. Same validation as import.
- `POST /repeaters/delete` `{"id"}` → `{"deleted": 1}`.
- `POST /freqman` `{"ids": [...]}` (1-500 ids) → `{"text", "count",
  "skipped": [{"id", "reason"}]}`. One Mayhem FREQMAN line per analog repeater:
  `f=<output in Hz>,d=<description>\n`; the description is callsign and
  location joined by a space, commas removed, at most 30 characters. Digital
  repeaters are skipped with the reason "The PortaPack cannot decode <mode>."
  The browser then saves the text with `POST /api/sigint/freqman`.

## Settings → Comms → Repeaters

1. Summary: counts, and a notice: "Import only lists you are allowed to use,
   such as your own export for personal use. Keep the source's credit line."
2. Import: choose a `.csv` or `.txt` file (read in the browser, at most 2 MB),
   list name, credit line, format (Auto, CHIRP, Other CSV). "Preview" shows the
   detected column for each field (a select per field to change it), the first
   rows and the skipped rows. "Import" stores it. Lists can be re-imported to
   replace a list.
3. Lists: name, credit, entries, date, and Delete (asks first).
4. Repeaters: filters (mode, band, search), a table (call sign, output,
   offset, tone, mode, access, location, source), Edit and Delete per row, and
   "Add repeater". `#comms/repeaters?id=<id>` scrolls to and highlights that
   repeater.
5. Save to PortaPack: check repeaters in the table, enter a list name (1-32 of
   A-Z a-z 0-9 _ -), and save. Shows how many were saved and which digital
   ones were skipped. Shows the PortaPack service error when it is not
   connected.

## Map overlay

After `/api/admin/session` says an admin is signed in and
`GET /api/repeaters/map` succeeds: a "Repeaters" switch (on) with indented
"Analog (FM)" and "Digital" switches (both on). Icons are a small tower drawn
on a canvas, one color for analog and one for digital, with a call sign and
output frequency label from zoom 9. The source credits are added to the map's
attribution. Clicking shows a popup (DOM and `textContent` only): call sign,
output, offset and input, tone, mode, color code, access, location, notes,
source credit, and "Open in Settings" (`/admin/#comms/repeaters?id=<id>`). It
reloads every 5 minutes while the page is visible. Any error hides the overlay
quietly without affecting other layers.

## PortaPack frequency lists

The PortaPack's SD card may have no `/FREQMAN` folder, and `fopen` cannot
create folders. The Sigint service may run exactly `mkdir /FREQMAN` (no other
`mkdir`) before saving a frequency list when `ls /` does not show `FREQMAN`.

## Online sources (phase 2)

Three free sources can fill the directory. Each source owns exactly one list
(table `lists`, `format` = the source id, fixed name and credit). Its rows are
replaced in one transaction on each successful update, so a failed update
keeps the last good copy and the map always works offline. A source's list
can be deleted like any list; the next update creates it again.

| id | Name | Credit (stored in the list) | Default | What it gives |
|---|---|---|---|---|
| `osm` | OpenStreetMap | `© OpenStreetMap contributors (ODbL)` | on, manual | Repeaters tagged on towers. Thin coverage (2 in Arizona, December 2026). |
| `brandmeister` | BrandMeister | `DMR data: BrandMeister network` | off | DMR repeaters with position, frequencies and color code; also the talkgroup names. |
| `radioid` | RadioID.net | `DMR data: RadioID.net` | off | DMR repeaters by US state with network and talkgroups, but no coordinates. |

BrandMeister and RadioID publish no reuse terms, so they are off until the
admin turns them on. Settings says: "OpenStreetMap is open data (ODbL).
BrandMeister and RadioID.net are free public lists without published reuse
terms: keep their data on this server for your own use." Updates need internet
access; nothing is fetched unless a source is on and the admin clicks "Update
now" or chose "Once a day" for it.

### Stored data

New columns in `repeaters`, added to an existing database with `ALTER TABLE
... ADD COLUMN` (check `PRAGMA table_info` first; a phase 1 database must keep
working):

| Field | Type | Rules |
|---|---|---|
| `dmr_id` | integer or null | 1 to 99999999; the repeater's DMR ID (BrandMeister device id; RadioID `locator`) |
| `network` | text or null | up to 40 characters, for example `BrandMeister` |
| `talkgroups` | text or null | JSON array, at most 64 items `{"tg": int 1-99999999, "slot": 1 or 2 or null}`, no duplicates |

Read APIs return `dmr_id`, `network` and `talkgroups` (decoded, `[]` when
null) on every repeater. `MERGE_FIELDS` gains all three. The duplicate rule
gains one case: two repeaters with `output_mhz` within 0.0005 MHz are also the
same when both have the same non-null `dmr_id` (so a RadioID entry without
coordinates merges with the BrandMeister entry that has them).
`POST /repeaters/save` accepts `dmr_id` and `network` (validated as above);
`talkgroups` is only set by imports.

New tables:

- `settings` (`key` text primary key, `value` text JSON). Key `area`:
  `{"lat", "lon", "radius_km", "state"}`. `lat` -90..90, `lon` -180..180,
  `radius_km` 10..500 (default 150), `state` a US state name from the fixed
  list of 50 states plus "District of Columbia", or `""`. No area until the
  admin saves one.
- `sources` (`id` text primary key, `enabled` 0/1, `schedule` `manual` or
  `daily`, `state` `idle`/`queued`/`running`/`ok`/`error`, `last_attempt` and
  `last_success` epoch seconds or null, `last_count` integer or null,
  `message` text or null). Rows for the three ids are created on start with the
  defaults above.
- `talkgroups` (`id` integer primary key, `name` text up to 60 characters,
  `network` text). Replaced as a whole by each BrandMeister update.

The service and the fetcher are separate processes sharing the SQLite file:
open it with a 30 second busy timeout, and before using the merged cache
compare `PRAGMA data_version` with the value seen when the cache was built
(another process's commit changes it), so the map shows new data without a
restart.

### Service API additions

- `GET /sources` → `{"area": {...} or null, "states": [the 51 names],
  "sources": [{"id", "name", "credit", "enabled", "schedule", "state",
  "last_attempt", "last_success", "last_count", "message", "list_id"}],
  "talkgroups": <count>}` in the order osm, brandmeister, radioid.
- `POST /sources/save` `{"area"?: {...}, "sources"?: [{"id", "enabled"?,
  "schedule"?}]}` → same as `GET /sources`. Unknown source id, bad schedule,
  or an out-of-range area value → 400 with a sentence naming the field. Turning
  a source off does not delete its list.
- `POST /sources/update` `{"id"}` → `{"source": {...}}` with state `queued`.
  400 "Turn this source on first." when it is off; 400 "Set the area first."
  when there is no area; for `radioid` without a state, 400 "Choose a state
  for RadioID.net in the area settings." When it is already queued or running
  it returns the current entry unchanged. It writes an empty request file
  `<data-dir>/repeaters/fetch-requests/<id>` (folder 0700, file 0600); only the
  three fixed ids are ever used as file names. The service itself never opens a
  network connection.
- `GET /talkgroups` with optional `q` (in id or name, up to 80 characters) and
  `limit` (1-5000, default 500) → `{"talkgroups": [{"id", "name"}], "total"}`
  sorted by id.

The portal forwards these four paths like the others (admin only).

### Fetcher

`python3 pipboy_repeaters.py fetch --data-dir <dir> [--source ID ...]
[--requested] [--due] [--overpass-url URL] [--brandmeister-url URL]
[--radioid-url URL] [--timeout SECONDS] [--retry-delay SECONDS]`

- `--source`: update these sources now (when they are on and the area allows).
- `--requested`: delete every file in `fetch-requests/` first, then update
  those sources.
- `--due`: update every source that is on, has schedule `daily`, and whose
  `last_attempt` is null or at least 23 hours old.
- URLs default to `https://overpass-api.de/api/interpreter`,
  `https://api.brandmeister.network/v2` and
  `https://radioid.net/api/dmr/repeater/`; the environment variables
  `PIPBOY_REPEATERS_OVERPASS_URL`, `PIPBOY_REPEATERS_BRANDMEISTER_URL` and
  `PIPBOY_REPEATERS_RADIOID_URL` override them (for tests). Only `http` and
  `https` URLs are accepted. URLs never come from the web API.
- Requests: `urllib`, `User-Agent: PipBoy-Cache repeater importer (personal
  offline map)`, timeout default 60 s, no cookies. Size limits: BrandMeister
  device list 50 MB, everything else 10 MB; larger is an error.
- On HTTP 429, 502, 503 or 504 retry up to 2 more times, waiting
  `retry-delay` (default 20 s) then twice that.
- State: `running` while working; on success `ok`, `last_success`,
  `last_count` (rows stored), message like "Updated 44 repeaters."; on failure
  `error` and a short sentence, never a traceback or URL with a query:
  "No internet connection, or the site could not be reached.", "The site is
  busy. Try again later.", "The site sent data PipBoy-Cache could not read.",
  "The download was larger than expected.", or the area messages above.
  `last_attempt` is set either way. Exit status 0 unless the arguments are bad.
- After an update the merged cache is rebuilt by the service on next read
  (data_version).

#### OpenStreetMap

One Overpass request: `[out:json][timeout:60];(nwr["communication:amateur_radio:repeater"](S,W,N,E);
nwr["communication:amateur_radio:repeater:frequency_out"](S,W,N,E););out center tags;`
where the bounding box covers the area circle. Then keep elements within
`radius_km` of the area center. Per element (node `lat`/`lon`, or `center`):

- `output_mhz`: `communication:amateur_radio:repeater:frequency_out`, else
  `frequency`; the value is in Hz per the OSM wiki, but read it like the CSV
  import (a number that is already 1-6000 is MHz). No valid output → skipped.
- `input_mhz` = output + `communication:amateur_radio:repeater:shift` (Hz,
  signed).
- `tone_up`: `...:repeater:ctcss` (Hz) as `"%.1f"`; else `...:repeater:dcs`
  (3 octal digits) as `"D%03dN"`.
- `mode` from `...:repeater:modulation` (a WARC emission designator, several
  separated by `;`, first known wins): contains `FXE` or starts `7K60` → DMR;
  `6K00F7W` or `F7W` with `6K00` → DSTAR; `9K36` → FUSION; `8K10F1E` → P25;
  `4K00F1E` or `8K30F1E` → NXDN; contains `F3E` → FM; else try the mode words of
  the CSV import; default FM.
- `callsign`: `communication:amateur_radio:callsign`, else `callsign`, else
  the value of `communication:amateur_radio:repeater` when it looks like a call
  sign.
- `location`: `name`, else `addr:city`. `notes`: `OSM <type>/<id>`. Access
  `unknown`.

#### BrandMeister

`GET <brandmeister-url>/device` returns a JSON array of every BrandMeister
device worldwide (about 33,000, 10 MB). Keep a device when `lat`/`lng` are
numbers within the area circle, `tx` and `rx` parse as MHz, and `|tx - rx|` is
at least 0.5 MHz (hotspots are simplex or close split), and its `hardware` does
not start with `MMDVM_MMDVM_HS`, `MMDVM_ZUMspot`, `MMDVM_Nano`, `MMDVM_DVMega`,
`MMDVM_SkyBridge`, `MMDVM_DMO` or `openSPOT`. Skip devices whose `last_seen`
(`YYYY-MM-DD HH:MM:SS`, UTC) is more than 180 days old. Row: `output_mhz` =
`tx` (what the repeater transmits), `input_mhz` = `rx`, mode DMR, `color_code`
= `colorcode` (0-15, else null), `dmr_id` = `id`, `callsign` = first word of
`callsign` when it is a valid call sign, `location` = `city`, `network`
`BrandMeister`, `notes` `Last seen <last_seen> UTC`, access `unknown`.

Then `GET <brandmeister-url>/talkgroup`: a JSON object `{"<id>": "<name>"}`.
Store ids 1-99999999 with names cleaned to 60 characters (at most 20,000).
A talkgroup failure fails the whole update (nothing replaced).

#### RadioID.net

`GET <radioid-url>?state=<State>` (URL encoded), then `&page=2`... while
`page < pages` (at most 10 pages). Each item in `results`: `output_mhz` =
`frequency`, `input_mhz` = frequency + `offset` (MHz, signed text; `0` → null),
mode DMR, `color_code`, `callsign`, `location` = `city` and `state` joined by
", ", `dmr_id` = `locator` when it is a positive integer, `network` =
`ipsc_network` trimmed (40 characters), `talkgroups` from `talkgroups`
(`talkgroup`, `timeslot`), `notes` = `details` (200 characters), no
coordinates, access `unknown`. Items with `status` `off-air` are skipped.

### Running fetches (systemd)

The repeater service keeps `IPAddressDeny=any`. Fetches run in
`pipboy-repeaters-fetch.service` (oneshot, same user, `ExecStart=... fetch
--data-dir ... --requested --due`, `ProtectSystem=strict`, `ReadWritePaths`
the repeaters folder only, `NoNewPrivileges`, `PrivateTmp`, `PrivateDevices`,
`RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`, `IPAddressDeny=localhost
169.254.0.0/16`, `TimeoutStartSec=15min`). It is started by
`pipboy-repeaters-fetch.path` (`PathExistsGlob=<repeaters>/fetch-requests/*`)
and by `pipboy-repeaters-fetch.timer` (`OnCalendar=hourly`,
`RandomizedDelaySec=900`, `Persistent=true`), which only does work for daily
sources that are due. The installer creates `fetch-requests/` (0700, service
user) and enables the path and timer units.

### Settings → Comms → Repeaters: "Online sources" card

Between Import and Lists:

1. Area: latitude, longitude, radius (km), state (select, "None" first), "Use
   this device's location" (browser geolocation; shows its error), and "Save
   area".
2. One row per source: name, credit, status ("Never updated", "Queued",
   "Updating...", "Updated <date>: <n> repeaters", or the error message), an
   On/Off switch, schedule select ("Only when I click Update" / "Once a day"),
   and "Update now". While any source is queued or running, poll `GET
   /api/repeaters/sources` every 3 seconds; when it finishes, reload the lists
   and the repeater table.
3. The terms notice above and "Updates need internet access. The map keeps the
   last good copy offline."
4. When talkgroups are stored: "BrandMeister talkgroups (<n>)" in a
   `<details>` with a search box and a table of id and name (first 200 shown).

The repeater table shows the network and color code under DMR modes, and the
edit form has DMR ID and network fields.

### Map popup

For DMR repeaters the popup also shows the network, DMR ID, and up to 8
talkgroups as `TG <id> (TS<slot>)`, then "+<n> more". The GeoJSON properties
gain `dmr_id`, `network` and `talkgroups`.

## Not built yet

RepeaterBook with a personal token (phase 3), DM-32 export (phase 4).
