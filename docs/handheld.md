# Handheld radio (Baofeng UV-82)

Status: phase 5a (read only). First read from a real UV-82 (firmware N822413) on
December 2, 2026. Phase 5a.2 adds the full backup (all of the radio's extra
memory) and a read-only settings view. Phase 5a.3 adds cable detection.
Phase 5b adds templates and writing channels to the radio (see "Phase 5b"). Phase 5c adds a rules
check for transmit channels (see "Phase 5c"). Phase 5d exports a
template for the DM-32 (see "Phase 5d"). Phase 6a reads the Baofeng DM-32UV
itself, read only (see "Phase 6a" and `docs/dm32.md`).

Field Cache can read the channels stored in a Baofeng UV-82 through its USB
programming cable, keep the result as a backup, and show the channels on the
Comms > Handheld tab. From phase 5b it can also keep channel templates, edit
them, and write a template to the radio.

**What can be written.** The service sends only the bytes on a fixed allowlist
(below). Reading never changes the radio and never makes it transmit. The clone
*write* command (`X`, 0x58) is on the allowlist only for the radio's channel
memory (radio `0x0000`-`0x07FF`) and channel names (radio `0x1000`-`0x17FF`),
16 bytes at a time. Settings, VFOs, DTMF codes, calibration and band limits are
never written: the service refuses to send a write to any other address, even by
mistake. Every write job backs up the radio first and reads it back afterward to
check the result. Writing never makes the radio transmit.

The protocol facts below were taken from the public CHIRP UV-5R driver
(`chirp/drivers/uv5r.py`) as a reference only. Field Cache's code is its own
(CHIRP is GPL, Field Cache is MIT); no CHIRP code is copied.

## Cable and port

The programming cable is a USB serial adapter (Prolific, CH340 or FTDI chip)
with a two-pin Kenwood (K1) plug. On Linux it appears as `/dev/ttyUSB*`. Setting
`serial_port` is `auto` or a path under `/dev/`, for example
`/dev/serial/by-id/usb-1a86_USB2.0-Serial-if00-port0`.

### Cable detection (phase 5a.3)

Mesh radios (Meshtastic boards) often use the same USB serial chips and also
appear as `/dev/ttyUSB*`, and `ttyUSB0`/`ttyUSB1` can swap after a reboot, so
the service looks at what each port is instead of taking the first one.

**Devices.** `list_serial_devices(dev_root="/dev", sys_root="/sys")` lists every
`ttyUSB*` and `ttyACM*` node in `dev_root`, sorted by name. Paths in the result
are always written as `/dev/<name>` (logical paths); the service maps a logical
`/dev/X` to `<dev_root>/X` whenever it checks or opens a port, so tests can use a
fake tree. For each node:

- `by_id`: the logical path of the `<dev_root>/serial/by-id/*` symlink that
  resolves to this node (`/dev/serial/by-id/<name>`), or null.
- USB facts: when the node is a character device, resolve
  `<sys_root>/dev/char/<major>:<minor>` (from the node's `st_rdev`); otherwise,
  or when that does not exist, resolve `<sys_root>/class/tty/<name>/device`.
  From there walk up at most 5 parent folders to the first one with an
  `idVendor` file. Read `idVendor`, `idProduct` (lowercase 4-digit hex strings),
  `manufacturer` and `product` (stripped text) from it; any missing file is null.

**Container pass-through.** Proxmox can pass the cable into a container under
its by-id name only (`pct set <ct> -devN /dev/serial/by-id/<cable>` creates the
device node at that path, with no `ttyUSB*` node). So after the `ttyUSB*` and
`ttyACM*` nodes, the list also has every entry of `<dev_root>/serial/by-id` that
is **not a symlink** and whose real path is not already listed, sorted by name;
its `path` and `by_id` are both `/dev/serial/by-id/<entry>`, and its USB facts
come from the rules above (on a real container the `dev/char` lookup finds them).
- `chip` and `kind` from the vendor:product table below.
- `in_use`: null, `"PortaPack"` or `"Mesh radio"` (see In use).
- `label`: `<chip or "Unknown chip"> <product or "USB serial device"> (<path>)`,
  for example `CH340 USB2.0-Serial (/dev/ttyUSB0)`.

Device JSON: `{"path", "by_id", "vid", "pid", "manufacturer", "product",
"chip", "kind", "in_use", "label"}`.

| vendor:product | chip | kind |
| --- | --- | --- |
| `1a86:7523` | CH340 | `cable` |
| `067b:2303`, `067b:23a3` | Prolific PL2303 | `cable` |
| `0403:6001`, `0403:6015` | FTDI | `cable` |
| `10c4:ea60` | Silicon Labs CP210x | `mesh` |
| `1a86:55d4` | CH9102 | `mesh` |
| `303a:*` | Espressif | `mesh` |
| `239a:*` | Adafruit nRF52 | `mesh` |
| `1d50:*` | HackRF / PortaPack | `portapack` |
| anything else, or no USB facts | null | `other` |

A cable with a CP210x chip is listed as `mesh`; the owner can still choose it by
hand.

**In use.** On every status and download the service asks the other two local
services, `GET <FIELDCACHE_SIGINT_URL>/status` (default `http://127.0.0.1:8096`)
and `GET <FIELDCACHE_MESH_URL>/status` (default `http://127.0.0.1:8095`), each
with a 1 second timeout; any failure is ignored.

- PortaPack: when `enabled` is true and `device` is a `/dev/` path, the device
  whose real path (after mapping and resolving symlinks) is the same is `in_use`
  `"PortaPack"`.
- Mesh: when `enabled` is true and `transport` is `"serial"`: if `target` is a
  `/dev/` path, that device is `in_use` `"Mesh radio"`; if `target` is `"auto"`,
  every device of kind `mesh` is `in_use` `"Mesh radio"`.

**Automatic choice.** `choose_auto(devices)` returns `(path, problem)`. The
candidates are devices of kind `cable` that are not in use. Exactly one: its
`by_id` (or `path` when there is none) and no problem. None: `(None, "No
programming cable was found. Plug in the cable, or choose its port under
Programming cable.")`. More than one: `(None, "More than one programming cable is
plugged in. Choose one under Programming cable.")`.

**Chosen by hand.** A `serial_port` path that is missing: "The programming cable
<path> was not found." A path that resolves to a device in use: "That port is in
use by the PortaPack. Choose the programming cable instead." or "That port is in
use by the mesh radio. Choose the programming cable instead." (400, the download
does not start).

Serial settings: 9600 baud, 8 data bits, no parity, 1 stop bit, read timeout
1 second, write timeout 2 seconds. The service opens the port only for one
download and closes it afterward.

## Read protocol (Baofeng UV-5R family, UV-82 ident)

`ACK` is 0x06. Addresses are radio memory addresses.

1. Clear the input buffer.
2. Send the UV-82 magic `50 BB FF 20 13 01 05` **one byte per write**, sleeping
   10 ms after each byte.
3. Read 1 byte. It must be `ACK`; anything else (or nothing) fails with the
   "did not answer" sentence.
4. Send `02`.
5. Read the ident one byte at a time, at most 12 bytes, stopping right after a
   `DD` byte. An 8-byte reply is the ident. A 12-byte reply is reduced to 8 bytes:
   byte 0, byte 3, byte 5, then bytes 7 to 11. Any other length fails with the
   "unknown identification" sentence.
6. Send `ACK`, read 1 byte. It must be `ACK`, else the "refused" sentence.
7. Read 64-byte blocks in this exact order (`READ_ADDRESSES`, 102 blocks):
   `0x1E80` (read first and thrown away: newer radios return bad aux data unless
   another block is read first), `0x1EC0`, `0x1FC0` (the dropped-byte check),
   then `0x0000` to `0x17C0` in steps of `0x40`, then `0x1F00`, `0x1F40`,
   `0x1F80`.
   **Dropped byte:** some firmware drops a byte when `0x1FC0` is read as one
   64-byte block. If byte 15 of the `0x1FC0` block (radio `0x1FCF`) is `FF`, the
   radio has this problem: after the 102 blocks above, read `0x1FC0`, `0x1FD0`,
   `0x1FE0`, `0x1FF0` as 16-byte blocks (`SMALL_READ_ADDRESSES`, size byte `10`)
   and use those for radio `0x1FC0`-`0x1FFF` instead (106 blocks in all).
   Progress `total` is 102 until the check, and 106 from then on when the byte is
   dropped. A real UV-82 (N822413) reads `0x1FC0` fine as one block.
   For each block:
   - Send 4 bytes: `53` (`S`), the address as 2 bytes big-endian, the size
     (`40`, or `10` for the small blocks).
   - For every block **except the first**, read 1 byte first; it must be `ACK`
     (the radio's answer to the previous block's `ACK`).
   - Read the 4-byte header: `58` (`X`), the same address big-endian, the same
     size. Any difference fails with the "unexpected reply" sentence.
   - Read exactly that many data bytes (short read: "unexpected reply" sentence).
   - Send `ACK`, then sleep 50 ms.
8. Close the port. Nothing else is sent; the radio leaves clone mode by itself.

### Outgoing allowlist (`check_outgoing`)

Every write to the port goes through `check_outgoing(data)`, which raises
`ForbiddenBytes` unless `data` is exactly one of:

- one byte that appears in the UV-82 magic;
- `02` or `06` alone;
- 4 bytes `53 hi lo 40` where the address is in `READ_ADDRESSES`;
- 4 bytes `53 hi lo 10` where the address is in `SMALL_READ_ADDRESSES`;
- (phase 5b) 20 bytes `58 hi lo 10` followed by 16 data bytes, where the address
  is in `WRITE_ADDRESSES`: radio `0x0000`-`0x07F0` and `0x1000`-`0x17F0`, in
  steps of `0x10` (256 addresses, ascending). A write to any other address, a
  write of another size, or a `58` header without exactly 16 data bytes is
  refused.

## Backup image

A backup is the raw bytes, `IMAGE_SIZE` = `0x1948` bytes. This is the same
layout and size as a CHIRP UV-5R image (without CHIRP's metadata trailer):

| Image offset | Contents |
| --- | --- |
| `0x0000`-`0x0007` | ident (8 bytes) |
| `0x0008`-`0x1807` | radio `0x0000`-`0x17FF` |
| `0x1808`-`0x1947` | radio `0x1EC0`-`0x1FFF` |

Radio `0x1F00`-`0x1FBF` holds the radio's factory calibration (squelch and
power tuning). The backup keeps it so a later restore can put it back exactly;
the page shows only the squelch tables from it.

Backups made before phase 5a.2 are `LEGACY_IMAGE_SIZE` = `0x1848` bytes (they
stop at radio `0x1EFF`). They still decode: channels and every setting except
the band limits and squelch tables, and `complete` is false.

Firmware string: image `0x1838`-`0x1845` (14 bytes, radio `0x1EF0`), as ASCII
with `FF` and `00` bytes removed and spaces trimmed. It is a known UV-82 when it
contains any of `US2S2`, `B82S`, `BF82`, `N82-2`, `N822`; otherwise the
warning is: "This radio reported firmware <firmware>, which is not a known
UV-82 version. Check the channels against the radio before relying on them."
(`<firmware>` is `(none)` when empty.)

### Channels (128, locations 0-127)

Channel `n` is 16 bytes at image `0x0008 + 16n`. Bit fields are listed from the
most significant bit.

| Byte | Field |
| --- | --- |
| 0-3 | receive frequency, little-endian BCD, 10 Hz units (146.940 MHz = `00 40 69 14`) |
| 4-7 | transmit frequency, same format |
| 8-9 | receive tone, unsigned 16-bit little-endian |
| 10-11 | transmit tone, same |
| 12 | 3 unused, `isuhf`:1, `scode`:4 |
| 13 | 7 unknown, `txtoneicon`:1 |
| 14 | `mailicon`:3, 3 unknown, `lowpower`:2 |
| 15 | 1 unknown, `wide`:1, 2 unknown, `bcl`:1, `scan`:1, `pttid`:2 |

- **Empty:** byte 0 is `FF`. Empty channels are left out of the list.
- **Unreadable:** a receive frequency with a nibble above 9 is not shown; its
  location goes in `unreadable`.
- **Name:** 7 bytes at image `0x1008 + 16n`. `FF` and `00` become spaces,
  other bytes outside printable ASCII (0x20-0x7E) become `?`, then trailing
  spaces are removed.
- **Duplex:** transmit bytes all `FF` or all `00`, or a nibble above 9: `off`
  (receive only, `tx_mhz` null, offset 0). Equal to receive: `""`. Differs by more
  than 70 MHz: `split` (offset = the transmit frequency). Otherwise `-` when
  transmit is lower, `+` when higher (offset = the difference).
- **Tones:** `0` or `FFFF` is off. A value of 600 (0x258) or more is CTCSS:
  Hz = value / 10. 1-105 is DTCS normal polarity: code = `DTCS_CODES[value-1]`.
  106-210 is DTCS reversed: code = `DTCS_CODES[value-106]`. Any other value is
  treated as off and adds the note "Unknown tone value 0x%04X." to the channel.
  `DTCS_CODES` (105 codes, sorted): 23, 25, 26, 31, 32, 36, 43, 47, 51, 53, 54,
  65, 71, 72, 73, 74, 114, 115, 116, 122, 125, 131, 132, 134, 143, 145, 152,
  155, 156, 162, 165, 172, 174, 205, 212, 223, 225, 226, 243, 244, 245, 246,
  251, 252, 255, 261, 263, 265, 266, 271, 274, 306, 311, 315, 325, 331, 332,
  343, 346, 351, 356, 364, 365, 371, 411, 412, 413, 423, 431, 432, 445, 446,
  452, 454, 455, 462, 464, 465, 466, 503, 506, 516, 523, 526, 532, 546, 565,
  606, 612, 624, 627, 631, 632, 645, 654, 662, 664, 703, 712, 723, 731, 732,
  734, 743, 754.
- **Tone mode** (transmit tone = `rtone`/`dtcs`, receive tone = `ctone`/`rx_dtcs`):
  transmit CTCSS only: `Tone`. Both CTCSS and equal: `TSQL`. Both DTCS with
  equal codes: `DTCS`. Neither: `""`. Anything else: `Cross` with
  `cross_mode` `"<tx>-><rx>"`, each side `""`, `Tone` or `DTCS` (for example
  `->Tone`, `Tone->DTCS`, `DTCS->DTCS`). `cross_mode` is `""` unless `Cross`.
- **Power:** `lowpower` 0 is `High` (4.0 W), 1 is `Low` (1.0 W), other values
  `Unknown` (watts null).
- **Mode:** `wide` 1 is `FM`, 0 is `NFM`. **Scan:** `scan` 1 means the channel is
  scanned. **BCL:** busy channel lockout.

Channel JSON: `location`, `name`, `rx_mhz` (string, 6 decimals, for example
`"146.940000"`), `tx_mhz` (string or null), `duplex`, `offset_mhz` (string, 6
decimals; `"0.000000"` for `""` and `off`), `tone_mode`, `rtone` (number or
null), `ctone` (number or null), `dtcs` (number or null), `rx_dtcs` (number or
null), `dtcs_polarity` (2 letters, transmit then receive, `N` or `R`; `"NN"`
when no DTCS), `cross_mode`, `power`, `watts`, `mode`, `scan` (bool), `bcl`
(bool), `notes` (list of strings).

### Settings (read only)

`settings` is a list of `{"group", "name", "value"}` in this order, every
value a string. Offsets are image offsets. Bits are counted from 0 (least
significant) to 7. Rules:

- **list[...]:** the byte (or bits) index the list; a value outside it is
  `Unknown (0x<HH>)` (2 uppercase hex digits).
- **on/off:** 0 is `Off`, 1 is `On`, anything else `Unknown (0x<HH>)`.
- **number:** the value as a decimal string.
- **digits:** one decimal digit per byte, most significant first; any byte above
  9 makes the value `Unknown`.
- **text:** bytes decoded like channel names (`FF`/`00` become spaces, other
  non-printable bytes `?`), then spaces trimmed.
- **dtmf:** bytes index `0123456789 *#ABCD`; stop at the first byte of `1F` or
  more; a byte from `11` to `1E` is `?`; empty is `(none)`.
- **tone:** like channel tones: `Off`, `100.0 Hz`, `D023N` or `D754R`, or
  `Unknown (0x<HHHH>)`.

| Group | Name | Source | Value |
| --- | --- | --- | --- |
| Basic | Squelch level | `0x0E28` | number |
| Basic | Battery saver | `0x0E2B` | list[Off, 1:1, 1:2, 1:3, 1:4] |
| Basic | Backlight timeout | `0x0E2E` | number |
| Basic | Beep | `0x0E30` | on/off |
| Basic | Timeout timer | `0x0E31` | 0-39: `<15*(v+1)> sec`; 40: `Off`; else `Unknown (0x<HH>)` |
| Basic | Voice prompts | `0x0E36` | list[Off, English, Chinese] |
| Basic | Roger beep (transmit) | `0x0E4F` | on/off |
| Basic | Roger beep (receive) | `0x0E50` | list[Off, A, B] |
| Basic | Automatic key lock | `0x0E40` | on/off |
| Basic | Keypad lock | `0x0E55` | on/off |
| Scan and receive | VOX sensitivity | `0x0E2C` | list[Off, 1 ... 10] |
| Scan and receive | Dual watch | `0x0E2F` | on/off |
| Scan and receive | Dual watch transmit priority | `0x0E4A` | list[Off, A, B] |
| Scan and receive | Scan resume | `0x0E3A` bits 1-0 | list[TO, CO, SE] |
| Scan and receive | Busy channel lockout | `0x0E3F` | on/off |
| Scan and receive | Squelch tail elimination | `0x0E4B` | on/off |
| Scan and receive | Repeater squelch tail elimination | `0x0E4C` | list[Off, 1 ... 10] |
| Scan and receive | Repeater tail delay | `0x0E4D` | list[Off, 100 ms, 200 ms ... 1000 ms] |
| Scan and receive | Alarm mode | `0x0E48` | list[Site, Tone, Code] |
| Display | Display mode A | `0x0E3D` | list[Channel, Name, Frequency] |
| Display | Display mode B | `0x0E3E` | same |
| Display | Standby LED | `0x0E45` | list[Off, Blue, Orange, Purple] |
| Display | Receive LED | `0x0E46` | same |
| Display | Transmit LED | `0x0E47` | same |
| Display | Power-on display | `0x0E4E` | list[Full, Message] |
| Display | Power-on message | `0x1828` 7 bytes + `0x182F` 7 bytes | text of each line, joined with ` / ` when both are non-empty; `(none)` when both are empty |
| Display | Factory message | `0x1818` 7 bytes + `0x181F` 7 bytes | same |
| Work mode | Active display | `0x0E52` bit 7 | list[A, B] |
| Work mode | Work mode | `0x0E54` | list[Frequency, Channel] |
| Work mode | Channel A | `0x0E7E` bits 6-0 | number |
| Work mode | Channel B | `0x0E7F` bits 6-0 | number |
| Work mode | VFO A frequency | `0x0F10` 8 digits, 10 Hz units | `146.520000 MHz` (6 decimals) |
| Work mode | VFO A shift | `0x0F24` bits 5-4 | list[Off, +, -] |
| Work mode | VFO A offset | `0x0F18` 6 digits, kHz | `0.600 MHz` (3 decimals) |
| Work mode | VFO A receive tone | `0x0F1E` little-endian 16-bit | tone |
| Work mode | VFO A transmit tone | `0x0F20` little-endian 16-bit | tone |
| Work mode | VFO A power | `0x0F27` bit 7 | list[High, Low] |
| Work mode | VFO A bandwidth | `0x0F27` bit 6 | list[Wide, Narrow] |
| Work mode | VFO A step | `0x0F26` bits 6-4 | list[2.5, 5.0, 6.25, 10.0, 12.5, 20.0, 25.0, 50.0], then ` kHz` |
| Work mode | VFO B frequency, shift, offset, receive tone, transmit tone, power, bandwidth, step | the same 8 rows at `0x0F30`-`0x0F47` (named `VFO B ...`) | same |
| Work mode | FM radio preset | `0x0F56` big-endian 16-bit | `92.3 MHz` (value / 10, 1 decimal); 0 or `FFFF`: `(none)` |
| DTMF | PTT-ID | `0x0E3B` | list[Off, BOT, EOT, Both] |
| DTMF | PTT-ID delay | `0x0E3C` | number |
| DTMF | ANI code | `0x0CB2` 5 bytes | dtmf |
| DTMF | ANI ID | `0x0CB7` bits 1-0 | list[Off, BOT, EOT, Both] |
| DTMF | Alarm code | `0x0C92` 3 bytes | dtmf |
| DTMF | DTMF sidetone | `0x0E38` | list[Off, DT-ST, ANI-ST, DT+ANI] |
| DTMF | DTMF speed (on) | `0x0CBA` | 0-195: `<50+10*v> ms`; else `Unknown (0x<HH>)` |
| DTMF | DTMF speed (off) | `0x0CBB` | same |
| DTMF | PTT-ID code 1 ... PTT-ID code 15 | `0x0B08 + 16(n-1)`, 5 bytes | dtmf; only codes that are not `(none)` are listed |
| Band limits | VHF transmit | `0x1908` | on/off |
| Band limits | VHF range | `0x1909` and `0x190B`, 2 bytes each, big-endian BCD MHz | `136-174 MHz`; a nibble above 9: `Unknown` |
| Band limits | UHF transmit | `0x190D` | on/off |
| Band limits | UHF range | `0x190E` and `0x1910` | same |
| Squelch thresholds | VHF squelch levels | `0x18A8` 10 bytes | decimals joined with `, ` |
| Squelch thresholds | UHF squelch levels | `0x18C8` 10 bytes | same |

The Band limits and Squelch thresholds groups appear only in full
(`IMAGE_SIZE`) backups.

## Python interface (`app/fieldcache_handheld.py`)

Standard library plus `pyserial` (apt `python3-serial`, imported only when a
real port is opened). The graders import these names:

- `MAGIC_UV82`, `ACK`, `READ_ADDRESSES`, `SMALL_READ_ADDRESSES`, `IMAGE_SIZE`,
  `LEGACY_IMAGE_SIZE`, `DTCS_CODES`
- `class ForbiddenBytes(Exception)`, `def check_outgoing(data)`
- `class CloneError(Exception)`: its message is the user-facing sentence.
- `def download_image(port, progress=None, sleep=time.sleep) -> bytes`: `port`
  has `write(bytes)`, `read(n) -> bytes` (short on timeout) and
  `reset_input_buffer()`. Calls `progress(done, total)` after each block (total
  102, or 106 with a dropped byte). Returns `IMAGE_SIZE` bytes.
- `def decode_image(image) -> dict`: `{"firmware", "known_model", "warning",
  "channels", "unreadable", "complete", "settings"}`. Raises `ValueError` unless
  the length is `IMAGE_SIZE` or `LEGACY_IMAGE_SIZE`. `settings` is the list
  described under Settings.
- `class SimulatedUV82(image=None, delay=0.0)`: a fake radio with the same port
  methods, speaking this protocol, loaded with `image` (default `seed_image()`),
  sleeping `delay` seconds per block. It records every write in `.writes` (a list
  of bytes).
- `def seed_image() -> bytes`: the simulator's image (see below).
- `def list_serial_devices(dev_root="/dev", sys_root="/sys") -> list` and
  `def choose_auto(devices) -> (path, problem)` (Cable detection). The listed
  devices have `in_use` null; the service fills it in.
- Phase 5b: `WRITE_ADDRESSES`, `TONES`, `MAX_TEMPLATES` (50), `WRITE_PAUSE`
  (3.0), `class ChannelError(ValueError)`, `def encode_channel(fields,
  old=None) -> bytes` (32 bytes), `def apply_template(image, records) -> bytes`,
  `def write_image(port, make_target, progress=None, sleep=time.sleep)`, and
  `SimulatedUV82.image()` (see Phase 5b).
- Phase 5c: `def check_rules(channels, license) -> list` (see Phase 5c).
- Phase 5d: `DM32_HEADER`, `DM32_BANDS`, `def dm32_csv(...)` (see Phase 5d).

### Simulated radio

`--simulate` uses `SimulatedUV82` instead of a cable (`device` is
`"simulated"`), waiting `--sim-delay` seconds (default 0.03) per block so progress
is visible. Its ident is `AA 30 76 04 00 05 20 DD`, its firmware bytes are
ASCII `N82-2` followed by nine `FF` bytes (firmware `N82-2`), and its other
non-`FF` bytes are listed below the channels (everything else is `FF`). Its
channels are:

| Loc | Name | Receive | Transmit | Tones | Power | Mode | Scan |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | W7TST | 146.940 | 146.340 | transmit CTCSS 100.0 | High | FM | yes |
| 1 | NOAA1 | 162.550 | off | none | Low | FM | no |
| 2 | UHF RPT | 444.100 | 449.100 | 127.3 both ways | Low | NFM | yes |
| 3 | DCS | 446.000 | 446.000 | DTCS 023 both ways, normal | High | NFM | yes |
| 5 | XBAND | 145.500 | 435.000 | receive DTCS 754 reversed only | High | FM | no |

Other simulator bytes (image offsets, hex):

- `0x0B08`: `02 00 02 00 02` (PTT-ID code 1 = `20202`); `0x0B18`: `01 01 01 01 01`.
- `0x0C88` (52 bytes): `02 02 02 FF FF 03 03 03 FF FF 01 01 09 FF FF 00 05 05 05
  FF FF 06 06 06 FF FF 07 07 07 FF FF 01 06 00 06 00 06 07 00 07 00 07 08 00 08
  00 08 02 1F 03 03 03`
- `0x0E28` (46 bytes): `03 00 00 03 00 01 05 00 01 03 00 00 00 00 01 00 03 00
  00 00 05 01 01 00 00 00 00 00 00 03 01 02 00 00 00 01 05 00 01 00 00 00 9F 01
  01 00`
- `0x0E7E`: `00 02` (channel A 0, channel B 2).
- `0x0F10` (VFO A, 24 bytes): `01 04 06 05 02 00 00 00 00 00 00 06 00 00 00 00
  E8 03 00 FF 20 00 60 00` (146.520000 MHz, shift -, offset 0.600, transmit tone
  100.0 Hz).
- `0x0F30` (VFO B, 24 bytes): `04 04 06 00 00 00 00 00 00 00 00 00 00 00 00 00
  00 00 01 FF 00 00 40 C0` (446.000000 MHz, step 12.5, Low, Narrow).
- `0x0F56`: `03 9B` (FM preset 92.3 MHz).
- `0x1818`: ASCII `SIM0001` then 7 spaces (factory message).
- `0x1828`: ASCII `FIELD C` then `ACHE  ` (power-on message).
- `0x18A8`: `00 16 17 18 19 1A 1B 1C 1D 1E` (VHF squelch levels); `0x18C8`:
  `00 11 12 13 14 15 16 17 18 19` (UHF squelch levels).
- `0x1908`: `01 01 36 01 74 01 04 00 05 20` (VHF 136-174 and UHF 400-520 MHz,
  transmit on for both).
- `0x1912`: `00 0E 0F 10 11 15` (radio `0x1FCA`-`0x1FCF`; like a real UV-82, the
  dropped-byte check byte at radio `0x1FCF` is not `FF`, so the simulator reads
  the 102-block way).

## Service (`fieldcache-handheld`, port 8098)

`python3 app/fieldcache_handheld.py --data-dir DIR --listen 127.0.0.1 --port 8098
[--simulate] [--sim-delay S] [--dev-root D] [--sys-root S]` (the last two are for
tests; defaults `/dev` and `/sys`). Data lives in `DIR/handheld` (mode 0700):
`settings.json` and `backups/<id>.img` + `backups/<id>.json`. Backup ids are
`YYYYMMDD-HHMMSS` in local time, with `-2`, `-3`, ... added on a clash; any id
not matching `^\d{8}-\d{6}(-\d{1,3})?$` is refused before touching the disk.
Requests come only from the portal; the service listens on loopback.

JSON API (errors are `{"error": "<sentence>"}` with a 4xx/5xx status):

- `GET /api/handheld/status` → `{"serial_port", "device", "simulate",
  "radio": "uv82", "radios": [{"id": "uv82", "label": "Baofeng UV-82"}], "job",
  "backups", "devices", "auto_device", "auto_problem"}`. `devices` is the device
  list (Cable detection); `auto_device` and `auto_problem` are `choose_auto`'s
  answer. `device` is the port a download would use now: `"simulated"`; for
  `auto` the `auto_device`; for a chosen path the path when it exists; else null.
  `job` is the current or last job or null; `backups` is the count. In simulate
  mode `devices` is still the real list.
- `POST /api/handheld/settings` `{"serial_port"?, "radio"?}` → status. `serial_port`
  is `auto` or a path under `/dev/` (at most 200 characters, no `..`); `radio` is
  `uv82` or (phase 6a) `dm32`. Unknown keys: 400 "Unknown setting: <key>".
- `POST /api/handheld/download` `{}` → 202 `{"job": job}`. A running job: 409 "A
  download is already running." Not simulating and no usable port: 400 with the
  `auto_problem` sentence, or for a chosen path the "not found" or "in use"
  sentence (Cable detection).
  More than 100 backups: 400 "There are already 100 backups. Delete some first."
- `GET /api/handheld/job` → `{"job": job or null}`. Job: `{"id", "state"
  ("running" | "done" | "failed"), "done", "total", "message", "error",
  "backup_id", "started"}`. `message` while running: "Reading block <done> of <total>."
- `GET /api/handheld/backups` → `{"backups": [meta, ...]}`, newest first. Meta:
  `{"id", "created" (ISO 8601 local time), "radio": "uv82", "label", "firmware",
  "known_model", "channel_count", "size", "complete"}`.
- `GET /api/handheld/backups/channels?id=<id>` → `{"backup": meta, "channels",
  "unreadable", "warning"}`. Unknown id: 404 "That backup was not found."
- `GET /api/handheld/backups/settings?id=<id>` → `{"backup": meta, "complete",
  "settings", "note"}`. `note` is null for a full backup, else "This backup was
  made before full backups were added. Read the radio again to see its band
  limits and squelch levels." Unknown id: the same 404.
- `POST /api/handheld/backups/delete` `{"id"}` → `{"deleted": id}`, or the 404.

Error sentences from the download:

- No `ACK` after the magic: "The radio did not answer. Turn the radio on, push
  the cable plug fully into the radio, turn the volume up, and try again."
- Ident length: "The radio sent an unknown identification. Check that the
  radio is a UV-82."
- No `ACK` after the ident: "The radio refused to start the download. Turn it
  off and on, then try again."
- Bad header, wrong address or short block: "The radio sent an unexpected
  reply at address 0x<ADDR>. Try again." (4 uppercase hex digits)
- No pyserial: "The pyserial package is not installed (python3-serial)."

## Portal

`/api/handheld/(status|settings|download|job|backups|backups/channels|backups/settings|backups/delete|templates|templates/get|templates/create|templates/rename|templates/delete|templates/channel|templates/remove|templates/move|templates/write|templates/receive_only|templates/dm32|backups/dm32)`
is proxied to `FIELDCACHE_HANDHELD_URL` (default `http://127.0.0.1:8098`) like the
PortaPack service: admin password required, JSON only, request bodies at most
4096 bytes, 15 second timeout, and when the service is down: "The handheld radio
service is not running. Check the fieldcache-handheld service."

## Install

`scripts/install_handheld_service.sh` (run as root, like the PortaPack
installer): installs `python3-serial` with apt if missing, creates the system
user `fieldcache-handheld` in `dialout`, installs the app, creates
`$FIELDCACHE_DATA_ROOT/handheld` (0700, owned by the user), and writes
`fieldcache-handheld.service` with the same hardening as `fieldcache-sigint` but
`DeviceAllow=char-ttyUSB rw`. `HANDHELD_PORT` (8098) and `HANDHELD_SIMULATE`
(0) come from `config/fieldcache.env`. `install_fieldcache.sh` runs it after
the PortaPack installer; `install_web_pages.sh` installs `comms-handheld.js`.

On Proxmox, pass the cable into the container from the host (the user does
this): `pct set <ct> -devN /dev/serial/by-id/<cable>`, then restart the container.

## Page (Comms > Handheld)

`web/admin/comms-handheld.js` registers `window.FieldCacheComms.handheld = { show,
hide }`; `index.html` adds the Handheld tab (`#comms/handheld`) after
Repeaters and its root `comms-handheld-root`.

- Intro: "Read the channels stored in your handheld radio and keep a backup on
  Field Cache. Reading never changes the radio and never makes it transmit."
- Cable card ("Programming cable"): "Using: <label of the device in use, or the
  path>" from `device`, or the `auto_problem` sentence, or "No programming cable
  found."; a "Simulated radio" note in simulate mode. Then "USB serial devices"
  with one row per entry in `devices`: its `label`, what it is ("Programming
  cable", "PortaPack", "Looks like a mesh radio" or "Other serial device" by
  `kind`), "In use by the PortaPack" / "In use by the mesh radio" when
  `in_use`, "Selected" on the row matching the setting, and a "Use this" button
  (hidden when in use) that saves `serial_port` = its `by_id`, or its `path` when
  there is none. "No USB serial devices found." when the list is empty. An
  "Automatic" button saves `auto` ("Selected" when the setting is `auto`).
  Under them, "Enter a port by hand" with the text box and Save as before. While
  the tab is shown and no job runs, the card refreshes `GET /status` every 5
  seconds, so plugging and unplugging show up by themselves.
- Steps: "Turn the radio off.", "Plug the programming cable into the radio and
  into Field Cache.", "Turn the radio on and turn the volume up.", "Select Read
  from radio."
- "Read from radio" button (disabled while a job runs) with a progress bar and the
  job message; polls `GET /job` every second only while a job runs and while the
  tab is shown. When it finishes it shows the new backup's channels; a failure
  shows the error sentence.
- Backups list: date, firmware, channel count, "Show channels", "Show settings"
  and "Delete" (asks first with `confirm`). A backup with `complete` false is
  marked "Partial backup".
- Channels table: Location, Name, Receive, Transmit (`+0.600`, `-5.000`, "Split
  435.000", or "Receive only"), Tone ("Tone 100.0", "TSQL 127.3", "DTCS 023 NN",
  "Cross Tone->DTCS ..."), Power, Mode, Scan. It scrolls sideways inside its own
  box at phone width. The warning and any `unreadable` locations are shown
  above it.
- Settings view ("Show settings", and also shown after a read finishes, below
  the channels): heading "Radio settings", the line "Read only. Compare these
  with the radio's menu; changing settings comes later.", the `note` when
  present, then one two-column table (Setting, Value) per group, with the group
  name as its heading, in the order given.

## Phase 5b: templates and writing to the radio

A **template** is a named list of up to 128 channels (locations 0-127) kept on
Field Cache. The owner makes one from a backup (a copy of the radio's channels
at that time) or starts empty, adds, changes, removes and moves channels, and
writes the template to the radio. Writing a template made from a backup
restores that backup's channels. Only channels and their names are written;
the radio's settings stay as they are.

### Template records

A template stores, for every filled location, the radio's own 32 bytes: the
16-byte channel record (radio `0x0000 + 16n`) followed by the 16-byte name
record (radio `0x1000 + 16n`). An empty location has no record. Keeping the raw
bytes means unchanged channels are written back exactly as they were read,
including bits Field Cache does not decode.

**From a backup:** every location whose channel record byte 0 is not `FF` is
copied (image offsets `0x0008 + 16n` and `0x1008 + 16n`), including unreadable
ones. Partial (legacy) backups work too.

**Decoding** a template uses the channel rules above (Channels): build an image
of `IMAGE_SIZE` `FF` bytes with the template's records in place and decode it.

### Encoding a channel

`encode_channel(fields, old=None)` returns the 32-byte record for a channel. `old`
is the location's current 32-byte record, or None.

`fields` is a JSON object. Allowed keys and defaults (any other key:
"Unknown channel field: <key>."; every key that is present is checked, even
when the chosen modes do not use it):

| Key | Default | Rule |
| --- | --- | --- |
| `name` | `""` | string; uppercased, then trailing spaces removed; at most 7 characters from `A`-`Z`, `0`-`9`, space and `!@#$%^&*()+-=[]:";'<>?,./` |
| `rx_mhz` | required | frequency string |
| `duplex` | `""` | `""`, `+`, `-`, `split` or `off` |
| `offset_mhz` | `"0"` | frequency string; used for `+` and `-` |
| `tx_mhz` | null | frequency string or null; used (and required) for `split` |
| `tone_mode` | `""` | `""`, `Tone`, `TSQL`, `DTCS` or `Cross` |
| `rtone` | `88.5` | CTCSS tone (number) |
| `ctone` | `88.5` | CTCSS tone (number) |
| `dtcs` | `23` | DTCS code (number) from `DTCS_CODES` |
| `rx_dtcs` | `23` | DTCS code |
| `dtcs_polarity` | `"NN"` | `NN`, `NR`, `RN` or `RR` (transmit, then receive) |
| `cross_mode` | `"Tone->Tone"` | one of `Tone->Tone`, `Tone->DTCS`, `DTCS->Tone`, `DTCS->DTCS`, `->Tone`, `->DTCS`, `Tone->`, `DTCS->` |
| `power` | `"High"` | `High` or `Low` |
| `mode` | `"FM"` | `FM` or `NFM` |
| `scan` | `true` | boolean |
| `bcl` | `false` | boolean |

Numbers are JSON numbers and booleans are JSON `true`/`false`; a boolean is
not a number, and a string is neither.

**Frequency strings** match `^\d{1,3}(\.\d{1,6})?$` (a JSON number or any
other text is refused). The value in Hz is the whole part times 1,000,000 plus
the fraction padded to 6 digits. It must be a multiple of 2,500 Hz or of 6,250
Hz (so 146.520, 162.550 and 462.5625 are fine). The radio stores 10 Hz units.

**Bands.** Receive, and transmit when not `off`, must each be from 136.000 to
174.000 MHz or from 400.000 to 520.000 MHz (inclusive).

**Transmit frequency** by `duplex`: `""` the receive frequency; `+` receive
plus offset; `-` receive minus offset (the offset must be more than 0 for `+`
and `-`); `split` `tx_mhz`; `off` none (receive only).

**CTCSS tones** (`TONES`, 50): 67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5,
85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5, 107.2, 110.9, 114.8, 118.8, 123.0,
127.3, 131.8, 136.5, 141.3, 146.2, 151.4, 156.7, 159.8, 162.2, 165.5, 167.9,
171.3, 173.8, 177.3, 179.9, 183.5, 186.2, 189.9, 192.8, 196.6, 199.5, 203.5,
206.5, 210.7, 218.1, 225.7, 229.1, 233.6, 241.8, 250.3, 254.1. A tone matches
when it is within 0.05 of a listed tone. Stored value: `round(Hz * 10)`.

**DTCS** stored value: `DTCS_CODES.index(code) + 1` for normal polarity,
`DTCS_CODES.index(code) + 106` for reversed.

**Tones by mode** (transmit value at channel bytes 10-11, receive value at
bytes 8-9; 0 means off):

| `tone_mode` | Transmit | Receive |
| --- | --- | --- |
| `""` | 0 | 0 |
| `Tone` | `rtone` | 0 |
| `TSQL` | `ctone` | `ctone` |
| `DTCS` | `dtcs`, polarity letter 1 | `dtcs`, polarity letter 2 |
| `Cross` | left of `->`: `Tone` = `rtone`, `DTCS` = `dtcs` with polarity letter 1, empty = 0 | right of `->`: `Tone` = `ctone`, `DTCS` = `rx_dtcs` with polarity letter 2, empty = 0 |

**The 16-byte channel record.** Start from 16 `00` bytes. When `old` is given
and its byte 0 is not `FF`, keep `old`'s byte 12 bits 3-0 (`scode`) and byte 15
bits 1-0 (`pttid`). Then:

- bytes 0-3: receive frequency, 10 Hz units, 8 BCD digits little-endian
  (146.940 MHz = `00 40 69 14`);
- bytes 4-7: transmit frequency the same way, or `FF FF FF FF` for `off`;
- bytes 8-9 and 10-11: the receive and transmit tone values, little-endian;
- byte 14 bits 1-0: 0 for `High`, 1 for `Low` (all other bits 0);
- byte 15: bit 6 = 1 for `FM` (0 for `NFM`), bit 3 = `bcl`, bit 2 = `scan`,
  bits 1-0 = the kept `pttid`.

**The 16-byte name record:** the name's ASCII bytes padded to 7 with `FF`,
then bytes 7-15 of `old`'s name record when `old` is given, else 9 `FF` bytes.

**Errors** (`ChannelError`, a `ValueError` whose message is the sentence;
the API answers 400 with it):

- name: "A channel name can have up to 7 letters, digits, spaces or these
  symbols: !@#$%^&*()+-=[]:";'<>?,./"
- `rx_mhz` missing or not a frequency string: "Enter the receive frequency in
  MHz, for example 146.520."
- `offset_mhz` not a frequency string, or 0 with `+`/`-`: "Enter the offset in
  MHz, for example 0.600."
- `tx_mhz` not null and not a frequency string, or null with `split`: "Enter
  the transmit frequency in MHz, for example 146.520."
- not a multiple of 2.5 or 6.25 kHz (receive, offset or transmit): "Frequencies
  must be a multiple of 2.5 kHz or 6.25 kHz."
- receive out of band: "The receive frequency must be from 136 to 174 MHz or
  from 400 to 520 MHz."
- transmit out of band: "The transmit frequency must be from 136 to 174 MHz or
  from 400 to 520 MHz."
- `duplex`: "Choose a duplex: none, +, -, split or off."
- `tone_mode`: "Choose a tone mode: none, Tone, TSQL, DTCS or Cross."
- `rtone`/`ctone`: "Choose a CTCSS tone from the list."
- `dtcs`/`rx_dtcs`: "Choose a DTCS code from the list."
- `dtcs_polarity`: "DTCS polarity must be NN, NR, RN or RR."
- `cross_mode`: "Choose a cross mode from the list."
- `power`: "Power must be High or Low."
- `mode`: "Mode must be FM or NFM."
- `scan`/`bcl` not a boolean: "Scan and busy channel lockout must be true or false."

The checks run in this order: unknown keys, name, `rx_mhz`, `duplex`,
`offset_mhz`, `tx_mhz`, steps, bands, `tone_mode`, tones, DTCS codes,
polarity, cross mode, power, mode, booleans. The first failure is reported.

### Transmit warning

The UV-82 transmits on any channel that has a transmit frequency. Field Cache
allows any frequency inside the radio's bands, and warns about transmit
frequencies outside the amateur 2 m band (144.000-148.000 MHz) and 70 cm band
(420.000-450.000 MHz), inclusive. In a template view each channel has
`tx_warning`: null, or "Transmits on <MHz> MHz, outside the amateur 2 m and 70
cm bands. Transmit only where you are licensed to." `<MHz>` is the transmit
frequency with 3 decimals, or more when needed (at most 5): `462.5625`,
`151.820`. Receive-only channels never warn.

### Applying a template

`apply_template(image, records)` returns a copy of `image` (`IMAGE_SIZE` or
`LEGACY_IMAGE_SIZE` bytes) where, for every location 0-127, image
`0x0008 + 16n` gets the record's first 16 bytes and image `0x1008 + 16n` its
last 16 bytes, or 16 `FF` bytes each when `records` (a dict of location to 32
bytes) has no entry. Nothing else changes.

### Write protocol

`write_image(port, make_target, progress=None, sleep=time.sleep)` returns
`(before, target, written)`:

1. The read protocol, steps 1-7 (handshake and every block, dropped byte
   included), in the same session. `progress("before", done, total)` after each
   block. `before` is the `IMAGE_SIZE` image read.
2. `target = make_target(before)`. It may raise `CloneError` to stop; nothing is
   then written and the error passes through. `target` is `IMAGE_SIZE` bytes.
3. `written` is every address in `WRITE_ADDRESSES`, ascending, whose 16 bytes
   (image offset address + 8) differ between `before` and `target`. Differences
   anywhere else are ignored. When `written` is empty, return without sending
   anything more.
4. Read 1 byte, the radio's answer to the last block's `ACK`. `ACK` or nothing
   (timeout) are both fine; any other byte fails with the "refused the write"
   sentence for the first address.
5. For each address: send `58`, the address as 2 bytes big-endian, `10`, then
   the 16 bytes, **as one write**; sleep 50 ms; read 1 byte. Anything but `ACK`
   fails with "The radio refused the write at address 0x<ADDR>." (4 uppercase hex
   digits). `progress("write", done, len(written))` after each block.
6. Return. The caller closes the port; the radio leaves clone mode by itself.

### Write job

`POST /api/handheld/templates/write` `{"id"}` starts a job that:

1. Checks like a download (busy: 409; no usable port: the same 400 sentences).
   It needs room for two backups: with more than `MAX_BACKUPS - 2` (98) backups,
   400 "Writing makes two backups. Delete some backups first." Unknown template:
   404. The template's records are copied when the job starts; later edits do
   not change this job.
2. Opens the port and runs `write_image`. `make_target` saves `before` as a
   backup with the note "Before writing <template name>", then requires a known
   UV-82 firmware (else `CloneError` "Field Cache writes only to radios with
   known UV-82 firmware. This radio reported firmware <firmware>. Nothing was
   written."), then returns `apply_template(before, records)`. Closes the port.
3. When nothing differed: done, "The radio already matches this template.
   Nothing was written." (no second read).
4. Otherwise waits `WRITE_PAUSE` (3 seconds; 0.1 in simulate mode), opens the
   port again and reads the radio (`download_image`). When it fails with the "did
   not answer" sentence, it waits 2 seconds (0.1 in simulate mode) and tries
   again, 3 tries in all. If reading back fails: failed, "The channels were
   written, but reading the radio back did not work. Turn the radio off and on,
   then select Read from radio to check them."
5. Saves the read as a backup with the note "After writing <template name>",
   then compares the 16 bytes at every `WRITE_ADDRESSES` address with `target`.
   Differences: failed, "Reading the radio back found differences at channel
   locations <list>. The backup made before writing is <before id>." (`<list>`:
   the sorted distinct locations, `address // 16` for channel memory and
   `(address - 0x1000) // 16` for names, joined with `, `). Otherwise done,
   "Changed <n> of 128 channel locations. Reading the radio back matched the
   template." (`n`: distinct locations in `written`).

Any other `CloneError` fails the job with its sentence; `ForbiddenBytes` fails
it with "The write stopped because of an internal error. Nothing more was sent."
and other exceptions with "The connection to the radio was lost. The backup made
before writing is <before id>." (or, before that backup exists, the download's
"connection was lost" sentence).

**Job JSON** gains `kind` (`"read"` or `"write"`), `stage` (null for reads;
`"before"`, `"write"` or `"check"`), `template_id`, `before_backup_id`,
`after_backup_id` and `written` (distinct locations written: 0 when nothing
differed; null for reads and before a write finishes). For a
write, `backup_id` is the after backup, or the before backup when there is none.
Messages while running: "Reading the radio before writing: block <done> of
<total>.", "Writing block <done> of <total>.", "Checking the radio: block <done>
of <total>." Reads keep "Reading block <done> of <total>." A second job while a
write runs: 409 "A write to the radio is running." (while a read runs, the read's
sentence as before, for both kinds).

**Backups** gain `note` in their metadata: null for an ordinary read, or the
before/after sentence above. Metadata without `note` reads as null.

**Simulate mode:** the service keeps one simulated radio image for its lifetime
(starting with `seed_image()`), opens each session as
`SimulatedUV82(image=<that image>, delay=<sim-delay>)` and, after every session,
keeps `port.image()`, so downloads see what was written. `SimulatedUV82`
accepts writes to `WRITE_ADDRESSES` (16 bytes, answers `ACK`) and has
`image()`, which returns its current `IMAGE_SIZE` image.

### Templates on disk

`DIR/handheld/templates/<id>.json` (folder 0700, files 0600), ids
`tYYYYMMDD-HHMMSS` in local time with `-2`, `-3`, ... on a clash; an id not
matching `^t\d{8}-\d{6}(-\d{1,3})?$` is refused (404 "That template was not
found.") before touching the disk. File: `{"id", "name", "created", "updated"
(ISO 8601 local time), "radio": "uv82", "source_backup" (backup id or null),
"records": {"<location>": "<64 lowercase hex digits>"}}`. A file that does not
parse is left out of the list, and `templates/get` answers 500 "That template
file is damaged." At most `MAX_TEMPLATES` = 50.

Template names: a string, spaces trimmed, 1 to 40 characters, no control
characters; else 400 "Give the template a name of 1 to 40 characters."

### Template API

All bodies are JSON objects; unknown keys are refused like the other POSTs.
`location`, `from` and `to` are JSON integers 0-127 (not booleans, strings or
fractions), else 400 "Choose a channel
location from 0 to 127." Template meta: `{"id", "name", "created", "updated",
"source_backup", "channel_count" (filled locations), "tx_warnings" (channels
with a warning)}`. A template view: `{"template": meta, "channels": [channel
JSON plus "tx_warning"], "unreadable": [locations], "free": the number of empty locations}`.

- `GET /api/handheld/templates` → `{"templates": [meta, ...]}`, most recently
  updated first.
- `GET /api/handheld/templates/get?id=<id>` → a template view.
- `POST /api/handheld/templates/create` `{"name", "backup_id"?}` → a template view.
  From a backup when `backup_id` is given (unknown: 404 "That backup was not
  found."), else empty. Over 50: 400 "There are already 50 templates. Delete some
  first."
- `POST /api/handheld/templates/rename` `{"id", "name"}` → a template view.
- `POST /api/handheld/templates/delete` `{"id"}` → `{"deleted": id}`.
- `POST /api/handheld/templates/channel` `{"id", "location", "channel"}` → a
  template view. Adds or changes the channel at `location`:
  `encode_channel(channel, old record or None)`.
- `POST /api/handheld/templates/remove` `{"id", "location"}` → a template view.
  An empty location: 400 "Channel location <n> is empty."
- `POST /api/handheld/templates/move` `{"id", "from", "to"}` → a template view.
  Moves the record from `from` to `to`; when `to` is filled the two swap. An
  empty `from`: the same "is empty" 400. `from` equal to `to` changes nothing.
- `POST /api/handheld/templates/write` `{"id"}` → 202 `{"job": job}` (Write job).

Every change updates `updated`. The portal proxies the new paths
`templates`, `templates/get`, `templates/create`, `templates/rename`,
`templates/delete`, `templates/channel`, `templates/remove`, `templates/move`
and `templates/write` with the same rules as the others.

### Page (phase 5b)

- The intro becomes: "Read the channels stored in your handheld radio, keep
  backups on Field Cache, and build templates to write back to it. Reading never
  changes the radio. Writing changes only its channels and names, after a backup."
- Backups list rows also show the `note` and a "Make template" button that asks
  for a name with `prompt()` (default "From backup <date>") and creates the
  template from that backup, then opens it.
- A "Templates" card under the backups: the line "A template is a list of up to
  128 channels. Make one from a backup or start empty, edit it here, then write
  it to the radio.", a "New empty template" button (name with `prompt()`), and
  one row per template: name, channel count, updated date, "Open", "Rename"
  (`prompt()`), "Delete" (asks first with `confirm()`). "No templates yet." when
  there are none.
- The open template: its name as a heading, "Add channel", "Write to radio" and
  "Close" buttons, then the channel table (as for backups) with an extra column
  of buttons per row: "Edit", "Move up", "Move down", "Move to" (asks for the
  location with `prompt()`), "Remove" (asks first with `confirm()`). "Move up"
  and "Move down" move to the location above or below (swapping when filled) and
  are disabled at 0 and 127. A row with `tx_warning` shows the warning under it.
  Unreadable locations are listed above the table ("Unreadable channel
  locations: ..."). The table scrolls sideways in its own box at phone width.
- The channel form ("Add channel" picks the first free location; "Edit" fills
  the form from the row): "Location", "Name", "Receive (MHz)", "Duplex"
  (options "Simplex" `""`, "Plus offset (+)", "Minus offset (-)", "Split",
  "Receive only" `off`), "Offset (MHz)" (shown for + and -), "Transmit (MHz)"
  (shown for Split), "Tone mode" ("None", "Tone", "TSQL", "DTCS", "Cross"),
  "Transmit tone" and "Receive tone" (selects of the 50 tones), "DTCS code",
  "Receive DTCS code" (selects of `DTCS_CODES`, shown with three digits),
  "DTCS polarity", "Cross mode", "Power", "Mode", "Scan" and "Busy channel
  lockout" check boxes, then "Save channel" and "Cancel". It posts every field
  as strings, numbers and booleans as in the table above, and shows the API's
  error sentence.
- "Write to radio" first asks with `confirm()`: "Write the template "<name>" to
  the radio? This replaces all 128 channels and names on the radio.
  Field Cache backs up the radio first and checks the result by reading it
  back.", adding "This template is empty: writing it removes every channel from
  the radio." when it has no channels, and "<n> channels transmit outside the
  amateur bands." when `tx_warnings` is more than 0. Then it shows the four
  steps, the progress bar and the job message like a read (the same 1-second
  polling), and when the job ends: the message or error, then "Backup before
  writing:" and "Backup after writing:" each with a "Show channels" button
  when the job has that backup.

## Phase 5c: rules check

The rules check helps an owner keep the radio legal to transmit with. It looks
at every channel that can transmit, names the rule each one may break, and can
make any of them receive only. Receiving is always allowed; only transmitting is
checked. It covers common U.S. FCC rules for this radio and is a guide, not
legal advice.

### License setting

`settings` gains `license`: `"none"` (default) or `"amateur"` (an amateur radio
license, Technician or higher). Anything else: 400 "The license must be none or
amateur." `POST /api/handheld/settings` accepts it like the other settings and
`GET /status` reports it.

### Rules

`check_rules(channels, license) -> list of issues`. `channels` is a list of
channel JSON (Channels section). Channels with `tx_mhz` null are skipped. For
the others, let `f` be the transmit frequency in Hz (from `tx_mhz`, exact
integer math) and `margin` 8,000 Hz for mode `FM`, 6,000 Hz for `NFM`. The
first matching rule wins:

| Rule id | When | Reason (exact text) |
| --- | --- | --- |
| `cw_segment` | 144,000,000 <= f < 144,100,000 | 144.000-144.100 MHz is for CW (Morse code) only; FM voice is not allowed there. |
| amateur band | 144,100,000 <= f <= 148,000,000 or 420,000,000 <= f <= 450,000,000 | see below |
| `frs_gmrs` | 462,550,000 <= f <= 462,725,000 or 467,550,000 <= f <= 467,725,000 | FRS and GMRS need a radio certified for those services (FCC Part 95). The UV-82 is not certified for them. |
| `murs` | f is 151,820,000, 151,880,000, 151,940,000, 154,570,000 or 154,600,000 | MURS needs a radio certified for MURS (FCC Part 95). The UV-82 is not certified for it. |
| `noaa` | 162,400,000 <= f <= 162,550,000 | NOAA Weather Radio is a broadcast service: listen only. |
| `marine` | 156,000,000 <= f <= 162,025,000 | Marine VHF needs a radio certified for marine use. |
| `not_amateur` | anything else | Outside the amateur bands. Transmitting here needs a license for that frequency (for example business, public safety or government) and a radio certified for it. |

**Amateur band** (2 m phone segment 144.100-148.000 MHz, 70 cm 420.000-450.000
MHz): with `license` `"none"`, rule `no_license`, "Transmitting on amateur
frequencies needs an amateur radio license (Technician or higher)." With
`"amateur"`: when `f - margin` is below the segment's low edge or `f + margin`
is above its high edge, rule `band_edge`, "Too close to the edge of the amateur
band: an FM signal here spills outside it. Keep the transmit frequency at least
8 kHz (FM) or 6 kHz (NFM) inside the band."; otherwise no issue.

Issue JSON: `{"location", "name", "tx_mhz", "rule", "reason"}`, in channel
order. `rules` JSON: `{"license", "issues": [...]}`.

### API

- The template view gains `rules` (for the current `license`), and template meta
  gains `issues` (the number of issues).
- `GET /api/handheld/backups/channels` gains `rules` too.
- `POST /api/handheld/templates/receive_only` `{"id", "locations": [...]}` →
  a template view. `locations` is a list of 1 to 128 distinct JSON integers
  0-127 (else 400 "Choose the channels to make receive only."; a bad entry
  gives the location sentence). Each must be filled (else the "is empty" 400;
  nothing changes when any location fails). For each, set bytes 4-7 of its
  channel record (the transmit frequency) to `FF FF FF FF` and change nothing
  else: name, tones, power, scan and unknown bits stay exactly as they were.
  Updates `updated`.
- The portal proxies `templates/receive_only` like the other template paths.

### Page (phase 5c)

- In the open template, under the buttons, a "Rules check" section:
  - "My license" select: "No license" (`none`) and "Amateur radio license
    (Technician or higher)" (`amateur`). Changing it saves `license` with
    `POST /settings` and reloads the template.
  - When `rules.issues` is empty: "Every channel follows the rules for your
    license." Otherwise "<n> channels may break the rules:" (or "1 channel may
    break the rules:") and a table (Location, Name, Transmit, Problem with the
    `reason`) with a "Make receive only" button per row, and a "Make all of
    these receive only" button that asks first with `confirm()` and posts every
    issue's location at once.
  - The note: "This check covers common U.S. FCC rules for this radio. It is a
    guide, not legal advice; you are responsible for how you transmit. Receiving
    is always allowed. North of Line A (near the Canadian border), 420-430 MHz is
    not available."
- The template list shows a "Rules" column: "OK" or "<n> issues" (`issues`).
- The backup channel view shows "Rules check: <n> channels may break the rules
  for your license." (or "Rules check: every channel follows the rules for your
  license.") and, when there are issues, a "Make a template that follows the
  rules" button: it asks for a name with `prompt()` (default "Rules-checked
  <date>"), creates a template from the backup, makes every issue's location
  receive only, and opens it.
- "Write to radio" adds "<n> channels may break the rules (see Rules check)."
  to its confirm text when the template has issues.

## Phase 5d: export a template for the DM-32

A template can be exported as a channel file for the Baofeng DM-32 (DM-32UV)
programming software (CPS). The DM-32 keeps the channels as **analog**
channels; DMR digital settings (talkgroups, color codes, time slots) are not
in a UV-82 template and stay at their defaults. The file format follows the
DM-32 CPS channel CSV export as documented by community tools (no CPS file or
code is copied); check the import in the CPS before writing to the radio.

### File format

UTF-8 without a byte order mark, CRLF after every line (the last one too),
standard CSV quoting (a field is quoted only when it holds a comma, a double
quote, CR or LF; quotes inside are doubled). The header row, 40 columns in this
order:

`No.,Channel Name,Channel Type,RX Frequency[MHz],TX Frequency[MHz],Power,Band Width,Scan List,TX Admit,Emergency System,Squelch Level,APRS Report Type,Forbid TX,APRS Receive,Forbid Talkaround,Auto Scan,Lone Work,Emergency Indicator,Emergency ACK,Analog APRS PTT Mode,Digital APRS PTT Mode,TX Contact,RX Group List,Color Code,Time Slot,Encryption,Encryption ID,APRS Report Channel,Direct Dual Mode,Private Confirm,Short Data Confirm,DMR ID,CTC/DCS Decode,CTC/DCS Encode,Scramble,RX Squelch Mode,Signaling Type,PTT ID,VOX Function,PTT ID Display`

Fixed values for every row: `Channel Type` `Analog`, `Scan List` `None`,
`TX Admit` `Allow TX`, `Emergency System` `None`, `Squelch Level` `3`,
`APRS Report Type` `Off`, `APRS Receive` `0`, `Forbid Talkaround` `0`,
`Auto Scan` `0`, `Lone Work` `0`, `Emergency Indicator` `0`, `Emergency ACK`
`0`, `Analog APRS PTT Mode` `0`, `Digital APRS PTT Mode` `0`, `TX Contact`
`None`, `RX Group List` `None`, `Color Code` `0`, `Time Slot` `Slot 1`,
`Encryption` `0`, `Encryption ID` `None`, `APRS Report Channel` `1`, `Direct
Dual Mode` `0`, `Private Confirm` `0`, `Short Data Confirm` `0`, `DMR ID`
`None`, `Scramble` `None`, `RX Squelch Mode` `Carrier/CTC`, `Signaling Type`
`None`, `PTT ID` `OFF`, `VOX Function` `0`, `PTT ID Display` `0`.

### Channels

The template's channels in location order (unreadable locations are left out).
`DM32_BANDS`: 136.000-174.000 MHz and 400.000-480.000 MHz, inclusive.

- A channel whose receive frequency is outside `DM32_BANDS` is skipped:
  `{"location", "name", "reason": "Outside the DM-32's bands (136-174 and
  400-480 MHz)."}` in `skipped`.
- `No.`: `start`, `start + 1`, ... for the exported channels, in order.
- `Channel Name`: the channel's name, or `CH<location>` (for example `CH12`)
  when it is empty.
- `RX Frequency[MHz]`: the receive frequency with exactly 5 decimals
  (`146.52000`, `462.56250`), from integer Hz.
- `TX Frequency[MHz]`: the transmit frequency the same way; the receive
  frequency for a receive-only channel, and also when the transmit frequency is
  outside `DM32_BANDS`.
- `Power`: `High` or `Low` (the UV-82's power; `Unknown` exports as `Low`).
- `Band Width`: `25KHz` for `FM`, `12.5KHz` for `NFM`.
- `CTC/DCS Encode` (transmit) and `CTC/DCS Decode` (receive): `None`, a CTCSS
  tone with 1 decimal (`88.5`, `100.0`), or DCS `D` + 3 digits + `N` (normal)
  or `I` (reversed), for example `D023N`, `D754I`. From the channel JSON: tone
  mode `""` both `None`; `Tone` encode `rtone`, decode `None`; `TSQL` both
  `ctone`; `DTCS` encode `dtcs` with polarity letter 1, decode `rx_dtcs` with
  polarity letter 2; `Cross`: the side left of `->` (encode) is `Tone` =
  `rtone`, `DTCS` = `dtcs` with polarity letter 1, empty = `None`; the right
  side (decode) is `Tone` = `ctone`, `DTCS` = `rx_dtcs` with polarity letter 2,
  empty = `None`.
- `Forbid TX`: `1` when the channel is receive only, when its transmit frequency
  is outside `DM32_BANDS`, or when `forbid` is on and `check_rules` (with the
  current `license`) has an issue for it; else `0`.

`changes` lists, in order, `{"location", "name", "change"}` for every exported
channel whose `Forbid TX` is `1` although the template lets it transmit:
"Transmit frequency outside the DM-32's bands; exported as receive only." or
"Breaks the rules check (<reason>); exported as receive only." (the first
applies when both do).

### Python and API

- `DM32_HEADER` (the 40 names), `DM32_BANDS`,
  `def dm32_csv(channels, start=1, forbid_rules=True, license="none") ->
  (text, count, skipped, changes)`; `channels` is a list of channel JSON.
- `GET /api/handheld/templates/dm32?id=<id>&start=<n>&forbid=<1|0>` →
  `{"filename", "csv", "count", "forbid_tx" (rows with Forbid TX 1),
  "skipped", "changes"}`. `start` defaults to 1, `forbid` to 1. `start` must be
  digits only, 1-4000, else 400 "The first channel number must be from 1 to
  4000."; when `start + count - 1` would pass 4000: 400 "The channels would go
  past channel 4000. Choose a lower first channel number." `forbid` other than
  `1`/`0`: 400 "Forbid must be 1 or 0." No exportable channel: 400 "This
  template has no channels the DM-32 can use." Unknown template: the 404.
- `filename`: the template name lowercased, every run of characters other than
  `a`-`z` and `0`-`9` replaced by one `-`, `-` trimmed from both ends, cut to 40
  characters (then `-` trimmed again), then `-dm32.csv`; `template-dm32.csv` when
  nothing is left.
- The portal proxies `templates/dm32` (GET) like the other template paths.

### Page (phase 5d)

In the open template, an "Export for the DM-32" section:

- The line: "Make a channel file for the Baofeng DM-32's programming software
  (CPS). The channels go in as analog channels."
- "First channel number" (number box, default 1) and the check box "Make
  channels that break the rules receive only (Forbid TX)", checked by default.
- A "Download DM-32 file" button: `GET /templates/dm32`, then saves `csv` as
  `filename` through a `Blob` (type `text/csv`) and a temporary `<a download>`
  link. Then it shows "Exported <n> channels to <filename>." (or "1 channel"),
  "<n> are receive only (Forbid TX)." when `forbid_tx` is more than 0, the
  `skipped` list ("Left out: ...") and the `changes` list, each as
  "<location> <name>: <reason or change>".
- The help: "In the DM-32 CPS, read the radio first so you have a backup, then
  import this file as the channel list. Importing does not add channels to a
  zone: add them on the Zone tab (up to 64 channels per zone). Check the
  channels in the CPS before writing to the radio."

## Phase 6a: reading the Baofeng DM-32UV

The DM-32UV uses the same programming cable as the UV-82. Its protocol,
backup format and decoding are in `docs/dm32.md` and `app/fieldcache_dm32.py`; this
section is how the handheld service, portal, installer and page use them.
**Phase 6a never writes to the DM-32UV.**

### Service

- `RADIOS` is `[{"id": "uv82", "label": "Baofeng UV-82"}, {"id": "dm32",
  "label": "Baofeng DM-32UV"}]`. Setting `radio` accepts `uv82` or `dm32`; any
  other value: 400 "The radio must be uv82 (Baofeng UV-82) or dm32 (Baofeng
  DM-32UV)." `GET /status` returns both in `radios` and the setting in `radio`.
- `app/fieldcache_handheld.py` imports `fieldcache_dm32` from its own folder (put the
  folder on `sys.path` first, so it works however the service is started).
- `POST /download` reads the radio named by the `radio` setting. Busy, port
  choice, in-use and backup-limit rules are the same for both radios.
- **DM-32UV read job.** Open the port at 115200 baud, 8 data bits, no parity, 1
  stop bit, read timeout 5 seconds, write timeout 2 seconds, and call
  `fieldcache_dm32.read_codeplug(port, progress)`. When the first try fails with
  `fieldcache_dm32.NO_ANSWER`, close the port, sleep 0.4 seconds, open it again and
  try once more (a real DM-32UV sometimes ignores the first `PSEARCH` after the
  cable is plugged in). Always close the port at the end. In simulate mode use one
  `SimulatedDM32(seed_codeplug(), delay=<--sim-delay>)` for the service's
  lifetime (separate from the simulated UV-82).
- Job: the same fields as a UV-82 read (`kind` `"read"`). It starts at `done` 0,
  `total` 200, message "Reading block 0 of 200."; each `progress(done, total)`
  sets `done`, `total` and "Reading block <done> of <total>.". Errors: a
  `DM32Error` fails the job with its sentence; `ForbiddenBytes` fails it with
  "The download stopped because of an internal error. Nothing more was sent."
  (logged); any other error, or a failure to save, fails it with the
  "connection to the radio was lost" sentence used for the UV-82. Channel data is
  never logged.
- **DM-32UV backup.** `backups/<id>.dm32` holds `dump_codeplug(codeplug)` (mode
  0600) and `backups/<id>.json` the meta: `{"id", "created", "radio": "dm32",
  "label": "Baofeng DM-32UV", "firmware", "known_model"
  (`known_firmware`), "channel_count", "size" (bytes of the .dm32 file),
  "complete": true, "note": null}`. An id is taken when either `<id>.img` or
  `<id>.dm32` exists. The backup limit counts both kinds.
- `GET /api/handheld/backups` lists both kinds, newest first.
- `GET /api/handheld/backups/dm32?id=<id>` → `{"backup": meta, "model",
  "firmware", "known_firmware", "warning", "info", "channel_count", "channels",
  "zones", "talk_groups", "radio_ids", "missing"}` (everything
  `decode_codeplug` returns, plus `backup`). Unknown id: 404 "That backup was not
  found." A UV-82 backup: 400 "That backup is from the Baofeng UV-82." A file
  that `load_codeplug` refuses: 500 "That backup file is damaged."
- `GET /backups/channels` and `GET /backups/settings` with a DM-32UV backup:
  400 "That backup is from the Baofeng DM-32UV."
- `POST /backups/delete` deletes `<id>.dm32` or `<id>.img`, and `<id>.json`.
- `POST /templates/create` from a DM-32UV backup: 400 "Templates can be made
  only from UV-82 backups."
- `POST /templates/write` (and the write job) refuses unless the `radio` setting
  is `uv82`: 400 "Writing works only with the Baofeng UV-82. Choose it under
  Radio first." This check comes right after the running-job check, before
  anything is read or sent.
- The phase 5d DM-32 export, the rules check and receive-only stay as they are.

### Portal and install

- `HANDHELD_PATH` also accepts `backups/dm32` (GET), proxied like the others.
- `scripts/install_handheld_service.sh` also installs `app/fieldcache_dm32.py` next to
  `fieldcache_handheld.py` (`install -m 0644`). `DeviceAllow=char-ttyUSB rw` already
  covers the cable.

### Page (phase 6a)

- A **Radio** card above the cable card: heading "Radio", the line "Which radio
  is plugged in:", then one button per entry in `radios` with its `label`; the one
  matching `radio` is marked "Selected" (and disabled). A button saves
  `{"radio": id}` with `POST /settings` and redraws. Under them, when `radio` is
  `dm32`: "Reading only. Writing to the DM-32UV comes later."
- Steps when `radio` is `dm32`: "Turn the radio off.", "Plug the programming cable
  into the radio's side jack and into Field Cache.", "Turn the radio on.",
  "Select Read from radio." (the UV-82 steps stay as they are).
- Backups list: each row also shows its `label`. A `dm32` row has "Show DM-32
  backup" and "Delete" only (no "Show channels", "Show settings" or "Make
  template").
- When a read job ends with a backup and that backup's `radio` is `dm32`, the
  page shows the DM-32 view for it (as a UV-82 read shows its channels).
- **DM-32 view** (`GET /backups/dm32`): heading "DM-32UV backup", the line "Read
  only. Writing to the DM-32UV comes later.", the `warning` when present, then:
  - "Radio information": a two-column table (Setting, Value) from `info`.
  - "Channels": a table with Number, Name, Mode, Receive, Transmit, Receive tone,
    Transmit tone, Power, Width, Color code, Time slot, Talk group, Forbid TX.
    Null values show as an empty cell; Forbid TX shows "Yes" or "No"; Time slot
    shows "TS 1" / "TS 2". "No channels." when empty.
  - "Zones": one line per zone, "<name> (<count> channels):" followed by the
    channels as "<number> <name>" (the number alone when it is not in the
    channel list), joined by ", ". "No zones." when empty.
  - "Talk groups": a table with Name, Number, Type. "No talk groups." when empty.
  - "Radio IDs": a table with Name, ID. "No radio IDs." when empty.
  Tables scroll sideways inside their own box at phone width.
- Templates: when `radio` is not `uv82`, "Write to radio" is disabled and the
  line "Choose the Baofeng UV-82 under Radio to write a template." is shown next
  to it.

## Phase 6b: writing to the Baofeng DM-32UV

Phase 6b lets the owner change the DM-32UV's **analog channels and zones** from
Field Cache: make a DM-32UV template from a DM-32UV backup, edit its analog
channels, add the channels of a UV-82 template (in a new zone), write it to the
radio, and restore a DM-32UV backup. The protocol, the allowlist and the editing
rules are in `docs/dm32.md` ("Phase 6b: writing"); this section is how the
service, portal and page use them. Digital channels, talk groups, TX contacts,
radio IDs, scan lists and settings are never changed. The page layout is also
cleaned up (Page (phase 6b)).

### DM-32UV templates

- Templates gain `radio`: `"uv82"` (every template before phase 6b; a file
  without `radio` reads as `uv82`) or `"dm32"`. Template meta gains `radio` and
  `label` (the radio's label from `RADIOS`).
- A DM-32UV template file: `{"id", "name", "created", "updated", "radio":
  "dm32", "source_backup", "firmware", "pages": {"<id>": "<8192 lowercase hex
  digits>", ...}, "context": {...}}`. Page keys are logical ids as 2 uppercase
  hex digits. `pages` holds the backup's live pages whose ids are in
  `WRITABLE_IDS` (these are what a write sends); `context` holds its live pages
  `42`, `43`, `44` and `67` when present (read only; they let the view show talk
  groups and radio IDs, and are never written). A file whose pages are not 4096
  bytes with byte `0xFFF` equal to their id is damaged (500 "That template file
  is damaged."; left out of the list).
- `POST /templates/create` `{"name", "backup_id"}` with a DM-32UV backup makes a
  DM-32UV template (phase 6a refused this). The backup must have live pages `12`
  and `5C`, else 400 "This backup does not have the radio's channel and zone
  memory. Read the radio again." A damaged backup: 500 "That backup file is
  damaged." Without `backup_id` the new empty template is a UV-82 template, as
  before.
- To decode a DM-32UV template, the service calls
  `decode_codeplug(codeplug_from_pages(pages + context, {"01": firmware}))`.
- Template meta for a DM-32UV template: `channel_count` is the number of
  decoded channels; `tx_warnings` and `issues` as for UV-82 templates.
- **DM-32UV template view** (answer of `templates/get` and of every DM-32UV
  template change): `{"template": meta, "radio": "dm32", "firmware",
  "channels": [decoded channel JSON plus "tx_warning"], "zones",
  "talk_groups", "radio_ids", "free_channels", "free_zones", "rules"}`.
  `tx_warning` uses the UV-82 sentence for channels that are not
  `receive_only` and transmit outside 144-148 and 420-450 MHz; else null.
- **Rules for DM-32UV channels.** `check_rules(channels, license, radio="uv82")`
  gains `radio`. For a DM-32UV template it is called with one entry per channel
  that is not `receive_only`: `{"location": number, "name", "tx_mhz", "mode":
  "FM" for 25 kHz, "NFM" for 12.5 kHz}`, and with `radio` `"dm32"` the two
  reasons that name the radio say "The DM-32UV is not certified for them." and
  "The DM-32UV is not certified for it." (the UV-82 sentences are unchanged).
  Issue `location` is then the channel number.

### Template API (phase 6b)

Unknown body keys are refused as before. `number`, when the key is present, is
a JSON integer from 1 to 4000 (not null, a boolean, a string or a fraction),
else 400 "Choose a channel number from 1 to 4000." A `ChannelError` answers 400 with its sentence. Every change
updates `updated` and answers the template view.

- `POST /templates/channel` with a DM-32UV template: `{"id", "number"?,
  "channel", "zone"?}`. Without `number`: `add_channel(pages, channel, zone)`
  (`zone` is null or a JSON integer, else 400 "Choose a zone from the list.").
  With `number`: `change_channel(pages, number, channel)` (`zone` is then
  refused: 400 "A zone can be chosen only for a new channel."). UV-82 templates
  keep `location` and refuse `number` and `zone` as unknown keys.
- `POST /templates/remove` with a DM-32UV template: `{"id", "number"}` →
  `remove_channel`.
- `POST /templates/move` with a DM-32UV template: 400 "Moving channels works
  only in UV-82 templates."
- `POST /templates/receive_only` with a DM-32UV template: `{"id", "locations"}`
  where `locations` are 1 to 128 distinct channel numbers (else 400 "Choose the
  channels to make receive only."; a bad entry gives the `number` sentence) →
  `forbid_tx`.
- `GET /templates/dm32` with a DM-32UV template: 400 "Exporting works only for
  UV-82 templates."
- **New:** `POST /templates/import` `{"id", "from"}` adds the channels of the
  UV-82 template `from` to the DM-32UV template `id`. Unknown `id` or `from`:
  404 "That template was not found." `id` a UV-82 template: 400 "Add channels
  to a DM-32UV template." `from` a DM-32UV template: 400 "Choose a UV-82
  template to add from." Each readable channel of `from`, in location order,
  becomes these fields:
  - receive frequency outside `DM32_BANDS`: left out, `{"location", "name",
    "reason": "Outside the DM-32's bands (136-174 and 400-480 MHz)."}` in
    `skipped`;
  - `name`: the UV-82 name, or `CH<location>` when it is empty;
  - `rx_mhz`: the receive frequency with 5 decimals (`146.52000`);
  - `tx_mhz`: the transmit frequency the same way, or null when the channel is
    receive only or its transmit frequency is outside `DM32_BANDS`;
  - `receive_only`: true when the channel is receive only, its transmit
    frequency is outside `DM32_BANDS`, or `check_rules` (UV-82 rules, current
    `license`) has an issue for it;
  - `power`: `High` for High, `Low` otherwise; `bandwidth`: `25 kHz` for FM,
    `12.5 kHz` for NFM; `scan`: the channel's scan;
  - `rx_tone` / `tx_tone`: the phase 5d `CTC/DCS Decode` / `CTC/DCS Encode`
    value, with `None` as `""`.

  `changes` lists `{"location", "name", "change"}` with the phase 5d sentences
  for channels made receive only although the UV-82 template lets them
  transmit. No channel left: 400 "That template has no channels the DM-32 can
  use." More channels than `free_channels`: 400 "Only <free> more channels fit
  in this DM-32UV template; <n> would be added." The channels are added in
  order with `add_channel`, then put in new zones of up to 64 channels with
  `add_zone`. Zone names: the UV-82 template's name with every character
  outside `0x20`-`0x7E` removed, spaces trimmed, cut to 10 characters and
  trimmed again (`Field Cache` when nothing is left); a second or third zone uses
  that name cut to 8 characters, trimmed, plus " 2" or " 3". Not enough
  `free_zones`: 400 "There is no room for another zone in this DM-32UV
  template." Nothing changes when anything fails. The answer is the template
  view plus `"import": {"added", "first_number", "zones": [names],
  "skipped", "changes"}`.
- `POST /templates/write` checks, right after the running-job check and the
  template lookup (unknown: 404 "That template was not found."), that the
  `radio` setting matches the template, before anything is read or sent: a
  DM-32UV template with another radio
  chosen: 400 "This template is for the Baofeng DM-32UV. Choose it under Radio
  first."; a UV-82 template with another radio chosen: 400 "This template is for
  the Baofeng UV-82. Choose it under Radio first." (this replaces the phase 6a
  sentence). The UV-82 write job is unchanged.
- **New:** `POST /backups/restore` `{"id"}` writes a DM-32UV backup's channel and
  zone pages back to the radio. Checks in this order: a running job (409, as
  for writes); unknown id: the 404; a UV-82 backup: 400 "Restoring works with
  DM-32UV backups. For a UV-82 backup, make a template from it and write
  that."; the `radio` setting must be `dm32`, else 400 "This backup is from the
  Baofeng DM-32UV. Choose it under Radio first."; a damaged backup: 500; no live
  page `12` or `5C`: the 400 "does not have the radio's channel and zone memory"
  sentence; then the port and backup-room checks of a write. The target is the
  backup's live pages whose ids are in `WRITABLE_IDS`.

### DM-32UV write job

`POST /templates/write` with a DM-32UV template and `POST /backups/restore`
start this job. The checks before it starts are the same as for a UV-82 write
(busy 409, the radio setting, port 400s, room for two backups). The target pages
are copied when the job starts.

1. **Before.** Read the radio exactly like a DM-32UV read job (115200 8N1,
   timeouts 5 s / 2 s, one retry after 0.4 s on `NO_ANSWER`, port always
   closed). Messages "Reading the radio before writing: block <done> of
   <total>." Save it as a backup with the note "Before writing <template name>"
   or "Before restoring <backup id>".
2. The firmware must be in `TESTED_FIRMWARE`, else failed "Field Cache writes
   only to DM-32UV radios with tested firmware (DM32.NRFB.01.050 or
   DM32.01.01.046). This radio reported firmware <firmware>. Nothing was
   written." Every target id must be live in the before read, else failed "The
   radio does not have the memory pages 0x<id>, 0x<id> that this <template or
   backup> uses. Nothing was written." (ids as 2 uppercase hex digits, ascending,
   joined by ", "; `<template or backup>` is "template" or "backup").
3. `changed` = the target ids whose 4096 bytes differ from the before read's page
   with that id. None: done, "The radio already matches this template. Nothing
   was written." (or "... this backup. ..."), `written` 0, no second backup.
4. **Write.** Sleep 0.4 s, open the port again (same settings) and call
   `write_pages(port, {id: target[id] for id in changed}, <the before read's
   live ids>, progress)`; messages "Writing page <done> of <total>." When it
   fails with `NO_ANSWER`, close, sleep 0.4 s, open and try once more. Always
   close the port.
5. **Check.** Wait `WRITE_PAUSE` (3 s; 0.1 in simulate mode), then read the
   radio like a DM-32UV read, up to 3 tries on `NO_ANSWER` (2 s apart; 0.1 in
   simulate mode). Messages "Checking the radio: block <done> of <total>." When
   reading back fails: failed, "The changes were written, but reading the radio
   back did not work. Turn the radio off and on, then select Read from radio to
   check them." Save it as a backup with the note "After writing <template
   name>" or "After restoring <backup id>".
6. Compare **by logical id** every target id (not only the changed ones) with
   the after read. Differences or a missing page: failed, "Reading the radio
   back found differences in memory pages 0x<id>, ... The backup made before
   writing is <before id>." Otherwise done, "Wrote <n> memory pages. Reading the
   radio back matched the template." (or "... matched the backup."), `n` =
   `len(changed)`.

Errors: a `DM32Error` from step 4 fails the job with its sentence plus " The
backup made before writing is <before id>."; a `DM32Error` in step 1 fails it
with its sentence; `ForbiddenBytes` anywhere: "The write stopped because of an
internal error. Nothing more was sent." (logged); anything else: "The connection
to the radio was lost. The backup made before writing is <before id>." (or,
before that backup exists, the download's "connection was lost" sentence).
Channel data is never logged.

**Job JSON** gains `radio` (`"uv82"` or `"dm32"`, every job) and `title`
(every job): "Reading the radio" for reads, "Writing <template name>" for
template writes, "Restoring backup <backup id>" for restores. `kind` gains
`"restore"`; a restore has `template_id` null and `restore_backup_id` set (null
for other jobs). `stage`, `before_backup_id`, `after_backup_id` and `backup_id`
work as for UV-82 writes; `written` is the number of memory pages for DM-32UV
jobs. A second job while one runs: 409 with the running job's sentence ("A write
to the radio is running." for writes and restores).

**Simulate mode:** the service's one `SimulatedDM32` is made with
`relocate=True`, so a write moves pages the way the real radio may.

### Portal (phase 6b)

`HANDHELD_PATH` also accepts `templates/import` and `backups/restore` (POST),
proxied like the others. Nothing else changes in the portal or the installer.

### Page (phase 6b)

The Handheld tab is reorganized. Everything from earlier phases stays unless
this section changes it.

- **Intro**: "Read, back up and program your handheld radios. Reading never
  changes the radio. Every write backs up the radio first and checks the result
  by reading it back."
- **Radio card** (heading "Radio", the line "Which radio is plugged in:", one
  button per radio as in phase 6a). The line "Reading only. Writing to the
  DM-32UV comes later." is removed. Under the buttons, the **cable line**:
  "Cable: <label of the device in use, or the path>", or the `auto_problem`
  sentence, or "No programming cable found."; plus "Simulated radio" in
  simulate mode. A "Cable settings" button shows and hides the cable details
  (the "USB serial devices" list, "Automatic" and "Enter a port by hand" from
  phase 5a.3). They start hidden, except that they start shown when no cable is
  usable (`device` null and not simulating). There is no separate "Programming
  cable" card any more. The 5-second status refresh stays.
- **Section buttons** under the Radio card: "Read", "Backups (<n>)" and
  "Templates (<n>)", where `<n>` counts only the backups or templates whose
  `radio` is the selected radio. They work as tabs: the chosen one has
  `aria-pressed="true"` and only its section is shown. The page starts on Read.
  Choosing another radio keeps the section but closes any open backup or
  template.
- **Job panel**, between the section buttons and the section, shown while a job
  runs and after one ends until "Dismiss" is chosen: the job's `title` as a
  heading; for `write` and `restore` jobs the three steps "Back up the radio",
  "Write the changes" and "Read back and check", each followed by "Done", "Now"
  or nothing (from `stage` and `state`: `before` is step 1, `write` step 2,
  `check` step 3; earlier steps are Done; when the job is done all are Done);
  the progress bar and the message, or the error; then "Backup before
  writing:" and "Backup after writing:", each with a "Show backup" button when
  the job has that backup (it opens the backup in the Backups section). Polling
  is as before (every second while a job runs and the tab is shown).
- **Read section**: the radio's steps and "Read from radio" as before. When a
  read ends: "Saved a backup with <n> channels." and a "Show backup" button.
- **Backups section**: only the selected radio's backups, in a table (Date with
  the note and "Partial backup" under it, Firmware, Channels, and the buttons).
  UV-82 rows: "Show channels", "Show settings", "Make template", "Delete".
  DM-32UV rows: "Show DM-32 backup", "Make template", "Restore to radio",
  "Delete". "No backups for this radio yet." when there are none. When other
  radios have backups: "<n> backups from other radios are hidden. Choose that
  radio above to see them." ("1 backup from another radio is hidden. Choose that
  radio above to see it." for one). Showing a backup replaces the table with
  the backup's view and a "Back to backups" button above it.
- "Restore to radio" (enabled only when the selected radio is `dm32`) asks with
  `confirm()`: "Restore the backup from <date> to the DM-32UV? This puts the
  radio's channels and zones back the way they were in this backup.
  Field Cache backs up the radio first and checks the result by reading it
  back." Then `POST /backups/restore` and the job panel.
- **DM-32 view** (a DM-32UV backup): the line "Read only. Writing to the DM-32UV
  comes later." becomes "To change these channels, make a template from this
  backup." with "Make template" and "Restore to radio" buttons; the rest stays.
- **Templates section**: only the selected radio's templates (Name, Channels,
  Rules, Updated, "Open", "Rename", "Delete"; "No templates yet."). With the
  UV-82 selected: the phase 5b line and "New empty template". With the DM-32UV
  selected: the line "A DM-32UV template is a copy of the radio's channels and
  zones. Make one from a DM-32UV backup in Backups, edit it here, then write it
  to the radio." and no "New empty template". Opening a template replaces the
  list with the editor and a "Back to templates" button above it ("Close" does
  the same).
- **DM-32UV template editor**:
  - Its name as a heading, the line "Made from the backup <source_backup>.",
    and "Room for <free_channels> more channels and <free_zones> more zones."
  - Buttons "Add channel" and "Write to radio". "Write to radio" is disabled
    when the selected radio is not `dm32`, with the line "Choose the Baofeng
    DM-32UV under Radio to write this template." next to it.
  - "Add channels from a UV-82 template": a select of the UV-82 templates and an
    "Add channels" button (`POST /templates/import`). Afterward: "Added <n>
    channels (numbers <first>-<last>) in the zone <names joined by ', '>." ("1
    channel (number <first>)" for one), the `changes` list and the `skipped`
    list ("Left out: "), each as "<location> <name>: <reason or change>". When
    there are no UV-82 templates: "Make a UV-82 template first to add its
    channels here."
  - The **Rules check** section as for UV-82 templates (license select,
    issues table with "Make receive only" and "Make all of these receive only",
    the note); its table's first column is "Number".
  - **Channels** table: Number, Name, Mode, Receive, Transmit, Receive tone,
    Transmit tone, Power, Width, Scan, Forbid TX, and a buttons column: analog
    channels (modes Analog and Fixed Analog) have "Edit" and "Remove" (asks
    first with `confirm()`: "Remove channel <n> <name>? It is also taken out of
    every zone."); digital channels show "Change with the CPS". A row with
    `tx_warning` shows it under the row. "No channels." when empty. The table
    scrolls sideways in its own box at phone width.
  - **Zones** lines as in the DM-32 view.
  - **Channel form** ("Add channel", or "Edit" which fills it from the row):
    "Number" (shown, not editable, when editing; "New channel" when adding),
    "Name", "Receive (MHz)", "Transmit (MHz)" with the hint "Leave empty to
    transmit on the receive frequency.", "Receive only" and "Scan" check boxes,
    "Power" (Low, Medium, High), "Width" (12.5 kHz, 25 kHz), "Receive tone" and
    "Transmit tone" selects ("None", the 50 CTCSS tones with one decimal, then
    every DCS code as `D023N` and every DCS code as `D023I`), and when adding a
    "Zone" select ("No zone" and every zone); "Save channel" and "Cancel". It
    posts `{"id", "number"?, "channel": {"name", "rx_mhz", "tx_mhz" (null when
    empty), "receive_only", "scan", "power", "bandwidth", "rx_tone", "tx_tone"},
    "zone"?}` and shows the API's error sentence.
  - "Write to radio" asks with `confirm()`: "Write the template "<name>" to the
    DM-32UV? This replaces the radio's channels and zones with the ones in this
    template. Field Cache backs up the radio first and checks the result by
    reading it back.", adding "<n> channels may break the rules (see Rules
    check)." when the template has issues. Then the job panel.
- The UV-82 template editor is unchanged (its "Write to radio" stays disabled
  with its phase 6a line when the selected radio is not `uv82`).
- Text only through `textContent`/`createElement`, no `innerHTML`, no
  `localStorage`/`sessionStorage`, works at phone width, `hide()` stops every
  timer.

## Phase 7: radio settings, digital channels and repeaters

Phase 7 adds four things:

1. **Radio settings** for both radios: a settings editor with a plain
   explanation of every setting, written to the radio by a job that backs up
   the radio first and reads it back.
2. **Digital (DMR) channels, talk groups and radio IDs** in DM-32UV templates
   (`docs/dm32.md` "Phase 7").
3. **Adding many channels at once** to a template, used by the Repeaters page
   to put repeaters on a radio (`docs/repeaters.md` "Phase 5").
4. **Optional transmit.** Channels stay receive only unless the owner chooses
   otherwise; wherever the owner can turn transmit on, the page shows the
   legality note `TX_NOTE` (exact text):

   "Transmitting needs a license for that frequency: an amateur radio license
   (Technician or higher) for ham repeaters, and on DMR your own DMR ID from
   RadioID.net. These Baofeng radios are not certified for FRS, GMRS, MURS or
   business channels. This is a guide, not legal advice; you are responsible
   for how you transmit. Receiving is always allowed."

   The rules check (Phase 5c) still lists issues and offers "Make receive
   only"; it never blocks a write.

### UV-82 settings (`app/fieldcache_uv82_settings.py`)

A new module, standard library only, imported by `fieldcache_handheld.py` from its
own folder like `fieldcache_dm32`. It never talks to the radio.

`SETTINGS_ADDRESSES` = `(0x0E20, 0x0E30, 0x0E40, 0x1EE0)`: the radio addresses
of the 16-byte blocks a settings write may send. The block at radio address
`A` is at image offset `A + 8` when `A < 0x1800`, else `A - 0x1EC0 + 0x1808`
(`block_offset(A)`). Nothing else (channels, VFOs, DTMF, band limits,
calibration at `0x1F00`-`0x1FBF`, the factory message) is ever changed.

`SETTINGS` is a tuple of dicts like the DM-32UV's, in this order. Offsets are
**image** offsets (as in "Settings (read only)").

| key | group | label | image offset | kind |
| --- | --- | --- | --- | --- |
| `squelch` | Basic | Squelch level | `0x0E28` | choice: 0, 1, ... 9 |
| `battery_saver` | Basic | Battery saver | `0x0E2B` | choice: Off, 1:1, 1:2, 1:3, 1:4 |
| `beep` | Basic | Key beep | `0x0E30` | bool |
| `tot` | Basic | Transmit timeout | `0x0E31` | choice: 15 s, 30 s, 45 s, ... 600 s, Off (41 choices; index `v` < 40 is `15 * (v + 1)` s, index 40 is Off) |
| `voice` | Basic | Voice prompts | `0x0E36` | choice: Off, English, Chinese |
| `roger` | Basic | Roger beep | `0x0E4F` | bool |
| `auto_lock` | Basic | Automatic key lock | `0x0E40` | bool |
| `vox` | Scan and receive | VOX | `0x0E2C` | choice: Off, 1, 2, ... 10 |
| `dual_watch` | Scan and receive | Dual watch | `0x0E2F` | bool |
| `scan_resume` | Scan and receive | Scan resume | `0x0E3A` bits 1-0 | choice: Time (TO), Carrier (CO), Search (SE) |
| `ste` | Scan and receive | Squelch tail elimination | `0x0E4B` | bool |
| `display_a` | Display | Display mode A | `0x0E3D` | choice: Channel, Name, Frequency |
| `display_b` | Display | Display mode B | `0x0E3E` | choice: Channel, Name, Frequency |
| `led_standby` | Display | Standby light color | `0x0E45` | choice: Off, Blue, Orange, Purple |
| `led_rx` | Display | Receive light color | `0x0E46` | choice: Off, Blue, Orange, Purple |
| `led_tx` | Display | Transmit light color | `0x0E47` | choice: Off, Blue, Orange, Purple |
| `power_on_display` | Display | Power-on display | `0x0E4E` | choice: Full, Message |
| `power_on_line1` | Display | Power-on message line 1 | `0x1828` 7 bytes | text |
| `power_on_line2` | Display | Power-on message line 2 | `0x182F` 7 bytes | text |

- **choice**: the whole byte (or bits 1-0 for `scan_resume`, other bits kept)
  is the index. **bool**: the whole byte; 0 is `false`, 1 is `true`, anything
  else is unknown; writing stores `00` or `01`.
- **text**: decoded like channel names (`FF`/`00` become spaces, other bytes
  outside `0x20`-`0x7E` become `?`, then trailing spaces removed); never null.
  Writing: spaces trimmed at both ends, uppercased, at most 7 characters from
  the channel-name set (`A`-`Z`, `0`-`9`, space and
  `!@#$%^&*()+-=[]:";'<>?,./`), stored as ASCII padded with `FF` to 7 bytes.
- `decode(image) -> list` returns the same shape as the DM-32UV's
  `decode_settings` (`key`, `group`, `label`, `help`, `kind`, `value`, `raw`,
  plus `choices` or `max_length` 7); `raw` is `"0x<HH>"` for an unknown byte.
  `image` is `IMAGE_SIZE` or `LEGACY_IMAGE_SIZE` bytes (else `ValueError`).
- `apply(image, changes) -> bytes` returns a new image with only those bytes
  (or bits) changed. `SettingsError(ValueError)` with the DM-32UV checks and
  sentences, in the same order (without the page check), except the text
  sentence: "<label> can have up to 7 letters, digits, spaces or these symbols:
  !@#$%^&*()+-=[]:";'<>?,./"
- `changed_keys(before, after) -> list` of the keys whose decoded `value`
  differs between two images, in `SETTINGS` order.

`help` (exact text):

| key | help |
| --- | --- |
| `squelch` | How strong a signal must be before you hear it. Higher levels block more noise but can cut off weak stations; 3 to 5 is typical. 0 leaves the squelch open. |
| `battery_saver` | Lets the receiver sleep between checks for a signal. Higher ratios save more battery but can miss the start of a call. |
| `beep` | Beeps when you press a key. |
| `tot` | Stops transmitting after this long if PTT stays pressed, so a stuck button does not keep the radio on the air. 60 to 180 seconds is common. |
| `voice` | Speaks menu items and channel changes aloud. |
| `roger` | Sends a short tone when you let go of PTT, so others know you have finished. |
| `auto_lock` | Locks the keypad after a short time without a key press, so settings are not changed by accident. |
| `vox` | Transmits by itself when you speak, without pressing PTT. 1 is the most sensitive. Off is safest: VOX can put the radio on the air by accident. |
| `dual_watch` | Listens to both the A and B channels and switches to whichever has a signal. |
| `scan_resume` | What scanning does after it stops on a signal: Time waits a few seconds and moves on, Carrier waits until the signal ends, Search stops scanning. |
| `ste` | Removes the short burst of noise at the end of a transmission. It works only when the other radio or repeater uses it too. |
| `display_a` | What the top line shows: the channel number, its name or its frequency. |
| `display_b` | What the bottom line shows: the channel number, its name or its frequency. |
| `led_standby` | Screen light color while the radio is idle. |
| `led_rx` | Screen light color while a signal is received. |
| `led_tx` | Screen light color while transmitting. |
| `power_on_display` | What the radio shows while it starts: a full screen test, or your power-on message. |
| `power_on_line1` | First line of the power-on message. Up to 7 letters, digits, spaces or symbols. |
| `power_on_line2` | Second line of the power-on message. Up to 7 letters, digits, spaces or symbols. |

### UV-82 write protocol (phase 7)

`write_image(port, make_target, progress=None, sleep=time.sleep,
addresses=WRITE_ADDRESSES)`: step 3 compares only the blocks at `addresses`
(16 bytes at `block_offset(address)`; for channel addresses that is the same
image offset `address + 8` as before). Everything else is unchanged.
`check_outgoing` accepts a `58` write frame for an address in
`SETTINGS_ADDRESSES` with exactly the rules it has for `WRITE_ADDRESSES`; no
other address.

### Radio settings API and job

- `GET /api/handheld/radio_settings?id=<backup id>` →
  `{"backup": meta, "radio", "settings": [...]}`. UV-82 backups use
  `fieldcache_uv82_settings.decode(image)`; DM-32UV backups use
  `decode_settings(page_set(codeplug))` (`[]` when the backup has no live page
  `04`). Unknown id: 404 "That backup was not found."; a damaged file: 500
  "That backup file is damaged."
- `POST /api/handheld/radio_settings/write` `{"id", "changes"}` → 202
  `{"job": job}`. Checks in this order: a running job (409, as for writes);
  unknown backup (404); damaged (500); the `radio` setting is not the backup's
  radio: 400 "This backup is from the <label>. Choose it under Radio first.";
  a DM-32UV backup without a live page `04`: 400 "This backup does not have the
  radio's settings memory. Read the radio again."; `changes` checked by
  applying them to the backup (`apply` / `apply_settings`; a `SettingsError`
  answers 400 with its sentence); then the port and backup-room checks of a
  write.
- **Settings job** (`kind` `"settings"`, `title` "Changing radio settings",
  `template_id` and `restore_backup_id` null). The changes are applied to what
  the radio holds **now**, never to the old backup, so nothing else is undone:
  - **UV-82:** `write_image(port, make_target, progress,
    addresses=SETTINGS_ADDRESSES)`. `make_target` saves `before` as a backup
    with the note "Before changing settings", requires a known UV-82 firmware
    (the phase 5b sentence), and returns `apply(before, changes)`. Then, as in
    the phase 5b write job: nothing differed → done "The radio already has
    these settings. Nothing was written."; otherwise `WRITE_PAUSE`, read back
    (3 tries), save "After changing settings", and compare the
    `SETTINGS_ADDRESSES` blocks with the target. Differences: failed "Reading
    the radio back found differences in the settings. The backup made before
    writing is <before id>." Otherwise done "Changed <n> settings. Reading the
    radio back matched." (`n` = `len(changed_keys(before, target))`; "Changed 1
    setting." for one).
  - **DM-32UV:** the phase 6b write job steps with the note "Before changing
    settings" / "After changing settings", where the target is
    `{0x04: apply_settings(page_set(before), changes)[0x04]}` computed from the
    before read (page `04` not live: failed with the phase 6b "does not have
    the memory pages 0x04 that these settings use. Nothing was written."
    sentence). Same done and failed sentences as the UV-82 (`n` counts the
    settings whose decoded value differs between the before page and the
    target page).
  - Messages, stages, errors, `written` (blocks or pages written) and the
    before/after backup fields work as for the radio's other write jobs.

### DM-32UV templates (phase 7)

- A new DM-32UV template keeps in `pages` the backup's live pages whose ids are
  in `TEMPLATE_IDS` (so `0B`, `42`, `44` and `67` are written with the template
  now) and in `context` its live page `43`. Settings (`04`) are never in a
  template: a template write never changes settings. Templates made before
  phase 7 keep their files as they are.
- The view gains `"contacts_editable"`: true when `pages` has `0B`, `42`, `44`
  and `67`. Channels carry the new `talk_group_index` and `radio_id`.
- `tx_warning` also covers digital channels that are not receive only and whose
  radio ID (the channel's `radio_id` entry in `radio_ids`) is missing or below
  1000000: "Set your own DMR ID under Radio IDs before transmitting on this
  channel." When both warnings apply, the band sentence comes first, then one
  space, then this one.
- `POST /templates/channel` passes the new digital fields to `check_fields`.
- **New:** `POST /templates/talk_group` `{"id", "name", "number",
  "call_type"?}` → the view plus `"talk_group": index` (`add_talk_group`). A
  UV-82 template: 400 "Talk groups are only on the DM-32UV."
- **New:** `POST /templates/radio_id` `{"id", "index", "dmr_id", "name"}` →
  the view (`set_radio_id`). A UV-82 template: 400 "Radio IDs are only on the
  DM-32UV."
- `POST /backups/restore`: the target is the backup's live pages whose ids are
  in `WRITABLE_IDS` (phase 7), so a restore also puts back the settings, talk
  groups, contact index, TX contacts and radio IDs.

### Adding many channels (`POST /templates/add_channels`)

`{"id", "channels": [...], "zone"?}`; `channels` is a list of 1 to 200 JSON
objects (else 400 "Choose 1 to 200 channels to add."). All or nothing: when
anything fails, the template does not change. A channel's error answers 400
"Channel <i>: <sentence>" (`i` counts from 1).

- **UV-82 template:** each object is `encode_channel` fields. `zone` present:
  400 "Zones are only on the DM-32UV." The channels go into the lowest empty
  locations, in order. Too few: 400 "Only <free> more channels fit in this
  template; <n> would be added." Answer: the view plus `"added": {"count",
  "locations": [...]}`.
- **DM-32UV template:** each object is `check_fields` fields, except that
  `talk_group` may also be an object `{"number", "name", "call_type"?}`: it is
  replaced by the index from `add_talk_group(pages, name, number, call_type)`
  (an existing talk group is reused). Then the channels are added in order with
  `add_channel`. Too few `free_channels`: 400 "Only <free> more channels fit in
  this DM-32UV template; <n> would be added." `zone` is null or a string: when
  a string, the channels are put in new zones of up to 64 channels with
  `add_zone`, named like the phase 6b import (the given text instead of the
  UV-82 template name; `Repeaters` when nothing is left). Answer: the view plus
  `"added": {"count", "numbers": [...], "zones": [names], "talk_groups_added":
  <talk groups newly added>}`.

### Simulate mode (phase 7)

The service's one `SimulatedDM32` starts with `seed_codeplug(extended=True)`
(still `relocate=True`), so it has settings and the contact index.
`SimulatedUV82` also accepts writes to `SETTINGS_ADDRESSES` (16 bytes, answers
`ACK`), like `WRITE_ADDRESSES`.

### Portal and install (phase 7)

`HANDHELD_PATH` also accepts `radio_settings` (GET), `radio_settings/write`,
`templates/add_channels`, `templates/talk_group` and `templates/radio_id`
(POST), proxied like the others. Adding up to 200 channels needs bigger
requests, so the portal's `HANDHELD_MAX_BODY` and the service's `MAX_BODY`
both become 131072 bytes (larger bodies: 413 as before).
`scripts/install_handheld_service.sh` also
installs `app/fieldcache_uv82_settings.py` next to `fieldcache_handheld.py`
(`install -m 0644`).

### Page (phase 7)

- **Backups section:** every row (both radios) gains "Change settings", which
  opens the settings editor in the Backups section with "Back to backups"
  above it.
- The read-only settings view (phase 5a) now says "Read only. To change
  settings, select Change settings next to a backup." instead of "...changing
  settings comes later."
- **Settings editor** (`GET /radio_settings`): heading "Radio settings", the
  line "From the backup of <date>. Change what you need, then select Write
  settings to radio. Only the settings you change are written. Field Cache
  backs up the radio first and checks the result by reading it back." Then one
  part per `group` (its name as a heading, in the order first seen) and one row
  per setting: a `<label>` for its control, the control (a select of
  `choices`; a check box for bool; a text box with `maxlength` = `max_length`),
  and the `help` text under it. When `value` is null the select starts on an
  extra option "Unknown (<raw>)" with value `""`, and an unchanged unknown
  setting is never sent. A changed setting shows "Changed" next to its label.
  Buttons "Write settings to radio" and "Undo changes" (both disabled while
  nothing is changed). "Write settings to radio" is also disabled when the
  selected radio is not the backup's radio, with the line "Choose the <label>
  under Radio to write these settings." It asks with `confirm()`: "Write <n>
  changed settings to the radio? Field Cache backs up the radio first and
  checks the result by reading it back." ("1 changed setting"), posts only the
  changed settings (`{"id", "changes"}`), then shows the job panel. When
  `settings` is empty: "This backup does not have the radio's settings memory.
  Read the radio again." and no buttons. Text values are compared after
  trimming spaces.
- **DM-32UV template editor:**
  - The Channels table gains the columns Color code, Time slot and Talk group
    (empty on analog rows). Every row has "Edit" and "Remove" (the "Change with
    the CPS" text is gone).
  - The channel form gains "Mode" (Analog, Digital) after "Name". Digital shows
    "Color code" (a select of 0-15), "Time slot" ("Time slot 1", "Time slot 2"),
    "Talk group" ("None" and one option per talk group, "<name> (<number>,
    <call type>)", value the `index`) and "Radio ID" ("<name> (<id>)", value the
    `index`), and hides Width and both tones; it posts `mode` "Digital",
    `bandwidth` "12.5 kHz", empty tones, `color_code`, `time_slot`,
    `talk_group` (null for None) and `radio_id`. Analog posts `mode` "Analog"
    and none of the digital keys. "Edit" fills the form from the row
    (`talk_group_index`, `radio_id`).
  - Whenever "Receive only" is not checked, the form shows `TX_NOTE` under it.
  - **Talk groups** part: a table (Name, Number, Type), then, when
    `contacts_editable`, an "Add talk group" form: "Name" (`maxlength` 16),
    "Number", "Type" (Group Call, Private Call) and "Add talk group" (`POST
    /templates/talk_group`), which shows "Added the talk group <name>
    (<number>)." When not `contacts_editable`: "This template was made before
    talk groups could be changed. Make a new template from a fresh backup to
    change them."
  - **Radio IDs** part: the line "Your DMR ID is sent every time you transmit
    on a digital channel. RadioID.net issues DMR IDs to licensed amateur radio
    operators." and a table (Name, DMR ID, and when `contacts_editable` an
    "Edit" button per row that shows a small form "DMR ID", "Name" (`maxlength`
    12), "Save" and "Cancel", posting `POST /templates/radio_id`).
  - "Write to radio" asks: "Write the template "<name>" to the DM-32UV? This
    replaces the radio's channels, zones, talk groups and radio IDs with the
    ones in this template. Field Cache backs up the radio first and checks the
    result by reading it back." (plus the phase 6b rules sentence).
- **UV-82 channel form:** whenever "Duplex" is not "Receive only", it shows
  `TX_NOTE` under the Duplex select.
- "Restore to radio" asks: "Restore the backup from <date> to the DM-32UV? This
  puts the radio's channels, zones, talk groups, radio IDs and settings back
  the way they were in this backup. Field Cache backs up the radio first and
  checks the result by reading it back."
- The job panel shows settings jobs like writes (title, three steps, backups).
- Text only through `textContent`/`createElement`, no `innerHTML`, no
  `localStorage`/`sessionStorage`, works at phone width, `hide()` stops every
  timer.
