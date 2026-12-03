#!/usr/bin/env python3
# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Handheld radio service (Baofeng UV-82): reads the radio's memory through its USB programming cable, read only,
# allowlisted bytes only, local JSON API (docs/handheld.md).

import argparse
import ipaddress
import json
import logging
import os
import re
import signal
import socket
import stat
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import request as urlrequest
from urllib.parse import parse_qs, urlsplit

log = logging.getLogger("pipboy-handheld")

# Protocol (Baofeng UV-5R family with the UV-82 ident; facts from docs/handheld.md).
MAGIC_UV82 = bytes.fromhex("50BBFF20130105")
ACK = 0x06
BLOCK_SIZE = 0x40
SMALL_BLOCK_SIZE = 0x10
# 0x1E80 is read first and thrown away: newer radios return bad aux data unless another block is read first.
# 0x1FC0 comes third: byte 15 of it tells whether the radio drops a byte when that block is read whole.
DROPPED_BYTE_CHECK = 0x1FC0
READ_ADDRESSES = ((0x1E80, 0x1EC0, DROPPED_BYTE_CHECK) + tuple(range(0x0000, 0x1800, BLOCK_SIZE))
                  + (0x1F00, 0x1F40, 0x1F80))
# With a dropped byte, radio 0x1FC0-0x1FFF is read again as these 16-byte blocks.
SMALL_READ_ADDRESSES = (0x1FC0, 0x1FD0, 0x1FE0, 0x1FF0)
IMAGE_SIZE = 0x1948
LEGACY_IMAGE_SIZE = 0x1848  # backups made before phase 5a.2 stop at radio 0x1EFF
IDENT_SIZE = 8
CHANNELS = 128
CHANNEL_OFFSET = 0x0008
NAME_OFFSET = 0x1008
NAME_LENGTH = 7
FIRMWARE_OFFSET = 0x1838
FIRMWARE_LENGTH = 14
KNOWN_FIRMWARE = ("US2S2", "B82S", "BF82", "N82-2", "N822")
SPLIT_LIMIT = 7000000  # 70 MHz in 10 Hz units
DTCS_CODES = (
    23, 25, 26, 31, 32, 36, 43, 47, 51, 53, 54, 65, 71, 72, 73, 74, 114, 115, 116, 122, 125, 131, 132, 134, 143, 145,
    152, 155, 156, 162, 165, 172, 174, 205, 212, 223, 225, 226, 243, 244, 245, 246, 251, 252, 255, 261, 263, 265, 266,
    271, 274, 306, 311, 315, 325, 331, 332, 343, 346, 351, 356, 364, 365, 371, 411, 412, 413, 423, 431, 432, 445, 446,
    452, 454, 455, 462, 464, 465, 466, 503, 506, 516, 523, 526, 532, 546, 565, 606, 612, 624, 627, 631, 632, 645, 654,
    662, 664, 703, 712, 723, 731, 732, 734, 743, 754,
)
POWER_LEVELS = {0: ("High", 4.0), 1: ("Low", 1.0)}
RADIOS = [{"id": "uv82", "label": "Baofeng UV-82"}]
RADIO_LABELS = {radio["id"]: radio["label"] for radio in RADIOS}

BAUD = 9600
MAX_BODY = 4096
MAX_PATH = 200
MAX_BACKUPS = 100
SERIAL_RE = re.compile(r"^/dev/[A-Za-z0-9._/:+-]+$")
BACKUP_ID_RE = re.compile(r"^\d{8}-\d{6}(-\d{1,3})?$")
DEFAULT_SETTINGS = {"serial_port": "auto", "radio": "uv82"}
API_PREFIX = "/api/handheld"

NO_ANSWER = ("The radio did not answer. Turn the radio on, push the cable plug fully into the radio, turn the volume "
             "up, and try again.")
UNKNOWN_IDENT = "The radio sent an unknown identification. Check that the radio is a UV-82."
REFUSED = "The radio refused to start the download. Turn it off and on, then try again."
UNEXPECTED = "The radio sent an unexpected reply at address 0x%04X. Try again."
NO_PYSERIAL = "The pyserial package is not installed (python3-serial)."
NO_CABLE = "No programming cable was found. Plug in the cable, or choose its port under Programming cable."
MANY_CABLES = "More than one programming cable is plugged in. Choose one under Programming cable."
CABLE_MISSING = "The programming cable %s was not found."
IN_USE = {"PortaPack": "That port is in use by the PortaPack. Choose the programming cable instead.",
          "Mesh radio": "That port is in use by the mesh radio. Choose the programming cable instead."}
BUSY = "A download is already running."
TOO_MANY = "There are already %d backups. Delete some first." % MAX_BACKUPS
NOT_FOUND = "That backup was not found."
LEGACY_NOTE = ("This backup was made before full backups were added. Read the radio again to see its band limits and "
               "squelch levels.")
UNKNOWN_FIRMWARE = ("This radio reported firmware %s, which is not a known UV-82 version. Check the channels against "
                    "the radio before relying on them.")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class ForbiddenBytes(Exception):
    pass


class CloneError(Exception):
    """A download failure; str() is the sentence shown to the user."""


def check_outgoing(data):
    """Raise ForbiddenBytes unless data is exactly one allowlisted write (docs/handheld.md). Returns bytes."""
    if not isinstance(data, (bytes, bytearray)):
        raise ForbiddenBytes("Outgoing data must be bytes.")
    data = bytes(data)
    if len(data) == 1 and (data[0] in MAGIC_UV82 or data[0] in (0x02, ACK)):
        return data
    if len(data) == 4 and data[0] == 0x53:
        addr = data[1] << 8 | data[2]
        if (data[3] == BLOCK_SIZE and addr in READ_ADDRESSES) or \
                (data[3] == SMALL_BLOCK_SIZE and addr in SMALL_READ_ADDRESSES):
            return data
    raise ForbiddenBytes("Refusing to send %s to the radio." % (data[:8].hex() or "nothing"))


# Read protocol


def _send(port, data):
    port.write(check_outgoing(data))


def _read(port, size):
    """Read size bytes; a shorter result means the radio timed out."""
    data = port.read(size)
    return bytes(data or b"")


def _read_ident(port):
    ident = bytearray()
    while len(ident) < 12:
        byte = _read(port, 1)
        if not byte:
            break
        ident += byte
        if byte[0] == 0xDD:
            break
    if len(ident) == 12:
        ident = ident[0:1] + ident[3:4] + ident[5:6] + ident[7:12]
    if len(ident) != IDENT_SIZE:
        raise CloneError(UNKNOWN_IDENT)
    return bytes(ident)


def download_image(port, progress=None, sleep=time.sleep):
    """Read the whole radio memory (docs/handheld.md, Read protocol) and return the IMAGE_SIZE backup image."""
    port.reset_input_buffer()
    for byte in MAGIC_UV82:
        _send(port, bytes([byte]))
        sleep(0.01)
    if _read(port, 1) != bytes([ACK]):
        raise CloneError(NO_ANSWER)
    _send(port, b"\x02")
    ident = _read_ident(port)
    _send(port, bytes([ACK]))
    if _read(port, 1) != bytes([ACK]):
        raise CloneError(REFUSED)
    blocks = {}
    reads = [(addr, BLOCK_SIZE) for addr in READ_ADDRESSES]
    index = 0
    while index < len(reads):
        addr, size = reads[index]
        _send(port, bytes([0x53, addr >> 8, addr & 0xFF, size]))
        if index and _read(port, 1) != bytes([ACK]):
            raise CloneError(UNEXPECTED % addr)
        if _read(port, 4) != bytes([0x58, addr >> 8, addr & 0xFF, size]):
            raise CloneError(UNEXPECTED % addr)
        data = _read(port, size)
        if len(data) != size:
            raise CloneError(UNEXPECTED % addr)
        blocks[addr, size] = data
        _send(port, bytes([ACK]))
        sleep(0.05)
        index += 1
        if progress:
            progress(index, len(reads))
        if addr == DROPPED_BYTE_CHECK and size == BLOCK_SIZE and data[15] == 0xFF:
            # This radio drops a byte when 0x1FC0 is read whole: read that area again as 16-byte blocks.
            reads += [(small, SMALL_BLOCK_SIZE) for small in SMALL_READ_ADDRESSES]
    main = b"".join(blocks[addr, BLOCK_SIZE] for addr in range(0x0000, 0x1800, BLOCK_SIZE))
    aux = b"".join(blocks[addr, BLOCK_SIZE] for addr in (0x1EC0, 0x1F00, 0x1F40, 0x1F80))
    if len(reads) > len(READ_ADDRESSES):
        aux += b"".join(blocks[addr, SMALL_BLOCK_SIZE] for addr in SMALL_READ_ADDRESSES)
    else:
        aux += blocks[DROPPED_BYTE_CHECK, BLOCK_SIZE]
    image = ident + main + aux
    assert len(image) == IMAGE_SIZE
    return image


# Decoding


def _bcd(data):
    """Little-endian BCD bytes to an integer, or None when a nibble is above 9."""
    value = 0
    for byte in reversed(data):
        high, low = byte >> 4, byte & 0x0F
        if high > 9 or low > 9:
            return None
        value = value * 100 + high * 10 + low
    return value


def _mhz(units):
    """10 Hz units to a 6-decimal MHz string."""
    hz = units * 10
    return "%d.%06d" % (hz // 1000000, hz % 1000000)


def _tone(value, notes):
    """Return (kind, value, reversed) with kind "", "Tone" or "DTCS"."""
    if value in (0, 0xFFFF):
        return "", None, False
    if value >= 600:
        return "Tone", value / 10.0, False
    if 1 <= value <= 105:
        return "DTCS", DTCS_CODES[value - 1], False
    if 106 <= value <= 210:
        return "DTCS", DTCS_CODES[value - 106], True
    notes.append("Unknown tone value 0x%04X." % value)
    return "", None, False


def _name(data):
    chars = []
    for byte in data:
        if byte in (0x00, 0xFF):
            chars.append(" ")
        elif 0x20 <= byte <= 0x7E:
            chars.append(chr(byte))
        else:
            chars.append("?")
    return "".join(chars).rstrip(" ")


def _firmware(image):
    raw = bytes(b for b in image[FIRMWARE_OFFSET:FIRMWARE_OFFSET + FIRMWARE_LENGTH] if b not in (0x00, 0xFF))
    return "".join(chr(b) if 0x20 <= b <= 0x7E else "?" for b in raw).strip(" ")


def _decode_channel(image, location):
    rec = image[CHANNEL_OFFSET + 16 * location:CHANNEL_OFFSET + 16 * location + 16]
    rx = _bcd(rec[0:4])
    if rx is None:
        return None
    tx_raw = rec[4:8]
    tx = None if tx_raw in (b"\xff" * 4, b"\x00" * 4) else _bcd(tx_raw)
    if tx is None:
        duplex, offset = "off", 0
    elif tx == rx:
        duplex, offset = "", 0
    elif abs(tx - rx) > SPLIT_LIMIT:
        duplex, offset = "split", tx
    elif tx < rx:
        duplex, offset = "-", rx - tx
    else:
        duplex, offset = "+", tx - rx

    notes = []
    rx_kind, rx_value, rx_rev = _tone(int.from_bytes(rec[8:10], "little"), notes)
    tx_kind, tx_value, tx_rev = _tone(int.from_bytes(rec[10:12], "little"), notes)
    cross_mode = ""
    if tx_kind == "Tone" and rx_kind == "":
        tone_mode = "Tone"
    elif tx_kind == rx_kind == "Tone" and tx_value == rx_value:
        tone_mode = "TSQL"
    elif tx_kind == rx_kind == "DTCS" and tx_value == rx_value:
        tone_mode = "DTCS"
    elif tx_kind == rx_kind == "":
        tone_mode = ""
    else:
        tone_mode = "Cross"
        cross_mode = "%s->%s" % (tx_kind, rx_kind)

    lowpower = rec[14] & 0x03
    power, watts = POWER_LEVELS.get(lowpower, ("Unknown", None))
    flags = rec[15]
    name_at = NAME_OFFSET + 16 * location
    return {
        "location": location,
        "name": _name(image[name_at:name_at + NAME_LENGTH]),
        "rx_mhz": _mhz(rx),
        "tx_mhz": None if tx is None else _mhz(tx),
        "duplex": duplex,
        "offset_mhz": _mhz(offset),
        "tone_mode": tone_mode,
        "rtone": tx_value if tx_kind == "Tone" else None,
        "ctone": rx_value if rx_kind == "Tone" else None,
        "dtcs": tx_value if tx_kind == "DTCS" else None,
        "rx_dtcs": rx_value if rx_kind == "DTCS" else None,
        "dtcs_polarity": ("R" if tx_rev else "N") + ("R" if rx_rev else "N"),
        "cross_mode": cross_mode,
        "power": power,
        "watts": watts,
        "mode": "FM" if flags & 0x40 else "NFM",
        "scan": bool(flags & 0x04),
        "bcl": bool(flags & 0x08),
        "notes": notes,
    }


# Settings (read only; image offsets from docs/handheld.md, Settings)

ON_OFF = ("Off", "On")
PTT_ID = ("Off", "BOT", "EOT", "Both")
OFF_A_B = ("Off", "A", "B")
OFF_1_TO_10 = ("Off",) + tuple(str(n) for n in range(1, 11))
DISPLAY_MODES = ("Channel", "Name", "Frequency")
LED_COLORS = ("Off", "Blue", "Orange", "Purple")
STEPS = ("2.5", "5.0", "6.25", "10.0", "12.5", "20.0", "25.0", "50.0")
DTMF_CHARS = "0123456789 *#ABCD"
PTT_ID_CODES = 15


def _unknown(value):
    return "Unknown (0x%02X)" % value


def _pick(options, value):
    return options[value] if value < len(options) else _unknown(value)


def _digits(data):
    """One decimal digit per byte, most significant first, or None when a byte is above 9."""
    value = 0
    for byte in data:
        if byte > 9:
            return None
        value = value * 10 + byte
    return value


def _text(data):
    return _name(data).strip(" ")


def _message(image, offset):
    lines = [line for line in (_text(image[offset:offset + 7]), _text(image[offset + 7:offset + 14])) if line]
    return " / ".join(lines) or "(none)"


def _dtmf(data):
    chars = []
    for byte in data:
        if byte >= 0x1F:
            break
        chars.append(DTMF_CHARS[byte] if byte < len(DTMF_CHARS) else "?")
    return "".join(chars) or "(none)"


def _tone_text(value):
    notes = []
    kind, tone, reverse = _tone(value, notes)
    if notes:
        return "Unknown (0x%04X)" % value
    if kind == "Tone":
        return "%.1f Hz" % tone
    if kind == "DTCS":
        return "D%03d%s" % (tone, "R" if reverse else "N")
    return "Off"


def _vfo(image, side, base):
    freq = _digits(image[base:base + 8])
    offset = _digits(image[base + 8:base + 14])
    flags = image[base + 23]
    return [
        ("VFO %s frequency" % side, "Unknown" if freq is None else "%s MHz" % _mhz(freq)),
        ("VFO %s shift" % side, _pick(("Off", "+", "-"), image[base + 20] >> 4 & 0x03)),
        ("VFO %s offset" % side, "Unknown" if offset is None else "%d.%03d MHz" % (offset // 1000, offset % 1000)),
        ("VFO %s receive tone" % side, _tone_text(int.from_bytes(image[base + 14:base + 16], "little"))),
        ("VFO %s transmit tone" % side, _tone_text(int.from_bytes(image[base + 16:base + 18], "little"))),
        ("VFO %s power" % side, ("High", "Low")[flags >> 7]),
        ("VFO %s bandwidth" % side, ("Wide", "Narrow")[flags >> 6 & 0x01]),
        ("VFO %s step" % side, STEPS[image[base + 22] >> 4 & 0x07] + " kHz"),
    ]


def _band(image, offset):
    low, high = _bcd(image[offset:offset + 2][::-1]), _bcd(image[offset + 2:offset + 4][::-1])
    return "Unknown" if low is None or high is None else "%d-%d MHz" % (low, high)


def _settings(image, complete):
    """The read-only settings list: {"group", "name", "value"} in the documented order."""
    def timeout(value):
        if value <= 39:
            return "%d sec" % (15 * (value + 1))
        return "Off" if value == 40 else _unknown(value)

    def dtmf_speed(value):
        return "%d ms" % (50 + 10 * value) if value <= 195 else _unknown(value)

    def fm_preset(value):
        return "(none)" if value in (0, 0xFFFF) else "%d.%d MHz" % (value // 10, value % 10)

    rows = []

    def add(group, items):
        rows.extend({"group": group, "name": name, "value": value} for name, value in items)

    add("Basic", [
        ("Squelch level", str(image[0x0E28])),
        ("Battery saver", _pick(("Off", "1:1", "1:2", "1:3", "1:4"), image[0x0E2B])),
        ("Backlight timeout", str(image[0x0E2E])),
        ("Beep", _pick(ON_OFF, image[0x0E30])),
        ("Timeout timer", timeout(image[0x0E31])),
        ("Voice prompts", _pick(("Off", "English", "Chinese"), image[0x0E36])),
        ("Roger beep (transmit)", _pick(ON_OFF, image[0x0E4F])),
        ("Roger beep (receive)", _pick(OFF_A_B, image[0x0E50])),
        ("Automatic key lock", _pick(ON_OFF, image[0x0E40])),
        ("Keypad lock", _pick(ON_OFF, image[0x0E55])),
    ])
    add("Scan and receive", [
        ("VOX sensitivity", _pick(OFF_1_TO_10, image[0x0E2C])),
        ("Dual watch", _pick(ON_OFF, image[0x0E2F])),
        ("Dual watch transmit priority", _pick(OFF_A_B, image[0x0E4A])),
        ("Scan resume", _pick(("TO", "CO", "SE"), image[0x0E3A] & 0x03)),
        ("Busy channel lockout", _pick(ON_OFF, image[0x0E3F])),
        ("Squelch tail elimination", _pick(ON_OFF, image[0x0E4B])),
        ("Repeater squelch tail elimination", _pick(OFF_1_TO_10, image[0x0E4C])),
        ("Repeater tail delay", _pick(("Off",) + tuple("%d ms" % (100 * n) for n in range(1, 11)), image[0x0E4D])),
        ("Alarm mode", _pick(("Site", "Tone", "Code"), image[0x0E48])),
    ])
    add("Display", [
        ("Display mode A", _pick(DISPLAY_MODES, image[0x0E3D])),
        ("Display mode B", _pick(DISPLAY_MODES, image[0x0E3E])),
        ("Standby LED", _pick(LED_COLORS, image[0x0E45])),
        ("Receive LED", _pick(LED_COLORS, image[0x0E46])),
        ("Transmit LED", _pick(LED_COLORS, image[0x0E47])),
        ("Power-on display", _pick(("Full", "Message"), image[0x0E4E])),
        ("Power-on message", _message(image, 0x1828)),
        ("Factory message", _message(image, 0x1818)),
    ])
    add("Work mode", [
        ("Active display", ("A", "B")[image[0x0E52] >> 7]),
        ("Work mode", _pick(("Frequency", "Channel"), image[0x0E54])),
        ("Channel A", str(image[0x0E7E] & 0x7F)),
        ("Channel B", str(image[0x0E7F] & 0x7F)),
    ] + _vfo(image, "A", 0x0F10) + _vfo(image, "B", 0x0F30) + [
        ("FM radio preset", fm_preset(int.from_bytes(image[0x0F56:0x0F58], "big"))),
    ])
    codes = []
    for number in range(1, PTT_ID_CODES + 1):
        start = 0x0B08 + 16 * (number - 1)
        code = _dtmf(image[start:start + 5])
        if code != "(none)":
            codes.append(("PTT-ID code %d" % number, code))
    add("DTMF", [
        ("PTT-ID", _pick(PTT_ID, image[0x0E3B])),
        ("PTT-ID delay", str(image[0x0E3C])),
        ("ANI code", _dtmf(image[0x0CB2:0x0CB7])),
        ("ANI ID", PTT_ID[image[0x0CB7] & 0x03]),
        ("Alarm code", _dtmf(image[0x0C92:0x0C95])),
        ("DTMF sidetone", _pick(("Off", "DT-ST", "ANI-ST", "DT+ANI"), image[0x0E38])),
        ("DTMF speed (on)", dtmf_speed(image[0x0CBA])),
        ("DTMF speed (off)", dtmf_speed(image[0x0CBB])),
    ] + codes)
    if complete:
        add("Band limits", [
            ("VHF transmit", _pick(ON_OFF, image[0x1908])),
            ("VHF range", _band(image, 0x1909)),
            ("UHF transmit", _pick(ON_OFF, image[0x190D])),
            ("UHF range", _band(image, 0x190E)),
        ])
        add("Squelch thresholds", [
            ("VHF squelch levels", ", ".join(str(byte) for byte in image[0x18A8:0x18B2])),
            ("UHF squelch levels", ", ".join(str(byte) for byte in image[0x18C8:0x18D2])),
        ])
    return rows


def decode_image(image):
    """Decode a backup image into {"firmware", "known_model", "warning", "channels", "unreadable", "complete",
    "settings"}. Legacy (LEGACY_IMAGE_SIZE) backups decode without the band limits and squelch tables."""
    image = bytes(image)
    if len(image) not in (IMAGE_SIZE, LEGACY_IMAGE_SIZE):
        raise ValueError("A UV-82 image is %d bytes (or %d for an older backup), not %d."
                         % (IMAGE_SIZE, LEGACY_IMAGE_SIZE, len(image)))
    complete = len(image) == IMAGE_SIZE
    channels, unreadable = [], []
    for location in range(CHANNELS):
        if image[CHANNEL_OFFSET + 16 * location] == 0xFF:
            continue
        channel = _decode_channel(image, location)
        if channel is None:
            unreadable.append(location)
        else:
            channels.append(channel)
    firmware = _firmware(image)
    known = any(mark in firmware for mark in KNOWN_FIRMWARE)
    return {
        "firmware": firmware,
        "known_model": known,
        "warning": None if known else UNKNOWN_FIRMWARE % (firmware or "(none)"),
        "channels": channels,
        "unreadable": unreadable,
        "complete": complete,
        "settings": _settings(image, complete),
    }


# Simulated radio

SIM_IDENT = bytes.fromhex("AA307604000520DD")
SIM_FIRMWARE = b"N82-2" + b"\xff" * 9
# The simulator's other non-FF bytes (image offsets, docs/handheld.md, Simulated radio).
SIM_EXTRA = {
    0x0B08: bytes.fromhex("02 00 02 00 02"),
    0x0B18: bytes.fromhex("01 01 01 01 01"),
    0x0C88: bytes.fromhex("02 02 02 FF FF 03 03 03 FF FF 01 01 09 FF FF 00 05 05 05 FF FF 06 06 06 FF FF 07 07 07 FF"
                          "FF 01 06 00 06 00 06 07 00 07 00 07 08 00 08 00 08 02 1F 03 03 03"),
    0x0E28: bytes.fromhex("03 00 00 03 00 01 05 00 01 03 00 00 00 00 01 00 03 00 00 00 05 01 01 00 00 00 00 00 00 03"
                          "01 02 00 00 00 01 05 00 01 00 00 00 9F 01 01 00"),
    0x0E7E: bytes.fromhex("00 02"),
    0x0F10: bytes.fromhex("01 04 06 05 02 00 00 00 00 00 00 06 00 00 00 00 E8 03 00 FF 20 00 60 00"),
    0x0F30: bytes.fromhex("04 04 06 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 01 FF 00 00 40 C0"),
    0x0F56: bytes.fromhex("03 9B"),
    0x1818: b"SIM0001" + b" " * 7,
    0x1828: b"PIPBOY CACHE  ",
    0x18A8: bytes.fromhex("00 16 17 18 19 1A 1B 1C 1D 1E"),
    0x18C8: bytes.fromhex("00 11 12 13 14 15 16 17 18 19"),
    0x1908: bytes.fromhex("01 01 36 01 74 01 04 00 05 20"),
    0x1912: bytes.fromhex("00 0E 0F 10 11 15"),
}


def _encode_bcd(units):
    digits = "%08d" % units
    return bytes(int(digits[i:i + 2], 16) for i in (6, 4, 2, 0))


def _encode_dtcs(code, reverse=False):
    return DTCS_CODES.index(code) + (106 if reverse else 1)


def _encode_channel(rx, tx, rx_tone=0, tx_tone=0, low=0, wide=1, scan=1, bcl=0):
    tx_bytes = b"\xff" * 4 if tx is None else _encode_bcd(tx)
    flags = (wide << 6) | (bcl << 3) | (scan << 2)
    return (_encode_bcd(rx) + tx_bytes + rx_tone.to_bytes(2, "little") + tx_tone.to_bytes(2, "little")
            + bytes([0, 0, low & 0x03, flags]))


def seed_image():
    """The simulated radio's memory (docs/handheld.md, Simulated radio)."""
    image = bytearray(b"\xff" * IMAGE_SIZE)
    image[0:IDENT_SIZE] = SIM_IDENT
    seed = (
        (0, b"W7TST", _encode_channel(14694000, 14634000, tx_tone=1000)),
        (1, b"NOAA1", _encode_channel(16255000, None, low=1, scan=0)),
        (2, b"UHF RPT", _encode_channel(44410000, 44910000, rx_tone=1273, tx_tone=1273, low=1, wide=0)),
        (3, b"DCS", _encode_channel(44600000, 44600000, rx_tone=_encode_dtcs(23), tx_tone=_encode_dtcs(23), wide=0)),
        (5, b"XBAND", _encode_channel(14550000, 43500000, rx_tone=_encode_dtcs(754, True), scan=0)),
    )
    for location, name, record in seed:
        start = CHANNEL_OFFSET + 16 * location
        image[start:start + 16] = record
        start = NAME_OFFSET + 16 * location
        image[start:start + NAME_LENGTH] = (name + b"\xff" * NAME_LENGTH)[:NAME_LENGTH]
    image[FIRMWARE_OFFSET:FIRMWARE_OFFSET + FIRMWARE_LENGTH] = SIM_FIRMWARE
    for offset, data in SIM_EXTRA.items():
        image[offset:offset + len(data)] = data
    return bytes(image)


class SimulatedUV82:
    """A fake UV-82 behind a port object (write, read, reset_input_buffer, close) that speaks the read protocol."""

    def __init__(self, image=None, delay=0.0):
        image = seed_image() if image is None else bytes(image)
        if len(image) not in (IMAGE_SIZE, LEGACY_IMAGE_SIZE):
            raise ValueError("A UV-82 image is %d bytes (or %d for an older backup)." % (IMAGE_SIZE, LEGACY_IMAGE_SIZE))
        self.ident = image[0:IDENT_SIZE]
        self.memory = bytearray(b"\xff" * 0x2000)
        self.memory[0x0000:0x1800] = image[IDENT_SIZE:IDENT_SIZE + 0x1800]
        aux = image[IDENT_SIZE + 0x1800:]
        self.memory[0x1EC0:0x1EC0 + len(aux)] = aux
        self.delay = delay
        self.writes = []
        self.out = bytearray()
        self.state = "magic"
        self.pending = bytearray()
        self.closed = False
        self.lock = threading.Lock()

    def write(self, data):
        data = bytes(data)
        with self.lock:
            self.writes.append(data)
        for byte in data:
            self._step(byte)
        return len(data)

    def read(self, size=1):
        with self.lock:
            data = bytes(self.out[:size])
            del self.out[:size]
            return data

    def reset_input_buffer(self):
        with self.lock:
            self.out.clear()

    def close(self):
        self.closed = True

    def _reply(self, data):
        with self.lock:
            self.out += data

    def _step(self, byte):
        if self.state == "magic":
            self.pending.append(byte)
            if not MAGIC_UV82.startswith(bytes(self.pending)):
                self.pending = bytearray([byte]) if byte == MAGIC_UV82[0] else bytearray()
            elif bytes(self.pending) == MAGIC_UV82:
                self.pending.clear()
                self._reply(bytes([ACK]))
                self.state = "ident"
        elif self.state == "ident":
            if byte == 0x02:
                self._reply(self.ident)
                self.state = "start"
        elif self.state == "start":
            if byte == ACK:
                self._reply(bytes([ACK]))
                self.state = "request"
        elif self.state == "request":
            self.pending.append(byte)
            if len(self.pending) < 4:
                return
            request, self.pending = bytes(self.pending), bytearray()
            if request[0] != 0x53 or request[3] not in (BLOCK_SIZE, SMALL_BLOCK_SIZE):
                return
            addr, size = request[1] << 8 | request[2], request[3]
            if self.delay:
                time.sleep(self.delay)
            self._reply(b"\x58" + request[1:] + bytes(self.memory[addr:addr + size]))
            self.state = "block_ack"
        elif self.state == "block_ack":
            if byte == ACK:
                self._reply(bytes([ACK]))
                self.state = "request"


# Service


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_setting(key, value):
    """Return the normalized value of one setting, or raise ApiError(400)."""
    if key == "serial_port":
        if not isinstance(value, str) or not (value == "auto" or (len(value) <= MAX_PATH and SERIAL_RE.match(value)
                                                                  and ".." not in value)):
            raise ApiError(400, "The programming cable must be auto or a device path under /dev/.")
    elif key == "radio":
        if value not in RADIO_LABELS:
            raise ApiError(400, "The radio must be uv82 (Baofeng UV-82).")
    else:
        raise ApiError(400, "Unknown setting: %s" % str(key)[:64])
    return value


def check_body(body, allowed):
    if not isinstance(body, dict):
        raise ApiError(400, "Request body must be a JSON object.")
    unknown = sorted(set(body) - set(allowed))
    if unknown:
        raise ApiError(400, "Unknown field: %s." % str(unknown[0])[:64])
    return body


def check_backup_id(value):
    if not isinstance(value, str) or not BACKUP_ID_RE.match(value):
        raise ApiError(400, "That backup id is not valid.")
    return value


# Cable detection (docs/handheld.md, Cable detection)

SERIAL_NODE_RE = re.compile(r"^tty(USB|ACM)\d+$")
# (vendor, product or None for any product) -> (chip, kind)
USB_CHIPS = {
    ("1a86", "7523"): ("CH340", "cable"),
    ("067b", "2303"): ("Prolific PL2303", "cable"),
    ("067b", "23a3"): ("Prolific PL2303", "cable"),
    ("0403", "6001"): ("FTDI", "cable"),
    ("0403", "6015"): ("FTDI", "cable"),
    ("10c4", "ea60"): ("Silicon Labs CP210x", "mesh"),
    ("1a86", "55d4"): ("CH9102", "mesh"),
    ("303a", None): ("Espressif", "mesh"),
    ("239a", None): ("Adafruit nRF52", "mesh"),
    ("1d50", None): ("HackRF / PortaPack", "portapack"),
}
SYSFS_WALK_UP = 5
PEER_TIMEOUT = 1


def map_dev(path, dev_root="/dev"):
    """A logical /dev/X path as <dev_root>/X (other paths unchanged)."""
    if path.startswith("/dev/"):
        return os.path.join(dev_root, path[len("/dev/"):])
    return path


def _real(path, dev_root):
    return os.path.realpath(map_dev(path, dev_root))


def _sysfs_text(folder, name):
    try:
        text = (folder / name).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return text or None


def _sysfs_device(node, sys_root):
    """The sysfs folder of a tty node: <sys_root>/dev/char/<major>:<minor> for a character device,
    else <sys_root>/class/tty/<name>/device; None when neither exists."""
    try:
        info = os.stat(node)
        if stat.S_ISCHR(info.st_mode):
            char = os.path.join(sys_root, "dev", "char", "%d:%d" % (os.major(info.st_rdev), os.minor(info.st_rdev)))
            if os.path.exists(char):
                return os.path.realpath(char)
    except (OSError, ValueError):
        pass
    try:
        tty = os.path.join(sys_root, "class", "tty", os.path.basename(node), "device")
        return os.path.realpath(tty) if os.path.exists(tty) else None
    except (OSError, ValueError):
        return None


def _usb_facts(node, sys_root):
    """(vid, pid, manufacturer, product) of a tty node (a real path) from sysfs; each None when missing."""
    found = _sysfs_device(node, sys_root)
    if found is None:
        return None, None, None, None
    folder = Path(found)
    for _ in range(SYSFS_WALK_UP + 1):
        if (folder / "idVendor").is_file():
            vid, pid = _sysfs_text(folder, "idVendor"), _sysfs_text(folder, "idProduct")
            return (vid.lower() if vid else None, pid.lower() if pid else None,
                    _sysfs_text(folder, "manufacturer"), _sysfs_text(folder, "product"))
        if folder.parent == folder:
            break
        folder = folder.parent
    return None, None, None, None


def _chip(vid, pid):
    return USB_CHIPS.get((vid, pid)) or USB_CHIPS.get((vid, None)) or (None, "other")


def _serial_device(path, by_id, dev_root, sys_root):
    vid, pid, manufacturer, product = _usb_facts(map_dev(path, dev_root), sys_root)
    chip, kind = _chip(vid, pid)
    return {
        "path": path, "by_id": by_id, "vid": vid, "pid": pid,
        "manufacturer": manufacturer, "product": product, "chip": chip, "kind": kind, "in_use": None,
        "label": "%s %s (%s)" % (chip or "Unknown chip", product or "USB serial device", path),
    }


def list_serial_devices(dev_root="/dev", sys_root="/sys"):
    """Every ttyUSB*/ttyACM* node with its by-id link, USB facts, chip and kind (in_use is left None),
    then every by-id entry that is a node itself (container pass-through) and not already listed."""
    try:
        names = sorted(name for name in os.listdir(dev_root) if SERIAL_NODE_RE.match(name))
    except OSError:
        return []
    links = {}
    by_id_dir = os.path.join(dev_root, "serial", "by-id")
    try:
        link_names = sorted(os.listdir(by_id_dir))
    except OSError:
        link_names = []
    for link in link_names:
        links.setdefault(os.path.realpath(os.path.join(by_id_dir, link)), "/dev/serial/by-id/" + link)
    devices = []
    for name in names:
        path = "/dev/" + name
        devices.append(_serial_device(path, links.get(_real(path, dev_root)), dev_root, sys_root))
    listed = {_real(device["path"], dev_root) for device in devices}
    for link in link_names:
        entry = os.path.join(by_id_dir, link)
        if os.path.islink(entry) or os.path.realpath(entry) in listed:
            continue
        path = "/dev/serial/by-id/" + link
        listed.add(os.path.realpath(entry))
        devices.append(_serial_device(path, path, dev_root, sys_root))
    return devices


def choose_auto(devices):
    """(path, problem): the one programming cable that is not in use, or None and the sentence why not."""
    cables = [device for device in devices if device.get("kind") == "cable" and not device.get("in_use")]
    if not cables:
        return None, NO_CABLE
    if len(cables) > 1:
        return None, MANY_CABLES
    return cables[0].get("by_id") or cables[0]["path"], None


def _peer_status(base_url):
    """GET <base_url>/status from a local service as a dict, or None on any failure."""
    if not base_url:
        return None
    opener = urlrequest.build_opener(urlrequest.ProxyHandler({}))
    try:
        with opener.open(base_url.rstrip("/") + "/status", timeout=PEER_TIMEOUT) as response:
            status = json.loads(response.read(65536).decode("utf-8"))
    except Exception:  # noqa: BLE001 - the other service is down, slow or answering nonsense
        return None
    return status if isinstance(status, dict) else None


def mark_in_use(devices, portapack, mesh, dev_root="/dev"):
    """Fill in in_use from the PortaPack and mesh services' /status answers (either may be None)."""
    def mark(target, owner):
        real = _real(target, dev_root)
        for device in devices:
            if not device["in_use"] and _real(device["path"], dev_root) == real:
                device["in_use"] = owner

    if portapack and portapack.get("enabled") is True:
        target = portapack.get("device")
        if isinstance(target, str) and target.startswith("/dev/"):
            mark(target, "PortaPack")
    if mesh and mesh.get("enabled") is True and mesh.get("transport") == "serial":
        target = mesh.get("target")
        if isinstance(target, str) and target.startswith("/dev/"):
            mark(target, "Mesh radio")
        elif target == "auto":
            for device in devices:
                if device["kind"] == "mesh" and not device["in_use"]:
                    device["in_use"] = "Mesh radio"
    return devices


def _backup_sort_key(backup_id):
    """Oldest to newest: the timestamp, then the -2, -3, ... clash number."""
    return backup_id[:15], int(backup_id[16:] or 1)


class HandheldService:
    def __init__(self, data_dir, simulate=False, sim_delay=0.03, dev_root="/dev", sys_root="/sys", sigint_url=None,
                 mesh_url=None):
        self.simulate = bool(simulate)
        self.sim_delay = sim_delay
        self.dev_root = dev_root
        self.sys_root = sys_root
        self.sigint_url = sigint_url if sigint_url is not None else \
            os.environ.get("PIPBOY_SIGINT_URL") or "http://127.0.0.1:8096"
        self.mesh_url = mesh_url if mesh_url is not None else os.environ.get("PIPBOY_MESH_URL") or "http://127.0.0.1:8095"
        self.handheld_dir = Path(data_dir) / "handheld"
        self.handheld_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(self.handheld_dir, 0o700)
        except OSError:
            pass
        self.backups_dir = self.handheld_dir / "backups"
        self.backups_dir.mkdir(mode=0o700, exist_ok=True)
        self.settings_path = self.handheld_dir / "settings.json"
        self.lock = threading.RLock()
        self.settings = self.load_settings()
        self.job = None
        self._job_ids = 0

    # Settings

    def load_settings(self):
        settings = dict(DEFAULT_SETTINGS)
        try:
            stored = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return settings
        except (OSError, ValueError) as exc:
            log.error("Could not read settings.json, using defaults: %s", exc)
            return settings
        if not isinstance(stored, dict):
            return settings
        for key in DEFAULT_SETTINGS:
            if key in stored:
                try:
                    settings[key] = check_setting(key, stored[key])
                except ApiError:
                    log.error("Ignoring a bad %s value in settings.json.", key)
        return settings

    def _write_file(self, path, data, directory):
        fd, tmp = tempfile.mkstemp(prefix="." + path.stem + "-", suffix=".tmp", dir=str(directory))
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _write_json(self, path, data, directory):
        text = json.dumps(data, indent=2, sort_keys=True) + "\n"
        self._write_file(path, text.encode("utf-8"), directory)

    def update_settings(self, updates):
        if not isinstance(updates, dict):
            raise ApiError(400, "Settings must be a JSON object.")
        for key in updates:
            if key not in DEFAULT_SETTINGS:
                raise ApiError(400, "Unknown setting: %s" % str(key)[:64])
        with self.lock:
            new = dict(self.settings)
            for key, value in updates.items():
                new[key] = check_setting(key, value)
            self._write_json(self.settings_path, new, self.handheld_dir)
            self.settings = new
        return self.status()

    # Status

    def _busy(self):
        return self.job is not None and self.job["state"] == "running"

    def scan_devices(self):
        """The serial devices with in_use filled in, and choose_auto's (path, problem). Asks the PortaPack and mesh
        services over HTTP, so call it without holding the lock."""
        devices = list_serial_devices(self.dev_root, self.sys_root)
        if devices:
            mark_in_use(devices, _peer_status(self.sigint_url), _peer_status(self.mesh_url), self.dev_root)
        auto_device, auto_problem = choose_auto(devices)
        return devices, auto_device, auto_problem

    def _device(self, auto_device):
        """The port a download would use now: "simulated", the auto choice, a chosen path that exists, or None."""
        if self.simulate:
            return "simulated"
        port = self.settings["serial_port"]
        if port == "auto":
            return auto_device
        return port if os.path.exists(map_dev(port, self.dev_root)) else None

    def status(self):
        devices, auto_device, auto_problem = self.scan_devices()
        with self.lock:
            return {
                "serial_port": self.settings["serial_port"], "device": self._device(auto_device),
                "simulate": self.simulate, "radio": self.settings["radio"],
                "radios": [dict(radio) for radio in RADIOS], "job": dict(self.job) if self.job else None,
                "backups": len(self._backup_ids()), "devices": devices, "auto_device": auto_device,
                "auto_problem": auto_problem,
            }

    # Download

    def get_job(self):
        with self.lock:
            return {"job": dict(self.job) if self.job else None}

    def start_download(self, body):
        check_body(body, ())
        scan = None if self.simulate else self.scan_devices()
        with self.lock:
            if self._busy():
                raise ApiError(409, BUSY)
            if len(self._backup_ids()) >= MAX_BACKUPS:
                raise ApiError(400, TOO_MANY)
            if self.simulate:
                device = "simulated"
            else:
                devices, auto_device, auto_problem = scan
                port = self.settings["serial_port"]
                if port == "auto":
                    if auto_device is None:
                        raise ApiError(400, auto_problem)
                    port = auto_device
                device = map_dev(port, self.dev_root)
                if not os.path.exists(device):
                    raise ApiError(400, CABLE_MISSING % port)
                real = os.path.realpath(device)
                for listed in devices:
                    if listed["in_use"] and _real(listed["path"], self.dev_root) == real:
                        raise ApiError(400, IN_USE[listed["in_use"]])
            self._job_ids += 1
            total = len(READ_ADDRESSES)
            self.job = {"id": self._job_ids, "state": "running", "done": 0, "total": total,
                        "message": "Reading block 0 of %d." % total, "error": None, "backup_id": None,
                        "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
            job = self.job
            thread = threading.Thread(target=self._run_download, args=(job, device), name="handheld-download",
                                      daemon=True)
            thread.start()
            return {"job": dict(job)}

    def _open_port(self, device):
        if device == "simulated":
            return SimulatedUV82(delay=self.sim_delay)
        try:
            import serial
        except ImportError:
            raise CloneError(NO_PYSERIAL)
        try:
            return serial.Serial(device, BAUD, bytesize=serial.EIGHTBITS, parity=serial.PARITY_NONE,
                                 stopbits=serial.STOPBITS_ONE, timeout=1, write_timeout=2)
        except (OSError, ValueError, serial.SerialException) as exc:
            raise CloneError("Could not open the programming cable %s (%s)."
                             % (device, getattr(exc, "strerror", None) or exc))

    def _progress(self, job, done, total):
        with self.lock:
            job["done"], job["total"] = done, total
            job["message"] = "Reading block %d of %d." % (done, total)

    def _run_download(self, job, device):
        port = None
        try:
            port = self._open_port(device)
            image = download_image(port, progress=lambda done, total: self._progress(job, done, total))
            backup_id, meta = self._save_backup(image)
        except CloneError as exc:
            log.error("Download from %s failed: %s", device, exc)
            self._end_job(job, "failed", str(exc))
            return
        except ForbiddenBytes as exc:
            log.error("Download from %s stopped: %s", device, exc)
            self._end_job(job, "failed", "The download stopped because of an internal error. Try again.")
            return
        except Exception as exc:  # noqa: BLE001 - serial errors, disk errors
            log.error("Download from %s failed (%s): %s", device, type(exc).__name__, exc)
            self._end_job(job, "failed", "The connection to the radio was lost or the backup could not be saved. "
                                         "Check the cable and try again.")
            return
        finally:
            if port is not None:
                try:
                    port.close()
                except Exception:  # noqa: BLE001
                    pass
        with self.lock:
            job["backup_id"] = backup_id
        log.info("Saved handheld backup %s.", backup_id)
        self._end_job(job, "done", None, "Saved a backup with %d channels." % meta["channel_count"])

    def _end_job(self, job, state, error, message=None):
        with self.lock:
            job["state"], job["error"] = state, error
            job["message"] = message if message is not None else "The download failed."

    # Backups

    def _backup_ids(self):
        ids = []
        try:
            for path in self.backups_dir.glob("*.json"):
                if BACKUP_ID_RE.match(path.stem):
                    ids.append(path.stem)
        except OSError:
            pass
        return ids

    def _save_backup(self, image):
        decoded = decode_image(image)
        now = time.localtime()
        base = time.strftime("%Y%m%d-%H%M%S", now)
        with self.lock:
            backup_id = base
            for number in range(2, 1000):
                if not (self.backups_dir / (backup_id + ".img")).exists() and \
                        not (self.backups_dir / (backup_id + ".json")).exists():
                    break
                backup_id = "%s-%d" % (base, number)
            else:
                raise RuntimeError("No free backup id.")
            meta = {"id": backup_id, "created": time.strftime("%Y-%m-%dT%H:%M:%S", now), "radio": "uv82",
                    "label": RADIO_LABELS["uv82"], "firmware": decoded["firmware"],
                    "known_model": decoded["known_model"], "channel_count": len(decoded["channels"]),
                    "size": len(image), "complete": decoded["complete"]}
            self._write_file(self.backups_dir / (backup_id + ".img"), image, self.backups_dir)
            self._write_json(self.backups_dir / (backup_id + ".json"), meta, self.backups_dir)
        return backup_id, meta

    def _read_meta(self, backup_id):
        try:
            meta = json.loads((self.backups_dir / (backup_id + ".json")).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            log.error("Could not read the metadata of backup %s: %s", backup_id, exc)
            return None
        if not isinstance(meta, dict):
            return None
        meta["id"] = backup_id
        if "complete" not in meta:
            # Metadata written before full backups: the image size tells.
            try:
                meta["complete"] = (self.backups_dir / (backup_id + ".img")).stat().st_size == IMAGE_SIZE
            except OSError:
                meta["complete"] = False
        return meta

    def list_backups(self):
        backups = []
        for backup_id in sorted(self._backup_ids(), key=_backup_sort_key, reverse=True):
            meta = self._read_meta(backup_id)
            if meta is not None:
                backups.append(meta)
        return {"backups": backups}

    def _load_backup(self, backup_id):
        """Return (meta, decoded image) of one backup, or raise ApiError."""
        check_backup_id(backup_id)
        meta = self._read_meta(backup_id)
        if meta is None:
            raise ApiError(404, NOT_FOUND)
        try:
            image = (self.backups_dir / (backup_id + ".img")).read_bytes()
        except FileNotFoundError:
            raise ApiError(404, NOT_FOUND)
        try:
            decoded = decode_image(image)
        except ValueError:
            log.error("Backup %s has the wrong size.", backup_id)
            raise ApiError(500, "That backup file is damaged.")
        return meta, decoded

    def backup_channels(self, backup_id):
        meta, decoded = self._load_backup(backup_id)
        return {"backup": meta, "channels": decoded["channels"], "unreadable": decoded["unreadable"],
                "warning": decoded["warning"]}

    def backup_settings(self, backup_id):
        meta, decoded = self._load_backup(backup_id)
        return {"backup": meta, "complete": decoded["complete"], "settings": decoded["settings"],
                "note": None if decoded["complete"] else LEGACY_NOTE}

    def delete_backup(self, body):
        check_body(body, ("id",))
        backup_id = check_backup_id(body.get("id"))
        with self.lock:
            found = False
            for suffix in (".img", ".json"):
                try:
                    (self.backups_dir / (backup_id + suffix)).unlink()
                    found = True
                except FileNotFoundError:
                    pass
            if not found:
                raise ApiError(404, NOT_FOUND)
        log.info("Deleted handheld backup %s.", backup_id)
        return {"deleted": backup_id}


# HTTP API

GET_ROUTES = ("/status", "/job", "/backups", "/backups/channels", "/backups/settings")
POST_ROUTES = ("/settings", "/download", "/backups/delete")


class HandheldHandler(BaseHTTPRequestHandler):
    server_version = "PipBoyHandheld/1"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _read_json(self):
        if self.headers.get("Transfer-Encoding"):
            raise ApiError(411, "A Content-Length header is required.")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "Bad Content-Length header.")
        if length < 0:
            raise ApiError(400, "Bad Content-Length header.")
        if length > MAX_BODY:
            if length <= 8 * MAX_BODY:
                self.rfile.read(length)
            raise ApiError(413, "The request body is too large.")
        raw = self.rfile.read(length) if length else b""
        if not raw.strip():
            return {}
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "The request body is not valid JSON.")
        if not isinstance(body, dict):
            raise ApiError(400, "Request body must be a JSON object.")
        return body

    def _dispatch(self, method):
        service = self.server.service
        url = urlsplit(self.path)
        path = url.path.rstrip("/") or "/"
        # The service answers with and without the /api/handheld prefix.
        if path.startswith(API_PREFIX + "/"):
            path = path[len(API_PREFIX):]
        query = parse_qs(url.query, keep_blank_values=True)
        try:
            status, payload = self._route(service, method, path, query)
        except ApiError as exc:
            status, payload = exc.status, {"error": exc.message}
        except Exception as exc:  # noqa: BLE001
            log.error("Request failed (%s).", type(exc).__name__)
            status, payload = 500, {"error": "The handheld radio service hit an internal error."}
        self._send(status, payload)

    def _route(self, service, method, path, query):
        if path not in GET_ROUTES and path not in POST_ROUTES:
            raise ApiError(404, "Not found.")
        if path not in (GET_ROUTES if method == "GET" else POST_ROUTES):
            raise ApiError(405, "Method not allowed.")
        if method == "GET":
            if path == "/status":
                return 200, service.status()
            if path == "/job":
                return 200, service.get_job()
            if path == "/backups":
                return 200, service.list_backups()
            if path == "/backups/settings":
                return 200, service.backup_settings((query.get("id") or [""])[0])
            return 200, service.backup_channels((query.get("id") or [""])[0])
        body = self._read_json()
        if path == "/settings":
            return 200, service.update_settings(body)
        if path == "/download":
            return 202, service.start_download(body)
        return 200, service.delete_backup(body)

    def _send(self, status, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if status == 413:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)


def make_server(service, host, port):
    host = "127.0.0.1" if host == "localhost" else host
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    server_class = type("HandheldServer", (ThreadingHTTPServer,), {"address_family": family, "daemon_threads": True})
    server = server_class((host, port), HandheldHandler)
    server.service = service
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="PipBoy-Cache handheld radio (Baofeng UV-82) service, read only.")
    parser.add_argument("--data-dir", default=os.environ.get("PREPPERCACHE_DATA_ROOT") or "/srv/preppercache/data")
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8098)
    parser.add_argument("--simulate", action="store_true", help="use a simulated UV-82 instead of the cable")
    parser.add_argument("--sim-delay", type=float, default=0.03, metavar="SECONDS",
                        help="with --simulate: seconds the simulated radio waits per block")
    parser.add_argument("--dev-root", default="/dev", help="for tests: the folder used as /dev")
    parser.add_argument("--sys-root", default="/sys", help="for tests: the folder used as /sys")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    if not is_loopback(args.listen):
        print("pipboy-handheld: --listen must be a loopback address (127.x.x.x, ::1 or localhost).", file=sys.stderr)
        return 2
    if not 0 <= args.port <= 65535:
        print("pipboy-handheld: --port must be from 1 to 65535.", file=sys.stderr)
        return 2
    if not 0 <= args.sim_delay <= 5:
        print("pipboy-handheld: --sim-delay must be from 0 to 5 seconds.", file=sys.stderr)
        return 2
    service = HandheldService(args.data_dir, simulate=args.simulate, sim_delay=args.sim_delay,
                              dev_root=args.dev_root, sys_root=args.sys_root)
    server = make_server(service, args.listen, args.port)

    def on_term(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, on_term)
    log.info("Handheld service listening on %s:%d%s.", args.listen, server.server_address[1],
             " (simulation)" if args.simulate else "")
    try:
        server.serve_forever(poll_interval=0.1)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        log.info("Handheld service stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
