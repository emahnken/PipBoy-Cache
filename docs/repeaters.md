# Repeaters (phase 1: your own lists, map layer, PortaPack lists)

PipBoy-Cache keeps a directory of radio repeaters that the admin imports from
files they are allowed to use (for example their own RepeaterBook export for
personal use, a club's CSV, or a CHIRP file). Phase 1 works fully offline: no
internet access and no API keys. Later phases add free online sources
(OpenStreetMap, BrandMeister), RepeaterBook with the owner's personal token, and
DM-32 programming files.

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

## Not in phase 1

Online sources, API keys, scheduled updates, DM-32 export.
