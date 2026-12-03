# Handheld radio (Baofeng UV-82)

Status: phase 5a (read only). First read from a real UV-82 (firmware N822413) on
December 2, 2026. Phase 5a.2 adds the full backup (all of the radio's extra
memory) and a read-only settings view.

PipBoy-Cache can read the channels stored in a Baofeng UV-82 through its USB
programming cable, keep the result as a backup, and show the channels on the
Comms > Handheld tab.

**Reading only.** This phase never changes the radio. The service sends only
the bytes on a fixed allowlist (below). The clone *write* command (`X`, 0x58) is
not on it, so the service refuses to send it even by mistake. Reading never makes
the radio transmit. Writing channels to the radio (phase 5b) comes later, with a
read-back check after every write.

The protocol facts below were taken from the public CHIRP UV-5R driver
(`chirp/drivers/uv5r.py`) as a reference only. PipBoy-Cache's code is its own
(CHIRP is GPL, PipBoy-Cache is MIT); no CHIRP code is copied.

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
services, `GET <PIPBOY_SIGINT_URL>/status` (default `http://127.0.0.1:8096`)
and `GET <PIPBOY_MESH_URL>/status` (default `http://127.0.0.1:8095`), each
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
- 4 bytes `53 hi lo 10` where the address is in `SMALL_READ_ADDRESSES`.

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

## Python interface (`app/pipboy_handheld.py`)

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
- `0x1828`: ASCII `PIPBOY ` then `CACHE  ` (power-on message).
- `0x18A8`: `00 16 17 18 19 1A 1B 1C 1D 1E` (VHF squelch levels); `0x18C8`:
  `00 11 12 13 14 15 16 17 18 19` (UHF squelch levels).
- `0x1908`: `01 01 36 01 74 01 04 00 05 20` (VHF 136-174 and UHF 400-520 MHz,
  transmit on for both).
- `0x1912`: `00 0E 0F 10 11 15` (radio `0x1FCA`-`0x1FCF`; like a real UV-82, the
  dropped-byte check byte at radio `0x1FCF` is not `FF`, so the simulator reads
  the 102-block way).

## Service (`pipboy-handheld`, port 8098)

`python3 app/pipboy_handheld.py --data-dir DIR --listen 127.0.0.1 --port 8098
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
  only `uv82`. Unknown keys: 400 "Unknown setting: <key>".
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

`/api/handheld/(status|settings|download|job|backups|backups/channels|backups/settings|backups/delete)`
is proxied to `PIPBOY_HANDHELD_URL` (default `http://127.0.0.1:8098`) like the
PortaPack service: admin password required, JSON only, request bodies at most
4096 bytes, 15 second timeout, and when the service is down: "The handheld radio
service is not running. Check the pipboy-handheld service."

## Install

`scripts/install_handheld_service.sh` (run as root, like the PortaPack
installer): installs `python3-serial` with apt if missing, creates the system
user `pipboy-handheld` in `dialout`, installs the app, creates
`$PREPPERCACHE_DATA_ROOT/handheld` (0700, owned by the user), and writes
`pipboy-handheld.service` with the same hardening as `pipboy-sigint` but
`DeviceAllow=char-ttyUSB rw`. `HANDHELD_PORT` (8098) and `HANDHELD_SIMULATE`
(0) come from `config/preppercache.env`. `install_preppercache.sh` runs it after
the PortaPack installer; `install_web_pages.sh` installs `comms-handheld.js`.

On Proxmox, pass the cable into the container from the host (the user does
this): `pct set <ct> -devN /dev/serial/by-id/<cable>`, then restart the container.

## Page (Comms > Handheld)

`web/admin/comms-handheld.js` registers `window.PipBoyComms.handheld = { show,
hide }`; `index.html` adds the Handheld tab (`#comms/handheld`) after
Repeaters and its root `comms-handheld-root`.

- Intro: "Read the channels stored in your handheld radio and keep a backup on
  PipBoy-Cache. Reading never changes the radio and never makes it transmit."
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
  into PipBoy-Cache.", "Turn the radio on and turn the volume up.", "Select Read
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
