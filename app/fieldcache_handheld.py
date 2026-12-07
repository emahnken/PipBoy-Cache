#!/usr/bin/env python3
# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Handheld radio service (Baofeng UV-82): reads the radio's memory through its USB programming cable, keeps backups and
# channel templates, writes a template back (channel memory and names only), allowlisted bytes only, local JSON API
# (docs/handheld.md). Phase 6a also reads a Baofeng DM-32UV through the same cable (docs/dm32.md); phase 6b writes its
# analog channels and zones (DM-32UV templates, restoring a DM-32UV backup), rewriting live channel and zone pages only.
# Phase 7 changes radio settings on both radios, digital channels, talk groups and radio IDs in DM-32UV templates, and
# adds many channels to a template at once.

import argparse
import csv
import io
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
from collections import namedtuple
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import request as urlrequest
from urllib.parse import parse_qs, urlsplit

# fieldcache_dm32 and fieldcache_uv82_settings live next to this file; this works however the service is started.
_APP_DIR = str(Path(__file__).resolve().parent)
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)
import fieldcache_dm32  # noqa: E402
import fieldcache_uv82_settings  # noqa: E402

log =logging.getLogger("fieldcache-handheld")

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
# Phase 5b: the only addresses ever written, 16 bytes each: channel memory (radio 0x0000-0x07FF) and names
# (radio 0x1000-0x17FF). Settings, VFOs, DTMF codes, calibration and band limits are never written.
WRITE_ADDRESSES = tuple(range(0x0000, 0x0800, SMALL_BLOCK_SIZE)) + tuple(range(0x1000, 0x1800, SMALL_BLOCK_SIZE))
WRITE_SET = frozenset(WRITE_ADDRESSES)
# Phase 7: a settings write sends only these 16-byte blocks (docs/handheld.md, UV-82 settings).
SETTINGS_ADDRESSES = fieldcache_uv82_settings.SETTINGS_ADDRESSES
SETTINGS_SET = frozenset(SETTINGS_ADDRESSES)
WRITE_BLOCK = 4 + SMALL_BLOCK_SIZE
TONES = (
    67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5, 107.2, 110.9, 114.8, 118.8,
    123.0, 127.3, 131.8, 136.5, 141.3, 146.2, 151.4, 156.7, 159.8, 162.2, 165.5, 167.9, 171.3, 173.8, 177.3, 179.9,
    183.5, 186.2, 189.9, 192.8, 196.6, 199.5, 203.5, 206.5, 210.7, 218.1, 225.7, 229.1, 233.6, 241.8, 250.3, 254.1,
)
MAX_TEMPLATES = 50
WRITE_PAUSE = 3.0
POWER_LEVELS = {0: ("High", 4.0), 1: ("Low", 1.0)}
RADIOS = [{"id": "uv82", "label": "Baofeng UV-82"}, {"id": "dm32", "label": "Baofeng DM-32UV"}]
RADIO_LABELS = {radio["id"]: radio["label"] for radio in RADIOS}

BAUD = 9600
MAX_BODY = 131072
MAX_PATH = 200
MAX_BACKUPS = 100
SERIAL_RE = re.compile(r"^/dev/[A-Za-z0-9._/:+-]+$")
BACKUP_ID_RE = re.compile(r"^\d{8}-\d{6}(-\d{1,3})?$")
DEFAULT_SETTINGS = {"serial_port": "auto", "radio": "uv82", "license": "none"}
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
DOWNLOAD_LOST = ("The connection to the radio was lost or the backup could not be saved. Check the cable and try "
                 "again.")
BAD_RADIO = "The radio must be uv82 (Baofeng UV-82) or dm32 (Baofeng DM-32UV)."

# Phase 6a: reading the DM-32UV (docs/handheld.md, Phase 6a; protocol in docs/dm32.md)
DM32_BAUD = 115200
DM32_READ_TIMEOUT = 5
DM32_WRITE_TIMEOUT = 2
DM32_RETRY_PAUSE = 0.4
DM32_PAGES = 200  # the page scan of a real DM-32UV; the job starts with this total
DM32_INTERNAL = "The download stopped because of an internal error. Nothing more was sent."
FROM_UV82 = "That backup is from the Baofeng UV-82."
FROM_DM32 = "That backup is from the Baofeng DM-32UV."

# Phase 5b sentences (docs/handheld.md, Phase 5b)
TEMPLATE_ID_RE = re.compile(r"^t\d{8}-\d{6}(-\d{1,3})?$")
TEMPLATE_NOT_FOUND = "That template was not found."
TEMPLATE_DAMAGED = "That template file is damaged."
TEMPLATE_NAME = "Give the template a name of 1 to 40 characters."
TOO_MANY_TEMPLATES = "There are already %d templates. Delete some first." % MAX_TEMPLATES
BAD_LOCATION = "Choose a channel location from 0 to 127."
EMPTY_LOCATION = "Channel location %d is empty."
MAX_TEMPLATE_NAME = 40
WRITE_BUSY = "A write to the radio is running."
NO_ROOM = "Writing makes two backups. Delete some backups first."
WRITE_REFUSED = "The radio refused the write at address 0x%04X."
WRITE_UNKNOWN_FIRMWARE = ("Field Cache writes only to radios with known UV-82 firmware. This radio reported firmware "
                          "%s. Nothing was written.")
WRITE_SAME = "The radio already matches this template. Nothing was written."
WRITE_READBACK_FAILED = ("The channels were written, but reading the radio back did not work. Turn the radio off and on, "
                         "then select Read from radio to check them.")
WRITE_DIFFERENT = ("Reading the radio back found differences at channel locations %s. The backup made before writing "
                   "is %s.")
WRITE_MATCHED = "Changed %d of 128 channel locations. Reading the radio back matched the template."
WRITE_INTERNAL = "The write stopped because of an internal error. Nothing more was sent."
WRITE_LOST = "The connection to the radio was lost. The backup made before writing is %s."
NOTE_BEFORE = "Before writing %s"
NOTE_AFTER = "After writing %s"
READBACK_TRIES = 3
READBACK_RETRY = 2.0
SIM_PAUSE = 0.1
TX_WARNING = ("Transmits on %s MHz, outside the amateur 2 m and 70 cm bands. Transmit only where you are licensed "
              "to.")

# Phase 5c (docs/handheld.md, Phase 5c: rules check)
LICENSES = ("none", "amateur")
BAD_LICENSE = "The license must be none or amateur."
RECEIVE_ONLY_LOCATIONS = "Choose the channels to make receive only."
# (low, high) Hz of the amateur 2 m phone segment and the 70 cm band, inclusive
AMATEUR_SEGMENTS = ((144100000, 148000000), (420000000, 450000000))
CW_SEGMENT = (144000000, 144100000)  # low inclusive, high exclusive
FRS_GMRS = ((462550000, 462725000), (467550000, 467725000))
MURS = (151820000, 151880000, 151940000, 154570000, 154600000)
NOAA = (162400000, 162550000)
MARINE = (156000000, 162025000)
RULE_MARGIN = {"FM": 8000, "NFM": 6000}
RULE_REASONS = {
    "cw_segment": "144.000-144.100 MHz is for CW (Morse code) only; FM voice is not allowed there.",
    "no_license": "Transmitting on amateur frequencies needs an amateur radio license (Technician or higher).",
    "band_edge": ("Too close to the edge of the amateur band: an FM signal here spills outside it. Keep the transmit "
                  "frequency at least 8 kHz (FM) or 6 kHz (NFM) inside the band."),
    "frs_gmrs": ("FRS and GMRS need a radio certified for those services (FCC Part 95). The UV-82 is not certified for "
                 "them."),
    "murs": "MURS needs a radio certified for MURS (FCC Part 95). The UV-82 is not certified for it.",
    "noaa": "NOAA Weather Radio is a broadcast service: listen only.",
    "marine": "Marine VHF needs a radio certified for marine use.",
    "not_amateur": ("Outside the amateur bands. Transmitting here needs a license for that frequency (for example "
                    "business, public safety or government) and a radio certified for it."),
}

# Phase 5d (docs/handheld.md, Phase 5d: export a template for the DM-32)
DM32_HEADER = (
    "No.", "Channel Name", "Channel Type", "RX Frequency[MHz]", "TX Frequency[MHz]", "Power", "Band Width",
    "Scan List", "TX Admit", "Emergency System", "Squelch Level", "APRS Report Type", "Forbid TX", "APRS Receive",
    "Forbid Talkaround", "Auto Scan", "Lone Work", "Emergency Indicator", "Emergency ACK", "Analog APRS PTT Mode",
    "Digital APRS PTT Mode", "TX Contact", "RX Group List", "Color Code", "Time Slot", "Encryption", "Encryption ID",
    "APRS Report Channel", "Direct Dual Mode", "Private Confirm", "Short Data Confirm", "DMR ID", "CTC/DCS Decode",
    "CTC/DCS Encode", "Scramble", "RX Squelch Mode", "Signaling Type", "PTT ID", "VOX Function", "PTT ID Display",
)
DM32_BANDS = ((136000000, 174000000), (400000000, 480000000))
DM32_FIXED = {
    "Channel Type": "Analog", "Scan List": "None", "TX Admit": "Allow TX", "Emergency System": "None",
    "Squelch Level": "3", "APRS Report Type": "Off", "APRS Receive": "0", "Forbid Talkaround": "0", "Auto Scan": "0",
    "Lone Work": "0", "Emergency Indicator": "0", "Emergency ACK": "0", "Analog APRS PTT Mode": "0",
    "Digital APRS PTT Mode": "0", "TX Contact": "None", "RX Group List": "None", "Color Code": "0",
    "Time Slot": "Slot 1", "Encryption": "0", "Encryption ID": "None", "APRS Report Channel": "1",
    "Direct Dual Mode": "0", "Private Confirm": "0", "Short Data Confirm": "0", "DMR ID": "None", "Scramble": "None",
    "RX Squelch Mode": "Carrier/CTC", "Signaling Type": "None", "PTT ID": "OFF", "VOX Function": "0",
    "PTT ID Display": "0",
}
DM32_MAX_CHANNEL = 4000
DM32_SKIP = "Outside the DM-32's bands (136-174 and 400-480 MHz)."
DM32_TX_OUT = "Transmit frequency outside the DM-32's bands; exported as receive only."
DM32_RULES = "Breaks the rules check (%s); exported as receive only."
DM32_BAD_START = "The first channel number must be from 1 to 4000."
DM32_PAST_END = "The channels would go past channel 4000. Choose a lower first channel number."
DM32_BAD_FORBID = "Forbid must be 1 or 0."
DM32_EMPTY = "This template has no channels the DM-32 can use."

# Phase 6b: writing to the DM-32UV (docs/handheld.md, Phase 6b; protocol and editing rules in docs/dm32.md)
DM32_CONTEXT_IDS = (0x43,)  # kept read only in a template: TX contacts of channels 2048 and up
# Templates made before phase 7 also kept TX contacts, talk groups and radio IDs read only.
DM32_OLD_CONTEXT_IDS = (0x42, 0x43, 0x44, 0x67)
DM32_CONTACT_IDS = (0x0B, 0x42, 0x44, 0x67)  # a template with these pages can change talk groups and radio IDs
DM32_NEEDED_IDS = (0x12, 0x5C)  # channel and zone memory
DM32_ZONE_SIZE = 64
DM32_ZONE_NAME = 10
DM32_TONE_NONE = "None"
BACKUP_DAMAGED = "That backup file is damaged."
TEMPLATE_FOR = "This template is for the %s. Choose it under Radio first."
NO_CHANNEL_MEMORY = "This backup does not have the radio's channel and zone memory. Read the radio again."
BAD_NUMBER = "Choose a channel number from 1 to 4000."
BAD_ZONE = "Choose a zone from the list."
ZONE_ONLY_NEW = "A zone can be chosen only for a new channel."
MOVE_UV82_ONLY = "Moving channels works only in UV-82 templates."
EXPORT_UV82_ONLY = "Exporting works only for UV-82 templates."
IMPORT_TO_DM32 = "Add channels to a DM-32UV template."
IMPORT_FROM_UV82 = "Choose a UV-82 template to add from."
IMPORT_EMPTY = "That template has no channels the DM-32 can use."
IMPORT_NO_ROOM = "Only %d more channels fit in this DM-32UV template; %d would be added."
IMPORT_NO_ZONE_ROOM = "There is no room for another zone in this DM-32UV template."
IMPORT_ZONE_DEFAULT = "Imported"
RESTORE_UV82 = "Restoring works with DM-32UV backups. For a UV-82 backup, make a template from it and write that."
BACKUP_FOR = "This backup is from the %s. Choose it under Radio first."
RESTORE_RADIO = BACKUP_FOR % "Baofeng DM-32UV"
DM32_WRITE_FIRMWARE = ("Field Cache writes only to DM-32UV radios with tested firmware (DM32.NRFB.01.050 or "
                       "DM32.01.01.046). This radio reported firmware %s. Nothing was written.")
DM32_WRITE_MISSING = "The radio does not have the memory pages %s that this %s uses. Nothing was written."
DM32_WRITE_SAME = "The radio already matches this %s. Nothing was written."
DM32_READBACK_FAILED = ("The changes were written, but reading the radio back did not work. Turn the radio off and "
                        "on, then select Read from radio to check them.")
DM32_WRITE_DIFFERENT = ("Reading the radio back found differences in memory pages %s. The backup made before writing "
                        "is %s.")
DM32_WRITE_MATCHED = "Wrote %d memory pages. Reading the radio back matched the %s."
BEFORE_BACKUP = " The backup made before writing is %s."
NOTE_BEFORE_RESTORE = "Before restoring %s"
NOTE_AFTER_RESTORE = "After restoring %s"
READ_TITLE = "Reading the radio"
WRITE_TITLE = "Writing %s"
RESTORE_TITLE = "Restoring backup %s"
WRITE_KINDS = ("write", "restore", "settings")
RULE_REASONS_DM32 = dict(RULE_REASONS, frs_gmrs=(
    "FRS and GMRS need a radio certified for those services (FCC Part 95). The DM-32UV is not certified for them."),
    murs="MURS needs a radio certified for MURS (FCC Part 95). The DM-32UV is not certified for it.")

# Phase 7: radio settings, digital channels, adding many channels (docs/handheld.md, Phase 7)
NO_SETTINGS_MEMORY = "This backup does not have the radio's settings memory. Read the radio again."
SETTINGS_TITLE = "Changing radio settings"
NOTE_BEFORE_SETTINGS = "Before changing settings"
NOTE_AFTER_SETTINGS = "After changing settings"
SETTINGS_SAME = "The radio already has these settings. Nothing was written."
SETTINGS_MISSING = "The radio does not have the memory pages %s that these settings use. Nothing was written."
SETTINGS_DIFFERENT = "Reading the radio back found differences in the settings. The backup made before writing is %s."
SETTINGS_MATCHED = "Changed %d settings. Reading the radio back matched."
SETTINGS_MATCHED_ONE = "Changed 1 setting. Reading the radio back matched."
DMR_ID_WARNING = "Set your own DMR ID under Radio IDs before transmitting on this channel."
OWN_DMR_ID = 1000000  # DMR IDs below this are not a person's own ID
TALK_GROUPS_DM32_ONLY = "Talk groups are only on the DM-32UV."
RADIO_IDS_DM32_ONLY = "Radio IDs are only on the DM-32UV."
MAX_ADD = 200
ADD_COUNT = "Choose 1 to 200 channels to add."
ZONES_DM32_ONLY = "Zones are only on the DM-32UV."
ADD_NO_ROOM = "Only %d more channels fit in this template; %d would be added."
ADD_CHANNEL_ERROR = "Channel %d: %s"
ADD_ZONE_DEFAULT = "Repeaters"


# What differs between the write jobs of one radio (template, restore and settings writes).
# UV-82: notes (before, after); apply(before) -> target image; addresses compared and written; count(written) -> the
# job's written; same, readback_failed sentences; different(addresses, before id) and matched(before, target, written)
# -> sentences.
UV82Plan = namedtuple("UV82Plan", "notes apply addresses count same readback_failed different matched")
# DM-32UV: notes; ids that must be live; target(live pages) -> {id: page}; missing(ids), different(ids, before id) and
# matched(changed ids, live pages, target) -> sentences; same sentence.
DM32Plan = namedtuple("DM32Plan", "notes ids target missing same different matched")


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
    # Phase 5b: one 16-byte write to channel memory or names, header and data together; phase 7 adds the settings
    # blocks.
    if len(data) == WRITE_BLOCK and data[0] == 0x58 and data[3] == SMALL_BLOCK_SIZE and \
            (data[1] << 8 | data[2]) in WRITE_SET | SETTINGS_SET:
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
    return _clone_read(port, progress, sleep)


def _block(image, addr):
    """The 16 bytes of the block at radio address addr in an image."""
    offset = fieldcache_uv82_settings.block_offset(addr)
    return image[offset:offset + SMALL_BLOCK_SIZE]


def _different_blocks(image, other, addresses):
    """The addresses whose 16-byte blocks differ between two images, in the order given."""
    return [addr for addr in addresses if _block(image, addr) != _block(other, addr)]


def write_image(port, make_target, progress=None, sleep=time.sleep, addresses=WRITE_ADDRESSES):
    """Read the radio, then write the blocks at addresses (channel memory and names, or the settings blocks) that
    differ from make_target(before), in the same session (docs/handheld.md, Write protocol). Returns (before, target,
    written addresses)."""
    before = _clone_read(port, (lambda done, total: progress("before", done, total)) if progress else None, sleep)
    target = bytes(make_target(before))
    if len(target) != IMAGE_SIZE:
        raise ValueError("The image to write must be %d bytes, not %d." % (IMAGE_SIZE, len(target)))
    written = _different_blocks(before, target, addresses)
    if not written:
        return before, target, written
    # The radio's answer to the last block's ACK: ACK or nothing are both fine.
    if _read(port, 1) not in (b"", bytes([ACK])):
        raise CloneError(WRITE_REFUSED % written[0])
    for done, addr in enumerate(written, 1):
        _send(port, bytes([0x58, addr >> 8, addr & 0xFF, SMALL_BLOCK_SIZE]) + _block(target, addr))
        sleep(0.05)
        if _read(port, 1) != bytes([ACK]):
            raise CloneError(WRITE_REFUSED % addr)
        if progress:
            progress("write", done, len(written))
    return before, target, written


def _clone_read(port, progress, sleep):
    """The read protocol, steps 1-7: handshake and every block. Calls progress(done, total) after each block."""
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


# Encoding a channel (phase 5b; docs/handheld.md, Encoding a channel)

class ChannelError(ValueError):
    """A channel that cannot be encoded; str() is the sentence shown to the user."""


NAME_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 !@#$%^&*()+-=[]:\";'<>?,./")
FREQ_RE = re.compile(r"[0-9]{1,3}(\.[0-9]{1,6})?")
DUPLEXES = ("", "+", "-", "split", "off")
TONE_MODES = ("", "Tone", "TSQL", "DTCS", "Cross")
POLARITIES = ("NN", "NR", "RN", "RR")
CROSS_MODES = ("Tone->Tone", "Tone->DTCS", "DTCS->Tone", "DTCS->DTCS", "->Tone", "->DTCS", "Tone->", "DTCS->")
CHANNEL_DEFAULTS = {
    "name": "", "rx_mhz": None, "duplex": "", "offset_mhz": "0", "tx_mhz": None, "tone_mode": "", "rtone": 88.5,
    "ctone": 88.5, "dtcs": 23, "rx_dtcs": 23, "dtcs_polarity": "NN", "cross_mode": "Tone->Tone", "power": "High",
    "mode": "FM", "scan": True, "bcl": False,
}
BANDS = ((136000000, 174000000), (400000000, 520000000))
AMATEUR_BANDS = ((144000000, 148000000), (420000000, 450000000))
STEPS_HZ = (2500, 6250)
TONE_MATCH = 0.05

E_NAME = "A channel name can have up to 7 letters, digits, spaces or these symbols: !@#$%^&*()+-=[]:\";'<>?,./"
E_RX = "Enter the receive frequency in MHz, for example 146.520."
E_OFFSET = "Enter the offset in MHz, for example 0.600."
E_TX = "Enter the transmit frequency in MHz, for example 146.520."
E_STEP = "Frequencies must be a multiple of 2.5 kHz or 6.25 kHz."
E_RX_BAND = "The receive frequency must be from 136 to 174 MHz or from 400 to 520 MHz."
E_TX_BAND = "The transmit frequency must be from 136 to 174 MHz or from 400 to 520 MHz."
E_DUPLEX = "Choose a duplex: none, +, -, split or off."
E_TONE_MODE = "Choose a tone mode: none, Tone, TSQL, DTCS or Cross."
E_TONE = "Choose a CTCSS tone from the list."
E_DTCS = "Choose a DTCS code from the list."
E_POLARITY = "DTCS polarity must be NN, NR, RN or RR."
E_CROSS = "Choose a cross mode from the list."
E_POWER = "Power must be High or Low."
E_MODE = "Mode must be FM or NFM."
E_BOOL = "Scan and busy channel lockout must be true or false."


def _freq_hz(value):
    """A frequency string ("146.52") as integer Hz, or None when it is not one (numbers are refused)."""
    if not isinstance(value, str) or not FREQ_RE.fullmatch(value):
        return None
    whole, _, fraction = value.partition(".")
    return int(whole) * 1000000 + int((fraction + "000000")[:6])


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _ctcss_value(value):
    """The stored value of a CTCSS tone (round(Hz * 10) of the listed tone), or None when it is not listed."""
    if not _is_number(value):
        return None
    for tone in TONES:
        if abs(value - tone) <= TONE_MATCH + 1e-9:
            return round(tone * 10)
    return None


def _in_bands(hz, bands=BANDS):
    return any(low <= hz <= high for low, high in bands)


def _choice(value, options):
    return isinstance(value, str) and value in options


def encode_channel(fields, old=None):
    """The 32-byte record (16-byte channel record, then 16-byte name record) for a channel's fields, or raise
    ChannelError with the first problem. old is the location's current 32 bytes or None."""
    if not isinstance(fields, dict):
        raise ChannelError(E_RX)
    unknown = sorted(str(key) for key in fields if key not in CHANNEL_DEFAULTS)
    if unknown:
        raise ChannelError("Unknown channel field: %s." % unknown[0][:64])
    f = dict(CHANNEL_DEFAULTS)
    f.update(fields)

    name = f["name"]
    if not isinstance(name, str):
        raise ChannelError(E_NAME)
    name = name.upper().rstrip(" ")
    if len(name) > NAME_LENGTH or any(char not in NAME_CHARS for char in name):
        raise ChannelError(E_NAME)
    rx = _freq_hz(f["rx_mhz"])
    if rx is None:
        raise ChannelError(E_RX)
    duplex = f["duplex"]
    if not _choice(duplex, DUPLEXES):
        raise ChannelError(E_DUPLEX)
    offset = _freq_hz(f["offset_mhz"])
    if offset is None or (duplex in ("+", "-") and offset == 0):
        raise ChannelError(E_OFFSET)
    given_tx = None
    if f["tx_mhz"] is not None:
        given_tx = _freq_hz(f["tx_mhz"])
        if given_tx is None:
            raise ChannelError(E_TX)
    elif duplex == "split":
        raise ChannelError(E_TX)
    tx = {"": rx, "+": rx + offset, "-": rx - offset, "split": given_tx, "off": None}[duplex]
    for hz in (rx, offset, given_tx, tx):
        if hz is not None and not any(hz % step == 0 for step in STEPS_HZ):
            raise ChannelError(E_STEP)
    if not _in_bands(rx):
        raise ChannelError(E_RX_BAND)
    if tx is not None and not _in_bands(tx):
        raise ChannelError(E_TX_BAND)

    tone_mode = f["tone_mode"]
    if not _choice(tone_mode, TONE_MODES):
        raise ChannelError(E_TONE_MODE)
    rtone, ctone = _ctcss_value(f["rtone"]), _ctcss_value(f["ctone"])
    if rtone is None or ctone is None:
        raise ChannelError(E_TONE)
    for key in ("dtcs", "rx_dtcs"):
        if not _is_number(f[key]) or f[key] not in DTCS_CODES:
            raise ChannelError(E_DTCS)
    polarity = f["dtcs_polarity"]
    if not _choice(polarity, POLARITIES):
        raise ChannelError(E_POLARITY)
    if not _choice(f["cross_mode"], CROSS_MODES):
        raise ChannelError(E_CROSS)
    if not _choice(f["power"], ("High", "Low")):
        raise ChannelError(E_POWER)
    if not _choice(f["mode"], ("FM", "NFM")):
        raise ChannelError(E_MODE)
    if not isinstance(f["scan"], bool) or not isinstance(f["bcl"], bool):
        raise ChannelError(E_BOOL)

    tx_dtcs = DTCS_CODES.index(f["dtcs"]) + (106 if polarity[0] == "R" else 1)
    rx_dtcs = DTCS_CODES.index(f["rx_dtcs"]) + (106 if polarity[1] == "R" else 1)
    if tone_mode == "Tone":
        tx_tone, rx_tone = rtone, 0
    elif tone_mode == "TSQL":
        tx_tone, rx_tone = ctone, ctone
    elif tone_mode == "DTCS":
        tx_tone = tx_dtcs
        rx_tone = DTCS_CODES.index(f["dtcs"]) + (106 if polarity[1] == "R" else 1)  # the same code both ways
    elif tone_mode == "Cross":
        left, right = f["cross_mode"].split("->")
        tx_tone = {"Tone": rtone, "DTCS": tx_dtcs, "": 0}[left]
        rx_tone = {"Tone": ctone, "DTCS": rx_dtcs, "": 0}[right]
    else:
        tx_tone, rx_tone = 0, 0

    record = bytearray(16)
    if old is not None and len(old) >= 32 and old[0] != 0xFF:
        record[12] = old[12] & 0x0F  # scode
        record[15] = old[15] & 0x03  # pttid
    record[0:4] = _encode_bcd(rx // 10)
    record[4:8] = b"\xff" * 4 if tx is None else _encode_bcd(tx // 10)
    record[8:10] = rx_tone.to_bytes(2, "little")
    record[10:12] = tx_tone.to_bytes(2, "little")
    record[14] = 1 if f["power"] == "Low" else 0
    record[15] |= (0x40 if f["mode"] == "FM" else 0) | (0x08 if f["bcl"] else 0) | (0x04 if f["scan"] else 0)
    tail = bytes(old[23:32]) if old is not None and len(old) >= 32 else b"\xff" * 9
    name_record = (name.encode("ascii") + b"\xff" * NAME_LENGTH)[:NAME_LENGTH] + tail
    return bytes(record) + name_record


def _short_mhz(hz):
    """Hz as MHz with 3 decimals, or more when needed (at most 5): 462.5625, 151.820."""
    fraction = ("%06d" % (hz % 1000000))[:5].rstrip("0")
    return "%d.%s" % (hz // 1000000, fraction.ljust(3, "0"))


def tx_warning(channel):
    """The transmit warning for a decoded channel, or None (receive only, or inside the amateur 2 m and 70 cm bands)."""
    hz = _freq_hz(channel.get("tx_mhz"))
    if hz is None or _in_bands(hz, AMATEUR_BANDS):
        return None
    return TX_WARNING % _short_mhz(hz)


def _rule(hz, mode, license):
    """The id of the first rule a transmit frequency (integer Hz) breaks, or None."""
    if CW_SEGMENT[0] <= hz < CW_SEGMENT[1]:
        return "cw_segment"
    for low, high in AMATEUR_SEGMENTS:
        if low <= hz <= high:
            if license != "amateur":
                return "no_license"
            margin = RULE_MARGIN.get(mode, RULE_MARGIN["FM"])
            return "band_edge" if hz - margin < low or hz + margin > high else None
    if _in_bands(hz, FRS_GMRS):
        return "frs_gmrs"
    if hz in MURS:
        return "murs"
    if NOAA[0] <= hz <= NOAA[1]:
        return "noaa"
    if MARINE[0] <= hz <= MARINE[1]:
        return "marine"
    return "not_amateur"


def check_rules(channels, license, radio="uv82"):
    """The issues of decoded channels for a license ("none" or "amateur"), in channel order. Receive-only channels
    (tx_mhz null) are skipped. Issue: {"location", "name", "tx_mhz", "rule", "reason"}. With radio "dm32" the
    reasons that name the radio name the DM-32UV."""
    reasons = RULE_REASONS_DM32 if radio == "dm32" else RULE_REASONS
    issues = []
    for channel in channels:
        tx_mhz = channel.get("tx_mhz")
        if tx_mhz is None:
            continue
        hz = _freq_hz(tx_mhz)
        rule = "not_amateur" if hz is None else _rule(hz, channel.get("mode"), license)
        if rule is not None:
            issues.append({"location": channel.get("location"), "name": channel.get("name"), "tx_mhz": tx_mhz,
                           "rule": rule, "reason": reasons[rule]})
    return issues


def dm32_rule_channels(channels):
    """The check_rules entries of decoded DM-32UV channels: every channel that is not receive only, its number as
    the location and its width as the mode."""
    return [{"location": channel["number"], "name": channel["name"], "tx_mhz": channel["tx_mhz"],
             "mode": "FM" if channel["bandwidth"] == "25 kHz" else "NFM"}
            for channel in channels if not channel["receive_only"]]


def dm32_tx_warning(channel, radio_ids=()):
    """The transmit warning of a decoded DM-32UV channel (None when it is receive only): the band sentence, and for a
    digital channel whose radio ID is missing or not a person's own DMR ID, the DMR ID sentence after it."""
    if channel["receive_only"]:
        return None
    warnings = [tx_warning(channel)]
    if channel.get("digital"):
        dmr_id = next((entry["id"] for entry in radio_ids if entry["index"] == channel.get("radio_id")), None)
        if dmr_id is None or dmr_id < OWN_DMR_ID:
            warnings.append(DMR_ID_WARNING)
    return " ".join(warning for warning in warnings if warning) or None


def _dm32_mhz(hz):
    """Integer Hz as MHz with exactly 5 decimals: 146.52000, 462.56250."""
    return "%d.%05d" % (hz // 1000000, hz % 1000000 // 10)


def _dm32_tone(kind, channel, ctcss_key, dtcs_key, polarity_index):
    """A DM-32 CTC/DCS value: None, a CTCSS tone with 1 decimal, or D + 3 digits + N (normal) or I (reversed)."""
    if kind == "Tone":
        value = channel.get(ctcss_key)
        return "None" if not _is_number(value) else "%.1f" % value
    if kind == "DTCS":
        code = channel.get(dtcs_key)
        if not _is_number(code):
            return "None"
        polarity = str(channel.get("dtcs_polarity") or "NN").ljust(2, "N")[polarity_index]
        return "D%03d%s" % (code, "I" if polarity == "R" else "N")
    return "None"


def _dm32_tones(channel):
    """(encode, decode) DM-32 tone values of a channel JSON."""
    mode = channel.get("tone_mode") or ""
    if mode == "Tone":
        sides = ("Tone", "")
    elif mode == "TSQL":
        return (_dm32_tone("Tone", channel, "ctone", None, 0),) * 2
    elif mode == "DTCS":
        sides = ("DTCS", "DTCS")
    elif mode == "Cross":
        left, _, right = str(channel.get("cross_mode") or "").partition("->")
        sides = (left, right)
    else:
        sides = ("", "")
    return (_dm32_tone(sides[0], channel, "rtone", "dtcs", 0), _dm32_tone(sides[1], channel, "ctone", "rx_dtcs", 1))


def dm32_csv(channels, start=1, forbid_rules=True, license="none"):
    """A DM-32 CPS channel CSV of decoded channels (analog channels): (text, count, skipped, changes)."""
    issues = {}
    for issue in check_rules(channels, license):
        issues.setdefault(issue["location"], issue)
    out = io.StringIO(newline="")
    writer = csv.writer(out, quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    writer.writerow(DM32_HEADER)
    count, skipped, changes = 0, [], []
    for channel in channels:
        location, name = channel.get("location"), channel.get("name") or ""
        rx = _freq_hz(channel.get("rx_mhz"))
        if rx is None or not _in_bands(rx, DM32_BANDS):
            skipped.append({"location": location, "name": name, "reason": DM32_SKIP})
            continue
        tx = _freq_hz(channel.get("tx_mhz"))
        forbid, change = tx is None, None
        if tx is not None and not _in_bands(tx, DM32_BANDS):
            forbid, change, tx = True, DM32_TX_OUT, None
        elif tx is not None and forbid_rules and location in issues:
            forbid, change = True, DM32_RULES % issues[location]["reason"]
        if change:
            changes.append({"location": location, "name": name, "change": change})
        encode, decode = _dm32_tones(channel)
        row = dict(DM32_FIXED)
        row.update({
            "No.": str(start + count), "Channel Name": name or "CH%d" % location,
            "RX Frequency[MHz]": _dm32_mhz(rx), "TX Frequency[MHz]": _dm32_mhz(rx if tx is None else tx),
            "Power": "High" if channel.get("power") == "High" else "Low",
            "Band Width": "25KHz" if channel.get("mode") == "FM" else "12.5KHz", "Forbid TX": "1" if forbid else "0",
            "CTC/DCS Decode": decode, "CTC/DCS Encode": encode,
        })
        writer.writerow([row[column] for column in DM32_HEADER])
        count += 1
    return out.getvalue(), count, skipped, changes


def dm32_filename(name):
    """The export file name of a template name: lowercase a-z0-9 runs joined by -, at most 40, then -dm32.csv."""
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-")
    return (base or "template") + "-dm32.csv"


# Adding a UV-82 template's channels to a DM-32UV template (phase 6b; docs/handheld.md, Template API (phase 6b))


def dm32_import_fields(channels, license):
    """The DM-32UV channel fields of decoded UV-82 channels, by the phase 5d export rules: (fields list, skipped,
    changes). A channel that may break the rules, or transmits outside the DM-32's bands, becomes receive only."""
    issues = {}
    for issue in check_rules(channels, license):
        issues.setdefault(issue["location"], issue)
    fields, skipped, changes = [], [], []
    for channel in channels:
        location, name = channel["location"], channel["name"]
        rx = _freq_hz(channel["rx_mhz"])
        if rx is None or not _in_bands(rx, DM32_BANDS):
            skipped.append({"location": location, "name": name, "reason": DM32_SKIP})
            continue
        tx = _freq_hz(channel["tx_mhz"])
        receive_only, change = tx is None, None
        if tx is not None and not _in_bands(tx, DM32_BANDS):
            receive_only, change, tx = True, DM32_TX_OUT, None
        elif tx is not None and location in issues:
            receive_only, change = True, DM32_RULES % issues[location]["reason"]
        if change:
            changes.append({"location": location, "name": name, "change": change})
        encode, decode = _dm32_tones(channel)
        fields.append({
            "name": name or "CH%d" % location, "rx_mhz": _dm32_mhz(rx),
            "tx_mhz": None if tx is None else _dm32_mhz(tx),
            "receive_only": receive_only, "power": "High" if channel["power"] == "High" else "Low",
            "bandwidth": "25 kHz" if channel["mode"] == "FM" else "12.5 kHz", "scan": channel["scan"],
            "rx_tone": "" if decode == DM32_TONE_NONE else decode, "tx_tone": "" if encode == DM32_TONE_NONE else encode,
        })
    return fields, skipped, changes


def dm32_zone_names(template_name, count, default=IMPORT_ZONE_DEFAULT):
    """Names of the count zones an import makes: the template name in printable ASCII, cut to 10 characters
    (default when nothing is left); a second or third zone is that name cut to 8 plus " 2" or " 3"."""
    base = "".join(char for char in template_name if 0x20 <= ord(char) <= 0x7E).strip(" ")
    base = base[:DM32_ZONE_NAME].strip(" ") or default
    return [base] + ["%s %d" % (base[:DM32_ZONE_NAME - 2].strip(" "), k) for k in range(2, count + 1)]


def dm32_import(pages, fields, zone_names):
    """Add the channels in order, then zones of up to 64 of them; return (new pages, first number). Raises
    ChannelError (the input pages are never changed)."""
    numbers = []
    for channel in fields:
        pages, number = fieldcache_dm32.add_channel(pages, channel)
        numbers.append(number)
    return dm32_add_zones(pages, zone_names, numbers), numbers[0]


def dm32_add_zones(pages, zone_names, numbers):
    """New zones named zone_names holding numbers, up to 64 each, in order; returns the new pages (ChannelError)."""
    for k, name in enumerate(zone_names):
        pages, _ = fieldcache_dm32.add_zone(pages, name, numbers[k * DM32_ZONE_SIZE:(k + 1) * DM32_ZONE_SIZE])
    return pages


def dm32_talk_group_index(pages, fields):
    """Channel fields whose talk_group may be an object {"number", "name", "call_type"?}: that talk group is found or
    added (add_talk_group) and replaced by its index. Returns (pages, fields, whether a talk group was added)."""
    group = fields.get("talk_group") if isinstance(fields, dict) else None
    if not isinstance(group, dict):
        return pages, fields, False
    new, index = fieldcache_dm32.add_talk_group(pages, group.get("name"), group.get("number"),
                                            group.get("call_type", "Group Call"))
    added = new.get(fieldcache_dm32.ID_TALK_GROUPS) != pages.get(fieldcache_dm32.ID_TALK_GROUPS)
    return new, dict(fields, talk_group=index), added


def dm32_add_many(pages, channels, zone_names):
    """Add channels (check_fields fields; talk_group may be an object) in order, then put them in new zones. Returns
    (pages, numbers, talk groups added). A ChannelError names the channel: "Channel <i>: <sentence>"."""
    numbers, groups_added = [], 0
    for i, channel in enumerate(channels, 1):
        try:
            pages, fields, added = dm32_talk_group_index(pages, channel)
            pages, number = fieldcache_dm32.add_channel(pages, fields)
        except fieldcache_dm32.ChannelError as exc:
            raise fieldcache_dm32.ChannelError(ADD_CHANNEL_ERROR % (i, exc))
        numbers.append(number)
        groups_added += added
    return dm32_add_zones(pages, zone_names, numbers), numbers, groups_added


def apply_template(image, records):
    """A copy of image with every location's channel and name record replaced by records[location] (32 bytes), or
    16 FF bytes each when the location has no record. Nothing else changes."""
    image = bytearray(image)
    if len(image) not in (IMAGE_SIZE, LEGACY_IMAGE_SIZE):
        raise ValueError("A UV-82 image is %d bytes (or %d for an older backup)." % (IMAGE_SIZE, LEGACY_IMAGE_SIZE))
    for location in range(CHANNELS):
        record = records.get(location)
        record = bytes(record) if record is not None else b"\xff" * 32
        if len(record) != 32:
            raise ValueError("A template record is 32 bytes.")
        image[CHANNEL_OFFSET + 16 * location:CHANNEL_OFFSET + 16 * location + 16] = record[:16]
        image[NAME_OFFSET + 16 * location:NAME_OFFSET + 16 * location + 16] = record[16:]
    return bytes(image)


def records_from_image(image):
    """Every location whose channel record byte 0 is not FF, as {location: 32 bytes} (including unreadable ones)."""
    records = {}
    for location in range(CHANNELS):
        start = CHANNEL_OFFSET + 16 * location
        if image[start] != 0xFF:
            name_at = NAME_OFFSET + 16 * location
            records[location] = bytes(image[start:start + 16]) + bytes(image[name_at:name_at + 16])
    return records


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
    0x1828: b"FIELD  CACHE  ",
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
    """A fake UV-82 behind a port object (write, read, reset_input_buffer, close) that speaks the read protocol and
    accepts 16-byte writes to WRITE_ADDRESSES and SETTINGS_ADDRESSES."""

    def __init__(self, image=None, delay=0.0):
        image = seed_image() if image is None else bytes(image)
        if len(image) not in (IMAGE_SIZE, LEGACY_IMAGE_SIZE):
            raise ValueError("A UV-82 image is %d bytes (or %d for an older backup)." % (IMAGE_SIZE, LEGACY_IMAGE_SIZE))
        self.ident = image[0:IDENT_SIZE]
        self.image_ident = image[0:IDENT_SIZE]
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

    def image(self):
        """The radio's current memory as an IMAGE_SIZE image (ident, radio 0x0000-0x17FF, radio 0x1EC0-0x1FFF)."""
        with self.lock:
            return bytes(self.image_ident) + bytes(self.memory[0x0000:0x1800]) + bytes(self.memory[0x1EC0:0x2000])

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
            if not self.pending and byte == MAGIC_UV82[0]:
                # A new session: the radio left clone mode after the last one.
                self.state = "magic"
                self._step(byte)
                return
            self.pending.append(byte)
            if self.pending[0] == 0x58:
                if len(self.pending) == 4 and self.pending[3] != SMALL_BLOCK_SIZE:
                    self.pending.clear()
                if len(self.pending) < WRITE_BLOCK:
                    return
                block, self.pending = bytes(self.pending), bytearray()
                addr = block[1] << 8 | block[2]
                if addr in WRITE_SET or addr in SETTINGS_SET:
                    if self.delay:
                        time.sleep(self.delay)
                    with self.lock:
                        self.memory[addr:addr + SMALL_BLOCK_SIZE] = block[4:]
                    self._reply(bytes([ACK]))
                return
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
        if not isinstance(value, str) or value not in RADIO_LABELS:
            raise ApiError(400, BAD_RADIO)
    elif key == "license":
        if not isinstance(value, str) or value not in LICENSES:
            raise ApiError(400, BAD_LICENSE)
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


def check_template_id(value):
    """A template id, refused (404) before touching the disk unless it matches TEMPLATE_ID_RE."""
    if not isinstance(value, str) or not TEMPLATE_ID_RE.match(value):
        raise ApiError(404, TEMPLATE_NOT_FOUND)
    return value


def check_template_name(value):
    if not isinstance(value, str):
        raise ApiError(400, TEMPLATE_NAME)
    value = value.strip(" ")
    if not 1 <= len(value) <= MAX_TEMPLATE_NAME or any(ord(char) < 0x20 or 0x7F <= ord(char) < 0xA0 for char in value):
        raise ApiError(400, TEMPLATE_NAME)
    return value


def check_location(value):
    """A channel location: a JSON integer 0-127 (not a boolean, string or fraction)."""
    if type(value) is not int or not 0 <= value < CHANNELS:
        raise ApiError(400, BAD_LOCATION)
    return value


def check_number(value):
    """A DM-32UV channel number: a JSON integer 1-4000 (not null, a boolean, a string or a fraction)."""
    if type(value) is not int or not 1 <= value <= DM32_MAX_CHANNEL:
        raise ApiError(400, BAD_NUMBER)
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
            os.environ.get("FIELDCACHE_SIGINT_URL") or "http://127.0.0.1:8096"
        self.mesh_url = mesh_url if mesh_url is not None else os.environ.get("FIELDCACHE_MESH_URL") or "http://127.0.0.1:8095"
        self.handheld_dir = Path(data_dir) / "handheld"
        self.handheld_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(self.handheld_dir, 0o700)
        except OSError:
            pass
        self.backups_dir = self.handheld_dir / "backups"
        self.backups_dir.mkdir(mode=0o700, exist_ok=True)
        self.templates_dir = self.handheld_dir / "templates"
        self.templates_dir.mkdir(mode=0o700, exist_ok=True)
        try:
            os.chmod(self.templates_dir, 0o700)
        except OSError:
            pass
        self.settings_path = self.handheld_dir / "settings.json"
        self.lock = threading.RLock()
        self.settings = self.load_settings()
        self.job = None
        self._job_ids = 0
        # Simulate mode: one radio image for the service's lifetime, so downloads see what was written.
        self.sim_image = seed_image()
        # ... and one simulated DM-32UV, separate from the simulated UV-82; a write moves pages like the real radio. It
        # has settings and the contact index (phase 7).
        self.sim_dm32 = fieldcache_dm32.SimulatedDM32(fieldcache_dm32.seed_codeplug(extended=True), delay=sim_delay,
                                                  relocate=True)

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
                "simulate": self.simulate, "radio": self.settings["radio"], "license": self.settings["license"],
                "radios": [dict(radio) for radio in RADIOS], "job": dict(self.job) if self.job else None,
                "backups": len(self._backup_ids()), "devices": devices, "auto_device": auto_device,
                "auto_problem": auto_problem,
            }

    # Download

    def get_job(self):
        with self.lock:
            return {"job": dict(self.job) if self.job else None}

    def _check_busy(self):
        if self._busy():
            raise ApiError(409, WRITE_BUSY if self.job.get("kind") in WRITE_KINDS else BUSY)

    def _pick_device(self, scan):
        """The device to open now ("simulated" or a mapped path), or raise ApiError(400) with the reason."""
        if self.simulate:
            return "simulated"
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
        return device

    def _new_job(self, kind, message, template_id=None, total=len(READ_ADDRESSES), radio="uv82", title=READ_TITLE,
                 restore_backup_id=None):
        self._job_ids += 1
        self.job = {"id": self._job_ids, "kind": kind, "radio": radio, "title": title, "state": "running",
                    "stage": "before" if kind in WRITE_KINDS else None, "done": 0, "total": total, "message": message,
                    "error": None, "backup_id": None, "template_id": template_id,
                    "restore_backup_id": restore_backup_id, "before_backup_id": None, "after_backup_id": None,
                    "written": None, "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
        return self.job

    def start_download(self, body):
        check_body(body, ())
        scan = None if self.simulate else self.scan_devices()
        with self.lock:
            self._check_busy()
            if len(self._backup_ids()) >= MAX_BACKUPS:
                raise ApiError(400, TOO_MANY)
            device = self._pick_device(scan)
            if self.settings["radio"] == "dm32":
                job = self._new_job("read", "Reading block 0 of %d." % DM32_PAGES, total=DM32_PAGES, radio="dm32")
                target = self._run_dm32_download
            else:
                job = self._new_job("read", "Reading block 0 of %d." % len(READ_ADDRESSES))
                target = self._run_download
            thread = threading.Thread(target=target, args=(job, device), name="handheld-download", daemon=True)
            thread.start()
            return {"job": dict(job)}

    def _open_port(self, device, radio="uv82"):
        if device == "simulated":
            if radio == "dm32":
                return self.sim_dm32
            with self.lock:
                return SimulatedUV82(image=self.sim_image, delay=self.sim_delay)
        try:
            import serial
        except ImportError:
            raise CloneError(NO_PYSERIAL)
        if radio == "dm32":
            baud, timeout, write_timeout = DM32_BAUD, DM32_READ_TIMEOUT, DM32_WRITE_TIMEOUT
        else:
            baud, timeout, write_timeout = BAUD, 1, 2
        try:
            return serial.Serial(device, baud, bytesize=serial.EIGHTBITS, parity=serial.PARITY_NONE,
                                 stopbits=serial.STOPBITS_ONE, timeout=timeout, write_timeout=write_timeout)
        except (OSError, ValueError, serial.SerialException) as exc:
            raise CloneError("Could not open the programming cable %s (%s)."
                             % (device, getattr(exc, "strerror", None) or exc))

    def _close_port(self, port):
        """Close a port; a simulated radio's memory is kept for the next session."""
        if port is None:
            return
        if isinstance(port, SimulatedUV82):
            with self.lock:
                self.sim_image = port.image()
        try:
            port.close()
        except Exception:  # noqa: BLE001
            pass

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
            self._end_job(job, "failed", DOWNLOAD_LOST)
            return
        finally:
            self._close_port(port)
        with self.lock:
            job["backup_id"] = backup_id
        log.info("Saved handheld backup %s.", backup_id)
        self._end_job(job, "done", None, "Saved a backup with %d channels." % meta["channel_count"])

    def _read_dm32(self, job, device, progress=None, tries=2, pause=DM32_RETRY_PAUSE):
        """Read the DM-32UV's codeplug. A try that gets no answer is tried again (tries in all) after closing the
        port and waiting pause seconds (a DM-32UV sometimes ignores the first PSEARCH after the cable is plugged
        in). progress(done, total) defaults to the read job's "Reading block" messages."""
        if progress is None:
            def progress(done, total):
                self._progress(job, done, total)

        for attempt in range(1, tries + 1):
            port = None
            try:
                port = self._open_port(device, "dm32")
                return fieldcache_dm32.read_codeplug(port, progress)
            except fieldcache_dm32.DM32Error as exc:
                if attempt == tries or str(exc) != fieldcache_dm32.NO_ANSWER:
                    raise
                log.info("The DM-32UV on %s did not answer; trying again.", device)
            finally:
                self._close_port(port)
            time.sleep(pause)

    def _run_dm32_download(self, job, device):
        """The DM-32UV read job (read only: read_codeplug sends nothing but allowlisted commands)."""
        try:
            codeplug = self._read_dm32(job, device)
            backup_id, meta = self._save_dm32_backup(codeplug)
        except (CloneError, fieldcache_dm32.DM32Error) as exc:
            log.error("DM-32UV download from %s failed: %s", device, exc)
            self._end_job(job, "failed", str(exc))
            return
        except fieldcache_dm32.ForbiddenBytes as exc:
            log.error("DM-32UV download from %s stopped: %s", device, exc)
            self._end_job(job, "failed", DM32_INTERNAL)
            return
        except Exception as exc:  # noqa: BLE001 - serial errors, disk errors
            log.error("DM-32UV download from %s failed (%s).", device, type(exc).__name__)
            self._end_job(job, "failed", DOWNLOAD_LOST)
            return
        with self.lock:
            job["backup_id"] = backup_id
        log.info("Saved DM-32UV backup %s.", backup_id)
        self._end_job(job, "done", None, "Saved a backup with %d channels." % meta["channel_count"])

    def _end_job(self, job, state, error, message=None):
        with self.lock:
            job["state"], job["error"] = state, error
            if message is None:
                message = "The write failed." if job.get("kind") in WRITE_KINDS else "The download failed."
            job["message"] = message

    # Writing a template (docs/handheld.md, Write job)

    def start_write(self, body):
        check_body(body, ("id",))
        template_id = check_template_id(body.get("id"))
        scan = None if self.simulate else self.scan_devices()
        with self.lock:
            self._check_busy()
            template = self._load_template(template_id)
            # The radio setting must match the template before anything is read or sent.
            self._check_write_radio(template["radio"])
            self._check_backup_room()
            device = self._pick_device(scan)
            title = WRITE_TITLE % template["name"]
            if template["radio"] == "dm32":
                # The pages are copied now: later edits do not change this job.
                job = self._new_job("write", "Reading the radio before writing: block 0 of %d." % DM32_PAGES,
                                    template_id, DM32_PAGES, "dm32", title)
                args = (job, device, dict(template["pages"]), "template", template["name"])
                target = self._run_dm32_write
            else:
                # The records are copied now: later edits do not change this job.
                job = self._new_job("write", "Reading the radio before writing: block 0 of %d."
                                    % len(READ_ADDRESSES), template_id, title=title)
                args = (job, device, template["name"], dict(template["records"]))
                target = self._run_write
            thread = threading.Thread(target=target, args=args, name="handheld-write", daemon=True)
            thread.start()
            return {"job": dict(job)}

    def _check_write_radio(self, radio):
        """A template is written only to the radio it is for, and only when that radio is chosen under Radio."""
        if self.settings["radio"] != radio:
            raise ApiError(400, TEMPLATE_FOR % RADIO_LABELS[radio])

    def _check_backup_room(self):
        if len(self._backup_ids()) > MAX_BACKUPS - 2:
            raise ApiError(400, NO_ROOM)

    def _job_radio_ok(self, job, radio):
        """A write job checks the radio setting again before it opens the port; False (the job failed) when the
        setting no longer matches."""
        with self.lock:
            chosen = self.settings["radio"]
        if chosen == radio:
            return True
        log.error("Write job %d refused: the radio setting is %s.", job["id"], chosen)
        self._end_job(job, "failed", (TEMPLATE_FOR if job["kind"] == "write" else BACKUP_FOR) % RADIO_LABELS[radio])
        return False

    def _write_progress(self, job, stage, done, total, messages=None):
        messages = messages or {"before": "Reading the radio before writing: block %d of %d.",
                                "write": "Writing block %d of %d.", "check": "Checking the radio: block %d of %d."}
        with self.lock:
            job["stage"], job["done"], job["total"] = stage, done, total
            job["message"] = messages[stage] % (done, total)

    def _run_write(self, job, device, name, records):
        """The UV-82 template write job: channel memory and names."""
        def different(addresses, before_id):
            return WRITE_DIFFERENT % (", ".join(str(n) for n in _locations(addresses)), before_id)

        self._run_uv82_job(job, device, UV82Plan(
            notes=(NOTE_BEFORE % name, NOTE_AFTER % name), apply=lambda before: apply_template(before, records),
            addresses=WRITE_ADDRESSES, count=lambda written: len(_locations(written)), same=WRITE_SAME,
            readback_failed=WRITE_READBACK_FAILED, different=different,
            matched=lambda before, target, written: WRITE_MATCHED % len(_locations(written))))

    def _run_uv82_settings(self, job, device, changes):
        """The UV-82 settings job: the changes applied to what the radio holds now, settings blocks only."""
        def matched(before, target, written):
            return _settings_matched(len(fieldcache_uv82_settings.changed_keys(before, target)))

        self._run_uv82_job(job, device, UV82Plan(
            notes=(NOTE_BEFORE_SETTINGS, NOTE_AFTER_SETTINGS),
            apply=lambda before: fieldcache_uv82_settings.apply(before, changes), addresses=SETTINGS_ADDRESSES,
            count=len, same=SETTINGS_SAME, readback_failed=DM32_READBACK_FAILED,
            different=lambda addresses, before_id: SETTINGS_DIFFERENT % before_id, matched=matched))

    def _run_uv82_job(self, job, device, plan):
        """The UV-82 write job steps (docs/handheld.md, Write job): back up the radio, write the blocks at
        plan.addresses that differ from plan.apply(before), read the radio back and compare those blocks."""
        def make_target(before):
            before_id, _ = self._save_backup(before, note=plan.notes[0])
            with self.lock:
                job["before_backup_id"] = job["backup_id"] = before_id
            firmware = _firmware(before)
            if not any(mark in firmware for mark in KNOWN_FIRMWARE):
                raise CloneError(WRITE_UNKNOWN_FIRMWARE % (firmware or "(none)"))
            return plan.apply(before)

        if not self._job_radio_ok(job, "uv82"):
            return
        port = None
        try:
            try:
                port = self._open_port(device)
                before, target, written = write_image(
                    port, make_target, progress=lambda stage, done, total: self._write_progress(job, stage, done, total),
                    addresses=plan.addresses)
            finally:
                self._close_port(port)
            with self.lock:
                job["written"] = plan.count(written)
            if not written:
                log.info("Write job %d: the radio already matches; nothing was written.", job["id"])
                self._end_job(job, "done", None, plan.same)
                return
            log.info("Write job %d wrote %d blocks; reading the radio back.", job["id"], len(written))
            after = self._read_back(job, device)
        except CloneError as exc:
            log.error("Write job %d to %s failed: %s", job["id"], device, exc)
            self._end_job(job, "failed", str(exc))
            return
        except ForbiddenBytes as exc:
            log.error("Write job %d to %s stopped: %s", job["id"], device, exc)
            self._end_job(job, "failed", WRITE_INTERNAL)
            return
        except Exception as exc:  # noqa: BLE001 - serial errors, disk errors
            log.error("Write job %d to %s failed (%s): %s", job["id"], device, type(exc).__name__, exc)
            before_id = job["before_backup_id"]
            self._end_job(job, "failed", WRITE_LOST % before_id if before_id else DOWNLOAD_LOST)
            return
        if after is None:
            self._end_job(job, "failed", plan.readback_failed)
            return
        try:
            after_id, _ = self._save_backup(after, note=plan.notes[1])
        except Exception as exc:  # noqa: BLE001 - disk errors
            log.error("Write job %d could not save the backup after writing (%s): %s", job["id"], type(exc).__name__,
                      exc)
            self._end_job(job, "failed", plan.readback_failed)
            return
        with self.lock:
            job["after_backup_id"] = job["backup_id"] = after_id
        different = _different_blocks(after, target, plan.addresses)
        if different:
            log.error("Write job %d: reading the radio back found %d different blocks.", job["id"], len(different))
            self._end_job(job, "failed", plan.different(different, job["before_backup_id"]))
            return
        log.info("Write job %d written and checked; backups %s and %s.", job["id"], job["before_backup_id"], after_id)
        self._end_job(job, "done", None, plan.matched(before, target, written))

    def _read_back(self, job, device):
        """Read the radio again after writing (up to READBACK_TRIES tries); the image, or None when it fails."""
        pause, retry = (SIM_PAUSE, SIM_PAUSE) if self.simulate else (WRITE_PAUSE, READBACK_RETRY)
        with self.lock:
            job["stage"] = "check"
            job["done"], job["total"] = 0, len(READ_ADDRESSES)
            job["message"] = "Checking the radio: block 0 of %d." % len(READ_ADDRESSES)
        time.sleep(pause)
        for attempt in range(1, READBACK_TRIES + 1):
            port = None
            try:
                port = self._open_port(device)
                return download_image(port, progress=lambda done, total: self._write_progress(job, "check", done,
                                                                                               total))
            except ForbiddenBytes:
                raise
            except CloneError as exc:
                log.error("Reading the radio back (try %d) failed: %s", attempt, exc)
                if str(exc) != NO_ANSWER:
                    return None
            except Exception as exc:  # noqa: BLE001 - serial errors
                log.error("Reading the radio back (try %d) failed (%s): %s", attempt, type(exc).__name__, exc)
                return None
            finally:
                self._close_port(port)
            if attempt < READBACK_TRIES:
                time.sleep(retry)
        return None

    # Writing to the DM-32UV: a DM-32UV template or a restored backup (docs/handheld.md, DM-32UV write job)

    def start_restore(self, body):
        """Write a DM-32UV backup's writable pages (channels, zones, talk groups, contacts, radio IDs and settings)
        back to the radio (the checks in the documented order)."""
        check_body(body, ("id",))
        backup_id = body.get("id")
        scan = None if self.simulate else self.scan_devices()
        with self.lock:
            self._check_busy()
            if self._backup_radio(backup_id) != "dm32":
                raise ApiError(400, RESTORE_UV82)
            if self.settings["radio"] != "dm32":
                raise ApiError(400, RESTORE_RADIO)
            pages = fieldcache_dm32.page_set(self._dm32_backup_codeplug(backup_id)[1])
            if any(block not in pages for block in DM32_NEEDED_IDS):
                raise ApiError(400, NO_CHANNEL_MEMORY)
            device = self._pick_device(scan)
            self._check_backup_room()
            target = {block: page for block, page in pages.items() if block in fieldcache_dm32.WRITABLE_IDS}
            job = self._new_job("restore", "Reading the radio before writing: block 0 of %d." % DM32_PAGES, None,
                                DM32_PAGES, "dm32", RESTORE_TITLE % backup_id, backup_id)
            thread = threading.Thread(target=self._run_dm32_write, args=(job, device, target, "backup", backup_id),
                                      name="handheld-restore", daemon=True)
            thread.start()
            return {"job": dict(job)}

    # Radio settings (docs/handheld.md, Radio settings API and job)

    def _settings_source(self, backup_id):
        """(meta, radio, settings data) of a backup: a UV-82 image or a DM-32UV page set. Raises ApiError (404
        unknown, 500 damaged)."""
        meta = self._backup_meta(backup_id)
        if meta.get("radio") == "dm32":
            return meta, "dm32", fieldcache_dm32.page_set(self._dm32_backup_codeplug(backup_id)[1])
        return meta, "uv82", self._backup_image(backup_id)

    def radio_settings(self, backup_id):
        """A backup's settings with their help text, choices and current values."""
        with self.lock:
            meta, radio, data = self._settings_source(backup_id)
        if radio == "dm32":
            settings = fieldcache_dm32.decode_settings(data)
        else:
            settings = fieldcache_uv82_settings.decode(data)
        return {"backup": meta, "radio": radio, "settings": settings}

    def start_settings_write(self, body):
        """Change settings on the radio a backup came from (the checks in the documented order). The job applies the
        changes to what the radio holds when it starts, never to the old backup."""
        check_body(body, ("id", "changes"))
        scan = None if self.simulate else self.scan_devices()
        with self.lock:
            self._check_busy()
            _, radio, data = self._settings_source(body.get("id"))
            if self.settings["radio"] != radio:
                raise ApiError(400, BACKUP_FOR % RADIO_LABELS[radio])
            changes = body.get("changes")
            _check_settings_changes(radio, data, changes)
            device = self._pick_device(scan)
            self._check_backup_room()
            total = DM32_PAGES if radio == "dm32" else len(READ_ADDRESSES)
            job = self._new_job("settings", "Reading the radio before writing: block 0 of %d." % total, None, total,
                                radio, SETTINGS_TITLE)
            target = self._run_dm32_settings if radio == "dm32" else self._run_uv82_settings
            thread = threading.Thread(target=target, args=(job, device, dict(changes)), name="handheld-settings",
                                      daemon=True)
            thread.start()
            return {"job": dict(job)}

    def _dm32_progress(self, job, stage):
        messages = {"before": "Reading the radio before writing: block %d of %d.", "write": "Writing page %d of %d.",
                    "check": "Checking the radio: block %d of %d."}
        return lambda done, total: self._write_progress(job, stage, done, total, messages)

    def _run_dm32_write(self, job, device, target, what, name):
        """The DM-32UV write job of a template or restored backup. target is {logical id: 4096 bytes}; what is
        "template" or "backup" and name the template name or backup id (for the notes and sentences)."""
        if what == "template":
            notes = (NOTE_BEFORE % name, NOTE_AFTER % name)
        else:
            notes = (NOTE_BEFORE_RESTORE % name, NOTE_AFTER_RESTORE % name)
        self._run_dm32_job(job, device, DM32Plan(
            notes=notes, ids=sorted(target), target=lambda live: target,
            missing=lambda ids: DM32_WRITE_MISSING % (_page_list(ids), what), same=DM32_WRITE_SAME % what,
            different=lambda ids, before_id: DM32_WRITE_DIFFERENT % (_page_list(ids), before_id),
            matched=lambda changed, live, target: DM32_WRITE_MATCHED % (len(changed), what)))

    def _run_dm32_settings(self, job, device, changes):
        """The DM-32UV settings job: page 04 of what the radio holds now, with the changes applied."""
        def target(live):
            return {fieldcache_dm32.SETTINGS_ID: fieldcache_dm32.apply_settings(live, changes)[fieldcache_dm32.SETTINGS_ID]}

        def matched(changed, live, target):
            return _settings_matched(_changed_dm32_settings(live, target))

        self._run_dm32_job(job, device, DM32Plan(
            notes=(NOTE_BEFORE_SETTINGS, NOTE_AFTER_SETTINGS), ids=[fieldcache_dm32.SETTINGS_ID], target=target,
            missing=lambda ids: SETTINGS_MISSING % _page_list(ids), same=SETTINGS_SAME,
            different=lambda ids, before_id: SETTINGS_DIFFERENT % before_id, matched=matched))

    def _run_dm32_job(self, job, device, plan):
        """A DM-32UV write job (docs/handheld.md, DM-32UV write job): the steps, then the end of the job."""
        if not self._job_radio_ok(job, "dm32"):
            return
        try:
            error, message = self._dm32_write_steps(job, device, plan)
        except (CloneError, fieldcache_dm32.DM32Error) as exc:
            # Only the before read lets these through: it has saved nothing yet.
            log.error("Write job %d: reading the DM-32UV on %s failed: %s", job["id"], device, exc)
            self._end_job(job, "failed", str(exc))
            return
        except (ForbiddenBytes, fieldcache_dm32.ForbiddenBytes) as exc:
            log.error("Write job %d to %s stopped: %s", job["id"], device, exc)
            self._end_job(job, "failed", WRITE_INTERNAL)
            return
        except Exception as exc:  # noqa: BLE001 - serial errors, disk errors
            log.error("Write job %d to %s failed (%s).", job["id"], device, type(exc).__name__)
            before_id = job["before_backup_id"]
            self._end_job(job, "failed", WRITE_LOST % before_id if before_id else DOWNLOAD_LOST)
            return
        if error:
            log.error("Write job %d failed: %s", job["id"], error)
            self._end_job(job, "failed", error)
        else:
            log.info("Write job %d done: %s", job["id"], message)
            self._end_job(job, "done", None, message)

    def _dm32_write_steps(self, job, device, plan):
        """Steps 1-6 of the DM-32UV write job; returns (error, message) for the end of the job. The target is
        plan.target(the before read's live pages), computed once every id in plan.ids is live."""
        before = self._read_dm32(job, device, self._dm32_progress(job, "before"))
        before_id, _ = self._save_dm32_backup(before, note=plan.notes[0])
        with self.lock:
            job["before_backup_id"] = job["backup_id"] = before_id
        firmware = fieldcache_dm32.decode_codeplug(before)["firmware"]
        if firmware not in fieldcache_dm32.TESTED_FIRMWARE:
            return DM32_WRITE_FIRMWARE % (firmware or "(unknown)"), None
        live = fieldcache_dm32.page_set(before)
        missing = sorted(block for block in plan.ids if block not in live)
        if missing:
            return plan.missing(missing), None
        target = plan.target(live)
        changed = sorted(block for block in target if target[block] != live[block])
        if not changed:
            with self.lock:
                job["written"] = 0
            return None, plan.same
        try:
            self._write_dm32_pages(job, device, {block: target[block] for block in changed}, set(live))
        except (CloneError, fieldcache_dm32.DM32Error) as exc:
            return str(exc) + BEFORE_BACKUP % before_id, None
        with self.lock:
            job["written"] = len(changed)
        log.info("Write job %d wrote %d pages; reading the radio back.", job["id"], len(changed))
        after = self._dm32_read_back(job, device)
        if after is None:
            return DM32_READBACK_FAILED, None
        try:
            after_id, _ = self._save_dm32_backup(after, note=plan.notes[1])
        except Exception as exc:  # noqa: BLE001 - disk errors
            log.error("Write job %d could not save the backup after writing (%s).", job["id"], type(exc).__name__)
            return DM32_READBACK_FAILED, None
        with self.lock:
            job["after_backup_id"] = job["backup_id"] = after_id
        # The radio may move a written page to another address: compare by logical id.
        after_pages = fieldcache_dm32.page_set(after)
        different = sorted(block for block in target if after_pages.get(block) != target[block])
        if different:
            return plan.different(different, before_id), None
        return None, plan.matched(changed, live, target)

    def _write_dm32_pages(self, job, device, pages, expected):
        """write_pages in a new session after a 0.4 s pause; one more try (after closing and another pause) when the
        radio does not answer. The port is always closed."""
        with self.lock:
            job["stage"], job["done"], job["total"] = "write", 0, len(pages)
            job["message"] = "Writing page 0 of %d." % len(pages)
        for attempt in (1, 2):
            time.sleep(DM32_RETRY_PAUSE)
            port = None
            try:
                port = self._open_port(device, "dm32")
                return fieldcache_dm32.write_pages(port, pages, expected, self._dm32_progress(job, "write"))
            except fieldcache_dm32.DM32Error as exc:
                if attempt == 2 or str(exc) != fieldcache_dm32.NO_ANSWER:
                    raise
                log.info("The DM-32UV on %s did not answer the write; trying once more.", device)
            finally:
                self._close_port(port)

    def _dm32_read_back(self, job, device):
        """Read the DM-32UV again after writing (up to READBACK_TRIES tries on no answer); the codeplug, or None."""
        pause, retry = (SIM_PAUSE, SIM_PAUSE) if self.simulate else (WRITE_PAUSE, READBACK_RETRY)
        with self.lock:
            job["stage"], job["done"], job["total"] = "check", 0, DM32_PAGES
            job["message"] = "Checking the radio: block 0 of %d." % DM32_PAGES
        time.sleep(pause)
        try:
            return self._read_dm32(job, device, self._dm32_progress(job, "check"), READBACK_TRIES, retry)
        except (ForbiddenBytes, fieldcache_dm32.ForbiddenBytes):
            raise
        except Exception as exc:  # noqa: BLE001 - DM32Error, CloneError, serial errors
            log.error("Reading the DM-32UV back failed (%s): %s", type(exc).__name__,
                      exc if isinstance(exc, (CloneError, fieldcache_dm32.DM32Error)) else "")
            return None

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

    def _free_backup_id(self, now):
        """A backup id for this time that no .img, .dm32 or .json file uses yet (call with the lock held)."""
        base = time.strftime("%Y%m%d-%H%M%S", now)
        backup_id = base
        for number in range(2, 1000):
            if not any((self.backups_dir / (backup_id + suffix)).exists() for suffix in (".img", ".dm32", ".json")):
                return backup_id
            backup_id = "%s-%d" % (base, number)
        raise RuntimeError("No free backup id.")

    def _save_backup(self, image, note=None):
        decoded = decode_image(image)
        now = time.localtime()
        with self.lock:
            backup_id = self._free_backup_id(now)
            meta = {"id": backup_id, "created": time.strftime("%Y-%m-%dT%H:%M:%S", now), "radio": "uv82",
                    "label": RADIO_LABELS["uv82"], "firmware": decoded["firmware"],
                    "known_model": decoded["known_model"], "channel_count": len(decoded["channels"]),
                    "size": len(image), "complete": decoded["complete"], "note": note}
            self._write_file(self.backups_dir / (backup_id + ".img"), image, self.backups_dir)
            self._write_json(self.backups_dir / (backup_id + ".json"), meta, self.backups_dir)
        return backup_id, meta

    def _save_dm32_backup(self, codeplug, note=None):
        """Save a DM-32UV codeplug as backups/<id>.dm32 (dump_codeplug, mode 0600) and its meta."""
        decoded = fieldcache_dm32.decode_codeplug(codeplug)
        data = fieldcache_dm32.dump_codeplug(codeplug)
        now = time.localtime()
        with self.lock:
            backup_id = self._free_backup_id(now)
            meta = {"id": backup_id, "created": time.strftime("%Y-%m-%dT%H:%M:%S", now), "radio": "dm32",
                    "label": RADIO_LABELS["dm32"], "firmware": decoded["firmware"],
                    "known_model": decoded["known_firmware"], "channel_count": decoded["channel_count"],
                    "size": len(data), "complete": True, "note": note}
            self._write_file(self.backups_dir / (backup_id + ".dm32"), data, self.backups_dir)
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
        meta.setdefault("note", None)  # metadata written before phase 5b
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
        if meta.get("radio") == "dm32":
            raise ApiError(400, FROM_DM32)
        try:
            image = (self.backups_dir / (backup_id + ".img")).read_bytes()
        except FileNotFoundError:
            raise ApiError(404, NOT_FOUND)
        try:
            decoded = decode_image(image)
        except ValueError:
            log.error("Backup %s has the wrong size.", backup_id)
            raise ApiError(500, BACKUP_DAMAGED)
        return meta, decoded

    def backup_channels(self, backup_id):
        meta, decoded = self._load_backup(backup_id)
        return {"backup": meta, "channels": decoded["channels"], "unreadable": decoded["unreadable"],
                "warning": decoded["warning"], "rules": self._rules(decoded["channels"])}

    def backup_settings(self, backup_id):
        meta, decoded = self._load_backup(backup_id)
        return {"backup": meta, "complete": decoded["complete"], "settings": decoded["settings"],
                "note": None if decoded["complete"] else LEGACY_NOTE}

    def backup_dm32(self, backup_id):
        """A DM-32UV backup's meta and everything decode_codeplug returns (docs/handheld.md, Phase 6a)."""
        meta, codeplug = self._dm32_backup_codeplug(backup_id)
        try:
            decoded = fieldcache_dm32.decode_codeplug(codeplug)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            log.error("DM-32UV backup %s is damaged (%s).", backup_id, type(exc).__name__)
            raise ApiError(500, BACKUP_DAMAGED)
        result = {"backup": meta}
        result.update(decoded)
        return result

    def delete_backup(self, body):
        check_body(body, ("id",))
        backup_id = check_backup_id(body.get("id"))
        with self.lock:
            found = False
            for suffix in (".img", ".dm32", ".json"):
                try:
                    (self.backups_dir / (backup_id + suffix)).unlink()
                    found = True
                except FileNotFoundError:
                    pass
            if not found:
                raise ApiError(404, NOT_FOUND)
        log.info("Deleted handheld backup %s.", backup_id)
        return {"deleted": backup_id}

    # Templates (docs/handheld.md, Templates on disk and Template API)

    def _template_path(self, template_id):
        return self.templates_dir / (template_id + ".json")

    def _template_ids(self):
        ids = []
        try:
            for path in self.templates_dir.glob("*.json"):
                if TEMPLATE_ID_RE.match(path.stem):
                    ids.append(path.stem)
        except OSError:
            pass
        return ids

    def _load_template(self, template_id):
        """The template as a dict with records {location: 32 bytes}, or raise ApiError (404 missing, 500 damaged)."""
        try:
            data = json.loads(self._template_path(template_id).read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ApiError(404, TEMPLATE_NOT_FOUND)
        except (OSError, ValueError) as exc:
            log.error("Could not read template %s: %s", template_id, type(exc).__name__)
            raise ApiError(500, TEMPLATE_DAMAGED)
        template = _parse_template(data, template_id)
        if template is None:
            log.error("Template %s is damaged.", template_id)
            raise ApiError(500, TEMPLATE_DAMAGED)
        return template

    def _save_template(self, template):
        self._write_json(self._template_path(template["id"]), _template_file(template), self.templates_dir)

    def _rules(self, channels, radio="uv82"):
        """The rules JSON of decoded channels (check_rules entries for a DM-32UV) for the current license."""
        license = self.settings["license"]
        return {"license": license, "issues": check_rules(channels, license, radio)}

    def _meta_fields(self, template):
        return {"id": template["id"], "name": template["name"], "created": template["created"],
                "updated": template["updated"], "radio": template["radio"], "label": RADIO_LABELS[template["radio"]],
                "source_backup": template["source_backup"]}

    def _template_meta(self, template, channels=None, rules=None):
        if template["radio"] == "dm32":
            return self._dm32_template_view(template)["template"]
        if channels is None:
            channels = _template_channels(template["records"])[0]
        if rules is None:
            rules = self._rules(channels)
        meta = self._meta_fields(template)
        meta.update({"channel_count": len(template["records"]),
                     "tx_warnings": sum(1 for channel in channels if channel["tx_warning"]),
                     "issues": len(rules["issues"])})
        return meta

    def _template_view(self, template):
        if template["radio"] == "dm32":
            return self._dm32_template_view(template)
        channels, unreadable = _template_channels(template["records"])
        rules = self._rules(channels)
        return {"template": self._template_meta(template, channels, rules), "channels": channels,
                "unreadable": unreadable, "free": CHANNELS - len(template["records"]), "rules": rules}

    def _dm32_template_view(self, template):
        """A DM-32UV template view: its pages and context decoded, the room left and the rules check."""
        decoded = fieldcache_dm32.decode_codeplug(_dm32_template_codeplug(template))
        channels = [dict(channel, tx_warning=dm32_tx_warning(channel, decoded["radio_ids"]))
                    for channel in decoded["channels"]]
        rules = self._rules(dm32_rule_channels(channels), "dm32")
        meta = self._meta_fields(template)
        meta.update({"channel_count": len(channels),
                     "tx_warnings": sum(1 for channel in channels if channel["tx_warning"]),
                     "issues": len(rules["issues"])})
        return {"template": meta, "radio": "dm32", "firmware": template["firmware"], "channels": channels,
                "zones": decoded["zones"], "talk_groups": decoded["talk_groups"], "radio_ids": decoded["radio_ids"],
                "contacts_editable": all(block in template["pages"] for block in DM32_CONTACT_IDS),
                "free_channels": fieldcache_dm32.free_channels(template["pages"]),
                "free_zones": fieldcache_dm32.free_zones(template["pages"]), "rules": rules}

    def list_templates(self):
        templates = []
        for template_id in self._template_ids():
            try:
                templates.append(self._template_meta(self._load_template(template_id)))
            except ApiError:
                continue
        templates.sort(key=lambda meta: (meta["updated"], _template_sort_key(meta["id"])), reverse=True)
        return {"templates": templates}

    def get_template(self, template_id):
        template_id = check_template_id(template_id)
        with self.lock:
            return self._template_view(self._load_template(template_id))

    def _new_template_id(self, now):
        base = "t" + time.strftime("%Y%m%d-%H%M%S", now)
        template_id = base
        for number in range(2, 1000):
            if not self._template_path(template_id).exists():
                return template_id
            template_id = "%s-%d" % (base, number)
        raise RuntimeError("No free template id.")

    def create_template(self, body):
        check_body(body, ("name", "backup_id"))
        name = check_template_name(body.get("name"))
        backup_id = body.get("backup_id")
        with self.lock:
            if len(self._template_ids()) >= MAX_TEMPLATES:
                raise ApiError(400, TOO_MANY_TEMPLATES)
            now = time.localtime()
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S", now)
            template = {"id": self._new_template_id(now), "name": name, "created": stamp, "updated": stamp,
                        "radio": "uv82", "source_backup": backup_id, "records": {}}
            if backup_id is not None and self._backup_radio(backup_id) == "dm32":
                del template["records"]
                template.update(self._dm32_template_parts(backup_id))
            elif backup_id is not None:
                template["records"] = records_from_image(self._backup_image(backup_id))
            self._save_template(template)
        log.info("Created handheld template %s.", template["id"])
        return self._template_view(template)

    def _dm32_template_parts(self, backup_id):
        """The DM-32UV template fields of a DM-32UV backup: its TEMPLATE_IDS pages (never the settings), its read-only
        context page and firmware. The backup must have channel and zone memory."""
        codeplug = self._dm32_backup_codeplug(backup_id)[1]
        pages = fieldcache_dm32.page_set(codeplug)
        if any(block not in pages for block in DM32_NEEDED_IDS):
            raise ApiError(400, NO_CHANNEL_MEMORY)
        return {"radio": "dm32",
                "firmware": fieldcache_dm32.decode_codeplug(codeplug)["firmware"],
                "pages": {block: page for block, page in pages.items() if block in fieldcache_dm32.TEMPLATE_IDS},
                "context": {block: page for block, page in pages.items() if block in DM32_CONTEXT_IDS}}

    def _change_template(self, body, keys, change, dm32_keys=None, dm32_change=None):
        """Load the template named in body, apply change(template) (dm32_change for a DM-32UV template) and save it
        with a new updated time. Unknown body keys are refused for the template's own radio."""
        dm32_keys = keys if dm32_keys is None else dm32_keys
        check_body(body, ("id",) + keys + dm32_keys)
        template_id = check_template_id(body.get("id"))
        with self.lock:
            template = self._load_template(template_id)
            dm32 = template["radio"] == "dm32"
            check_body(body, ("id",) + (dm32_keys if dm32 else keys))
            if (dm32_change if dm32 and dm32_change else change)(template) is not False:
                template["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                self._save_template(template)
            return self._template_view(template)

    def rename_template(self, body):
        def change(template):
            template["name"] = check_template_name(body.get("name"))
        return self._change_template(body, ("name",), change)

    def set_channel(self, body):
        def change(template):
            location = check_location(body.get("location"))
            try:
                template["records"][location] = encode_channel(body.get("channel"), template["records"].get(location))
            except ChannelError as exc:
                raise ApiError(400, str(exc))

        def change_dm32(template):
            zone = body.get("zone")
            if "number" in body:
                number = check_number(body["number"])
                if "zone" in body:
                    raise ApiError(400, ZONE_ONLY_NEW)
                _edit_pages(template, fieldcache_dm32.change_channel, number, body.get("channel"))
            elif zone is not None and type(zone) is not int:
                raise ApiError(400, BAD_ZONE)
            else:
                _edit_pages(template, lambda pages: fieldcache_dm32.add_channel(pages, body.get("channel"), zone)[0])
        return self._change_template(body, ("location", "channel"), change, ("number", "channel", "zone"),
                                     change_dm32)

    def remove_channel(self, body):
        def change(template):
            location = check_location(body.get("location"))
            if location not in template["records"]:
                raise ApiError(400, EMPTY_LOCATION % location)
            del template["records"][location]

        def change_dm32(template):
            _edit_pages(template, fieldcache_dm32.remove_channel, check_number(body.get("number")))
        return self._change_template(body, ("location",), change, ("number",), change_dm32)

    def move_channel(self, body):
        def change(template):
            if template["radio"] == "dm32":
                raise ApiError(400, MOVE_UV82_ONLY)
            source, dest = check_location(body.get("from")), check_location(body.get("to"))
            records = template["records"]
            if source not in records:
                raise ApiError(400, EMPTY_LOCATION % source)
            if source == dest:
                return False
            moving = records.pop(source)
            if dest in records:
                records[source] = records[dest]
            records[dest] = moving
        return self._change_template(body, ("from", "to"), change)

    def receive_only(self, body):
        """Set bytes 4-7 (the transmit frequency) of each listed location's channel record to FF and change nothing
        else. Every location is checked before any changes. In a DM-32UV template the locations are channel numbers
        and each gets Forbid TX (forbid_tx)."""
        def checked_locations(check):
            locations = body.get("locations")
            if not isinstance(locations, list) or not 1 <= len(locations) <= CHANNELS:
                raise ApiError(400, RECEIVE_ONLY_LOCATIONS)
            for location in locations:
                check(location)
            if len(set(locations)) != len(locations):
                raise ApiError(400, RECEIVE_ONLY_LOCATIONS)
            return locations

        def change(template):
            locations = checked_locations(check_location)
            records = template["records"]
            for location in locations:
                if location not in records:
                    raise ApiError(400, EMPTY_LOCATION % location)
            for location in locations:
                record = records[location]
                records[location] = record[:4] + b"\xff" * 4 + record[8:]

        def change_dm32(template):
            _edit_pages(template, fieldcache_dm32.forbid_tx, checked_locations(check_number))
        return self._change_template(body, ("locations",), change, dm32_change=change_dm32)

    def export_dm32(self, template_id, start="1", forbid="1"):
        """The template as a DM-32 CPS channel CSV (docs/handheld.md, Phase 5d)."""
        template_id = check_template_id(template_id)
        if not (isinstance(start, str) and re.fullmatch(r"0*[0-9]{1,4}", start)
                and 1 <= int(start) <= DM32_MAX_CHANNEL):
            raise ApiError(400, DM32_BAD_START)
        if forbid not in ("1", "0"):
            raise ApiError(400, DM32_BAD_FORBID)
        with self.lock:
            template = self._load_template(template_id)
            license = self.settings["license"]
        if template["radio"] == "dm32":
            raise ApiError(400, EXPORT_UV82_ONLY)
        channels = _template_channels(template["records"])[0]
        text, count, skipped, changes = dm32_csv(channels, int(start), forbid == "1", license)
        if count == 0:
            raise ApiError(400, DM32_EMPTY)
        if int(start) + count - 1 > DM32_MAX_CHANNEL:
            raise ApiError(400, DM32_PAST_END)
        forbid_tx = sum(1 for row in list(csv.reader(io.StringIO(text, newline="")))[1:]
                        if row[DM32_HEADER.index("Forbid TX")] == "1")
        return {"filename": dm32_filename(template["name"]), "csv": text, "count": count, "forbid_tx": forbid_tx,
                "skipped": skipped, "changes": changes}

    def import_template(self, body):
        """Add the channels of the UV-82 template "from" to the DM-32UV template "id", in new zones. Nothing changes
        when anything fails (docs/handheld.md, Template API (phase 6b))."""
        check_body(body, ("id", "from"))
        template_id, source_id = check_template_id(body.get("id")), check_template_id(body.get("from"))
        with self.lock:
            template, source = self._load_template(template_id), self._load_template(source_id)
            if template["radio"] != "dm32":
                raise ApiError(400, IMPORT_TO_DM32)
            if source["radio"] != "uv82":
                raise ApiError(400, IMPORT_FROM_UV82)
            channels = _template_channels(source["records"])[0]
            fields, skipped, changes = dm32_import_fields(channels, self.settings["license"])
            if not fields:
                raise ApiError(400, IMPORT_EMPTY)
            free = fieldcache_dm32.free_channels(template["pages"])
            if len(fields) > free:
                raise ApiError(400, IMPORT_NO_ROOM % (free, len(fields)))
            zones = dm32_zone_names(source["name"], -(-len(fields) // DM32_ZONE_SIZE))
            if len(zones) > fieldcache_dm32.free_zones(template["pages"]):
                raise ApiError(400, IMPORT_NO_ZONE_ROOM)
            try:
                pages, first = dm32_import(template["pages"], fields, zones)
            except fieldcache_dm32.ChannelError as exc:
                raise ApiError(400, str(exc))
            template["pages"] = pages
            template["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            self._save_template(template)
            view = self._template_view(template)
        log.info("Added %d channels of template %s to template %s.", len(fields), source_id, template_id)
        view["import"] = {"added": len(fields), "first_number": first, "zones": zones, "skipped": skipped,
                          "changes": changes}
        return view

    def add_talk_group(self, body):
        """Add a talk group to a DM-32UV template, or find the same number and call type: the view plus its index."""
        found = {}

        def edit(pages):
            pages, found["index"] = fieldcache_dm32.add_talk_group(pages, body.get("name"), body.get("number"),
                                                               body.get("call_type", "Group Call"))
            return pages

        def change(template):
            if template["radio"] != "dm32":
                raise ApiError(400, TALK_GROUPS_DM32_ONLY)
            _edit_pages(template, edit)
        view = self._change_template(body, ("name", "number", "call_type"), change)
        view["talk_group"] = found["index"]
        return view

    def set_radio_id(self, body):
        """Change the DMR ID and name of one of a DM-32UV template's radio IDs."""
        def change(template):
            if template["radio"] != "dm32":
                raise ApiError(400, RADIO_IDS_DM32_ONLY)
            _edit_pages(template, fieldcache_dm32.set_radio_id, body.get("index"), body.get("dmr_id"), body.get("name"))
        return self._change_template(body, ("index", "dmr_id", "name"), change)

    def add_channels(self, body):
        """Add 1 to 200 channels to a template, all or nothing (docs/handheld.md, Adding many channels): the view plus
        what was added."""
        added = {}

        def change(template):
            channels = body.get("channels")
            if not isinstance(channels, list) or not 1 <= len(channels) <= MAX_ADD or \
                    not all(isinstance(channel, dict) for channel in channels):
                raise ApiError(400, ADD_COUNT)
            if template["radio"] == "dm32":
                added.update(_add_dm32_channels(template, channels, body.get("zone")))
            elif "zone" in body:
                raise ApiError(400, ZONES_DM32_ONLY)
            else:
                added.update(_add_uv82_channels(template, channels))
        view = self._change_template(body, ("channels", "zone"), change)
        log.info("Added %d channels to template %s.", added["count"], view["template"]["id"])
        view["added"] = added
        return view

    def delete_template(self, body):
        check_body(body, ("id",))
        template_id = check_template_id(body.get("id"))
        with self.lock:
            try:
                self._template_path(template_id).unlink()
            except FileNotFoundError:
                raise ApiError(404, TEMPLATE_NOT_FOUND)
        log.info("Deleted handheld template %s.", template_id)
        return {"deleted": template_id}

    def _backup_meta(self, backup_id):
        """A backup's meta, or raise ApiError(404) (a bad id is refused before touching the disk)."""
        meta = None
        if isinstance(backup_id, str) and BACKUP_ID_RE.match(backup_id):
            meta = self._read_meta(backup_id)
        if meta is None:
            raise ApiError(404, NOT_FOUND)
        return meta

    def _backup_radio(self, backup_id):
        return "dm32" if self._backup_meta(backup_id).get("radio") == "dm32" else "uv82"

    def _backup_image(self, backup_id):
        """The raw image of a UV-82 backup, or raise ApiError (404 unknown, 500 damaged)."""
        self._backup_meta(backup_id)
        try:
            image = (self.backups_dir / (backup_id + ".img")).read_bytes()
        except FileNotFoundError:
            raise ApiError(404, NOT_FOUND)
        if len(image) not in (IMAGE_SIZE, LEGACY_IMAGE_SIZE):
            log.error("Backup %s has the wrong size.", backup_id)
            raise ApiError(500, BACKUP_DAMAGED)
        return image

    def _dm32_backup_codeplug(self, backup_id):
        """(meta, codeplug) of a DM-32UV backup, or raise ApiError (404 unknown, 400 a UV-82 backup, 500 damaged)."""
        meta = self._backup_meta(backup_id)
        if meta.get("radio") != "dm32":
            raise ApiError(400, FROM_UV82)
        try:
            data = (self.backups_dir / (backup_id + ".dm32")).read_bytes()
        except FileNotFoundError:
            raise ApiError(404, NOT_FOUND)
        try:
            return meta, fieldcache_dm32.load_codeplug(data)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            log.error("DM-32UV backup %s is damaged (%s).", backup_id, type(exc).__name__)
            raise ApiError(500, BACKUP_DAMAGED)


def _edit_pages(template, edit, *args):
    """Replace a DM-32UV template's pages with edit(pages, *args); a ChannelError answers 400 with its sentence."""
    try:
        template["pages"] = edit(template["pages"], *args)
    except fieldcache_dm32.ChannelError as exc:
        raise ApiError(400, str(exc))


def _add_uv82_channels(template, channels):
    """Encode channels into the lowest empty locations of a UV-82 template, in order; the "added" answer."""
    records = template["records"]
    free = [location for location in range(CHANNELS) if location not in records]
    if len(channels) > len(free):
        raise ApiError(400, ADD_NO_ROOM % (len(free), len(channels)))
    new = {}
    for i, (location, fields) in enumerate(zip(free, channels), 1):
        try:
            new[location] = encode_channel(fields)
        except ChannelError as exc:
            raise ApiError(400, ADD_CHANNEL_ERROR % (i, exc))
    records.update(new)
    return {"count": len(new), "locations": sorted(new)}


def _add_dm32_channels(template, channels, zone):
    """Add channels to a DM-32UV template, in new zones named after zone when it is a string; the "added" answer."""
    pages = template["pages"]
    free = fieldcache_dm32.free_channels(pages)
    if len(channels) > free:
        raise ApiError(400, IMPORT_NO_ROOM % (free, len(channels)))
    if zone is not None and not isinstance(zone, str):
        raise ApiError(400, BAD_ZONE)
    zones = [] if zone is None else dm32_zone_names(zone, -(-len(channels) // DM32_ZONE_SIZE), ADD_ZONE_DEFAULT)
    if len(zones) > fieldcache_dm32.free_zones(pages):
        raise ApiError(400, IMPORT_NO_ZONE_ROOM)
    try:
        template["pages"], numbers, groups_added = dm32_add_many(pages, channels, zones)
    except fieldcache_dm32.ChannelError as exc:
        raise ApiError(400, str(exc))
    return {"count": len(numbers), "numbers": numbers, "zones": zones, "talk_groups_added": groups_added}


def _check_settings_changes(radio, data, changes):
    """Refuse (400) settings changes that cannot be applied to a backup's image (UV-82) or page set (DM-32UV)."""
    try:
        if radio == "uv82":
            fieldcache_uv82_settings.apply(data, changes)
        elif fieldcache_dm32.SETTINGS_ID not in data:
            raise ApiError(400, NO_SETTINGS_MEMORY)
        else:
            fieldcache_dm32.apply_settings(data, changes)
    except (fieldcache_uv82_settings.SettingsError, fieldcache_dm32.SettingsError) as exc:
        raise ApiError(400, str(exc))


def _page_list(blocks):
    """Logical ids as "0x12, 0x5C" (ascending)."""
    return ", ".join("0x%02X" % block for block in sorted(blocks))


def _location_of(addr):
    """The channel location of a WRITE_ADDRESSES address (channel memory or names)."""
    return addr // 16 if addr < 0x1000 else (addr - 0x1000) // 16


def _locations(addresses):
    """The channel locations of WRITE_ADDRESSES addresses, sorted, each once."""
    return sorted({_location_of(addr) for addr in addresses})


def _settings_matched(count):
    """The done sentence of a settings job that changed count settings."""
    return SETTINGS_MATCHED_ONE if count == 1 else SETTINGS_MATCHED % count


def _changed_dm32_settings(before, after):
    """How many DM-32UV settings decode to a different value between two page sets."""
    pairs = zip(fieldcache_dm32.decode_settings(before), fieldcache_dm32.decode_settings(after))
    return sum(1 for old, new in pairs if old["value"] != new["value"])


def _template_sort_key(template_id):
    return template_id[:16], int(template_id[17:] or 1)


def _template_channels(records):
    """Decode template records like a backup: (channels with tx_warning, unreadable locations)."""
    image = apply_template(b"\xff" * IMAGE_SIZE, records)
    channels, unreadable = [], []
    for location in range(CHANNELS):
        if image[CHANNEL_OFFSET + 16 * location] == 0xFF:
            continue
        channel = _decode_channel(image, location)
        if channel is None:
            unreadable.append(location)
        else:
            channel["tx_warning"] = tx_warning(channel)
            channels.append(channel)
    return channels, unreadable


def _parse_template(data, template_id):
    """A template file's JSON as a template dict with records {location: 32 bytes}, or None when it is damaged."""
    if not isinstance(data, dict):
        return None
    name, radio = data.get("name"), data.get("radio", "uv82")
    if not isinstance(name, str) or radio not in RADIO_LABELS:
        return None
    source = data.get("source_backup")
    template = {"id": template_id, "name": name, "created": str(data.get("created") or ""),
                "updated": str(data.get("updated") or ""), "radio": radio,
                "source_backup": source if isinstance(source, str) else None}
    if radio == "dm32":
        return _parse_dm32_template(data, template)
    records = data.get("records")
    if not isinstance(records, dict):
        return None
    parsed = {}
    for key, value in records.items():
        if not (isinstance(key, str) and re.fullmatch(r"[0-9]{1,3}", key) and int(key) < CHANNELS):
            return None
        if not (isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)):
            return None
        parsed[int(key)] = bytes.fromhex(value)
    template["records"] = parsed
    return template


def _parse_dm32_pages(pages, allowed_ids):
    """A DM-32UV template's {"<id>": "<8192 hex digits>"} as {id: 4096 bytes}, or None when a page is damaged (a key
    that is not an allowed id, data that is not 4096 bytes, or a byte 0xFFF that is not its id)."""
    if not isinstance(pages, dict):
        return None
    parsed = {}
    for key, value in pages.items():
        if not (isinstance(key, str) and re.fullmatch(r"[0-9A-F]{2}", key) and int(key, 16) in allowed_ids):
            return None
        if not (isinstance(value, str) and re.fullmatch(r"[0-9a-f]{%d}" % (2 * fieldcache_dm32.PAGE_SIZE), value)):
            return None
        data = bytes.fromhex(value)
        if data[-1] != int(key, 16):
            return None
        parsed[int(key, 16)] = data
    return parsed


def _parse_dm32_template(data, template):
    firmware = data.get("firmware")
    # A template never holds the settings page; files made before phase 7 keep 42, 44 and 67 in context.
    pages = _parse_dm32_pages(data.get("pages"), fieldcache_dm32.TEMPLATE_IDS)
    context = _parse_dm32_pages(data.get("context", {}), DM32_OLD_CONTEXT_IDS)
    if not isinstance(firmware, str) or pages is None or context is None:
        return None
    template.update({"firmware": firmware, "pages": pages, "context": context})
    return template


def _template_file(template):
    """A template dict as the JSON saved on disk (docs/handheld.md, Templates on disk and DM-32UV templates)."""
    data = {"id": template["id"], "name": template["name"], "created": template["created"],
            "updated": template["updated"], "radio": template["radio"], "source_backup": template["source_backup"]}
    if template["radio"] == "dm32":
        data["firmware"] = template["firmware"]
        for key in ("pages", "context"):
            data[key] = {"%02X" % block: bytes(page).hex() for block, page in sorted(template[key].items())}
    else:
        data["records"] = {str(location): record.hex() for location, record in sorted(template["records"].items())}
    return data


def _dm32_template_codeplug(template):
    """A codeplug decode_codeplug can read from a DM-32UV template's pages, context and firmware."""
    pages = dict(template["context"])
    pages.update(template["pages"])
    return fieldcache_dm32.codeplug_from_pages(pages, {"01": template["firmware"].encode("ascii", "replace")})


# HTTP API

GET_ROUTES = ("/status", "/job", "/backups", "/backups/channels", "/backups/settings", "/backups/dm32", "/templates",
              "/templates/get", "/templates/dm32", "/radio_settings")
POST_ROUTES = ("/settings", "/download", "/backups/delete", "/templates/create", "/templates/rename",
               "/templates/delete", "/templates/channel", "/templates/remove", "/templates/move", "/templates/write",
               "/templates/receive_only", "/templates/import", "/backups/restore", "/radio_settings/write",
               "/templates/add_channels", "/templates/talk_group", "/templates/radio_id")


class HandheldHandler(BaseHTTPRequestHandler):
    server_version = "FieldCacheHandheld/1"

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
            if path == "/backups/dm32":
                return 200, service.backup_dm32((query.get("id") or [""])[0])
            if path == "/templates":
                return 200, service.list_templates()
            if path == "/templates/get":
                return 200, service.get_template((query.get("id") or [""])[0])
            if path == "/templates/dm32":
                return 200, service.export_dm32((query.get("id") or [""])[0], (query.get("start") or ["1"])[0],
                                                (query.get("forbid") or ["1"])[0])
            if path == "/radio_settings":
                return 200, service.radio_settings((query.get("id") or [""])[0])
            return 200, service.backup_channels((query.get("id") or [""])[0])
        body = self._read_json()
        if path == "/settings":
            return 200, service.update_settings(body)
        if path == "/download":
            return 202, service.start_download(body)
        if path == "/templates/write":
            return 202, service.start_write(body)
        if path == "/backups/restore":
            return 202, service.start_restore(body)
        if path == "/radio_settings/write":
            return 202, service.start_settings_write(body)
        handlers = {"/templates/create": service.create_template, "/templates/rename": service.rename_template,
                    "/templates/delete": service.delete_template, "/templates/channel": service.set_channel,
                    "/templates/remove": service.remove_channel, "/templates/move": service.move_channel,
                    "/templates/receive_only": service.receive_only, "/templates/import": service.import_template,
                    "/templates/add_channels": service.add_channels, "/templates/talk_group": service.add_talk_group,
                    "/templates/radio_id": service.set_radio_id}
        if path in handlers:
            return 200, handlers[path](body)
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
    parser = argparse.ArgumentParser(description="Field Cache handheld radio service: Baofeng UV-82 backups, "
                                                 "templates, writing channels and settings; the Baofeng DM-32UV's "
                                                 "channels, zones, talk groups, radio IDs and settings.")
    parser.add_argument("--data-dir", default=os.environ.get("FIELDCACHE_DATA_ROOT") or "/srv/fieldcache/data")
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8098)
    parser.add_argument("--simulate", action="store_true", help="use a simulated UV-82 and DM-32UV instead of the cable")
    parser.add_argument("--sim-delay", type=float, default=0.03, metavar="SECONDS",
                        help="with --simulate: seconds the simulated radio waits per block")
    parser.add_argument("--dev-root", default="/dev", help="for tests: the folder used as /dev")
    parser.add_argument("--sys-root", default="/sys", help="for tests: the folder used as /sys")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    if not is_loopback(args.listen):
        print("fieldcache-handheld: --listen must be a loopback address (127.x.x.x, ::1 or localhost).", file=sys.stderr)
        return 2
    if not 0 <= args.port <= 65535:
        print("fieldcache-handheld: --port must be from 1 to 65535.", file=sys.stderr)
        return 2
    if not 0 <= args.sim_delay <= 5:
        print("fieldcache-handheld: --sim-delay must be from 0 to 5 seconds.", file=sys.stderr)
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
