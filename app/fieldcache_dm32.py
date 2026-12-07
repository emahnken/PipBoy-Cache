# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Baofeng DM-32UV codeplug reader and writer (phases 6a, 6b and 7): allowlisted protocol, backup file, decoding,
# channel and zone editing, general settings, talk groups, radio IDs and a simulated radio. Standard library only; the
# handheld service opens the real port
# (docs/dm32.md). Protocol facts come from the DM32-Protocol-Spec (MIT License, Copyright (c) 2025 DM-32UV Protocol
# Documentation Contributors), checked against a real radio; no code is copied from any other program.

import copy
import json
import re
import time

ACK = 0x06
PAGE_SIZE = 0x1000
READ_RANGE = (0x001000, 0x0C8FFF)
# Frame 0x0C is deliberately absent: it is not part of the read.
VFRAMES = (0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0D, 0x0E, 0x0F, 0x10)
MODEL_TAGS = ("DP570", "DM32", "DM-32")
TESTED_FIRMWARE = ("DM32.NRFB.01.050", "DM32.01.01.046")
BACKUP_FORMAT = "fieldcache-dm32-1"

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
LAYOUT = "The radio reported a memory layout that Field Cache does not know. Nothing was saved."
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

SETTINGS_ID = 0x04
CONTACT_INDEX_ID = 0x0B
# The only logical block ids ever written: settings, the contact index, channels, TX contacts of channels 1-2047, talk
# groups, zones and radio IDs. Page 0x41 is written when it changes, but channels are never added there because it
# also holds the VFO records.
WRITABLE_IDS = (frozenset((SETTINGS_ID, CONTACT_INDEX_ID, ID_CONTACTS, ID_TALK_GROUPS, ID_RADIO_IDS))
                | frozenset(range(0x12, 0x42)) | frozenset(range(0x5C, 0x65)))
TEMPLATE_IDS = WRITABLE_IDS - {SETTINGS_ID}
LAST_CHANNEL_PAGE = 0x40
MAX_DMR_ID = 16776415
# Page 0x42 holds 2 bytes per channel for channels 1-2047.
LAST_CONTACT_CHANNEL = 2047
WRITE_CMD = 0x57
WRITE_FRAME = 6 + PAGE_SIZE
DM32_BANDS = ((136000000, 174000000), (400000000, 480000000))
# The same tones and DCS codes as the UV-82 (app/fieldcache_handheld.py TONES and DTCS_CODES).
TONES = (
    67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5, 107.2, 110.9, 114.8, 118.8,
    123.0, 127.3, 131.8, 136.5, 141.3, 146.2, 151.4, 156.7, 159.8, 162.2, 165.5, 167.9, 171.3, 173.8, 177.3, 179.9,
    183.5, 186.2, 189.9, 192.8, 196.6, 199.5, 203.5, 206.5, 210.7, 218.1, 225.7, 229.1, 233.6, 241.8, 250.3, 254.1,
)
DCS_CODES = (
    23, 25, 26, 31, 32, 36, 43, 47, 51, 53, 54, 65, 71, 72, 73, 74, 114, 115, 116, 122, 125, 131, 132, 134, 143, 145,
    152, 155, 156, 162, 165, 172, 174, 205, 212, 223, 225, 226, 243, 244, 245, 246, 251, 252, 255, 261, 263, 265, 266,
    271, 274, 306, 311, 315, 325, 331, 332, 343, 346, 351, 356, 364, 365, 371, 411, 412, 413, 423, 431, 432, 445, 446,
    452, 454, 455, 462, 464, 465, 466, 503, 506, 516, 523, 526, 532, 546, 565, 606, 612, 624, 627, 631, 632, 645, 654,
    662, 664, 703, 712, 723, 731, 732, 734, 743, 754,
)
TONE_TEXTS = frozenset("%.1f" % tone for tone in TONES)
DEFAULT_ANALOG = b"\xff" * 0x18 + b"\x00" * 4 + b"\x30" + b"\x00" * 4 + b"\xff" * 4 + b"\x00" * 11
FIELD_DEFAULTS = {"tx_mhz": None, "receive_only": False, "scan": False, "power": "High", "bandwidth": "25 kHz",
                  "rx_tone": "", "tx_tone": "", "mode": "Analog", "color_code": 1, "time_slot": 1, "talk_group": None,
                  "radio_id": 1}
FIELD_KEYS = ("name", "rx_mhz") + tuple(FIELD_DEFAULTS)
DIGITAL_KEYS = ("mode", "color_code", "time_slot", "talk_group", "radio_id")
POWER_CODES = {"Low": 0, "Medium": 1, "High": 2}
BANDWIDTHS = ("12.5 kHz", "25 kHz")
FREQ_RE = re.compile(r"\d{1,3}(\.\d{1,6})?", re.ASCII)
CTCSS_RE = re.compile(r"\d{2,3}\.\d", re.ASCII)
DCS_RE = re.compile(r"D(\d{3})([NI])", re.ASCII)
MAX_CHANNEL_NAME = 15
MAX_ZONE_NAME = 10

MAP_CHANGED = ("The radio's memory changed since it was read. Nothing was written. Read the radio again and try "
               "again.")
WRITE_REFUSED = "The radio refused the write at address 0x%06X."

BAD_NAME = "A channel name can have 1 to 15 letters, digits, spaces or symbols."
BAD_RX = "Enter the receive frequency in MHz, for example 146.520."
BAD_TX = "Enter the transmit frequency in MHz, for example 146.520."
BAD_STEP = "Frequencies must be a multiple of 2.5 kHz or 6.25 kHz."
BAD_RX_BAND = "The receive frequency must be from 136 to 174 MHz or from 400 to 480 MHz."
BAD_TX_BAND = "The transmit frequency must be from 136 to 174 MHz or from 400 to 480 MHz."
BAD_BOOL = "Receive only and scan must be true or false."
BAD_POWER = "Power must be Low, Medium or High."
BAD_WIDTH = "Width must be 12.5 kHz or 25 kHz."
BAD_TONE = "Choose a tone from the list."
NO_CHANNEL_ROOM = "There is no room for another channel in the radio's memory that Field Cache can write."
BAD_ZONE = "Choose a zone from the list."
ZONE_FULL = "That zone already has 64 channels."
EMPTY_CHANNEL = "Channel %s is empty."
BAD_ZONE_NAME = "A zone name can have 1 to 10 letters, digits, spaces or symbols."
# docs/dm32.md gives no sentence for a bad channel list in add_zone; this one is ours.
BAD_ZONE_CHANNELS = "A zone can have 1 to 64 channels."
NO_ZONE_ROOM = "There is no room for another zone in the radio's memory that Field Cache can write."

BAD_MODE = "Mode must be Analog or Digital."
BAD_COLOR_CODE = "A color code must be from 0 to 15."
BAD_TIME_SLOT = "The time slot must be 1 or 2."
BAD_TALK_GROUP = "Choose a talk group from the list."
BAD_RADIO_ID = "Choose a radio ID from the list."
DIGITAL_TONE = "Digital channels have no tones."
DIGITAL_WIDTH = "Digital channels use 12.5 kHz."
NO_TALK_GROUP = "Choose a talk group for a digital channel that can transmit."
NO_CONTACTS = "This template does not have the radio's contact memory. Make a new template from a fresh backup."
DIGITAL_TOO_HIGH = "Digital channels can be added only up to channel 2047."
BAD_TALK_GROUP_NAME = "A talk group name can have 1 to 16 letters, digits, spaces or symbols."
BAD_TALK_GROUP_NUMBER = "A talk group number must be from 1 to 16776415."
BAD_CALL_TYPE = "The call type must be Group Call or Private Call."
CONTACT_LAYOUT = ("The radio's contact list is laid out in a way Field Cache does not expect. Change talk groups with "
                  "the DM-32 CPS.")
TALK_GROUPS_FULL = "The radio's talk group list is full."
NO_RADIO_IDS = "This template does not have the radio ID memory. Make a new template from a fresh backup."
BAD_DMR_ID = "A DMR ID must be from 1 to 16776415."
BAD_RADIO_ID_NAME = "A radio ID name can have 1 to 12 letters, digits, spaces or symbols."

NO_SETTINGS = "This radio's settings memory was not read. Read the radio again."
NO_CHANGES = "Choose at least one setting to change."
UNKNOWN_SETTING = "Unknown setting: %s."
BAD_CHOICE = "Choose a value for %s from the list."
BAD_SWITCH = "%s must be on or off."
BAD_SETTING_TEXT = "%s can have up to 13 letters, digits, spaces or symbols."

MAX_TALK_GROUP_NAME = 16
MAX_RADIO_ID_NAME = 12
MAX_SETTING_TEXT = 13
SETTING_TEXT_SIZE = 14
CALL_TYPE_CODES = {"Group Call": 4, "Private Call": 3}
# Contact index (page 0x0B) offsets.
INDEX_FREE_MAP = 0x010
INDEX_BY_NAME = 0x100
INDEX_BY_NUMBER = 0x740
INDEX_END = 0xD80


class DM32Error(Exception):
    """A read or write failed; the message is the sentence shown to the user."""


class ForbiddenBytes(Exception):
    """Bytes that are not on the outgoing allowlist were about to be sent."""


class ChannelError(ValueError):
    """An edit was refused; the message is the sentence shown to the user."""


class SettingsError(ValueError):
    """A settings change was refused; the message is the sentence shown to the user."""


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


def _write_allowed(frame, allowed):
    if not isinstance(allowed, dict) or not isinstance(frame, (bytes, bytearray)) or len(frame) != WRITE_FRAME:
        return False
    addr = int.from_bytes(frame[1:4], "little")
    # _is_page also keeps out the CPS's "no page" address 0xFFF001, whatever a caller puts in allowed.
    return (frame[0] == WRITE_CMD and _is_page(addr) and addr in allowed and frame[4:6] == b"\x00\x10"
            and allowed[addr] in WRITABLE_IDS and frame[-1] == allowed[addr])


def check_write(frame, allowed):
    """Raise ForbiddenBytes unless frame is one 4096-byte page write of a writable id at a live address in allowed."""
    if not _write_allowed(frame, allowed):
        raise ForbiddenBytes("refused write frame")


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


def _open_session(port, progress, sleep):
    """Read protocol steps 1-8: identify, handshake, frames, programming mode and the page scan."""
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
    return {"model": model, "vframes": vframes, "start": start, "end": end, "page_ids": page_ids}, pages


def read_codeplug(port, progress=None, sleep=time.sleep):
    """Read the whole codeplug from a DM-32UV on an open port (read only; see docs/dm32.md "Read protocol")."""
    codeplug, pages = _open_session(port, progress, sleep)
    codeplug["pages"] = _read_live_pages(port, pages, codeplug["page_ids"], progress, sleep)
    return codeplug


# ---------------------------------------------------------------------------------------------------------------------
# Write protocol

def _check_pages(pages, expected):
    for block_id, data in pages.items():
        if block_id not in WRITABLE_IDS or block_id not in expected:
            raise ForbiddenBytes("block 0x%02X may not be written" % block_id)
        if not isinstance(data, (bytes, bytearray)) or len(data) != PAGE_SIZE or data[PAGE_SIZE - 1] != block_id:
            raise ForbiddenBytes("page 0x%02X is not a 4096-byte page ending in its id" % block_id)


def write_pages(port, pages, expected, progress=None, sleep=time.sleep):
    """Rewrite live channel and zone pages in place (docs/dm32.md "Write protocol"); return the ids written."""
    _check_pages(pages, expected)
    if not pages:
        return []
    session, _ = _open_session(port, None, sleep)
    live = {block: page for page, block in session["page_ids"].items() if block not in (SUPERSEDED, FREE)}
    if set(live) != set(expected):
        raise DM32Error(MAP_CHANGED)
    allowed = {page: block for block, page in live.items() if block in WRITABLE_IDS}
    written = []
    for i, block_id in enumerate(sorted(pages)):
        addr = live[block_id]
        frame = bytes([WRITE_CMD]) + addr.to_bytes(3, "little") + PAGE_SIZE.to_bytes(2, "little")
        frame += bytes(pages[block_id])
        check_write(frame, allowed)
        port.write(frame)
        if _read(port, 1) != bytes([ACK]):
            raise DM32Error(WRITE_REFUSED % addr)
        written.append(block_id)
        sleep(0.15)
        if progress:
            progress(i + 1, len(pages))
    return written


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
    if not isinstance(doc, dict) or doc.get("format") not in (BACKUP_FORMAT, "pipboy-dm32-1"):  # legacy backup format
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


def _tx_contact_index(blocks, number):
    """The talk group index of a channel's TX contact, or None (no contact, or its page is absent)."""
    if number <= LAST_CONTACT_CHANNEL:
        page, offset = blocks.get(ID_CONTACTS), (number - 1) * 2
    else:
        page, offset = blocks.get(ID_CONTACTS_HIGH), (number & 0x7FF) * 2
    if page is None:
        return None
    b0, b1 = page[offset], page[offset + 1]
    contact = ((b0 >> 4) << 8) | b1
    if (b0, b1) == (0xFF, 0xFF) or contact == 0:
        return None
    return contact


def _tx_contact(contact, talk_groups):
    if contact is None:
        return None
    for group in talk_groups:
        if group["index"] == contact:
            return group["name"]
    return "#%d" % contact


def _decode_channel(number, rec, blocks, talk_groups):
    mode = rec[0x18] >> 4
    power = (rec[0x18] >> 1) & 0x03
    digital = mode in (1, 3)
    contact = _tx_contact_index(blocks, number) if digital else None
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
        "talk_group": _tx_contact(contact, talk_groups),
        "talk_group_index": contact,
        "radio_id": rec[0x2B] + 1 if digital else None,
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
        rec = _talk_group_record(page, index)
        if _talk_group_empty(rec):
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
        warnings.append("This radio reported firmware %s. Field Cache was tested with DM32.NRFB.01.050 and "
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
# Page sets

def page_set(codeplug):
    """Return a codeplug's live pages as a dict of logical id to 4096 bytes."""
    return {block: bytes(data) for block, data in _live_by_id(codeplug).items()}


def codeplug_from_pages(pages, vframes):
    """Build a codeplug from a page set: the pages in ascending id order from 0x001000, every other page free."""
    page_ids = {page: FREE for page in range(READ_RANGE[0], READ_RANGE[1] + 1, PAGE_SIZE)}
    data = {}
    for k, block in enumerate(sorted(pages)):
        page = READ_RANGE[0] + k * PAGE_SIZE
        page_ids[page] = block
        data[page] = bytes(pages[block])
    return {"model": "DP570UV", "vframes": dict(vframes), "start": READ_RANGE[0], "end": READ_RANGE[1],
            "page_ids": page_ids, "pages": data}


# ---------------------------------------------------------------------------------------------------------------------
# Channel fields and record encoding

def _hz(text):
    """Parse a frequency string to Hz, or None when it is not one (the UV-82 rule)."""
    if not isinstance(text, str) or not FREQ_RE.fullmatch(text):
        return None
    whole, _, fraction = text.partition(".")
    return int(whole) * 1000000 + int(fraction.ljust(6, "0"))


def _in_band(hz):
    return any(low <= hz <= high for low, high in DM32_BANDS)


def _good_text(value, longest):
    return 1 <= len(value) <= longest and all(0x20 <= ord(c) <= 0x7E for c in value)


def _good_tone(text):
    if not isinstance(text, str):
        return False
    if text == "":
        return True
    dcs = DCS_RE.fullmatch(text)
    if dcs:
        return int(dcs.group(1)) in DCS_CODES
    return bool(CTCSS_RE.fullmatch(text)) and text in TONE_TEXTS


def _field_error(fields):
    """Return the first error sentence for channel fields (docs/dm32.md check order), or None."""
    for key in fields:
        if key not in FIELD_KEYS:
            return "Unknown channel field: %s." % key
    name = fields.get("name")
    if not isinstance(name, str) or not _good_text(name.strip(" "), MAX_CHANNEL_NAME):
        return BAD_NAME
    rx = _hz(fields.get("rx_mhz"))
    if rx is None:
        return BAD_RX
    tx = rx if fields["tx_mhz"] is None else _hz(fields["tx_mhz"])
    if tx is None:
        return BAD_TX
    if any(hz % 2500 and hz % 6250 for hz in (rx, tx)):
        return BAD_STEP
    if not _in_band(rx):
        return BAD_RX_BAND
    if not _in_band(tx):
        return BAD_TX_BAND
    if not isinstance(fields["receive_only"], bool) or not isinstance(fields["scan"], bool):
        return BAD_BOOL
    if not isinstance(fields["power"], str) or fields["power"] not in POWER_CODES:
        return BAD_POWER
    if not isinstance(fields["bandwidth"], str) or fields["bandwidth"] not in BANDWIDTHS:
        return BAD_WIDTH
    if not _good_tone(fields["rx_tone"]) or not _good_tone(fields["tx_tone"]):
        return BAD_TONE
    return _digital_field_error(fields)


def _in_range(value, low, high):
    return _is_number(value) and low <= value <= high


def _digital_field_error(fields):
    """Return the first error sentence for the phase 7 digital keys (checked whatever the mode), or None."""
    if not isinstance(fields["mode"], str) or fields["mode"] not in ("Analog", "Digital"):
        return BAD_MODE
    if not _in_range(fields["color_code"], 0, 15):
        return BAD_COLOR_CODE
    if not _in_range(fields["time_slot"], 1, 2):
        return BAD_TIME_SLOT
    if fields["talk_group"] is not None and not _in_range(fields["talk_group"], 1, MAX_TALK_GROUPS):
        return BAD_TALK_GROUP
    if not _in_range(fields["radio_id"], 1, MAX_RADIO_IDS):
        return BAD_RADIO_ID
    if fields["mode"] == "Digital":
        if fields["rx_tone"] != "" or fields["tx_tone"] != "":
            return DIGITAL_TONE
        if fields["bandwidth"] != "12.5 kHz":
            return DIGITAL_WIDTH
        if not fields["receive_only"] and fields["talk_group"] is None:
            return NO_TALK_GROUP
    return None


def check_fields(fields):
    """Check a channel's JSON fields; return them with every key filled in and the name trimmed (ChannelError).

    The phase 7 digital keys come back only when the fields name at least one of them, so a phase 6b
    analog channel keeps exactly its phase 6b keys (an absent digital key means its default).
    """
    checked = _checked_fields(fields)
    if any(key in fields for key in DIGITAL_KEYS):
        return checked
    return {key: value for key, value in checked.items() if key not in DIGITAL_KEYS}


def _checked_fields(fields):
    """check_fields with every phase 7 key filled in, for the editing functions."""
    if not isinstance(fields, dict):
        raise ChannelError(BAD_NAME)
    filled = dict(FIELD_DEFAULTS)
    if fields.get("mode") == "Digital":
        filled["bandwidth"] = "12.5 kHz"
    filled.update(fields)
    error = _field_error(filled)
    if error:
        raise ChannelError(error)
    filled["name"] = filled["name"].strip(" ")
    return {key: filled[key] for key in FIELD_KEYS}


def encode_freq(hz):
    """Encode a frequency in Hz as 4 BCD bytes (the reverse of decode_freq)."""
    digits = "%08d" % (hz // 10)
    return bytes(int(digits[i:i + 2], 16) for i in (6, 4, 2, 0))


def encode_tone(text):
    """Encode '' (no tone), a CTCSS tone like '67.0' or a DCS code like 'D023N' as [low, high] bytes."""
    if text == "":
        return b"\xff\xff"
    if text.startswith("D"):
        x, y, z = (int(c) for c in text[1:4])
        return bytes([y << 4 | z, (0xC0 if text.endswith("I") else 0x80) | x])
    a, b, c, d = (int(ch) for ch in "%04d" % round(float(text) * 10))
    return bytes([c << 4 | d, a << 4 | b])


def _build_record(fields, base, new):
    """Build a 48-byte channel record from checked fields over a base record (docs/dm32.md "Encoding")."""
    rec = bytearray(base)
    rx = _hz(fields["rx_mhz"])
    tx = rx if fields["tx_mhz"] is None else _hz(fields["tx_mhz"])
    rec[0x00:0x10] = (fields["name"].encode("ascii") + b"\x00").ljust(16, b"\xff")
    rec[0x10:0x14] = encode_freq(rx)
    rec[0x14:0x18] = encode_freq(tx)
    digital = fields["mode"] == "Digital"
    # A changed Fixed Analog or Fixed Digital channel (2 or 3) stays fixed.
    mode = (1 if digital else 0) + (2 if not new and base[0x18] >> 4 in (2, 3) else 0)
    rec[0x18] = (mode << 4 | (0x08 if fields["receive_only"] else 0) | POWER_CODES[fields["power"]] << 1
                 | base[0x18] & 0x01)
    # A new channel joins no scan list (bits 5-2); a changed one keeps its own.
    keep = base[0x19] & (0x03 if new else 0x3F)
    rec[0x19] = (0x80 if fields["bandwidth"] == "25 kHz" else 0) | (0x40 if fields["scan"] else 0) | keep
    rec[0x1D] = base[0x1D] & 0xE0
    if digital:
        rec[0x1D] |= (0x10 if fields["time_slot"] == 2 else 0) | fields["color_code"]
        rec[0x2B] = fields["radio_id"] - 1
    rec[0x21:0x23] = encode_tone(fields["rx_tone"])
    rec[0x23:0x25] = encode_tone(fields["tx_tone"])
    return bytes(rec)


def _contact_bytes(fields):
    """A channel's 2-byte TX contact entry for page 0x42."""
    if fields["mode"] != "Digital":
        return b"\x00\x00"
    t = fields["talk_group"] or 0
    return bytes([0x01 | ((t >> 8) << 4), t & 0xFF])


# ---------------------------------------------------------------------------------------------------------------------
# Editing page sets (each function returns a new page set and leaves its input alone)

def _is_number(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _put(pages, block_id, offset, data):
    page = pages[block_id]
    pages[block_id] = bytes(page[:offset]) + bytes(data) + bytes(page[offset + len(data):])


def _channel_count(pages):
    head = pages.get(ID_CHANNELS)
    return int.from_bytes(head[0:2], "little") if head is not None else 0


def _channel_record(pages, number):
    """The channel's 48 bytes, or None when its page is not in the set."""
    block_id, offset = _channel_location(number)
    page = pages.get(block_id)
    return None if page is None else bytes(page[offset:offset + CHANNEL_SIZE])


def _channel_writable(pages, number):
    if not 1 <= number <= MAX_CHANNELS:
        return False
    block_id, _ = _channel_location(number)
    return block_id <= LAST_CHANNEL_PAGE and block_id in pages


def _used_channel(pages, number):
    """Return the record of a channel that exists, else raise 'Channel <n> is empty.'."""
    if _is_number(number) and 1 <= number <= _channel_count(pages):
        rec = _channel_record(pages, number)
        if rec is not None and not _blank(rec):
            return rec
    raise ChannelError(EMPTY_CHANNEL % number)


def _put_channel(pages, number, rec):
    block_id, offset = _channel_location(number)
    _put(pages, block_id, offset, rec)


def _set_channel_count(pages, count):
    _put(pages, ID_CHANNELS, 0, count.to_bytes(2, "little"))


def _put_contact(pages, number, fields):
    if ID_CONTACTS in pages and number <= LAST_CONTACT_CHANNEL:
        _put(pages, ID_CONTACTS, (number - 1) * 2, _contact_bytes(fields))


def _first_channel_of_mode(pages, mode):
    for number in range(1, _channel_count(pages) + 1):
        rec = _channel_record(pages, number)
        if rec is not None and not _blank(rec) and rec[0x18] >> 4 == mode:
            return rec
    return None


def _new_channel_base(pages, digital=False):
    base = _first_channel_of_mode(pages, 1) if digital else None
    return base or _first_channel_of_mode(pages, 0) or DEFAULT_ANALOG


def _talk_group_record(page, index):
    # Entry 1 starts at byte 1, so every entry is at 1 + (N - 1) * 24.
    offset = 1 + (index - 1) * TALK_GROUP_SIZE
    return bytes(page[offset:offset + TALK_GROUP_SIZE])


def _talk_group_empty(rec):
    return rec[0x01] in (0x00, 0xFF)


def _radio_id_record(page, index):
    offset = 0x10 + (index - 1) * RADIO_ID_SIZE
    return bytes(page[offset:offset + RADIO_ID_SIZE])


def _radio_id_listed(page, index):
    return (_in_range(index, 1, min(page[0], MAX_RADIO_IDS))
            and not _blank(_radio_id_record(page, index)))


def _check_contacts(pages, fields, number, was_digital):
    """The phase 7 page checks for a channel being added or changed (after the field checks)."""
    digital = fields["mode"] == "Digital"
    if (digital or was_digital) and ID_CONTACTS not in pages:
        raise ChannelError(NO_CONTACTS)
    if digital and (ID_TALK_GROUPS not in pages or ID_RADIO_IDS not in pages):
        raise ChannelError(NO_CONTACTS)
    if digital and number > LAST_CONTACT_CHANNEL:
        raise ChannelError(DIGITAL_TOO_HIGH)
    group = fields["talk_group"]
    if group is not None and (ID_TALK_GROUPS not in pages
                              or _talk_group_empty(_talk_group_record(pages[ID_TALK_GROUPS], group))):
        raise ChannelError(BAD_TALK_GROUP)
    if digital and not _radio_id_listed(pages[ID_RADIO_IDS], fields["radio_id"]):
        raise ChannelError(BAD_RADIO_ID)


def _zone_count(pages):
    head = pages.get(ID_ZONES)
    return head[0] if head is not None else 0


def _zone_location(zone):
    i = zone - 1
    return ID_ZONES + i // ZONES_PER_PAGE, (16 if i < ZONES_PER_PAGE else 0) + (i % ZONES_PER_PAGE) * ZONE_SIZE


def _zone_record(pages, zone):
    """The zone's 145 bytes, or None when its page is not in the set."""
    block_id, offset = _zone_location(zone)
    page = pages.get(block_id)
    return None if page is None else bytes(page[offset:offset + ZONE_SIZE])


def _zone_channels(rec):
    members = []
    for k in range(min(rec[0x10], MAX_ZONE_CHANNELS)):
        number = int.from_bytes(rec[0x11 + 2 * k:0x13 + 2 * k], "little")
        if number in (0, 0xFFFF):
            break
        members.append(number)
    return members


def _build_zone(name_bytes, members):
    # No 00 00 after the list: the radio goes by the count, and a terminator made a real radio lose channels.
    rec = bytes(name_bytes) + b"\xff" * 5 + bytes([len(members)])
    rec += b"".join(number.to_bytes(2, "little") for number in members)
    return rec.ljust(ZONE_SIZE, b"\xff")


def _put_zone(pages, zone, rec):
    block_id, offset = _zone_location(zone)
    _put(pages, block_id, offset, rec)


def add_channel(pages, fields, zone=None):
    """Add an analog or digital channel after the last one, optionally to a zone; return (new pages, number)."""
    fields = _checked_fields(fields)
    number = _channel_count(pages) + 1
    _check_contacts(pages, fields, number, was_digital=False)
    if ID_CHANNELS not in pages or not _channel_writable(pages, number):
        raise ChannelError(NO_CHANNEL_ROOM)
    members = None
    if zone is not None:
        rec = _zone_record(pages, zone) if _is_number(zone) and 1 <= zone <= _zone_count(pages) else None
        if rec is None or _blank(rec):
            raise ChannelError(BAD_ZONE)
        members = _zone_channels(rec)
        if len(members) >= MAX_ZONE_CHANNELS:
            raise ChannelError(ZONE_FULL)
    out = dict(pages)
    base = _new_channel_base(pages, digital=fields["mode"] == "Digital")
    _put_channel(out, number, _build_record(fields, base, new=True))
    _put_contact(out, number, fields)
    _set_channel_count(out, number)
    if members is not None:
        _put_zone(out, zone, _build_zone(rec[0x00:0x0B], members + [number]))
    return out, number


def change_channel(pages, number, fields):
    """Rebuild an analog or digital channel from its own record and new fields; return the new pages."""
    rec = _used_channel(pages, number)
    fields = _checked_fields(fields)
    _check_contacts(pages, fields, number, was_digital=rec[0x18] >> 4 in (1, 3))
    out = dict(pages)
    _put_channel(out, number, _build_record(fields, rec, new=False))
    _put_contact(out, number, fields)
    return out


def remove_channel(pages, number):
    """Blank a channel and take it out of every zone; channels are never renumbered and page 0x42 stays."""
    _used_channel(pages, number)
    out = dict(pages)
    _put_channel(out, number, b"\xff" * CHANNEL_SIZE)
    for zone in range(1, _zone_count(pages) + 1):
        rec = _zone_record(pages, zone)
        if rec is None or _blank(rec):
            continue
        members = _zone_channels(rec)
        if number in members:
            _put_zone(out, zone, _build_zone(rec[0x00:0x0B], [n for n in members if n != number]))
    if number == _channel_count(pages):
        # A record whose page is not in the set counts as used: it may hold a channel.
        last = number - 1
        while last > 0 and _channel_record(out, last) is not None and _blank(_channel_record(out, last)):
            last -= 1
        _set_channel_count(out, last)
    return out


def forbid_tx(pages, numbers):
    """Set forbid TX (byte 0x18 bit 3) on each listed channel, analog or digital; return the new pages."""
    records = [(number, _used_channel(pages, number)) for number in numbers]
    out = dict(pages)
    for number, rec in records:
        _put_channel(out, number, rec[:0x18] + bytes([rec[0x18] | 0x08]) + rec[0x19:])
    return out


def add_zone(pages, name, numbers):
    """Add a zone after the last one with the given channel numbers; return (new pages, zone number)."""
    if not isinstance(name, str) or not _good_text(name.strip(" "), MAX_ZONE_NAME):
        raise ChannelError(BAD_ZONE_NAME)
    name = name.strip(" ")
    if (not isinstance(numbers, (list, tuple, range)) or not 1 <= len(numbers) <= MAX_ZONE_CHANNELS
            or not all(_is_number(n) and 1 <= n <= MAX_CHANNELS for n in numbers)):
        raise ChannelError(BAD_ZONE_CHANNELS)
    zone = _zone_count(pages) + 1
    if ID_ZONES not in pages or zone > MAX_ZONES or _zone_location(zone)[0] not in pages:
        raise ChannelError(NO_ZONE_ROOM)
    out = dict(pages)
    _put_zone(out, zone, _build_zone((name.encode("ascii") + b"\x00").ljust(11, b"\xff"), list(numbers)))
    _put(out, ID_ZONES, 0, bytes([zone]))
    return out, zone


def free_channels(pages):
    """How many channels can still be added to the page set."""
    if ID_CHANNELS not in pages:
        return 0
    first = number = _channel_count(pages) + 1
    while _channel_writable(pages, number):
        number += 1
    return number - first


def free_zones(pages):
    """How many zones can still be added to the page set."""
    if ID_ZONES not in pages:
        return 0
    first = zone = _zone_count(pages) + 1
    while zone <= MAX_ZONES and _zone_location(zone)[0] in pages:
        zone += 1
    return zone - first


# ---------------------------------------------------------------------------------------------------------------------
# Talk groups, the contact index and radio IDs

def _until_end(raw):
    """The bytes up to the first 00 or FF."""
    for i, b in enumerate(raw):
        if b in (0x00, 0xFF):
            return bytes(raw[:i])
    return bytes(raw)


def _name_text(rec):
    """A talk group entry's name text: bytes 0x01-0x10 up to the first 00 or FF."""
    return _until_end(rec[0x01:0x11])


def _talk_group_entries(page):
    """(index, name text, number, call type) of every entry of page 0x44 that is not empty."""
    entries = []
    for index in range(1, MAX_TALK_GROUPS + 1):
        rec = _talk_group_record(page, index)
        if not _talk_group_empty(rec):
            entries.append((index, _name_text(rec), int.from_bytes(rec[0x12:0x15], "little"), rec[0x15]))
    return entries


def _index_list(entries, size):
    items = b"".join(bytes([index & 0xFF, (call_type << 4 | index >> 8) & 0xFF])
                     for index, _, _, call_type in entries)
    return items + b"\xff" * (size - len(items))


def _contact_index(index_page, talk_group_page):
    """Page 0x0B rebuilt from page 0x44: counts, free map and both sorted lists; every other byte kept."""
    page = bytearray(index_page)
    entries = _talk_group_entries(talk_group_page)
    page[0:2] = len(entries).to_bytes(2, "little")
    page[2:4] = sum(1 for entry in entries if entry[3] == CALL_TYPE_CODES["Group Call"]).to_bytes(2, "little")
    used = {entry[0] for entry in entries}
    for index in range(1, MAX_TALK_GROUPS + 1):
        offset, bit = INDEX_FREE_MAP + (index - 1) // 8, 1 << (index - 1) % 8
        page[offset] = page[offset] & ~bit if index in used else page[offset] | bit
    by_name = sorted(entries, key=lambda entry: (entry[1], entry[0]))
    by_number = sorted(entries, key=lambda entry: (entry[2], entry[0]))
    page[INDEX_BY_NAME:INDEX_BY_NUMBER] = _index_list(by_name, INDEX_BY_NUMBER - INDEX_BY_NAME)
    page[INDEX_BY_NUMBER:INDEX_END] = _index_list(by_number, INDEX_END - INDEX_BY_NUMBER)
    return bytes(page)


def add_talk_group(pages, name, number, call_type="Group Call"):
    """Add a talk group (or find the same number and call type); return (new pages, its index)."""
    if CONTACT_INDEX_ID not in pages or ID_TALK_GROUPS not in pages:
        raise ChannelError(NO_CONTACTS)
    if not isinstance(name, str) or not _good_text(name.strip(" "), MAX_TALK_GROUP_NAME):
        raise ChannelError(BAD_TALK_GROUP_NAME)
    if not _in_range(number, 1, MAX_DMR_ID):
        raise ChannelError(BAD_TALK_GROUP_NUMBER)
    if not isinstance(call_type, str) or call_type not in CALL_TYPE_CODES:
        raise ChannelError(BAD_CALL_TYPE)
    groups, index_page = pages[ID_TALK_GROUPS], pages[CONTACT_INDEX_ID]
    if _contact_index(index_page, groups) != bytes(index_page):
        raise ChannelError(CONTACT_LAYOUT)
    code = CALL_TYPE_CODES[call_type]
    for index, _, entry_number, entry_type in _talk_group_entries(groups):
        if (entry_number, entry_type) == (number, code):
            return dict(pages), index
    empty = [i for i in range(1, MAX_TALK_GROUPS + 1) if _talk_group_empty(_talk_group_record(groups, i))]
    if not empty:
        raise ChannelError(TALK_GROUPS_FULL)
    index = empty[0]
    rec = (b"\x00" + name.strip(" ").encode("ascii").ljust(16, b"\x00") + b"\x00" + number.to_bytes(3, "little")
           + bytes([code]) + b"\x00\x00")
    out = dict(pages)
    _put(out, ID_TALK_GROUPS, 1 + (index - 1) * TALK_GROUP_SIZE, rec)
    out[CONTACT_INDEX_ID] = _contact_index(index_page, out[ID_TALK_GROUPS])
    return out, index


def set_radio_id(pages, index, dmr_id, name):
    """Change an existing radio ID's DMR ID and name; return the new pages."""
    if ID_RADIO_IDS not in pages:
        raise ChannelError(NO_RADIO_IDS)
    if not _radio_id_listed(pages[ID_RADIO_IDS], index):
        raise ChannelError(BAD_RADIO_ID)
    if not _in_range(dmr_id, 1, MAX_DMR_ID):
        raise ChannelError(BAD_DMR_ID)
    if not isinstance(name, str) or not _good_text(name.strip(" "), MAX_RADIO_ID_NAME):
        raise ChannelError(BAD_RADIO_ID_NAME)
    out = dict(pages)
    entry = dmr_id.to_bytes(3, "little") + name.strip(" ").encode("ascii").ljust(MAX_RADIO_ID_NAME, b"\x00")
    _put(out, ID_RADIO_IDS, 0x10 + (index - 1) * RADIO_ID_SIZE, entry)
    return out


# ---------------------------------------------------------------------------------------------------------------------
# General settings (page 0x04)

def _setting(key, group, label, kind, offset, help_text, shift=0, bits=8, choices=None):
    entry = {"key": key, "group": group, "label": label, "help": help_text, "kind": kind, "offset": offset}
    if kind == "text":
        entry["length"] = SETTING_TEXT_SIZE
    else:
        entry.update(shift=shift, bits=1 if kind == "bool" else bits)
    if kind == "choice":
        entry["choices"] = tuple(choices)
    return entry


def _switch(key, group, label, offset, bit, help_text):
    return _setting(key, group, label, "bool", offset, help_text, shift=bit)


_SECONDS = ["%d s" % seconds for seconds in range(5, 65, 5)]
SETTINGS = (
    _setting("boot_screen", "Power on", "Power-on screen", "choice", 0x00,
             "What the radio shows while it starts: its built-in picture, your two message lines, or the battery "
             "voltage.", choices=("Picture", "Custom message", "Battery voltage")),
    _setting("boot_line1", "Power on", "Power-on message line 1", "text", 0x01,
             "First line shown at power-on when the power-on screen is Custom message. Up to 13 letters, digits, "
             "spaces or symbols."),
    _setting("boot_line2", "Power on", "Power-on message line 2", "text", 0x0F,
             "Second line shown at power-on when the power-on screen is Custom message. Up to 13 letters, digits, "
             "spaces or symbols."),
    _setting("auto_power_off", "Power on", "Automatic power off", "choice", 0x1E,
             "Turns the radio off after this long with no key presses or calls, to save the battery.",
             choices=("Off", "30 min", "60 min", "120 min", "240 min", "480 min")),
    _switch("radio_silent", "Sounds", "Silent mode", 0x20, 7,
            "Turns off every beep and alert tone at once. The other sound settings are kept for when you turn it off "
            "again."),
    _switch("key_tone", "Sounds", "Key beep", 0x20, 6, "Beeps when you press a key."),
    _switch("sms_alert", "Sounds", "Text message alert", 0x20, 5, "Plays a tone when a DMR text message arrives."),
    _switch("group_call_tone", "Sounds", "Group call tone", 0x20, 4,
            "Plays a tone when a DMR group call (a talk group) starts."),
    _switch("private_call_tone", "Sounds", "Private call tone", 0x20, 3,
            "Plays a tone when someone calls your DMR ID directly."),
    _switch("call_end_tone", "Sounds", "Call end tone", 0x20, 2, "Plays a short tone when a DMR call ends."),
    _switch("talk_permit_tone", "Sounds", "Talk permit tone", 0x20, 1,
            "On DMR, beeps when you press the PTT button and the channel is free, so you know when to start "
            "talking."),
    _switch("startup_sound", "Sounds", "Startup sound", 0x20, 0, "Plays a tone when the radio turns on."),
    _switch("voice_prompt", "Sounds", "Voice prompts", 0x21, 7, "Speaks menu items and channel changes aloud."),
    _switch("battery_low_alert", "Sounds", "Low battery alert", 0x21, 6, "Beeps when the battery is low."),
    _setting("roger_tone", "Sounds", "Analog roger tone", "choice", 0x21,
             "Sends a short tone when you let go of PTT on analog channels, so others know you have finished. BDC is "
             "a different tone pattern.", shift=4, bits=2, choices=("Off", "Tone", "BDC")),
    _setting("brightness", "Display", "Screen brightness", "choice", 0x30,
             "How bright the screen is. Lower uses less battery.", choices=("1", "2", "3", "4", "5", "6")),
    _setting("backlight_time", "Display", "Backlight time", "choice", 0x31,
             "How long the screen stays lit after a key press or call. Always on uses the most battery.",
             choices=["Always on"] + _SECONDS[:6] + ["1 min", "2 min", "3 min", "4 min", "5 min"]),
    _setting("menu_exit", "Display", "Menu exit time", "choice", 0x32,
             "Leaves the menu after this long without a key press. Off stays in the menu until you exit.",
             choices=["Off"] + _SECONDS),
    _switch("group_call_match", "Digital", "Group call match", 0x60, 1,
            "On: you hear only the talk groups in the channel's receive group list. Off: you hear every talk group on "
            "the channel's time slot, which is best for listening."),
    _switch("private_call_match", "Digital", "Private call match", 0x60, 0,
            "On: you hear private calls only when they are to your DMR ID."),
    _setting("tot", "Transmit", "Transmit timeout", "choice", 0xA0,
             "Stops transmitting after this long if PTT stays pressed, so a stuck button does not keep the radio on "
             "the air. 60 to 180 seconds is common.",
             choices=["Off"] + ["%d s" % seconds for seconds in range(15, 305, 5)]),
    _setting("tbst", "Transmit", "Tone burst frequency", "choice", 0xA5,
             "The tone some older repeaters need to open. 1750 Hz is the usual one; most U.S. repeaters use CTCSS "
             "tones instead.", shift=4, bits=2, choices=("1000 Hz", "1450 Hz", "1750 Hz", "2100 Hz")),
    _setting("tail_noise", "Transmit", "Squelch tail elimination", "choice", 0xA5,
             "Removes the short burst of noise at the end of an analog transmission. It works only when the other "
             "radio or repeater uses the same setting.", bits=2,
             choices=("Off", "120 degrees", "180 degrees", "55 Hz")),
    _setting("power_save", "Battery", "Battery saver", "choice", 0xA4,
             "Lets the receiver sleep between checks for a signal. Higher ratios save more battery but can miss the "
             "start of a call.", shift=4, bits=2, choices=("Off", "1:1", "1:2", "1:4")),
    _switch("weather_alarm", "Battery", "Weather alert", 0xA4, 2,
            "Listens for NOAA weather alert tones on weather channels and sounds an alarm."),
    _switch("leds_off", "Battery", "Turn off the lights", 0xA4, 0,
            "Turns off the receive and transmit lights, for example at night."),
)
SETTINGS_BY_KEY = {setting["key"]: setting for setting in SETTINGS}


def _setting_number(page, setting):
    return page[setting["offset"]] >> setting["shift"] & (1 << setting["bits"]) - 1


def _decode_setting(page, setting):
    entry = {name: setting[name] for name in ("key", "group", "label", "help", "kind")}
    if setting["kind"] == "text":
        raw = bytes(page[setting["offset"]:setting["offset"] + SETTING_TEXT_SIZE])
        text = _until_end(raw)
        value = text.decode("ascii") if all(0x20 <= b <= 0x7E for b in text) else None
        entry.update(value=value, raw=None if value is not None else "0x" + raw.hex().upper(),
                     max_length=MAX_SETTING_TEXT)
    elif setting["kind"] == "bool":
        entry.update(value=bool(_setting_number(page, setting)), raw=None)
    else:
        number, choices = _setting_number(page, setting), list(setting["choices"])
        value = choices[number] if number < len(choices) else None
        entry.update(value=value, raw=None if value is not None else "0x%02X" % number, choices=choices)
    return entry


def decode_settings(pages):
    """Decode page 0x04 into one dict per SETTINGS entry, in order; [] when the page is not in the set."""
    page = pages.get(SETTINGS_ID)
    if page is None:
        return []
    return [_decode_setting(page, setting) for setting in SETTINGS]


def _setting_error(setting, value):
    """Return the error sentence for one setting's new value, or None."""
    label = setting["label"]
    if setting["kind"] == "choice":
        if not isinstance(value, str) or value not in setting["choices"]:
            return BAD_CHOICE % label
    elif setting["kind"] == "bool":
        if not isinstance(value, bool):
            return BAD_SWITCH % label
    elif not isinstance(value, str) or not all(0x20 <= ord(c) <= 0x7E for c in value.strip(" ")) \
            or len(value.strip(" ")) > MAX_SETTING_TEXT:
        return BAD_SETTING_TEXT % label
    return None


def _write_setting(page, setting, value):
    offset = setting["offset"]
    if setting["kind"] == "text":
        page[offset:offset + SETTING_TEXT_SIZE] = value.strip(" ").encode("ascii").ljust(SETTING_TEXT_SIZE, b"\x00")
        return
    number = setting["choices"].index(value) if setting["kind"] == "choice" else int(value)
    mask = ((1 << setting["bits"]) - 1) << setting["shift"]
    page[offset] = page[offset] & ~mask & 0xFF | number << setting["shift"]


def apply_settings(pages, changes):
    """Write setting changes (key to JSON value) into page 0x04; return the new pages (SettingsError)."""
    if SETTINGS_ID not in pages:
        raise SettingsError(NO_SETTINGS)
    if not isinstance(changes, dict) or not changes:
        raise SettingsError(NO_CHANGES)
    for key in changes:
        if key not in SETTINGS_BY_KEY:
            raise SettingsError(UNKNOWN_SETTING % key)
    for setting in SETTINGS:
        if setting["key"] in changes:
            error = _setting_error(setting, changes[setting["key"]])
            if error:
                raise SettingsError(error)
    page = bytearray(pages[SETTINGS_ID])
    for setting in SETTINGS:
        if setting["key"] in changes:
            _write_setting(page, setting, changes[setting["key"]])
    out = dict(pages)
    out[SETTINGS_ID] = bytes(page)
    return out


# ---------------------------------------------------------------------------------------------------------------------
# Simulated radio and seed codeplug

class SimulatedDM32:
    """A DM-32UV that speaks the read and write protocol over the port interface (write, read, reset_input_buffer).

    With relocate true a written page moves to the lowest free page and the old page is superseded, like the real
    radio's flash."""

    def __init__(self, codeplug=None, delay=0.0, relocate=False):
        self._codeplug = codeplug if codeplug is not None else seed_codeplug()
        self.delay = delay
        self.relocate = relocate
        self.writes = []
        self.programming = False
        self._out = bytearray()

    def codeplug(self):
        """Return a copy of the radio's current codeplug."""
        return copy.deepcopy(self._codeplug)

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
        if data[:1] == bytes([WRITE_CMD]):
            self._out += self._answer_write(data)
            return len(data)
        try:
            check_outgoing(data)
        except ForbiddenBytes:
            return len(data)
        self._out += self._answer(data)
        return len(data)

    def _page_bytes(self, page):
        block = self._codeplug["pages"].get(page)
        if block is None:
            # Superseded and free pages hold their id byte throughout.
            block = bytes([self._codeplug["page_ids"][page]]) * PAGE_SIZE
        return block

    def _answer(self, data):
        if data == PSEARCH:
            self.programming = False
            return bytes([ACK]) + self._codeplug["model"].encode("ascii")[:7].ljust(7, b"\x00")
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
            payload = self._codeplug["vframes"].get("%02X" % data[4], b"")
            return bytes([0x56, data[4], len(payload)]) + payload
        return self._answer_read(data)

    def _answer_read(self, data):
        addr = int.from_bytes(data[1:4], "little")
        length = int.from_bytes(data[4:6], "little")
        page = addr - addr % PAGE_SIZE
        if not self.programming or page not in self._codeplug["page_ids"]:
            return b""
        if length == PAGE_SIZE and self.delay:
            time.sleep(self.delay)
        offset = addr - page
        return bytes([READ_REPLY]) + data[1:] + self._page_bytes(page)[offset:offset + length]

    def _answer_write(self, data):
        if not self.programming:
            return b""
        page_ids, pages = self._codeplug["page_ids"], self._codeplug["pages"]
        allowed = {page: block for page, block in page_ids.items() if page in pages and block in WRITABLE_IDS}
        try:
            check_write(data, allowed)
        except ForbiddenBytes:
            return b""
        addr = int.from_bytes(data[1:4], "little")
        target = addr
        free = sorted(page for page, block in page_ids.items() if block == FREE)
        if self.relocate and free:
            target = free[0]
            page_ids[addr] = SUPERSEDED
            del pages[addr]
        page_ids[target] = allowed[addr]
        pages[target] = data[6:]
        return bytes([ACK])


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
    page[0x10:0x20] = (1234567).to_bytes(3, "little") + b"FIELDCACHE".ljust(12, b"\x00") + b"\x00"
    return page


def _seed_settings_page():
    page = _seed_page(SETTINGS_ID)
    page[0x00] = 0x00
    page[0x01:0x0F] = b"Welcome".ljust(SETTING_TEXT_SIZE, b"\x00")
    page[0x0F:0x1D] = b"DM-32UV".ljust(SETTING_TEXT_SIZE, b"\x00")
    for offset, value in ((0x1E, 0x00), (0x20, 0x7F), (0x21, 0xC0), (0x30, 0x04), (0x31, 0x01), (0x32, 0x02),
                          (0x60, 0x03), (0xA0, 0x16), (0xA4, 0x36), (0xA5, 0x23)):
        page[offset] = value
    return page


def _seed_contact_index_page():
    """The contact index of the seed's three talk groups (Local 2, Worldwide 91, Parrot 9990)."""
    page = _seed_page(CONTACT_INDEX_ID)
    page[0x000:0x005] = bytes.fromhex("0300020001")
    page[0x010] = 0xF8
    page[0x100:0x106] = bytes.fromhex("014003300240")
    page[0x740:0x746] = bytes.fromhex("014002400330")
    return page


def seed_codeplug(extended=False):
    """Return the simulated radio's codeplug (made-up data only; docs/dm32.md "Simulated radio").

    With extended true it also has the settings page (04) and the contact index (0B), as in "Seed (phase 7)"."""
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
    if extended:
        pages[0x0B0000] = _seed_settings_page()
        pages[0x0B1000] = _seed_contact_index_page()
    page_ids = {page: FREE for page in range(READ_RANGE[0], READ_RANGE[1] + 1, PAGE_SIZE)}
    page_ids[0x002000] = SUPERSEDED
    for page, data in pages.items():
        page_ids[page] = data[PAGE_SIZE - 1]
    return {"model": "DP570UV", "vframes": vframes, "start": READ_RANGE[0], "end": READ_RANGE[1],
            "page_ids": page_ids, "pages": {page: bytes(data) for page, data in sorted(pages.items())}}
