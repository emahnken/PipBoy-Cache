# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Baofeng DM-32UV codeplug reader (phase 6a, read only): allowlisted protocol, backup file, decoding and a simulated
# radio. Standard library only; the handheld service opens the real port (docs/dm32.md). Protocol facts come from the
# DM32-Protocol-Spec (MIT License, Copyright (c) 2025 DM-32UV Protocol Documentation Contributors), checked against a
# real radio; no code is copied from any other program.

import json
import time

ACK = 0x06
PAGE_SIZE = 0x1000
READ_RANGE = (0x001000, 0x0C8FFF)
# Frame 0x0C is deliberately absent: it is not part of the read.
VFRAMES = (0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0D, 0x0E, 0x0F, 0x10)
MODEL_TAGS = ("DP570", "DM32", "DM-32")
TESTED_FIRMWARE = ("DM32.NRFB.01.050", "DM32.01.01.046")
BACKUP_FORMAT = "pipboy-dm32-1"

PSEARCH = b"PSEARCH"
PASSSTA = b"PASSSTA"
SYSINFO = b"SYSINFO"
PROGRAM = b"\xff\xff\xff\xff\x0cPROGRAM"
VFRAME_PREFIX = b"\x56\x00\x00\x00"
READ_CMD = 0x52
READ_REPLY = 0x57
PASSSTA_OK = 0x50
SUPERSEDED = 0x00
FREE = 0xFF

NO_ANSWER = ("The radio did not answer. Turn the radio on, push the cable plug fully into the radio's side jack, "
             "and try again.")
NOT_DM32 = "The radio identified itself as %s, not a DM-32UV. Choose the right radio under Radio."
REFUSED = "The radio refused to start the download. Turn it off and on, then try again."
UNEXPECTED = "The radio sent an unexpected reply. Try again."
UNEXPECTED_AT = "The radio sent an unexpected reply at address 0x%06X. Try again."
LAYOUT = "The radio reported a memory layout that PipBoy-Cache does not know. Nothing was saved."
DUPLICATE = "The radio's memory map lists block 0x%02X twice. Nothing was saved."

# Logical block ids of the decoded parts.
ID_CHANNELS = 0x12
ID_CONTACTS = 0x42
ID_CONTACTS_HIGH = 0x43
ID_TALK_GROUPS = 0x44
ID_ZONES = 0x5C
ID_RADIO_IDS = 0x67

CHANNEL_SIZE = 48
MAX_CHANNELS = 4000
ZONE_SIZE = 145
ZONES_PER_PAGE = 28
MAX_ZONES = 250
MAX_ZONE_CHANNELS = 64
TALK_GROUP_SIZE = 24
MAX_TALK_GROUPS = 169
RADIO_ID_SIZE = 16
MAX_RADIO_IDS = 250

MODES = {0: "Analog", 1: "Digital", 2: "Fixed Analog", 3: "Fixed Digital"}
POWERS = {0: "Low", 1: "Medium", 2: "High"}
CALL_TYPES = {3: "Private Call", 4: "Group Call", 5: "All Call"}


class DM32Error(Exception):
    """A read failed; the message is the sentence shown to the user."""


class ForbiddenBytes(Exception):
    """Bytes that are not on the outgoing allowlist were about to be sent."""


# ---------------------------------------------------------------------------------------------------------------------
# Allowlist

def _is_page(addr):
    return addr % PAGE_SIZE == 0 and READ_RANGE[0] <= addr <= READ_RANGE[1] - (PAGE_SIZE - 1)


def _allowed(data):
    if data in (PSEARCH, PASSSTA, SYSINFO, PROGRAM, b"\x02", b"\x06"):
        return True
    if len(data) == 5 and data[:4] == VFRAME_PREFIX:
        return data[4] in VFRAMES
    if len(data) == 6 and data[0] == READ_CMD:
        addr = int.from_bytes(data[1:4], "little")
        length = int.from_bytes(data[4:6], "little")
        if length == 1:
            return _is_page(addr - (PAGE_SIZE - 1))
        if length == PAGE_SIZE:
            return _is_page(addr)
    return False


def check_outgoing(data):
    """Raise ForbiddenBytes unless data is exactly one allowed DM-32UV read command."""
    if not isinstance(data, (bytes, bytearray)) or not _allowed(bytes(data)):
        raise ForbiddenBytes("refused outgoing bytes")


# ---------------------------------------------------------------------------------------------------------------------
# Read protocol

def _send(port, data):
    check_outgoing(data)
    port.write(bytes(data))


def _read(port, n):
    """Read up to n bytes; stops early only when the port returns nothing."""
    data = b""
    while len(data) < n:
        chunk = port.read(n - len(data))
        if not chunk:
            break
        data += bytes(chunk)
    return data


def _read_memory(port, addr, n, sleep):
    header = bytes([READ_CMD]) + addr.to_bytes(3, "little") + n.to_bytes(2, "little")
    _send(port, header)
    sleep(0.025)
    if _read(port, 6) != bytes([READ_REPLY]) + header[1:]:
        raise DM32Error(UNEXPECTED_AT % addr)
    data = _read(port, n)
    if len(data) != n:
        raise DM32Error(UNEXPECTED_AT % addr)
    sleep(0.03)
    return data


def _identify(port, sleep):
    _send(port, PSEARCH)
    sleep(0.15)
    reply = _read(port, 8)
    if len(reply) < 8 or reply[0] != ACK:
        raise DM32Error(NO_ANSWER)
    model = bytes(b for b in reply[1:8] if b not in (0x00, 0xFF)).decode("ascii", "replace").strip(" ")
    if not any(tag in model for tag in MODEL_TAGS):
        raise DM32Error(NOT_DM32 % (model or "(nothing)"))
    return model


def _handshake(port, sleep):
    sleep(0.05)
    _send(port, PASSSTA)
    sleep(0.05)
    reply = _read(port, 3)
    if len(reply) < 3 or reply[0] != PASSSTA_OK:
        raise DM32Error(REFUSED)
    sleep(0.05)
    _send(port, SYSINFO)
    sleep(0.05)
    if _read(port, 1) != bytes([ACK]):
        raise DM32Error(REFUSED)
    sleep(0.01)


def _read_vframes(port, sleep):
    vframes = {}
    for frame_id in VFRAMES:
        _send(port, VFRAME_PREFIX + bytes([frame_id]))
        sleep(0.05)
        header = _read(port, 3)
        if len(header) != 3 or header[0] != 0x56 or header[1] != frame_id:
            raise DM32Error(UNEXPECTED)
        payload = b""
        if header[2] > 0:
            payload = _read(port, header[2])
            if len(payload) != header[2]:
                raise DM32Error(UNEXPECTED)
        sleep(0.05)
        vframes["%02X" % frame_id] = payload
    return vframes


def _layout(vframes):
    payload = vframes.get("0A", b"")
    if len(payload) < 8:
        raise DM32Error(LAYOUT)
    start = int.from_bytes(payload[0:4], "little")
    end = int.from_bytes(payload[4:8], "little")
    if start % PAGE_SIZE or not READ_RANGE[0] <= start <= end <= READ_RANGE[1]:
        raise DM32Error(LAYOUT)
    return start, end


def _enter_programming(port, sleep):
    _send(port, PROGRAM)
    if _read(port, 1) != bytes([ACK]):
        raise DM32Error(REFUSED)
    sleep(0.01)
    _send(port, b"\x02")
    if _read(port, 8) != b"\xff" * 8:
        raise DM32Error(REFUSED)
    sleep(0.01)
    _send(port, b"\x06")
    if _read(port, 1) != bytes([ACK]):
        raise DM32Error(REFUSED)
    sleep(0.01)


def _scan_pages(port, pages, progress, sleep):
    page_ids = {}
    for i, page in enumerate(pages):
        page_ids[page] = _read_memory(port, page + PAGE_SIZE - 1, 1, sleep)[0]
        sleep(0.005)
        if progress:
            progress(i + 1, len(pages))
    seen = set()
    for page in pages:
        block = page_ids[page]
        if block in (SUPERSEDED, FREE):
            continue
        if block in seen:
            raise DM32Error(DUPLICATE % block)
        seen.add(block)
    return page_ids


def _read_live_pages(port, pages, page_ids, progress, sleep):
    live = [page for page in pages if page_ids[page] not in (SUPERSEDED, FREE)]
    data = {}
    for j, page in enumerate(live):
        block = _read_memory(port, page, PAGE_SIZE, sleep)
        sleep(0.15)
        if progress:
            progress(len(pages) + j + 1, len(pages) + len(live))
        if block[PAGE_SIZE - 1] != page_ids[page]:
            raise DM32Error(UNEXPECTED_AT % page)
        data[page] = block
    return data


def read_codeplug(port, progress=None, sleep=time.sleep):
    """Read the whole codeplug from a DM-32UV on an open port (read only; see docs/dm32.md "Read protocol")."""
    # The radio needs quiet time after the port opens.
    sleep(0.4)
    port.reset_input_buffer()
    sleep(0.4)
    model = _identify(port, sleep)
    _handshake(port, sleep)
    vframes = _read_vframes(port, sleep)
    start, end = _layout(vframes)
    pages = list(range(start, end - end % PAGE_SIZE + 1, PAGE_SIZE))
    _enter_programming(port, sleep)
    page_ids = _scan_pages(port, pages, progress, sleep)
    data = _read_live_pages(port, pages, page_ids, progress, sleep)
    return {"model": model, "vframes": vframes, "start": start, "end": end, "page_ids": page_ids, "pages": data}


# ---------------------------------------------------------------------------------------------------------------------
# Backup file

def dump_codeplug(codeplug):
    """Return the backup file bytes (sorted, compact UTF-8 JSON) for a codeplug."""
    doc = {
        "format": BACKUP_FORMAT,
        "model": codeplug["model"],
        "start": codeplug["start"],
        "end": codeplug["end"],
        "vframes": {key: bytes(value).hex() for key, value in codeplug["vframes"].items()},
        "page_ids": {"%06X" % page: "%02X" % block for page, block in codeplug["page_ids"].items()},
        "pages": {"%06X" % page: bytes(data).hex() for page, data in codeplug["pages"].items()},
    }
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _hex_key(key, digits):
    if not isinstance(key, str) or len(key) != digits or key.upper() != key:
        raise ValueError("bad key")
    return int(key, 16)


def _hex_bytes(text):
    if not isinstance(text, str):
        raise ValueError("bad hex")
    return bytes.fromhex(text)


def load_codeplug(data):
    """Parse a backup file made by dump_codeplug; raise ValueError when it is not a valid DM-32UV backup."""
    try:
        doc = json.loads(bytes(data).decode("utf-8"))
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise ValueError("not a DM-32UV backup") from exc
    if not isinstance(doc, dict) or doc.get("format") != BACKUP_FORMAT:
        raise ValueError("not a DM-32UV backup")
    try:
        model, start, end = doc["model"], doc["start"], doc["end"]
        raw_vframes, raw_ids, raw_pages = doc["vframes"], doc["page_ids"], doc["pages"]
        if not isinstance(model, str) or type(start) is not int or type(end) is not int:
            raise ValueError("bad header")
        vframes = {"%02X" % _hex_key(key, 2): _hex_bytes(value) for key, value in raw_vframes.items()}
        page_ids = {_hex_key(key, 6): _hex_key(value, 2) for key, value in raw_ids.items()}
        pages = {_hex_key(key, 6): _hex_bytes(value) for key, value in raw_pages.items()}
    except (KeyError, AttributeError, TypeError, ValueError) as exc:
        raise ValueError("damaged DM-32UV backup") from exc
    for page, block in pages.items():
        if page % PAGE_SIZE or not start <= page <= end:
            raise ValueError("page outside the memory range")
        if len(block) != PAGE_SIZE:
            raise ValueError("page is not 4096 bytes")
        if page_ids.get(page, FREE) in (SUPERSEDED, FREE):
            raise ValueError("page is not live")
        if block[PAGE_SIZE - 1] != page_ids[page]:
            raise ValueError("page id does not match")
    return {"model": model, "vframes": vframes, "start": start, "end": end, "page_ids": page_ids, "pages": pages}


# ---------------------------------------------------------------------------------------------------------------------
# Decoding

def _text(raw):
    out = []
    for b in raw:
        if b in (0x00, 0xFF):
            break
        out.append(chr(b) if 0x20 <= b <= 0x7E else "?")
    return "".join(out).rstrip(" ")


def _blank(raw):
    return all(b == 0x00 for b in raw) or all(b == 0xFF for b in raw)


def decode_freq(four_bytes):
    """Decode a 4-byte BCD frequency to 'MHz.ddddd' text, or None when a digit is not 0-9."""
    digits = "".join("%02X" % b for b in reversed(bytes(four_bytes)))
    if len(digits) != 8 or not digits.isdigit():
        return None
    return "%d.%s" % (int(digits[:3]), digits[3:])


def decode_tone(low, high):
    """Decode a CTCSS or DCS tone from its two bytes; None when there is no tone."""
    if (low, high) in ((0xFF, 0xFF), (0x00, 0x00)):
        return None
    if high >= 0x80:
        code = (high & 0x0F) * 100 + (low >> 4) * 10 + (low & 0x0F)
        return ("D%03dI" if high >= 0xC0 else "D%03dN") % code
    tenths = (high >> 4) * 1000 + (high & 0x0F) * 100 + (low >> 4) * 10 + (low & 0x0F)
    return "%d.%d" % (tenths // 10, tenths % 10)


def _live_by_id(codeplug):
    pages = {}
    for page, data in codeplug.get("pages", {}).items():
        block = codeplug.get("page_ids", {}).get(page)
        if block not in (None, SUPERSEDED, FREE):
            pages[block] = data
    return pages


def _channel_location(number):
    if number <= 84:
        return ID_CHANNELS, 0x010 + (number - 1) * CHANNEL_SIZE
    return ID_CHANNELS + 1 + (number - 85) // 85, ((number - 85) % 85) * CHANNEL_SIZE


def _tx_contact(blocks, number, talk_groups):
    if number <= 2047:
        page, offset = blocks.get(ID_CONTACTS), (number - 1) * 2
    else:
        page, offset = blocks.get(ID_CONTACTS_HIGH), (number & 0x7FF) * 2
    if page is None:
        return None
    b0, b1 = page[offset], page[offset + 1]
    contact = ((b0 >> 4) << 8) | b1
    if (b0, b1) == (0xFF, 0xFF) or contact == 0:
        return None
    for group in talk_groups:
        if group["index"] == contact:
            return group["name"]
    return "#%d" % contact


def _decode_channel(number, rec, blocks, talk_groups):
    mode = rec[0x18] >> 4
    power = (rec[0x18] >> 1) & 0x03
    digital = mode in (1, 3)
    return {
        "number": number,
        "name": _text(rec[0x00:0x10]),
        "mode": MODES.get(mode, "Unknown (%d)" % mode),
        "digital": digital,
        "rx_mhz": decode_freq(rec[0x10:0x14]),
        "tx_mhz": decode_freq(rec[0x14:0x18]),
        "receive_only": bool(rec[0x18] & 0x08),
        "power": POWERS.get(power, "Unknown (%d)" % power),
        "bandwidth": "25 kHz" if rec[0x19] & 0x80 else "12.5 kHz",
        "scan": bool(rec[0x19] & 0x40),
        "squelch": rec[0x1C] >> 4,
        "rx_tone": decode_tone(rec[0x21], rec[0x22]),
        "tx_tone": decode_tone(rec[0x23], rec[0x24]),
        "color_code": rec[0x1D] & 0x0F if digital else None,
        "time_slot": (2 if rec[0x1D] & 0x10 else 1) if digital else None,
        "talk_group": _tx_contact(blocks, number, talk_groups) if digital else None,
    }


def _decode_channels(blocks, talk_groups):
    """Return (channels, a channel page was absent)."""
    head = blocks.get(ID_CHANNELS)
    if head is None:
        return [], False
    count = min(int.from_bytes(head[0:2], "little"), MAX_CHANNELS)
    channels, page_missing = [], False
    for number in range(1, count + 1):
        block_id, offset = _channel_location(number)
        page = blocks.get(block_id)
        if page is None:
            page_missing = True
            continue
        rec = page[offset:offset + CHANNEL_SIZE]
        if not _blank(rec):
            channels.append(_decode_channel(number, rec, blocks, talk_groups))
    return channels, page_missing


def _decode_zones(blocks):
    head = blocks.get(ID_ZONES)
    if head is None:
        return []
    zones = []
    for i in range(min(head[0], MAX_ZONES)):
        page = blocks.get(ID_ZONES + i // ZONES_PER_PAGE)
        if page is None:
            continue
        offset = (16 if i < ZONES_PER_PAGE else 0) + (i % ZONES_PER_PAGE) * ZONE_SIZE
        rec = page[offset:offset + ZONE_SIZE]
        name = _text(rec[0x00:0x0B])
        if _blank(rec) or not name:
            continue
        members = []
        for k in range(min(rec[0x10], MAX_ZONE_CHANNELS)):
            number = int.from_bytes(rec[0x11 + 2 * k:0x13 + 2 * k], "little")
            if number in (0, 0xFFFF):
                break
            members.append(number)
        zones.append({"number": i + 1, "name": name, "channels": members})
    return zones


def _decode_talk_groups(blocks):
    page = blocks.get(ID_TALK_GROUPS)
    if page is None:
        return []
    groups = []
    for index in range(1, MAX_TALK_GROUPS + 1):
        # Entry 1 starts at byte 1, so every entry is at 1 + (N - 1) * 24.
        rec = page[1 + (index - 1) * TALK_GROUP_SIZE:1 + index * TALK_GROUP_SIZE]
        if rec[0x01] in (0x00, 0xFF):
            continue
        groups.append({
            "index": index,
            "name": _text(rec[0x01:0x11]),
            "number": int.from_bytes(rec[0x12:0x15], "little"),
            "call_type": CALL_TYPES.get(rec[0x15], "Unknown (%d)" % rec[0x15]),
        })
    return groups


def _decode_radio_ids(blocks):
    page = blocks.get(ID_RADIO_IDS)
    if page is None:
        return []
    ids = []
    for k in range(min(page[0], MAX_RADIO_IDS)):
        rec = page[0x10 + RADIO_ID_SIZE * k:0x10 + RADIO_ID_SIZE * (k + 1)]
        if _blank(rec):
            continue
        ids.append({"index": k + 1, "id": int.from_bytes(rec[0:3], "little"), "name": _text(rec[3:15])})
    return ids


def _info(codeplug):
    vframes = codeplug.get("vframes", {})

    def text(key):
        return _text(vframes.get(key, b"")) or "(unknown)"

    capacity = vframes.get("10", b"")
    return [
        {"name": "Model", "value": codeplug.get("model") or "(unknown)"},
        {"name": "Firmware", "value": text("01")},
        {"name": "Build date", "value": text("03")},
        {"name": "DSP version", "value": text("04")},
        {"name": "Radio version", "value": text("05")},
        {"name": "Codeplug version", "value": text("0B")},
        {"name": "Contact capacity", "value": str(int.from_bytes(capacity, "little")) if capacity else "(unknown)"},
    ]


def decode_codeplug(codeplug):
    """Decode a codeplug into radio information, channels, zones, talk groups and radio IDs (docs/dm32.md)."""
    blocks = _live_by_id(codeplug)
    firmware = _text(codeplug.get("vframes", {}).get("01", b""))
    known = firmware in TESTED_FIRMWARE
    talk_groups = _decode_talk_groups(blocks)
    channels, channel_page_missing = _decode_channels(blocks, talk_groups)

    missing = []
    if ID_CHANNELS not in blocks or channel_page_missing:
        missing.append("channels")
    for block_id, part in ((ID_CONTACTS, "TX contacts"), (ID_TALK_GROUPS, "talk groups"), (ID_ZONES, "zones"),
                           (ID_RADIO_IDS, "radio IDs")):
        if block_id not in blocks:
            missing.append(part)

    warnings = []
    if not known:
        warnings.append("This radio reported firmware %s. PipBoy-Cache was tested with DM32.NRFB.01.050 and "
                        "DM32.01.01.046; check the channels against the radio." % firmware)
    if missing:
        warnings.append("Some parts of the radio's memory were not in this backup: %s." % ", ".join(missing))

    return {
        "model": codeplug.get("model"),
        "firmware": firmware,
        "known_firmware": known,
        "warning": " ".join(warnings) or None,
        "info": _info(codeplug),
        "channel_count": len(channels),
        "channels": channels,
        "zones": _decode_zones(blocks),
        "talk_groups": talk_groups,
        "radio_ids": _decode_radio_ids(blocks),
        "missing": missing,
    }


# ---------------------------------------------------------------------------------------------------------------------
# Simulated radio and seed codeplug

class SimulatedDM32:
    """A DM-32UV that speaks the read protocol over the port interface (write, read, reset_input_buffer)."""

    def __init__(self, codeplug=None, delay=0.0):
        self.codeplug = codeplug if codeplug is not None else seed_codeplug()
        self.delay = delay
        self.writes = []
        self.programming = False
        self._out = bytearray()

    def reset_input_buffer(self):
        self._out.clear()

    def close(self):
        self.programming = False

    def read(self, n):
        data = bytes(self._out[:n])
        del self._out[:n]
        return data

    def write(self, data):
        data = bytes(data)
        self.writes.append(data)
        try:
            check_outgoing(data)
        except ForbiddenBytes:
            return len(data)
        self._out += self._answer(data)
        return len(data)

    def _page_bytes(self, page):
        block = self.codeplug["pages"].get(page)
        if block is None:
            # Superseded and free pages hold their id byte throughout.
            block = bytes([self.codeplug["page_ids"][page]]) * PAGE_SIZE
        return block

    def _answer(self, data):
        if data == PSEARCH:
            self.programming = False
            return bytes([ACK]) + self.codeplug["model"].encode("ascii")[:7].ljust(7, b"\x00")
        if data == PASSSTA:
            return bytes([PASSSTA_OK, 0x00, 0x00])
        if data in (SYSINFO, b"\x06"):
            return bytes([ACK])
        if data == PROGRAM:
            self.programming = True
            return bytes([ACK])
        if data == b"\x02":
            return b"\xff" * 8
        if data[:4] == VFRAME_PREFIX:
            payload = self.codeplug["vframes"].get("%02X" % data[4], b"")
            return bytes([0x56, data[4], len(payload)]) + payload
        return self._answer_read(data)

    def _answer_read(self, data):
        addr = int.from_bytes(data[1:4], "little")
        length = int.from_bytes(data[4:6], "little")
        page = addr - addr % PAGE_SIZE
        if not self.programming or page not in self.codeplug["page_ids"]:
            return b""
        if length == PAGE_SIZE and self.delay:
            time.sleep(self.delay)
        offset = addr - page
        return bytes([READ_REPLY]) + data[1:] + self._page_bytes(page)[offset:offset + length]


def _bcd(mhz):
    digits = "%08d" % round(float(mhz) * 100000)
    return bytes(int(digits[i:i + 2], 16) for i in (6, 4, 2, 0))


def _tone_bytes(tone):
    if tone is None:
        return b"\xff\xff"
    if tone.startswith("D"):
        code = int(tone[1:4])
        high = (0xC0 if tone.endswith("I") else 0x80) | (code // 100)
        return bytes([((code // 10 % 10) << 4) | (code % 10), high])
    tenths = round(float(tone) * 10)
    digits = "%04d" % tenths
    return bytes([int(digits[2:4], 16), int(digits[0:2], 16)])


def _seed_channel(name, rx, tx, mode, forbid, power, wide, scan, rx_tone, tx_tone, cc=0, slot=1):
    rec = bytearray(CHANNEL_SIZE)
    rec[0:16] = (name.encode("ascii") + b"\x00").ljust(16, b"\xff")
    rec[0x10:0x14] = _bcd(rx)
    rec[0x14:0x18] = _bcd(tx)
    rec[0x18] = (mode << 4) | (0x08 if forbid else 0) | (power << 1)
    rec[0x19] = (0x80 if wide else 0) | (0x40 if scan else 0)
    rec[0x1C] = 0x30
    if mode in (1, 3):
        rec[0x1D] = (0x10 if slot == 2 else 0) | cc
    rec[0x21:0x23] = _tone_bytes(rx_tone)
    rec[0x23:0x25] = _tone_bytes(tx_tone)
    return bytes(rec)


def _seed_page(block_id, fill=0xFF):
    page = bytearray([fill]) * PAGE_SIZE
    page[PAGE_SIZE - 1] = block_id
    return page


def _seed_channel_pages():
    head = _seed_page(ID_CHANNELS)
    head[0:2] = (86).to_bytes(2, "little")
    low = [
        (1, _seed_channel("SIMPLEX 2M", "146.52", "146.52", 0, False, 2, True, True, None, None)),
        (2, _seed_channel("W7TST RPT", "146.94", "146.34", 0, False, 1, True, False, None, "100.0")),
        (3, _seed_channel("NOAA WX1", "162.55", "162.55", 0, True, 0, True, False, None, None)),
        (5, _seed_channel("DMR TG91", "441.00", "446.00", 1, False, 2, False, False, None, None, cc=1, slot=2)),
        (6, _seed_channel("UHF DCS", "446.00", "446.00", 0, False, 0, False, False, "D023N", "D754I")),
    ]
    for number, rec in low:
        offset = 0x010 + (number - 1) * CHANNEL_SIZE
        head[offset:offset + CHANNEL_SIZE] = rec
    second = _seed_page(ID_CHANNELS + 1)
    second[0:CHANNEL_SIZE] = _seed_channel("CH85 BLOCK2", "145.50", "145.50", 0, False, 2, True, False, None, None)
    second[CHANNEL_SIZE:2 * CHANNEL_SIZE] = _seed_channel("CH86", "434.00", "434.00", 1, False, 0, False, False,
                                                         None, None, cc=3, slot=1)
    return head, second


def _seed_contacts_page():
    page = _seed_page(ID_CONTACTS, fill=0x00)
    page[8:10] = b"\x01\x02"
    return page


def _seed_talk_groups_page():
    page = _seed_page(ID_TALK_GROUPS, fill=0x00)
    for index, (name, number, call_type) in enumerate((("Local", 2, 4), ("Worldwide", 91, 4),
                                                       ("Parrot", 9990, 3)), start=1):
        offset = 1 + (index - 1) * TALK_GROUP_SIZE
        rec = b"\x00" + name.encode("ascii").ljust(16, b"\x00") + b"\x00" + number.to_bytes(3, "little")
        page[offset:offset + TALK_GROUP_SIZE] = rec + bytes([call_type]) + b"\x00\x00"
    return page


def _seed_zones_page():
    page = _seed_page(ID_ZONES)
    page[0:16] = b"\x02" + b"\x00" * 15
    for offset, name, members in ((16, "Home", (1, 2, 3, 5)), (16 + ZONE_SIZE, "Digital", (5, 86))):
        rec = name.encode("ascii").ljust(11, b"\x00") + b"\xff" * 5 + bytes([len(members)])
        rec += b"".join(number.to_bytes(2, "little") for number in members)
        page[offset:offset + len(rec)] = rec
    return page


def _seed_radio_ids_page():
    page = _seed_page(ID_RADIO_IDS)
    page[0:16] = b"\x01" + b"\x00" * 15
    page[0x10:0x20] = (1234567).to_bytes(3, "little") + b"PIPBOY".ljust(12, b"\x00") + b"\x00"
    return page


def seed_codeplug():
    """Return the simulated radio's codeplug (made-up data only; docs/dm32.md "Simulated radio")."""
    vframes = {
        "01": b"DM32.NRFB.01.050",
        "02": bytes.fromhex("000000000000 0CD8 00000CD8"),
        "03": b"2022-06-27",
        "04": b"D1.01.01.004",
        "05": b"R1.00.01.001",
        "06": bytes.fromhex("00102000FF4F2600"),
        "07": bytes.fromhex("00900C00FF9F1400"),
        "08": bytes.fromhex("00001800FF0F2000"),
        "09": bytes.fromhex("00C06D00FFFFFF00"),
        "0A": bytes.fromhex("00100000FF8F0C00"),
        "0B": b"C1.00.01.001",
        "0D": b"",
        "0E": bytes.fromhex("00001500FF5F1700"),
        "0F": bytes.fromhex("00802700FFBF6D00"),
        "10": bytes.fromhex("50C300"),
    }
    channels, channels2 = _seed_channel_pages()
    pages = {
        0x001000: _seed_page(0x01),
        0x005000: channels2,
        0x011000: _seed_talk_groups_page(),
        0x020000: channels,
        0x030000: _seed_contacts_page(),
        0x040000: _seed_zones_page(),
        0x0A0000: _seed_radio_ids_page(),
    }
    page_ids = {page: FREE for page in range(READ_RANGE[0], READ_RANGE[1] + 1, PAGE_SIZE)}
    page_ids[0x002000] = SUPERSEDED
    for page, data in pages.items():
        page_ids[page] = data[PAGE_SIZE - 1]
    return {"model": "DP570UV", "vframes": vframes, "start": READ_RANGE[0], "end": READ_RANGE[1],
            "page_ids": page_ids, "pages": {page: bytes(data) for page, data in sorted(pages.items())}}
