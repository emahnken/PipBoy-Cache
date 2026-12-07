# Repeaters (your own lists, free online sources, map layer, PortaPack lists)

Field Cache keeps a directory of radio repeaters that the admin imports from
files they are allowed to use (for example their own RepeaterBook export for
personal use, a club's CSV, or a CHIRP file). Phase 1 works fully offline: no
internet access and no API keys. Phase 2 adds free online sources
(OpenStreetMap, BrandMeister, RadioID.net) that update only when the admin asks
or on an opt-in daily schedule; the map keeps the last good copy offline. Phase 3
adds RepeaterBook searches with the owner's own token (results are not stored).
Phase 4 will add DM-32 programming files.

## Parts

| Part | File | Notes |
|---|---|---|
| Service | `app/fieldcache_repeaters.py` | Python standard library only. 127.0.0.1:8097. User `fieldcache-repeaters`. |
| Data | `<data-dir>/repeaters/repeaters.db` | SQLite. Folder 0700, file 0600, owned by the service user. |
| Installer | `scripts/install_repeaters_service.sh` | Called from `scripts/install_fieldcache.sh`. `REPEATERS_PORT=8097` in the env file. |
| Portal | `app/fieldcache_portal.py` | Forwards `/api/repeaters/*` (fixed list, see `REPEATERS_PATH`) for a signed-in admin only. |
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
| `color_code` | color code, cc |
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

`python3 fieldcache_repeaters.py fetch --data-dir <dir> [--source ID ...]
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
  `FIELDCACHE_REPEATERS_OVERPASS_URL`, `FIELDCACHE_REPEATERS_BRANDMEISTER_URL` and
  `FIELDCACHE_REPEATERS_RADIOID_URL` override them (for tests). Only `http` and
  `https` URLs are accepted. URLs never come from the web API.
- Requests: `urllib`, `User-Agent: FieldCache repeater importer (personal
  offline map)`, timeout default 60 s, no cookies. Size limits: BrandMeister
  device list 50 MB, everything else 10 MB; larger is an error.
- On HTTP 429, 502, 503 or 504 retry up to 2 more times, waiting
  `retry-delay` (default 20 s) then twice that.
- State: `running` while working; on success `ok`, `last_success`,
  `last_count` (rows stored), message like "Updated 44 repeaters."; on failure
  `error` and a short sentence, never a traceback or URL with a query:
  "No internet connection, or the site could not be reached.", "The site is
  busy. Try again later.", "The site sent data Field Cache could not read.",
  "The download was larger than expected.", or the area messages above.
  `last_attempt` is set either way. Exit status 0 unless the arguments are bad.
- After an update the merged cache is rebuilt by the service on next read
  (data_version).

#### OpenStreetMap

One Overpass request: `[out:json][timeout:60];(nwr["communication:amateur_radio:repeater"](S, W, N, E);
nwr["communication:amateur_radio:repeater:frequency_out"](S, W, N, E););out center tags;`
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
`fieldcache-repeaters-fetch.service` (oneshot, same user, `ExecStart=... fetch
--data-dir ... --requested --due`, `ProtectSystem=strict`, `ReadWritePaths`
the repeaters folder only, `NoNewPrivileges`, `PrivateTmp`, `PrivateDevices`,
`RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`, `IPAddressDeny=localhost
169.254.0.0/16`, `TimeoutStartSec=15min`). It is started by
`fieldcache-repeaters-fetch.path` (`PathExistsGlob=<repeaters>/fetch-requests/*`)
and by `fieldcache-repeaters-fetch.timer` (`OnCalendar=hourly`,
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

## RepeaterBook search (phase 3)

RepeaterBook's API needs an approved token (since March 3, 2026 it refuses
requests without one), and its terms allow approved programming clients to
keep "only the minimum data reasonably necessary". So Field Cache uses it as a
**programming tool**, not as a directory source:

- The admin's own token is stored encrypted in the key vault.
- A search asks RepeaterBook live and shows the results in Settings. Results
  are **never stored** on the server or put on the map; they live only in the
  open page.
- The admin picks repeaters from the results and saves them to the PortaPack
  as a frequency list (and, in phase 4, to the DM-32 files).
- Every result view shows "Data courtesy of RepeaterBook.com" linked to
  `https://www.repeaterbook.com`, and each repeater links to its RepeaterBook
  page when the reply has its ids.

RepeaterBook's own rules the client follows: header `X-RB-App-Token`, a
User-Agent with the app name and the owner's contact email (the one registered
with the token, otherwise RepeaterBook answers `ua_mismatch`), no automatic
redirects (any 3xx is an error and the token is never sent elsewhere), TLS
verification on, back off immediately on 429 and honor `Retry-After`, and no
retry on auth, scope or User-Agent errors.

### Parts

| Part | File | Notes |
|---|---|---|
| Client and parser | `app/fieldcache_repeaterbook.py` (new) | Standard library only. Imports helpers from `fieldcache_repeaters.py` (same folder). Installed by `scripts/install_portal_service.sh`. |
| Token storage | `app/fieldcache_vault.py` | New "service tokens" in the vault. |
| API | `app/fieldcache_portal.py` | `/api/repeaterbook/*`, handled by the portal itself (it holds the unlocked vault); admin only. |
| Settings | `web/admin/comms-repeaters.js` | "RepeaterBook" card after "Online sources". |

### Vault: service tokens

The vault file gains an optional top-level object `service_tokens` (a vault
without it stays valid; `version` stays 1). Only the service id
`repeaterbook` is allowed. Entry: `{"created_at", "last4", "user_agent",
"secret": {"nonce", "ciphertext"}}`; the secret is the token encrypted with the
master key (AES-256-GCM, associated data `b"service-token:repeaterbook"`).
`_validate_file` checks it like the radio keys (unknown service id, missing
fields or a bad cipher make the file invalid).

New `KeyVault` methods (all `@synchronized`, `remote` keyword like the others):

- `set_service_token(service, token, user_agent, *, remote='')`: unlocked
  vault required (423), replaces an existing token. Audit `service-token-saved`,
  detail `RepeaterBook token ending <last4>`.
- `delete_service_token(service, *, remote='')`: vault must exist (unlock not
  needed). 404 "No RepeaterBook token is saved." when absent. Audit
  `service-token-deleted`.
- `service_token_info(service)`: `{"created_at", "last4", "user_agent"}` or
  `None`; no unlock needed.
- `use_service_token(service, purpose, *, remote='')`: unlocked vault
  required (423); returns `(token, user_agent)`. Audit `service-token-used`,
  detail = `purpose` (for example `RepeaterBook search: Arizona`).
- `status()` gains `"service_tokens": {service: info}` (never the token).
- `destroy()` removes them with everything else; `rewrap` and `recover` keep
  them (same master key).

Token rules: `^(rbuapp_|app_)[A-Za-z0-9._-]{8,200}$` (spaces trimmed first),
else 400 "Enter the RepeaterBook token exactly as shown. It starts with rbuapp_
or app_." User-Agent: 10-200 printable ASCII characters containing `@`, else
400 "Enter the User-Agent registered with RepeaterBook, with the app name and
your contact email." `last4` is the token's last 4 characters. The token never
appears in any API reply, log line, audit detail or error message.

### Portal API (admin only; 404 for any other `/api/repeaterbook/...` path)

Gate like the repeater routes (an admin password must be set and the request
signed in). The four POST paths (`token`, `token/delete`, `test`, `search`) are
added to `RISKY_POST_PATHS` (35 → 39; update the count in
`tests/test_hardening.py`). Errors are `{"error": "<sentence>"}`.

- `GET /api/repeaterbook` → `{"vault": {"available", "exists", "unlocked"},
  "token": null or {"created_at", "last4", "user_agent"}, "states": [{"name",
  "id"}] (50 states plus District of Columbia with two-digit FIPS ids, in name
  order), "modes": ["any", "analog", "DMR", "NXDN", "P25", "tetra"], "bands":
  ["any", "10m", "6m", "2m", "1.25m", "70cm", "33cm", "23cm"], "services":
  ["amateur", "gmrs"], "credit": "Data courtesy of RepeaterBook.com", "link":
  "https://www.repeaterbook.com"}`.
- `POST /api/repeaterbook/token` `{"token", "user_agent"}` → same as GET.
  404 "Create the key vault first in Settings > Security." when there is no
  vault; 423 "Unlock the key vault first: sign out and sign in again." when
  locked.
- `POST /api/repeaterbook/token/delete` `{"confirm": "DELETE"}` → same as GET
  (400 "Type DELETE to confirm this action." otherwise).
- `POST /api/repeaterbook/test` `{}` → one request,
  `export.php?callsign=W1AW`, and `{"ok": true, "message": "RepeaterBook
  accepted the token."}`, or the error below.
- `POST /api/repeaterbook/search` `{"state": "<FIPS id>", "service":
  "amateur"|"gmrs", "mode"?: one of modes, "band"?: one of bands, "city"?: up
  to 40 letters, digits, spaces, `.`, `'`, `-`, "callsign"?: up to 10 of A-Z
  0-9 `%` (upper-cased), "include_off_air"?: bool}` → `{"repeaters": [...],
  "total" (rows RepeaterBook sent), "count" (rows returned), "credit", "link"}`.
  Bad input → 400 naming the field. No token saved → 409 "Save your RepeaterBook
  token first." Locked vault → 423 as above.

Request: `GET <base>?state_id=<id>` plus `&mode=<mode>` unless any, `&city=`,
`&callsign=`, `&stype=gmrs` for GMRS (URL-encoded). `<base>` is
`https://www.repeaterbook.com/api/export.php`; the environment variable
`FIELDCACHE_REPEATERBOOK_URL` overrides it for tests, and only `https` URLs, or
`http` to `127.0.0.1`/`localhost`, are accepted (else 500 "The RepeaterBook
address is not allowed."). Headers: `X-RB-App-Token`, `User-Agent` (saved),
`Accept: application/json`. Timeout 30 s, reply at most 5 MB.

Throttle (in the portal, in memory): at most one RepeaterBook request per
10 seconds (429 "Wait <n> seconds before asking RepeaterBook again."). After
RepeaterBook answers 429, refuse further requests until `Retry-After` seconds
(default 60, at most 3600) have passed, with the same message. Both limits live in
`fieldcache_repeaterbook.py`, which also has `reset_repeaterbook_throttle()` (clears
both; used by tests only).

Errors from RepeaterBook (the reply body may be JSON with `code` or `error`
holding one of these codes; match the code first, then the HTTP status):

| Code or status | HTTP to the browser | Message |
|---|---|---|
| `auth_missing`, `auth_invalid`, 401 | 502 | RepeaterBook rejected the token. Check it on repeaterbook.com. |
| `auth_inactive`, `auth_revoked` | 502 | RepeaterBook says this token is no longer active. |
| `auth_scope_denied`, 403 without a code | 502 | This token is not allowed to use RepeaterBook's North America data. |
| `ua_mismatch` | 502 | RepeaterBook says the User-Agent does not match the one registered with this token. |
| `rate_limited`, 429 | 429 | RepeaterBook asked us to slow down. Try again in <n> seconds. |
| 3xx | 502 | RepeaterBook redirected the request, so it was stopped. |
| other 4xx/5xx, unreadable JSON | 502 | RepeaterBook sent a reply Field Cache could not read. |
| network error, timeout | 502 | No internet connection, or RepeaterBook could not be reached. |

### Parsing the reply

RepeaterBook does not publish its JSON key names, so read them loosely: the
reply is `{"count", "results": [...]}` (a bare list is also accepted), and each
key is matched after lower-casing and removing everything but letters and
digits (`"Input Freq"` → `inputfreq`). Known names (from RepeaterBook's export
format; the first present wins):

| Field | Keys |
|---|---|
| `output_mhz` | Frequency |
| `input_mhz` | Input Freq, Input Frequency |
| `tone_up` | PL, PL/CTCSS Uplink, Uplink Tone, CTCSS |
| `tone_down` | TSQ, PL/CTCSS TSQ Downlink, Downlink Tone |
| `callsign` | Callsign |
| `location` | Nearest City, Location, City, then Landmark; `, <State>` added when State is present |
| `lat`, `lon` | Lat, Latitude / Long, Lon, Longitude |
| `access` | Use, Use/Membership (same words as the CSV import) |
| `status` | Operational Status (`on-air`, `off-air`, `unknown` from the text) |
| `color_code` | DMR Color Code |
| `dmr_id` | DMR ID |
| `notes` | Notes |
| `last_update` | Last Update (text, up to 20 characters) |
| ids | State ID, Rptr ID / Repeater ID |

Values go through the same helpers as the CSV import (frequencies, tones,
access, text limits). Modes: the capability flags `FM Analog` / `Analog
Capable`, `DMR` / `DMR Capable`, `D-Star` / `D-Star Capable`, `System Fusion` /
`Yaesu System Fusion Capable`, `APCO P-25` / `P-25 Capable`, `NXDN` / `NXDN
Capable`, `M17`, `Tetra` / `Tetra Capable` count as on when the value is `Yes`,
`true`, `1` or `On`. `modes` lists every capability that is on (`FM`, `DMR`,
`DSTAR`, `FUSION`, `P25`, `NXDN`, `M17` → `OTHER`, `TETRA` → `OTHER`, without
duplicates); `mode` is the first of FM, DMR, DSTAR, FUSION, P25, NXDN, OTHER
that is on, else FM. Rows without a valid output frequency are skipped.
`offset_mhz` as elsewhere. `rb_link` =
`https://www.repeaterbook.com/repeaters/details.php?state_id=<State ID>&ID=<Rptr ID>`
when both are digits, else null. Off-air rows are dropped unless
`include_off_air`. The `band` filter uses the repeater service's bands. At most
1000 rows are returned, sorted by output frequency.

Each returned repeater also has `freqman`: the Mayhem line
`f=<output Hz>,d=<description>` built with the repeater service's
`freqman_description`, when `mode` is analog (FM), else null with
`freqman_skip` "The PortaPack cannot decode <mode>.". The browser joins the
lines of the repeaters the admin picked and saves them with `POST
/api/sigint/freqman` like the other lists.

### Settings → Comms → Repeaters: "RepeaterBook" card

After "Online sources":

1. Intro: "Search RepeaterBook with your own approved API token. Results are
   shown here only and are not stored on this server or put on the map." and a
   link "Request a token" to
   `https://www.repeaterbook.com/api/token_request.php` (opens in a new tab,
   `rel="noopener noreferrer"`).
2. Token: when the vault is missing or locked, a sentence saying so (with the
   Security page link) and no form. Otherwise: "Saved <date>, ends in
   <last4>" and the User-Agent, or "No token saved"; a password field for the
   token (never pre-filled, `autocomplete="off"`), a User-Agent field
   (pre-filled with the saved one, else `FieldCache/1.0 (personal radio
   programming; <your email>)` as placeholder only), "Save token", "Test
   connection", and "Delete token" (asks first, sends `confirm: "DELETE"`).
   The token field is cleared after every save attempt.
3. Search (only when a token is saved): state (select from `states`,
   defaulting to the Online sources area state when set), service (Amateur /
   GMRS), mode, band, city, call sign, "Include off-air repeaters", and
   "Search RepeaterBook". Shows the throttle and error sentences as returned.
4. Results: count line ("<count> of <total> repeaters"), the credit line
   "Data courtesy of RepeaterBook.com" as a link to `https://www.repeaterbook.com`,
   and a table: checkbox, call sign (linked to `rb_link` when present), output,
   offset, tone, modes, access, status, location. Checkboxes are disabled for
   rows without `freqman` (title = `freqman_skip`). "Select all analog", a list
   name (same rules as the other PortaPack save), and "Save to PortaPack",
   which joins the picked `freqman` lines and posts
   `{"name", "text"}` to `/api/sigint/freqman`, with the same replace prompt and
   messages as the existing Save to PortaPack.
5. Results are dropped when the view is hidden. Nothing about the results is
   written to `localStorage`.

## CHIRP export (phase 4)

The admin checks repeaters (in the main table, or in RepeaterBook results) and
downloads a CHIRP CSV file. In CHIRP they read their radio (Radio → Download
from radio), import the file (File → Import), and write it back. Field Cache
never talks to the radio itself in this phase, and it never transmits.

Channels are **receive only by default** (CHIRP `Duplex` = `off`), because
the owner is not licensed yet and the Baofeng UV-82 is not certified for
GMRS. Unchecking "Receive only" writes the repeater's real split and tones.

### Radios (`RADIOS` in `fieldcache_repeaters.py`)

| id | label | locations | default start | name length | receives (MHz) | modes | Power |
|---|---|---|---|---|---|---|---|
| `uv82` | `Baofeng UV-82` | 0 to 127 | 0 | 7 | 130-176 and 400-521 | FM, NFM | `4.0W` |
| `chirp` | `Any CHIRP radio` | 0 to 999 | 1 | 8 | 1-6000 | FM, NFM, AM | `5.0W` |

For `uv82` the transmit range is the same as the receive range. For `chirp`
there is no band check.

### File format (CHIRP generic CSV)

Header row, exactly these 21 columns, and **every** row has all 21 cells
(CHIRP drops rows with missing cells). Written with Python's `csv` module,
lines end in `\r\n`.

`Location,Name,Frequency,Duplex,Offset,Tone,rToneFreq,cToneFreq,DtcsCode,DtcsPolarity,RxDtcsCode,CrossMode,Mode,TStep,Skip,Power,Comment,URCALL,RPT1CALL,RPT2CALL,DVCODE`

Per exported repeater, in the order the request lists them, locations count
up from `start` with no gaps:

- **Location**: whole number.
- **Name**: the call sign, else the location text, else the output frequency
  as `%.3f`. Folded to ASCII (NFKD), uppercased, every character outside
  `A-Z 0-9 - . /` removed, runs of spaces collapsed, cut to the radio's name
  length, trailing spaces stripped.
- **Frequency**: output MHz as `%.6f`.
- **Duplex / Offset**:
  - Receive only: `off` and `0.000000`.
  - No input frequency, or input equal to output: empty Duplex and
    `0.000000`.
  - Input within 50 MHz of the output and in the same receive band of the
    radio (for `chirp`: within 50 MHz): `+` or `-` and the absolute
    difference as `%.6f`.
  - Otherwise: `split` and the input frequency as `%.6f`.
  - Not receive only, `uv82`, and the input is outside the radio's transmit
    range: the repeater is skipped, reason
    `The Baofeng UV-82 cannot transmit on <input> MHz. Export it as receive only.`
- **Tones**: unused tone cells keep CHIRP's defaults: rToneFreq `88.5`,
  cToneFreq `88.5`, DtcsCode `023`, DtcsPolarity `NN`, RxDtcsCode `023`,
  CrossMode `Tone->Tone`. CTCSS values are written as `%.1f`, DCS codes as
  three digits (`D023N` → `023`), polarity `N` stays `N` and `I` becomes `R`.
  - Receive only: only the receive tone (`tone_down`) is used. None gives an
    empty Tone. CTCSS gives `TSQL`, with rToneFreq and cToneFreq both set to
    it. DCS gives `DTCS`, with DtcsCode and RxDtcsCode both set to it and
    DtcsPolarity set to its polarity twice (`NN` or `RR`).
  - Otherwise, with up = `tone_up` and down = `tone_down`:

    | Case | Tone | Cells set |
    |---|---|---|
    | Neither tone | empty | none |
    | Up CTCSS only | `Tone` | rToneFreq = up |
    | Up and down the same CTCSS | `TSQL` | rToneFreq and cToneFreq = it |
    | Up and down the same DCS | `DTCS` | DtcsCode and RxDtcsCode = code, DtcsPolarity = polarity twice |
    | Up DCS only | `Cross` | CrossMode `DTCS->`, DtcsCode = up, DtcsPolarity = up polarity + `N` |
    | Any other combination | `Cross` | see below |

    For any other combination, CrossMode is `<up kind>-><down kind>`, where a
    kind is `Tone`, `DTCS` or empty (for example `Tone->DTCS`, `->Tone`,
    `DTCS->DTCS`). The TX tone goes in rToneFreq or DtcsCode, and the RX tone
    in cToneFreq or RxDtcsCode. DtcsPolarity is the TX polarity followed by
    the RX polarity, using `N` for a side with no DCS.
- **Mode**: `FM`, `NFM` or `AM`. A mode the radio lacks is skipped with
  reason `The <label> cannot use <mode>.`. That covers digital modes (DMR,
  DSTAR, FUSION, P25, NXDN, OTHER) and AM on the `uv82`.
- **Receive range**: checked after the mode. An output outside the radio's
  receive range is skipped, reason `The <label> cannot receive <output> MHz.`
  (`%.3f`). The transmit message above also uses `%.3f` for the input.
- **TStep**: `5.00` when the output is a whole multiple of 5 kHz, else `6.25`
  when it is a multiple of 6.25 kHz, else `2.50`.
- **Skip**: empty. **Power**: the radio's Power value.
- **Comment**: the call sign and location joined with a space. After that
  comes ` | ` and the distinct non-empty source credits joined with `; `: the
  repeater's sources (credit, else the list name), or the request's `credit`
  for `entries`. Control characters are removed and the result is cut to 200
  characters.
- **URCALL, RPT1CALL, RPT2CALL, DVCODE**: empty.

Skipped repeaters do not use a location. When nothing can be exported, the
reply is still 200, with the header row only and `count` 0.

### Service API additions (127.0.0.1:8097)

- `GET /chirp/radios` returns
  `{"radios": [{"id", "label", "first", "last", "default_start", "name_length"}, ...]}`.
  The list holds `uv82` then `chirp`.
- `POST /chirp` takes `{"radio", "start", "receive_only", "ids" | "entries", "credit"}`:
  - `radio` is required and must be one of the ids.
  - `start` is optional, defaulting to the radio's default start. It must
    be a JSON whole number in the radio's location range. Booleans and strings
    are rejected.
  - `receive_only` is optional and defaults to `true`. It must be a boolean.
  - Exactly one of `ids` or `entries`:
    - `ids`: 1 to 500 repeater ids, the same rules as `/freqman`. A merged
      repeater is exported once, and an unknown id is skipped with reason
      `That repeater does not exist.`. Skipped items name `id`.
    - `entries`: 1 to 500 objects, used for RepeaterBook results, which are
      never stored. From each object only `output_mhz`, `input_mhz`,
      `tone_up`, `tone_down`, `mode`, `callsign` and `location` are read,
      validated like `/repeaters/save` (`validate_repeater`). An invalid
      entry is skipped with its error sentence. Skipped items name `index`
      (0-based). Nothing from `entries` is stored or logged.
  - `credit` is optional, used only with `entries`, and is text of at most
    120 characters.

  More exportable repeaters than locations from `start` to `last` is a 400:
  `Only <n> of the <count> repeaters fit in the <label> from location <start> to <last>. Check fewer repeaters or start lower.`
  (`<count>` is the number that could be exported.)
  Any other bad input is a 400 with a sentence.

  Reply:
  `{"text": <csv>, "count": n, "first": start or null, "last": start+n-1 or null, "radio": id, "skipped": [...]}`.

Both paths are added to `GET_ROUTES` and `POST_ROUTES`, and the portal's
`REPEATERS_PATH` allows `chirp` and `chirp/radios`, matched exactly. They
are admin-gated like every `/api/repeaters/` path. `RISKY_POST_PATHS` does
not change.

### Settings → Comms → Repeaters

- New card **"Export for CHIRP"** after "Save to PortaPack":
  - Intro: "Check repeaters in the table above, then download a CHIRP file.
    In CHIRP, read your radio (Radio → Download from radio), then use File →
    Import to add this file, and write it back to the radio."
  - Controls:
    - A **Radio** select, filled from `GET /api/repeaters/chirp/radios` when
      the view is shown.
    - A **First memory location** number input, reset to the radio's
      `default_start` when the radio changes.
    - A **"Receive only (recommended until you are licensed)"** checkbox,
      checked by default, with the hint "The radio will not transmit on
      these channels. Transmitting needs a license for that service and a
      radio certified for it."
    - A **"Download CHIRP file"** button, disabled while the request runs.
  - It sends the checked repeaters' ids (the same selection as Save to
    PortaPack) to `POST /api/repeaters/chirp`. The download is
    `fieldcache-<radio id>-<YYYY-MM-DD>.csv` (local date), made with a `Blob` of
    type `text/csv`, an `<a download>` click, and `URL.revokeObjectURL`.
  - Status: "Downloaded <n> repeaters (locations <first> to <last>) as
    <file>.", followed by the skipped reasons, the same way as the PortaPack
    save. With count 0 it downloads nothing and says "None of the checked
    repeaters can be exported for this radio." plus the reasons.
- In the **RepeaterBook** results:
  - The same three controls, with their own ids.
  - A "Download CHIRP file" button next to "Save to PortaPack".
  - It sends `entries` built from the checked results (only the seven
    fields above) with `credit: "Data courtesy of RepeaterBook.com"`.
  - The same file name and messages.
- The radio list is the only extra request when the view is shown. Nothing is
  written to `localStorage`.

## Repeaters to the handheld radios (phase 5)

The admin checks repeaters (in the main table, or in RepeaterBook results) and
adds them to a radio template on the Handheld tab, which then writes the
template to the radio (see [handheld.md](handheld.md) "Phase 7"). The repeater
service only turns repeaters into channel fields; it never talks to the radio
or the handheld service. Channels are **receive only by default**.

### Radios (`HANDHELD_RADIOS` in `fieldcache_repeaters.py`)

| id | label | name length | receive and transmit (MHz, inclusive) | modes |
|---|---|---|---|---|
| `uv82` | `Baofeng UV-82` | 7 | 136-174 and 400-520 | FM, NFM |
| `dm32` | `Baofeng DM-32UV` | 15 | 136-174 and 400-480 | FM, NFM, DMR |

`HANDHELD_TONES` are the 50 CTCSS tones of the handheld (`67.0` ... `254.1`,
as in handheld.md) and `HANDHELD_DCS` its 105 DCS codes (copied as literals;
the repeater service does not import the handheld service).

### `POST /handheld`

`{"radio", "receive_only", "ids" | "entries", "credit"}`, validated like `POST
/chirp` (`radio` one of the ids above, else 400 "Choose a radio: uv82 or
dm32."; `receive_only` optional boolean, default `true`; exactly one of `ids`
(1-500, merged repeaters once, unknown id skipped with "That repeater does not
exist.") or `entries` (1-500 objects; read only `output_mhz`, `input_mhz`,
`tone_up`, `tone_down`, `mode`, `callsign`, `location` and `color_code`,
validated with `validate_repeater`; an invalid entry is skipped with its
sentence; nothing is stored or logged); `credit` optional, at most 120
characters, unused).

Reply: `{"radio", "label", "channels": [...], "count", "skipped": [{"id" or
"index", "reason"}]}`. `count` is the number of channels. Channel objects hold
exactly the keys listed below (the handheld service refuses any other key).
Each repeater, in the request's order:

1. A mode the radio lacks: skipped, "The <label> cannot use <mode>."
2. The output outside the radio's range: skipped, "The <label> cannot receive
   <output> MHz." (`%.3f`).
3. A frequency that is not a multiple of 2,500 Hz or 6,250 Hz (Hz =
   `round(MHz * 1,000,000)`): skipped, "<MHz> MHz is not on a 2.5 or 6.25 kHz
   step." (`%.4f`). Checked for the output, and for the input whenever the
   input is used.
4. A tone that is not in `HANDHELD_TONES` (within 0.05) or `HANDHELD_DCS`,
   when that tone is used: skipped, "The tone <tone> cannot be used on the
   <label>."
5. When not receive only and the repeater has an input frequency different
   from its output, the input outside the radio's range: skipped, "The <label>
   cannot transmit on <input> MHz. Add it as receive only." (`%.3f`).

**Name.** The call sign, else the location, else the output as `%.3f`, folded
to ASCII (NFKD). For `uv82`: uppercased, every character outside `A-Z 0-9 -
. /` and space removed. For `dm32`: every character outside `0x20`-`0x7E`
removed. Then runs of spaces become one, trimmed, cut to the name length and
trimmed again. `dm32` names with a suffix (below) cut the name first so the
whole fits in 15 characters.

**UV-82 channel** (`encode_channel` fields): `name`, `rx_mhz` (output, `%.6f`),
`duplex`, `offset_mhz`, `tx_mhz`, `tone_mode`, `rtone`, `ctone`, `dtcs`,
`rx_dtcs`, `dtcs_polarity`, `cross_mode`, `power` `"High"`, `mode` (`FM` or
`NFM`), `scan` `true`, `bcl` `false`.

- Duplex: receive only `off` (`offset_mhz` `"0"`, `tx_mhz` null). No input, or
  input equal to output: `""` and `"0"`. Input within 50 MHz of the output and
  in the same range: `+` or `-`, `offset_mhz` the difference as `%.6f`.
  Otherwise `split`, `tx_mhz` the input as `%.6f` (`offset_mhz` `"0"`).
- Tones: the same cases as the CHIRP export (receive only uses only
  `tone_down`), written as fields: CHIRP's `Tone` column is `tone_mode`,
  rToneFreq `rtone`, cToneFreq `ctone` (numbers), DtcsCode `dtcs`, RxDtcsCode
  `rx_dtcs` (integers), DtcsPolarity `dtcs_polarity` (`N`/`R`, `I` becomes
  `R`), CrossMode `cross_mode`. Unused fields keep `88.5`, `88.5`, `23`, `23`,
  `"NN"`, `"Tone->Tone"`. For `TSQL` both `rtone` and `ctone` are the tone.

**DM-32UV analog channel** (`check_fields` fields): `name`, `rx_mhz` (output,
`%.5f`), `tx_mhz` (null when receive only or when there is no input or it
equals the output; else the input, `%.5f`), `receive_only`, `scan` `false`,
`power` `"High"`, `bandwidth` (`25 kHz` for FM, `12.5 kHz` for NFM),
`rx_tone` (`tone_down` or `""`), `tx_tone` (`""` when receive only, else
`tone_up` or `""`), `mode` `"Analog"`. Tones are written as `%.1f` or `D023N`.

**DM-32UV DMR channels** (mode DMR). No `color_code`: skipped, "The color code
of this DMR repeater is not known." Every channel has `name`, `mode`
`"Digital"`, `rx_mhz` (`%.5f`), `tx_mhz`, `receive_only`, `scan` `false`,
`power` `"High"`, `bandwidth` `"12.5 kHz"`, `rx_tone` `""`, `tx_tone` `""`,
`color_code`, `time_slot`, `talk_group`, `radio_id` `1`.

- **Receive only:** one channel per time slot: the distinct `slot` values of
  the repeater's `talkgroups` (ascending), or 1 and 2 when none is known.
  Name `<name> TS<slot>`; `tx_mhz` null; `receive_only` `true`; `talk_group`
  null.
- **Transmit:** no input: skipped, "This DMR repeater has no input frequency.
  Add it as receive only." No talkgroups (always so for `entries`): skipped,
  "No talk groups are listed for this DMR repeater, so there is nothing to call.
  Add it as receive only." Otherwise one channel for each of the first 16
  talkgroups in list order: name `<name> <tg>`; `tx_mhz` the input (`%.5f`);
  `receive_only` `false`; `time_slot` the talkgroup's slot or 1; `talk_group`
  `{"number": tg, "name", "call_type": "Group Call"}` where `name` is the
  talkgroup's name from the `talkgroups` table (folded and cut like a `dm32`
  name, to 16 characters) or `TG <tg>` when it has none.

`handheld` is added to `POST_ROUTES` and the portal's `REPEATERS_PATH` (matched
exactly, admin only). `RISKY_POST_PATHS` does not change.

### Settings → Comms → Repeaters (phase 5)

- New card **"Put on a radio"** after "Export for CHIRP":
  - Intro: "Add the checked repeaters to a radio template on the Handheld tab.
    Then open the template there and write it to the radio."
  - A **Template** select filled from `GET /api/handheld/templates` when the
    view is shown: one option per template, "<name> (<label>)". With none: the
    line "Make a template on the Handheld tab first (from a backup of your
    radio)." and the button disabled. When the handheld service does not
    answer: "The Handheld service is not available." and the button disabled.
  - A **Zone name** text box (`maxlength` 10, default `Repeaters`), shown only
    when the chosen template's `radio` is `dm32`.
  - A **"Receive only (recommended until you are licensed)"** check box,
    checked by default. When it is not checked, the card shows the handheld
    `TX_NOTE` (exact text, handheld.md Phase 7) under it.
  - For a `dm32` template, the hint: "DMR repeaters become one receive-only
    channel per time slot, or, with transmit, one channel per listed talk
    group (up to 16)."
  - An **"Add to template"** button, disabled while it runs. It sends the
    checked repeaters' ids to `POST /api/repeaters/handheld` (`radio` = the
    template's `radio`). With `count` 0 it says "None of the checked repeaters
    can be added to this radio." plus the skipped reasons. Otherwise it posts
    `{"id", "channels", "zone"}` (`zone` only for `dm32`: the trimmed zone
    name, or null when empty) to `POST /api/handheld/templates/add_channels`
    and says "Added <n> channels to <template name>." ("1 channel"), then for
    `dm32` "In the zone <names joined by ', '>." when zones were made, then the
    skipped reasons the same way as the PortaPack save, then "Open the Handheld
    tab to write the template to the radio." An error answer shows its
    sentence.
- In the **RepeaterBook** results: the same controls with their own ids and an
  "Add to template" button, sending `entries` (the seven CHIRP fields plus
  `color_code`) with `credit: "Data courtesy of RepeaterBook.com"`.
- The template list is the only extra request when the view is shown. Nothing
  is written to `localStorage`.

## Not built yet

Writing contacts lists from RadioID.net to the DM-32UV.
