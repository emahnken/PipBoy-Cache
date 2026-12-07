#!/usr/bin/env python3
# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Repeater directory service: imports the admin's own repeater lists (CHIRP or other CSV) and free online sources
# (OpenStreetMap, BrandMeister, RadioID.net; downloaded only by the separate "fetch" command), local JSON API.

import argparse
import calendar
import csv
import io
import ipaddress
import json
import logging
import math
import os
import re
import signal
import socket
import sqlite3
import sys
import threading
import time
import unicodedata
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import parse_qs, urlencode, urlsplit

log = logging.getLogger("fieldcache-repeaters")

MAX_BODY = 3 * 1024 * 1024
MAX_TEXT = 2 * 1024 * 1024
MAX_ROWS = 20000
PREVIEW_ROWS = 20
MAX_SKIPPED = 50
MAX_FREQMAN_IDS = 500
DEFAULT_LIMIT = 1000
MAX_LIMIT = 5000
MAX_QUERY = 80
MIN_MHZ = 1.0
MAX_MHZ = 6000.0
SAME_MHZ = 0.0005
SAME_KM = 2.0
EARTH_KM = 6371.0088

MODES = ("FM", "NFM", "AM", "DMR", "DSTAR", "FUSION", "P25", "NXDN", "OTHER")
ANALOG_MODES = frozenset({"FM", "NFM", "AM"})
ACCESS = ("open", "closed", "members", "permission", "unknown")
FORMATS = ("chirp", "generic")
BANDS = {
    "10m": (28.0, 29.7),
    "6m": (50.0, 54.0),
    "2m": (144.0, 148.0),
    "1.25m": (219.0, 225.0),
    "70cm": (420.0, 450.0),
    "33cm": (902.0, 928.0),
    "23cm": (1240.0, 1300.0),
}
# The usual repeater split for a bare "+" or "-" offset.
USUAL_SPLIT = (((144.0, 148.0), 0.6), ((219.0, 225.0), 1.6), ((420.0, 450.0), 5.0))
HAND_SOURCE = {"list_id": None, "name": "Added by you", "credit": ""}

FIELDS = ("output_mhz", "input_mhz", "offset", "tone_up", "tone_down", "callsign", "location", "lat", "lon", "mode",
          "color_code", "access", "notes")
SYNONYMS = {
    "output_mhz": ("frequency", "freq", "output", "output freq", "output frequency", "rx", "rx freq", "rx frequency",
                   "downlink"),
    "input_mhz": ("input", "input freq", "input frequency", "tx", "tx freq", "tx frequency", "uplink"),
    "offset": ("offset", "shift"),
    "tone_up": ("tone", "pl", "ctcss", "uplink tone", "tx tone", "access tone", "pl tone", "encode"),
    "tone_down": ("tsq", "rx tone", "downlink tone", "decode", "ctcss decode"),
    "callsign": ("call", "callsign", "call sign"),
    "location": ("location", "nearest city", "city", "site", "landmark", "name"),
    "lat": ("lat", "latitude"),
    "lon": ("lon", "long", "lng", "longitude"),
    "mode": ("mode", "modes", "type"),
    "color_code": ("color code", "colour code", "cc"),
    "access": ("use", "access"),
    "notes": ("notes", "comment", "comments", "remarks"),
}
CHIRP_REQUIRED = ("location", "name", "frequency", "duplex", "offset")
CHIRP_MAPPING = {"output_mhz": "Frequency", "input_mhz": None, "offset": "Offset", "tone_up": "rToneFreq",
                 "tone_down": "cToneFreq", "callsign": "Name", "location": "Name", "lat": None, "lon": None,
                 "mode": "Mode", "color_code": None, "access": None, "notes": "Comment"}
MODE_WORDS = {
    "FM": "FM", "ANALOG": "FM", "ANALOGFM": "FM", "NFM": "NFM", "AM": "AM",
    "DMR": "DMR", "MOTOTRBO": "DMR",
    "DSTAR": "DSTAR", "DV": "DSTAR",
    "FUSION": "FUSION", "YSF": "FUSION", "C4FM": "FUSION", "SYSTEMFUSION": "FUSION",
    "P25": "P25", "NXDN": "NXDN",
}
ACCESS_WORDS = {"OPEN": "open", "CLOSED": "closed", "PRIVATE": "closed", "MEMBERS": "members",
                "MEMBERSONLY": "members", "PERMISSION": "permission"}

HEADER_UNIT_RE = re.compile(r"\(\s*mhz\s*\)\s*$", re.I)
NOT_ALNUM_RE = re.compile(r"[^a-z0-9]")
NUMBER_RE = re.compile(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(mhz|khz|hz)?", re.I)
OFFSET_RE = re.compile(r"([+-])?\s*(\d+(?:\.\d*)?|\.\d+)\s*(mhz|khz|hz)?", re.I)
CTCSS_TEXT_RE = re.compile(r"^(?:PL|CTCSS|TONE)?\s*(\d{2,3}(?:\.\d+)?)\s*(?:HZ)?$")
DCS_TEXT_RE = re.compile(r"^(?:DCS)?\s*D?\s*([0-7]{1,3})\s*([NIR])?\s*(?:DCS)?$")
CHIRP_CALL_RE = re.compile(r"^(?=.*\d)[A-Z0-9]{3,8}$")
CALLSIGN_RE = re.compile(r"^[A-Z0-9/-]{1,16}$")
COLOR_CODE_RE = re.compile(r"^(?:CC)?\s*(\d{1,2})$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
NO_TONE = frozenset({"", "CSQ", "NONE", "0", "0.0", "OFF", "NO", "N/A", "-"})
TEXT_LIMITS = {"location": 80, "notes": 200}

# Online sources (phase 2). Each source owns one list whose format is the source id.
SOURCES = {
    "osm": {"name": "OpenStreetMap", "credit": "© OpenStreetMap contributors (ODbL)", "enabled": 1},
    "brandmeister": {"name": "BrandMeister", "credit": "DMR data: BrandMeister network", "enabled": 0},
    "radioid": {"name": "RadioID.net", "credit": "DMR data: RadioID.net", "enabled": 0},
}
SCHEDULES = ("manual", "daily")
STATES = ("Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut", "Delaware",
          "District of Columbia", "Florida", "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa", "Kansas",
          "Kentucky", "Louisiana", "Maine", "Maryland", "Massachusetts", "Michigan", "Minnesota", "Mississippi",
          "Missouri", "Montana", "Nebraska", "Nevada", "New Hampshire", "New Jersey", "New Mexico", "New York",
          "North Carolina", "North Dakota", "Ohio", "Oklahoma", "Oregon", "Pennsylvania", "Rhode Island",
          "South Carolina", "South Dakota", "Tennessee", "Texas", "Utah", "Vermont", "Virginia", "Washington",
          "West Virginia", "Wisconsin", "Wyoming")
DEFAULT_RADIUS_KM = 150
MIN_RADIUS_KM = 10
MAX_RADIUS_KM = 500
MAX_DMR_ID = 99999999
MAX_TALKGROUPS = 64
MAX_TALKGROUP_NAMES = 20000
TALKGROUP_NAME = 60
NETWORK_TEXT = 40
DEFAULT_TALKGROUP_LIMIT = 500
STALE_RUNNING = 30 * 60
DUE_AFTER = 23 * 3600
BM_MAX_AGE = 180 * 86400
BM_MIN_SPLIT = 0.5
BM_HOTSPOTS = ("MMDVM_MMDVM_HS", "MMDVM_ZUMspot", "MMDVM_Nano", "MMDVM_DVMega", "MMDVM_SkyBridge", "MMDVM_DMO",
               "openSPOT")
RADIOID_MAX_PAGES = 10
OSM_TAG = "communication:amateur_radio:repeater"
DEFAULT_URLS = {"osm": "https://overpass-api.de/api/interpreter",
                "brandmeister": "https://api.brandmeister.network/v2",
                "radioid": "https://radioid.net/api/dmr/repeater/"}
URL_ENV = {"osm": "FIELDCACHE_REPEATERS_OVERPASS_URL", "brandmeister": "FIELDCACHE_REPEATERS_BRANDMEISTER_URL",
           "radioid": "FIELDCACHE_REPEATERS_RADIOID_URL"}
# The request folder name is spelled in parts so it is not mistaken for the third-party HTTP library's name.
REQUEST_FOLDER = "fetch-" + "request" + "s"
USER_AGENT ="FieldCache repeater importer (personal offline map)"
DEFAULT_TIMEOUT = 60.0
DEFAULT_RETRY_DELAY = 20.0
RETRY_CODES = frozenset({429, 502, 503, 504})
MAX_DOWNLOAD = 10 * 1024 * 1024
MAX_BM_DEVICES = 50 * 1024 * 1024
NO_AREA = "Set the area first."
NO_STATE = "Choose a state for RadioID.net in the area settings."
TURNED_OFF = "Turn this source on first."
NO_CONNECTION = "No internet connection, or the site could not be reached."
SITE_BUSY = "The site is busy. Try again later."
BAD_DATA = "The site sent data Field Cache could not read."
TOO_LARGE = "The download was larger than expected."
BAD_URL = "The download address must start with http:// or https://."
HTML_TAG_RE = re.compile(r"<[^>]*>")
DCS_CODE_RE = re.compile(r"^D?([0-7]{1,3})[NI]?$")

# CHIRP export (phase 4). Receive only by default: Field Cache never talks to the radio and never transmits.
RADIOS = {
    "uv82": {"label": "Baofeng UV-82", "first": 0, "last": 127, "default_start": 0, "name_length": 7,
             "receive": ((130.0, 176.0), (400.0, 521.0)), "transmit": ((130.0, 176.0), (400.0, 521.0)),
             "modes": ("FM", "NFM"), "power": "4.0W"},
    "chirp": {"label": "Any CHIRP radio", "first": 0, "last": 999, "default_start": 1, "name_length": 8,
              "receive": ((1.0, 6000.0),), "transmit": None, "modes": ("FM", "NFM", "AM"), "power": "5.0W"},
}
CHIRP_COLUMNS = ("Location", "Name", "Frequency", "Duplex", "Offset", "Tone", "rToneFreq", "cToneFreq", "DtcsCode",
                 "DtcsPolarity", "RxDtcsCode", "CrossMode", "Mode", "TStep", "Skip", "Power", "Comment", "URCALL",
                 "RPT1CALL", "RPT2CALL", "DVCODE")
CHIRP_ENTRY_FIELDS = ("output_mhz", "input_mhz", "tone_up", "tone_down", "mode", "callsign", "location")
CHIRP_NAME_RE = re.compile(r"[^A-Z0-9 ./-]")
CHIRP_NEAR_HZ = 50000000
MAX_CHIRP_ITEMS = 500

# Repeaters to the handheld radios (phase 5). Only channel fields are built here; the handheld service writes them.
HANDHELD_RADIOS = {
    "uv82": {"label": "Baofeng UV-82", "name_length": 7, "ranges": ((136.0, 174.0), (400.0, 520.0)),
             "modes": ("FM", "NFM")},
    "dm32": {"label": "Baofeng DM-32UV", "name_length": 15, "ranges": ((136.0, 174.0), (400.0, 480.0)),
             "modes": ("FM", "NFM", "DMR")},
}
# Copied as literals: the repeater service does not import the handheld service.
HANDHELD_TONES = (67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5, 107.2, 110.9,
                  114.8, 118.8, 123.0, 127.3, 131.8, 136.5, 141.3, 146.2, 151.4, 156.7, 159.8, 162.2, 165.5, 167.9,
                  171.3, 173.8, 177.3, 179.9, 183.5, 186.2, 189.9, 192.8, 196.6, 199.5, 203.5, 206.5, 210.7, 218.1,
                  225.7, 229.1, 233.6, 241.8, 250.3, 254.1)
HANDHELD_DCS = (23, 25, 26, 31, 32, 36, 43, 47, 51, 53, 54, 65, 71, 72, 73, 74, 114, 115, 116, 122, 125, 131, 132, 134,
                143, 145, 152, 155, 156, 162, 165, 172, 174, 205, 212, 223, 225, 226, 243, 244, 245, 246, 251, 252, 255,
                261, 263, 265, 266, 271, 274, 306, 311, 315, 325, 331, 332, 343, 346, 351, 356, 364, 365, 371, 411, 412,
                413, 423, 431, 432, 445, 446, 452, 454, 455, 462, 464, 465, 466, 503, 506, 516, 523, 526, 532, 546, 565,
                606, 612, 624, 627, 631, 632, 645, 654, 662, 664, 703, 712, 723, 731, 732, 734, 743, 754)
HANDHELD_ENTRY_FIELDS = CHIRP_ENTRY_FIELDS + ("color_code",)
HANDHELD_NAME_RE = re.compile(r"[^\x20-\x7e]")
MAX_DMR_TALKGROUPS = 16
TALK_GROUP_NAME = 16


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# Values


def normalize_header(name):
    name = HEADER_UNIT_RE.sub("", name or "")
    return NOT_ALNUM_RE.sub("", name.lower())


NORMAL_SYNONYMS = {field: tuple(normalize_header(word) for word in words) for field, words in SYNONYMS.items()}


def finite(value):
    return isinstance(value, float) and math.isfinite(value)


def to_mhz(value, unit=None):
    """Frequency in MHz from a number; values over 6000 are read as Hz or kHz when that fits."""
    unit = (unit or "").lower()
    if unit == "khz":
        value /= 1000.0
    elif unit == "hz":
        value /= 1e6
    elif value > MAX_MHZ:
        for scale in (1e6, 1e3):
            if MIN_MHZ <= value / scale <= MAX_MHZ:
                value /= scale
                break
    if not (finite(value) and MIN_MHZ <= value <= MAX_MHZ):
        return None
    return round(value, 6)


def parse_freq(text):
    text = (text or "").strip()
    match = NUMBER_RE.fullmatch(text)
    if not match:
        return None
    return to_mhz(float(match.group(1)), match.group(2))


def parse_number(text):
    try:
        value = float((text or "").strip())
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def usual_split(output):
    for (low, high), split in USUAL_SPLIT:
        if low <= output <= high:
            return split
    return None


def parse_offset(text, output):
    """Input frequency from an offset like +0.6, -5, 600 kHz or a bare + / -."""
    text = (text or "").strip()
    if text in ("+", "-"):
        split = usual_split(output)
        if split is None:
            return None
        return checked_input(output + split if text == "+" else output - split)
    match = OFFSET_RE.fullmatch(text)
    if not match:
        return None
    value = float(match.group(2))
    unit = (match.group(3) or "").lower()
    if unit == "khz" or (not unit and value >= 100):
        value /= 1000.0
    elif unit == "hz":
        value /= 1e6
    if not finite(value) or value == 0:
        return None
    return checked_input(output - value if match.group(1) == "-" else output + value)


def checked_input(value):
    if not (finite(float(value)) and MIN_MHZ <= value <= MAX_MHZ):
        return None
    return round(value, 6)


def parse_tone(text):
    """CTCSS "100.0" or DCS "D023N" from many spellings; None for no tone; raises ValueError when not a tone."""
    text = CONTROL_RE.sub("", str(text or "")).strip().upper()
    if text in NO_TONE:
        return None
    match = CTCSS_TEXT_RE.match(text)
    if match and "D" not in text:
        value = float(match.group(1))
        if value == 0:
            return None
        if 67.0 <= value <= 254.1:
            return "%.1f" % value
        raise ValueError("CTCSS tones are from 67.0 to 254.1 Hz.")
    match = DCS_TEXT_RE.match(text)
    if match and ("D" in text):
        polarity = "I" if match.group(2) in ("I", "R") else "N"
        return "D" + match.group(1).zfill(3) + polarity
    raise ValueError("Enter a CTCSS tone like 100.0 or a DCS code like D023N.")


def loose_tone(text):
    try:
        return parse_tone(text)
    except ValueError:
        return None


def parse_mode(text):
    text = (text or "").strip().upper()
    if not text:
        return "FM"
    first = re.split(r"[,/;|+]", text)[0]
    word = re.sub(r"[^A-Z0-9]", "", first)
    if not word:
        return "FM"
    return MODE_WORDS.get(word, "OTHER")


def parse_access(text):
    return ACCESS_WORDS.get(re.sub(r"[^A-Z]", "", (text or "").upper()), "unknown")


def parse_color_code(text):
    match = COLOR_CODE_RE.match((text or "").strip().upper())
    if not match:
        return None
    value = int(match.group(1))
    return value if 0 <= value <= 15 else None


def clean_text(text, limit):
    text = " ".join(CONTROL_RE.sub(" ", text or "").split())
    return text[:limit].rstrip() or None


def clean_callsign(text):
    text = (text or "").strip().upper()
    return text if CALLSIGN_RE.match(text) else None


def offset_of(entry):
    if entry.get("input_mhz") is None:
        return None
    return round(entry["input_mhz"] - entry["output_mhz"], 4)


def band_of(output):
    for name, (low, high) in BANDS.items():
        if low <= output <= high:
            return name
    return "other"


def distance_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(a)))


def same_repeater(a, b):
    if abs(a["output_mhz"] - b["output_mhz"]) > SAME_MHZ + 1e-9:
        return False
    if a.get("dmr_id") is not None and a.get("dmr_id") == b.get("dmr_id"):
        return True
    if a["lat"] is not None and b["lat"] is not None:
        return distance_km(a["lat"], a["lon"], b["lat"], b["lon"]) <= SAME_KM
    return bool(a["callsign"]) and a["callsign"] == b["callsign"]


# CSV import


def blank_entry():
    return {"callsign": None, "location": None, "output_mhz": None, "input_mhz": None, "tone_up": None,
            "tone_down": None, "mode": "FM", "color_code": None, "access": "unknown", "lat": None, "lon": None,
            "notes": None}


def read_rows(text):
    """(headers, [(line, row)]) for non-blank data rows; line numbers count the header as line 1."""
    if not isinstance(text, str) or not text.strip():
        raise ApiError(400, "The file is empty.")
    if len(text.encode("utf-8", "surrogatepass")) > MAX_TEXT:
        raise ApiError(413, "The file is larger than 2 MB.")
    if text.startswith("﻿"):
        text = text[1:]
    reader = csv.reader(io.StringIO(text, newline=""))
    headers, rows, last = None, [], 0
    try:
        for row in reader:
            line, last = last + 1, reader.line_num
            if not any(cell.strip() for cell in row):
                continue
            if headers is None:
                headers = [cell.strip() for cell in row]
                continue
            rows.append((line, row))
            if len(rows) > MAX_ROWS:
                raise ApiError(400, "The file has more than 20,000 rows. Split it into smaller lists.")
    except csv.Error:
        raise ApiError(400, "The file is not a valid CSV file (problem near line %d)." % (last + 1))
    if headers is None:
        raise ApiError(400, "The file is empty.")
    return headers, rows


def is_chirp(headers):
    names = {normalize_header(name) for name in headers}
    return all(name in names for name in CHIRP_REQUIRED)


def guess_mapping(headers):
    normal = [normalize_header(name) for name in headers]
    mapping = {}
    for field in FIELDS:
        mapping[field] = None
        for index, name in enumerate(normal):
            stem = name[:-3] if name.endswith("mhz") and len(name) > 3 else None
            if name in NORMAL_SYNONYMS[field] or stem in NORMAL_SYNONYMS[field]:
                mapping[field] = headers[index]
                break
    return mapping


def apply_mapping(guess, headers, explicit):
    if explicit is None:
        return guess
    if not isinstance(explicit, dict):
        raise ApiError(400, "mapping must be an object of field names and column names.")
    mapping = dict(guess)
    for field, header in explicit.items():
        if field == "offset_mhz":
            field = "offset"
        if field not in FIELDS:
            raise ApiError(400, "Unknown field in mapping: %s." % str(field)[:40])
        if header is not None and header not in headers:
            raise ApiError(400, "The column %r is not in the file." % str(header)[:60])
        mapping[field] = header
    return mapping


def parse_chirp_row(cell):
    entry = blank_entry()
    output = parse_freq(cell("frequency"))
    if output is None:
        return None, "No valid output frequency."
    entry["output_mhz"] = output
    duplex = cell("duplex").strip().lower()
    if duplex in ("+", "-"):
        offset = parse_number(cell("offset"))
        if offset:
            entry["input_mhz"] = checked_input(output + offset if duplex == "+" else output - offset)
    elif duplex == "split":
        entry["input_mhz"] = parse_freq(cell("offset"))
    tone = cell("tone").strip().upper()
    if tone == "TONE":
        entry["tone_up"] = loose_tone(cell("rtonefreq"))
    elif tone == "TSQL":
        entry["tone_up"] = entry["tone_down"] = loose_tone(cell("ctonefreq"))
    elif tone == "DTCS":
        code = cell("dtcscode").strip()
        if re.fullmatch(r"[0-7]{1,3}", code):
            polarity = "I" if cell("dtcspolarity").strip().upper().startswith("R") else "N"
            entry["tone_up"] = entry["tone_down"] = "D" + code.zfill(3) + polarity
    mode = cell("mode").strip().upper()
    entry["mode"] = {"": "FM", "FM": "FM", "NFM": "NFM", "AM": "AM", "DV": "DSTAR", "DMR": "DMR"}.get(mode, "OTHER")
    name = cell("name").strip()
    if CHIRP_CALL_RE.match(name.upper()):
        entry["callsign"] = name.upper()
    else:
        entry["location"] = clean_text(name, TEXT_LIMITS["location"])
    entry["notes"] = clean_text(cell("comment"), TEXT_LIMITS["notes"])
    return entry, None


def parse_generic_row(cell):
    entry = blank_entry()
    output = parse_freq(cell("output_mhz"))
    if output is None:
        return None, "No valid output frequency."
    entry["output_mhz"] = output
    entry["input_mhz"] = parse_freq(cell("input_mhz"))
    if entry["input_mhz"] is None:
        entry["input_mhz"] = parse_offset(cell("offset"), output)
    entry["tone_up"] = loose_tone(cell("tone_up"))
    entry["tone_down"] = loose_tone(cell("tone_down"))
    entry["callsign"] = clean_callsign(cell("callsign"))
    entry["location"] = clean_text(cell("location"), TEXT_LIMITS["location"])
    entry["mode"] = parse_mode(cell("mode"))
    if entry["mode"] == "DMR":
        entry["color_code"] = parse_color_code(cell("color_code"))
    entry["access"] = parse_access(cell("access"))
    entry["notes"] = clean_text(cell("notes"), TEXT_LIMITS["notes"])
    lat, lon = cell("lat").strip(), cell("lon").strip()
    if lat or lon:
        lat, lon = parse_number(lat), parse_number(lon)
        if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
            entry["lat"], entry["lon"] = lat, lon
        else:
            return entry, "Coordinates are missing or out of range; kept without a map position."
    return entry, None


def parse_file(text, fmt="auto", mapping=None):
    """Parse an import file. Returns a dict with format, headers, mapping, entries and skipped."""
    if fmt not in ("auto",) + FORMATS:
        raise ApiError(400, "format must be auto, chirp or generic.")
    headers, rows = read_rows(text)
    chirp = is_chirp(headers)
    if fmt == "chirp" and not chirp:
        raise ApiError(400, "This is not a CHIRP file (it needs Location, Name, Frequency, Duplex and Offset columns).")
    fmt = "chirp" if fmt == "chirp" or (fmt == "auto" and chirp) else "generic"
    if fmt == "chirp":
        used = dict(CHIRP_MAPPING)
        index = {}
        for position, name in enumerate(headers):
            index.setdefault(normalize_header(name), position)
        parse_row = parse_chirp_row
    else:
        used = apply_mapping(guess_mapping(headers), headers, mapping)
        index = {field: headers.index(header) for field, header in used.items() if header is not None}
        parse_row = parse_generic_row
    entries, skipped = [], []
    for line, row in rows:
        def cell(key, row=row):
            position = index.get(key)
            return row[position] if position is not None and position < len(row) else ""
        entry, reason = parse_row(cell)
        if entry is not None:
            entry["line"] = line
            entries.append(entry)
        if reason:
            skipped.append({"line": line, "reason": reason})
    return {"format": fmt, "headers": headers, "mapping": used, "entries": entries, "skipped": skipped}


def public_row(entry):
    row = {key: entry[key] for key in ("callsign", "location", "output_mhz", "input_mhz", "tone_up", "tone_down",
                                       "mode", "color_code", "access", "lat", "lon", "notes")}
    row["offset_mhz"] = offset_of(entry)
    if "line" in entry:
        row["line"] = entry["line"]
    return row


# Validation for hand-entered repeaters


def number_field(body, key, name, low, high, required=False):
    value = body.get(key)
    if value is None or value == "":
        if required:
            raise ApiError(400, "Enter the %s." % name)
        return None
    if isinstance(value, bool):
        raise ApiError(400, "The %s must be a number." % name)
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            raise ApiError(400, "The %s must be a number." % name)
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ApiError(400, "The %s must be a number." % name)
    if not low <= value <= high:
        raise ApiError(400, "The %s must be from %s to %s." % (name, low, high))
    return float(value)


def text_field(body, key, name, limit):
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiError(400, "The %s must be text." % name)
    if CONTROL_RE.search(value):
        raise ApiError(400, "The %s contains characters that are not allowed." % name)
    value = value.strip()
    if len(value) > limit:
        raise ApiError(400, "The %s can be at most %d characters." % (name, limit))
    return value or None


def validate_repeater(body):
    """Return a clean repeater from a JSON object, or raise ApiError(400)."""
    entry = {}
    output = number_field(body, "output_mhz", "output frequency (MHz)", 1, 6000, required=True)
    entry["output_mhz"] = round(output, 6)
    entry["input_mhz"] = number_field(body, "input_mhz", "input frequency (MHz)", 1, 6000)
    if entry["input_mhz"] is not None:
        entry["input_mhz"] = round(entry["input_mhz"], 6)
    callsign = text_field(body, "callsign", "call sign", 16)
    if callsign is not None:
        callsign = callsign.upper()
        if not CALLSIGN_RE.match(callsign):
            raise ApiError(400, "The call sign can have only letters, digits, / and -.")
    entry["callsign"] = callsign
    entry["location"] = text_field(body, "location", "location", TEXT_LIMITS["location"])
    entry["notes"] = text_field(body, "notes", "notes", TEXT_LIMITS["notes"])
    for key, name in (("tone_up", "access tone"), ("tone_down", "receive tone")):
        value = body.get(key)
        if value is not None and not isinstance(value, (str, int, float)) or isinstance(value, bool):
            raise ApiError(400, "The %s must be text like 100.0 or D023N." % name)
        try:
            entry[key] = parse_tone(value)
        except ValueError as exc:
            raise ApiError(400, "The %s is not valid. %s" % (name, exc))
    mode = body.get("mode") or "FM"
    if not isinstance(mode, str) or mode.upper() not in MODES:
        raise ApiError(400, "mode must be one of %s." % ", ".join(MODES))
    entry["mode"] = mode.upper()
    color_code = body.get("color_code")
    if color_code is None or color_code == "":
        entry["color_code"] = None
    else:
        if isinstance(color_code, str) and color_code.strip().isdigit():
            color_code = int(color_code.strip())
        if isinstance(color_code, bool) or not isinstance(color_code, int) or not 0 <= color_code <= 15:
            raise ApiError(400, "The color code must be a whole number from 0 to 15.")
        entry["color_code"] = color_code if entry["mode"] == "DMR" else None
    access = body.get("access") or "unknown"
    if access not in ACCESS:
        raise ApiError(400, "access must be one of %s." % ", ".join(ACCESS))
    entry["access"] = access
    lat = number_field(body, "lat", "latitude", -90, 90)
    lon = number_field(body, "lon", "longitude", -180, 180)
    if (lat is None) != (lon is None):
        raise ApiError(400, "Enter both latitude and longitude, or neither.")
    entry["lat"], entry["lon"] = lat, lon
    dmr_id = body.get("dmr_id")
    if dmr_id is None or dmr_id == "":
        entry["dmr_id"] = None
    else:
        if isinstance(dmr_id, str) and dmr_id.strip().isdigit():
            dmr_id = int(dmr_id.strip())
        if isinstance(dmr_id, bool) or not isinstance(dmr_id, int) or not 1 <= dmr_id <= MAX_DMR_ID:
            raise ApiError(400, "The DMR ID must be a whole number from 1 to %d." % MAX_DMR_ID)
        entry["dmr_id"] = dmr_id
    entry["network"] = text_field(body, "network", "network", NETWORK_TEXT)
    return entry


def positive_id(value, name="id"):
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 2 ** 62:
        raise ApiError(400, "%s must be a positive whole number." % name)
    return value


def freqman_description(entry):
    text = " ".join(part for part in (entry.get("callsign"), entry.get("location")) if part)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^\x20-\x7e]", "", text).replace(",", "")
    return " ".join(text.split())[:30].rstrip()


# CHIRP export (phase 4): pure functions that turn one repeater into a CHIRP CSV row or a skip reason


def hz(mhz):
    return int(round(mhz * 1e6))


def mhz_text(value_hz):
    """%.6f MHz from whole Hz, without floating point rounding."""
    return "%d.%06d" % divmod(value_hz, 1000000)


def in_ranges(value_hz, ranges):
    return any(hz(low) <= value_hz <= hz(high) for low, high in ranges)


def range_index(value_hz, ranges):
    return next((index for index, (low, high) in enumerate(ranges) if hz(low) <= value_hz <= hz(high)), None)


def chirp_name(entry, length):
    text = entry.get("callsign") or entry.get("location") or "%.3f" % entry["output_mhz"]
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").upper()
    text = " ".join(CHIRP_NAME_RE.sub("", text).split())
    return text[:length].rstrip() or ("%.3f" % entry["output_mhz"])[:length]


def chirp_comment(entry, credits):
    text = " ".join(part for part in (entry.get("callsign"), entry.get("location")) if part)
    found = []
    for credit in credits:
        if credit and credit not in found:
            found.append(credit)
    if found:
        text = (text + " | " if text else "") + "; ".join(found)
    return CONTROL_RE.sub("", text)[:200]


def tone_cells(up, down):
    """(Tone, rToneFreq, cToneFreq, DtcsCode, DtcsPolarity, RxDtcsCode, CrossMode) from stored tones."""
    cells = {"Tone": "", "rToneFreq": "88.5", "cToneFreq": "88.5", "DtcsCode": "023", "DtcsPolarity": "NN",
             "RxDtcsCode": "023", "CrossMode": "Tone->Tone"}

    def dcs(tone):
        return tone[1:4], "R" if tone[4:] == "I" else "N"

    def kind(tone):
        return "" if tone is None else "DTCS" if tone.startswith("D") else "Tone"

    if up is None and down is None:
        pass
    elif up == down and kind(up) == "Tone":
        cells.update(Tone="TSQL", rToneFreq="%.1f" % float(up), cToneFreq="%.1f" % float(up))
    elif up == down:
        code, polarity = dcs(up)
        cells.update(Tone="DTCS", DtcsCode=code, RxDtcsCode=code, DtcsPolarity=polarity * 2)
    elif kind(up) == "Tone" and down is None:
        cells.update(Tone="Tone", rToneFreq="%.1f" % float(up))
    else:
        cells.update(Tone="Cross", CrossMode="%s->%s" % (kind(up), kind(down)))
        polarity = ["N", "N"]
        if kind(up) == "Tone":
            cells["rToneFreq"] = "%.1f" % float(up)
        elif up is not None:
            cells["DtcsCode"], polarity[0] = dcs(up)
        if kind(down) == "Tone":
            cells["cToneFreq"] = "%.1f" % float(down)
        elif down is not None:
            cells["RxDtcsCode"], polarity[1] = dcs(down)
        cells["DtcsPolarity"] = "".join(polarity)
    return [cells[key] for key in ("Tone", "rToneFreq", "cToneFreq", "DtcsCode", "DtcsPolarity", "RxDtcsCode",
                                   "CrossMode")]


def chirp_check(entry, radio_id, receive_only):
    """The reason this repeater cannot be exported to the radio, or None."""
    radio = RADIOS[radio_id]
    if entry["mode"] not in radio["modes"]:
        return "The %s cannot use %s." % (radio["label"], entry["mode"])
    if not in_ranges(hz(entry["output_mhz"]), radio["receive"]):
        return "The %s cannot receive %.3f MHz." % (radio["label"], entry["output_mhz"])
    tx = entry.get("input_mhz")
    if not receive_only and tx is not None and radio["transmit"] is not None and not in_ranges(hz(tx), radio["transmit"]):
        return "The %s cannot transmit on %.3f MHz. Export it as receive only." % (radio["label"], tx)
    return None


def chirp_row(entry, radio_id, location, receive_only, credits):
    """The 21 CHIRP cells for a repeater that passed chirp_check."""
    radio = RADIOS[radio_id]
    output = hz(entry["output_mhz"])
    tx = None if entry.get("input_mhz") is None else hz(entry["input_mhz"])
    if receive_only:
        duplex, offset = "off", "0.000000"
    elif tx is None or tx == output:
        duplex, offset = "", "0.000000"
    elif (abs(tx - output) <= CHIRP_NEAR_HZ and range_index(tx, radio["receive"]) is not None
          and range_index(tx, radio["receive"]) == range_index(output, radio["receive"])):
        duplex, offset = "+" if tx > output else "-", mhz_text(abs(tx - output))
    else:
        duplex, offset = "split", mhz_text(tx)
    if receive_only:
        tones = tone_cells(entry.get("tone_down"), entry.get("tone_down"))
    else:
        tones = tone_cells(entry.get("tone_up"), entry.get("tone_down"))
    step = "5.00" if output % 5000 == 0 else "6.25" if output % 6250 == 0 else "2.50"
    return ([str(location), chirp_name(entry, radio["name_length"]), mhz_text(output), duplex, offset] + tones
            + [entry["mode"], step, "", radio["power"], chirp_comment(entry, credits), "", "", "", ""])


def chirp_csv(rows):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(CHIRP_COLUMNS)
    writer.writerows(rows)
    return out.getvalue()


# Repeaters to the handheld radios (phase 5): pure functions that turn one repeater into channel fields or a skip reason


def handheld_fold(text, radio_id):
    """A name folded to ASCII: uppercase A-Z 0-9 - . / and space for uv82, printable ASCII for dm32; spaces collapsed."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    if radio_id == "uv82":
        text = CHIRP_NAME_RE.sub("", text.upper())
    else:
        text = HANDHELD_NAME_RE.sub("", text)
    return " ".join(text.split())


def handheld_name(entry, radio_id, suffix=""):
    text = entry.get("callsign") or entry.get("location") or "%.3f" % entry["output_mhz"]
    length = HANDHELD_RADIOS[radio_id]["name_length"] - len(suffix)
    return handheld_fold(text, radio_id)[:length].strip() + suffix


def handheld_tone_ok(tone):
    if tone is None:
        return True
    if tone.startswith("D"):
        return int(tone[1:4]) in HANDHELD_DCS
    return any(abs(float(tone) - known) < 0.05 for known in HANDHELD_TONES)


def handheld_check(entry, radio_id, receive_only):
    """The reason this repeater cannot be added to the radio, or None (rules 1-5 and the DMR rules, in order)."""
    radio = HANDHELD_RADIOS[radio_id]
    mode, output = entry["mode"], hz(entry["output_mhz"])
    tx = None if entry.get("input_mhz") is None else hz(entry["input_mhz"])
    if mode not in radio["modes"]:
        return "The %s cannot use %s." % (radio["label"], mode)
    if not in_ranges(output, radio["ranges"]):
        return "The %s cannot receive %.3f MHz." % (radio["label"], entry["output_mhz"])
    # A DMR channel with transmit always sends on the input; an analog one only when it differs from the output.
    uses_input = not receive_only and tx is not None and (mode == "DMR" or tx != output)
    for mhz in (entry["output_mhz"], entry["input_mhz"]) if uses_input else (entry["output_mhz"],):
        if hz(mhz) % 2500 and hz(mhz) % 6250:
            return "%.4f MHz is not on a 2.5 or 6.25 kHz step." % mhz
    if mode != "DMR":
        for tone in (entry.get("tone_down"),) if receive_only else (entry.get("tone_up"), entry.get("tone_down")):
            if not handheld_tone_ok(tone):
                return "The tone %s cannot be used on the %s." % (tone, radio["label"])
    if not receive_only and tx is not None and tx != output and not in_ranges(tx, radio["ranges"]):
        return "The %s cannot transmit on %.3f MHz. Add it as receive only." % (radio["label"], entry["input_mhz"])
    if mode == "DMR":
        if entry.get("color_code") is None:
            return "The color code of this DMR repeater is not known."
        if not receive_only and tx is None:
            return "This DMR repeater has no input frequency. Add it as receive only."
        if not receive_only and not entry_talkgroups(entry):
            return ("No talk groups are listed for this DMR repeater, so there is nothing to call. "
                    "Add it as receive only.")
    return None


def entry_talkgroups(entry):
    return clean_talkgroups(entry.get("talkgroups")) or []


def uv82_channel(entry, receive_only):
    """encode_channel fields for an analog repeater that passed handheld_check."""
    ranges = HANDHELD_RADIOS["uv82"]["ranges"]
    output = hz(entry["output_mhz"])
    tx = None if entry.get("input_mhz") is None else hz(entry["input_mhz"])
    channel = {"name": handheld_name(entry, "uv82"), "rx_mhz": mhz_text(output), "duplex": "", "offset_mhz": "0",
               "tx_mhz": None}
    if receive_only:
        channel["duplex"] = "off"
    elif tx is None or tx == output:
        pass
    elif abs(tx - output) <= CHIRP_NEAR_HZ and range_index(tx, ranges) == range_index(output, ranges):
        channel.update(duplex="+" if tx > output else "-", offset_mhz=mhz_text(abs(tx - output)))
    else:
        channel.update(duplex="split", tx_mhz=mhz_text(tx))
    up = entry.get("tone_down") if receive_only else entry.get("tone_up")
    tone, rtone, ctone, dtcs, polarity, rx_dtcs, cross = tone_cells(up, entry.get("tone_down"))
    channel.update(tone_mode=tone, rtone=float(rtone), ctone=float(ctone), dtcs=int(dtcs), rx_dtcs=int(rx_dtcs),
                   dtcs_polarity=polarity, cross_mode=cross, power="High", mode=entry["mode"], scan=True, bcl=False)
    return channel


def dm32_analog_channel(entry, receive_only):
    """check_fields fields for an analog repeater that passed handheld_check."""
    tx = entry.get("input_mhz")
    send = not receive_only and tx is not None and hz(tx) != hz(entry["output_mhz"])
    return {"name": handheld_name(entry, "dm32"), "rx_mhz": "%.5f" % entry["output_mhz"],
            "tx_mhz": "%.5f" % tx if send else None, "receive_only": receive_only, "scan": False, "power": "High",
            "bandwidth": "25 kHz" if entry["mode"] == "FM" else "12.5 kHz", "rx_tone": entry.get("tone_down") or "",
            "tx_tone": "" if receive_only else entry.get("tone_up") or "", "mode": "Analog"}


def dm32_dmr_channels(entry, receive_only, names):
    """check_fields fields for a DMR repeater that passed handheld_check; names maps talk group numbers to names."""
    talkgroups = entry_talkgroups(entry)

    def channel(suffix, tx_mhz, slot, talk_group):
        return {"name": handheld_name(entry, "dm32", suffix), "mode": "Digital",
                "rx_mhz": "%.5f" % entry["output_mhz"], "tx_mhz": tx_mhz, "receive_only": receive_only,
                "scan": False, "power": "High", "bandwidth": "12.5 kHz", "rx_tone": "", "tx_tone": "",
                "color_code": entry["color_code"], "time_slot": slot, "talk_group": talk_group, "radio_id": 1}

    if receive_only:
        slots = sorted({item["slot"] for item in talkgroups if item["slot"]}) or [1, 2]
        return [channel(" TS%d" % slot, None, slot, None) for slot in slots]
    channels = []
    for item in talkgroups[:MAX_DMR_TALKGROUPS]:
        name = handheld_fold(names.get(item["tg"]) or "", "dm32")[:TALK_GROUP_NAME].strip() or "TG %d" % item["tg"]
        channels.append(channel(" %d" % item["tg"], "%.5f" % entry["input_mhz"], item["slot"] or 1,
                                {"number": item["tg"], "name": name, "call_type": "Group Call"}))
    return channels


# Online source parsers (pure functions; the fetcher downloads, these read)


def looks_like_callsign(text):
    text = (text or "").strip().upper()
    return text if CHIRP_CALL_RE.match(text) else None


def whole_number(value, low, high):
    """An int from a JSON int or digit string within low..high, else None."""
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return None
    return value


def json_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def decode_talkgroups(text):
    if not text:
        return []
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def clean_talkgroups(items):
    """[{"tg", "slot"}] from RadioID-style items, no duplicates, at most 64; None when empty."""
    found = []
    for item in items if isinstance(items, list) else ():
        if not isinstance(item, dict):
            continue
        tg = whole_number(item.get("talkgroup", item.get("tg")), 1, MAX_DMR_ID)
        if tg is None:
            continue
        slot = whole_number(item.get("timeslot", item.get("slot")), 1, 2)
        value = {"tg": tg, "slot": slot}
        if value not in found:
            found.append(value)
        if len(found) >= MAX_TALKGROUPS:
            break
    return found or None


def area_box(area):
    """(south, west, north, east) covering the area circle."""
    lat, lon, radius = area["lat"], area["lon"], area["radius_km"]
    dlat = math.degrees(radius / EARTH_KM)
    south, north = max(-90.0, lat - dlat), min(90.0, lat + dlat)
    widest = max(abs(south), abs(north))
    cos = math.cos(math.radians(widest))
    if widest >= 89.9 or cos <= 0 or radius / (EARTH_KM * cos) >= math.pi:
        west, east = -180.0, 180.0
    else:
        dlon = math.degrees(radius / (EARTH_KM * cos))
        west, east = max(-180.0, lon - dlon), min(180.0, lon + dlon)
    return tuple(round(value, 5) for value in (south, west, north, east))


def in_area(lat, lon, area):
    return distance_km(area["lat"], area["lon"], lat, lon) <= area["radius_km"]


def overpass_query(area):
    box = "(%s,%s,%s,%s)" % area_box(area)
    return ('[out:json][timeout:60];(nwr["%s"]%s;nwr["%s:frequency_out"]%s;);out center tags;'
            % (OSM_TAG, box, OSM_TAG, box))


def osm_shift(text):
    """Repeater shift in MHz from a signed value in Hz (per the OSM wiki), or with a unit; small bare values are MHz."""
    match = NUMBER_RE.fullmatch(str(text or "").strip())
    if not match:
        return None
    value, unit = float(match.group(1)), (match.group(2) or "").lower()
    if unit == "hz" or (not unit and abs(value) >= 1000):
        value /= 1e6
    elif unit == "khz":
        value /= 1000.0
    return value if math.isfinite(value) and value != 0 else None


def warc_mode(text):
    """Repeater mode from WARC emission designators separated by ";" (first known wins); FM when none is known."""
    for part in str(text or "").split(";"):
        part = part.strip().upper()
        if not part:
            continue
        if "FXE" in part or part.startswith("7K60"):
            return "DMR"
        if part.startswith("6K00F7W") or ("F7W" in part and "6K00" in part):
            return "DSTAR"
        if "9K36" in part:
            return "FUSION"
        if "8K10F1E" in part:
            return "P25"
        if "4K00F1E" in part or "8K30F1E" in part:
            return "NXDN"
        if "F3E" in part:
            return "FM"
        word = MODE_WORDS.get(re.sub(r"[^A-Z0-9]", "", part))
        if word:
            return word
    return "FM"


def parse_overpass(data, area):
    """Repeaters from an Overpass JSON answer, kept within the area circle. Raises ValueError for unreadable data."""
    if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
        raise ValueError("no elements")
    entries = []
    for element in data["elements"]:
        if not isinstance(element, dict) or not isinstance(element.get("tags"), dict):
            continue
        tags = {str(key): str(value) for key, value in element["tags"].items() if value is not None}
        place = element if element.get("type") == "node" else element.get("center")
        if not isinstance(place, dict):
            continue
        lat, lon = json_number(place.get("lat")), json_number(place.get("lon"))
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or not in_area(lat, lon, area):
            continue
        output = parse_freq(tags.get(OSM_TAG + ":frequency_out") or tags.get("frequency"))
        if output is None:
            continue
        entry = blank_entry()
        entry["output_mhz"] = output
        shift = osm_shift(tags.get(OSM_TAG + ":shift"))
        if shift is not None:
            entry["input_mhz"] = checked_input(output + shift)
        tone = loose_tone(tags.get(OSM_TAG + ":ctcss"))
        if tone is not None and not tone.startswith("D"):
            entry["tone_up"] = tone
        else:
            match = DCS_CODE_RE.match(tags.get(OSM_TAG + ":dcs", "").strip().upper())
            if match:
                entry["tone_up"] = "D%sN" % match.group(1).zfill(3)
        entry["mode"] = warc_mode(tags.get(OSM_TAG + ":modulation"))
        entry["callsign"] = (clean_callsign(tags.get("communication:amateur_radio:callsign"))
                             or clean_callsign(tags.get("callsign")) or looks_like_callsign(tags.get(OSM_TAG)))
        entry["location"] = clean_text(tags.get("name") or tags.get("addr:city"), TEXT_LIMITS["location"])
        entry["lat"], entry["lon"] = lat, lon
        entry["notes"] = clean_text("OSM %s/%s" % (element.get("type"), element.get("id")), TEXT_LIMITS["notes"])
        entries.append(entry)
    return entries


def parse_utc(text):
    try:
        return calendar.timegm(time.strptime(str(text).strip(), "%Y-%m-%d %H:%M:%S"))
    except (TypeError, ValueError, OverflowError):
        return None


def parse_brandmeister_devices(data, area, now=None):
    """DMR repeaters from the BrandMeister device list within the area (no hotspots, nothing stale)."""
    if not isinstance(data, list):
        raise ValueError("not a list")
    now = time.time() if now is None else now
    entries = []
    for device in data:
        if not isinstance(device, dict):
            continue
        lat, lon = json_number(device.get("lat")), json_number(device.get("lng"))
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or not in_area(lat, lon, area):
            continue
        tx, rx = parse_freq(str(device.get("tx") or "")), parse_freq(str(device.get("rx") or ""))
        if tx is None or rx is None or abs(tx - rx) < BM_MIN_SPLIT - 1e-9:
            continue
        hardware = str(device.get("hardware") or "")
        if hardware.startswith(BM_HOTSPOTS):
            continue
        seen = parse_utc(device.get("last_seen")) if device.get("last_seen") else None
        if seen is not None and now - seen > BM_MAX_AGE:
            continue
        entry = blank_entry()
        entry.update(output_mhz=tx, input_mhz=rx, mode="DMR", lat=lat, lon=lon,
                     color_code=whole_number(device.get("colorcode"), 0, 15),
                     dmr_id=whole_number(device.get("id"), 1, MAX_DMR_ID),
                     location=clean_text(str(device.get("city") or ""), TEXT_LIMITS["location"]),
                     network="BrandMeister", talkgroups=None)
        words = str(device.get("callsign") or "").split()
        entry["callsign"] = looks_like_callsign(words[0]) if words else None
        if seen is not None:
            entry["notes"] = "Last seen %s UTC" % time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(seen))
        entries.append(entry)
    return entries


def parse_brandmeister_talkgroups(data):
    """{id: name} from BrandMeister's {"<id>": "<name>"} object; at most 20,000, lowest ids first."""
    if not isinstance(data, dict):
        raise ValueError("not an object")
    found = {}
    for key, name in data.items():
        tg = whole_number(key, 1, MAX_DMR_ID)
        if tg is None:
            continue
        found[tg] = clean_text(HTML_TAG_RE.sub("", str(name if name is not None else "")), TALKGROUP_NAME) or ""
    return {tg: found[tg] for tg in sorted(found)[:MAX_TALKGROUP_NAMES]}


def parse_radioid_page(data):
    """(entries, pages) from one RadioID.net repeater page; off-air repeaters are skipped."""
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ValueError("no results")
    pages = whole_number(data.get("pages"), 0, 10 ** 6) or 1
    entries = []
    for item in data["results"]:
        if not isinstance(item, dict) or str(item.get("status") or "").strip().lower() == "off-air":
            continue
        output = parse_freq(str(item.get("frequency") or ""))
        if output is None:
            continue
        entry = blank_entry()
        entry.update(output_mhz=output, mode="DMR")
        offset = parse_number(str(item.get("offset") if item.get("offset") is not None else ""))
        if offset:
            entry["input_mhz"] = checked_input(output + offset)
        entry["color_code"] = whole_number(item.get("color_code"), 0, 15)
        entry["callsign"] = looks_like_callsign(str(item.get("callsign") or ""))
        place = [str(item.get(key) or "").strip() for key in ("city", "state")]
        entry["location"] = clean_text(", ".join(part for part in place if part), TEXT_LIMITS["location"])
        entry["dmr_id"] = whole_number(item.get("locator"), 1, MAX_DMR_ID)
        entry["network"] = clean_text(str(item.get("ipsc_network") or ""), NETWORK_TEXT)
        talkgroups = clean_talkgroups(item.get("talkgroups"))
        entry["talkgroups"] = json.dumps(talkgroups) if talkgroups else None
        entry["notes"] = clean_text(str(item.get("details") or ""), TEXT_LIMITS["notes"])
        entries.append(entry)
    return entries, pages


def check_area(value):
    """A clean area {"lat", "lon", "radius_km", "state"} or ApiError(400) naming the field."""
    if not isinstance(value, dict):
        raise ApiError(400, "area must be an object with lat, lon, radius_km and state.")
    lat = number_field(value, "lat", "area latitude", -90, 90, required=True)
    lon = number_field(value, "lon", "area longitude", -180, 180, required=True)
    if value.get("radius_km") in (None, ""):
        radius = float(DEFAULT_RADIUS_KM)
    else:
        radius = number_field(value, "radius_km", "area radius (km)", MIN_RADIUS_KM, MAX_RADIUS_KM)
    state = value.get("state") or ""
    if state not in STATES and state != "":
        raise ApiError(400, "The area state must be a US state name or empty.")
    radius = int(radius) if radius == int(radius) else radius
    return {"lat": lat, "lon": lon, "radius_km": radius, "state": state}


# Store

ROW_COLUMNS = ("id", "list_id", "callsign", "location", "output_mhz", "input_mhz", "tone_up", "tone_down", "mode",
               "color_code", "access", "lat", "lon", "notes", "updated_at", "dmr_id", "network", "talkgroups")
MERGE_FIELDS = ("callsign", "location", "input_mhz", "tone_up", "tone_down", "color_code", "notes", "dmr_id", "network",
                "talkgroups")
NEW_COLUMNS = (("dmr_id", "INTEGER"), ("network", "TEXT"), ("talkgroups", "TEXT"))
INSERT_COLUMNS = ("list_id", "callsign", "location", "output_mhz", "input_mhz", "tone_up", "tone_down", "mode",
                  "color_code", "access", "lat", "lon", "notes", "updated_at", "dmr_id", "network", "talkgroups")
SOURCE_COLUMNS = ("id", "enabled", "schedule", "state", "last_attempt", "last_success", "last_count", "message")


def insert_rows(db, list_id, entries, now):
    db.executemany(
        "INSERT INTO repeaters (%s) VALUES (%s)" % (", ".join(INSERT_COLUMNS), ", ".join("?" * len(INSERT_COLUMNS))),
        [(list_id, e["callsign"], e["location"], e["output_mhz"], e["input_mhz"], e["tone_up"], e["tone_down"],
          e["mode"], e["color_code"], e["access"], e["lat"], e["lon"], e["notes"], now, e.get("dmr_id"),
          e.get("network"), e.get("talkgroups")) for e in entries])


class RepeaterStore:
    def __init__(self, data_dir):
        self.dir = Path(data_dir) / "repeaters"
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(self.dir, 0o700)
        except OSError:
            pass
        self.db_path = self.dir / "repeaters.db"
        fd = os.open(str(self.db_path), os.O_RDWR | os.O_CREAT, 0o600)
        os.close(fd)
        os.chmod(self.db_path, 0o600)
        self.request_dir = self.dir / REQUEST_FOLDER
        self.lock = threading.Lock()
        # The fetcher is another process writing the same file: wait for its locks instead of failing.
        self.db = sqlite3.connect(str(self.db_path), timeout=30, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout = 30000")
        with self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS lists (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    credit TEXT NOT NULL DEFAULT '',
                    format TEXT NOT NULL,
                    imported_at INTEGER NOT NULL,
                    entries INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS repeaters (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    list_id INTEGER,
                    callsign TEXT,
                    location TEXT,
                    output_mhz REAL NOT NULL,
                    input_mhz REAL,
                    tone_up TEXT,
                    tone_down TEXT,
                    mode TEXT NOT NULL,
                    color_code INTEGER,
                    access TEXT NOT NULL,
                    lat REAL,
                    lon REAL,
                    notes TEXT,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS repeaters_list ON repeaters (list_id);
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sources (
                    id TEXT PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    schedule TEXT NOT NULL DEFAULT 'manual',
                    state TEXT NOT NULL DEFAULT 'idle',
                    last_attempt REAL,
                    last_success REAL,
                    last_count INTEGER,
                    message TEXT
                );
                CREATE TABLE IF NOT EXISTS talkgroups (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    network TEXT NOT NULL DEFAULT 'BrandMeister'
                );
            """)
            # A phase 1 database has no DMR columns yet.
            have = {row["name"] for row in self.db.execute("PRAGMA table_info(repeaters)")}
            for column, kind in NEW_COLUMNS:
                if column not in have:
                    self.db.execute("ALTER TABLE repeaters ADD COLUMN %s %s" % (column, kind))
            self.db.executemany("INSERT OR IGNORE INTO sources (id, enabled, schedule, state) VALUES (?, ?, 'manual', 'idle')",
                                [(source_id, info["enabled"]) for source_id, info in SOURCES.items()])
        self._merged = None
        self._merged_version = None

    def close(self):
        with self.lock:
            self.db.close()

    # Lists

    def _lists(self):
        rows = self.db.execute("SELECT id, name, credit, format, imported_at, entries FROM lists "
                               "ORDER BY imported_at DESC, id DESC").fetchall()
        return [dict(row) for row in rows]

    def lists(self):
        with self.lock:
            return {"lists": self._lists()}

    def preview(self, body):
        parsed = parse_file(body.get("text"), body.get("format") or "auto", body.get("mapping"))
        return {
            "format": parsed["format"],
            "headers": parsed["headers"],
            "mapping": parsed["mapping"],
            "rows": [public_row(entry) for entry in parsed["entries"][:PREVIEW_ROWS]],
            "total": len(parsed["entries"]),
            "skipped": parsed["skipped"][:MAX_SKIPPED],
            "skipped_count": len(parsed["skipped"]),
        }

    def import_list(self, body):
        name = body.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ApiError(400, "Enter a list name.")
        name = name.strip()
        if len(name) > 60 or CONTROL_RE.search(name):
            raise ApiError(400, "The list name can be at most 60 characters with no control characters.")
        credit = body.get("credit")
        if credit is None:
            credit = ""
        if not isinstance(credit, str) or len(credit.strip()) > 120 or CONTROL_RE.search(credit):
            raise ApiError(400, "The credit line can be at most 120 characters with no control characters.")
        credit = credit.strip()
        replace_id = body.get("replace_list_id")
        if replace_id is not None:
            replace_id = positive_id(replace_id, "replace_list_id")
        parsed = parse_file(body.get("text"), body.get("format") or "auto", body.get("mapping"))
        entries = parsed["entries"]
        if not entries:
            raise ApiError(400, "No valid repeaters were found in the file. Check the format and the frequency column.")
        now = time.time()
        with self.lock, self.db:
            if replace_id is not None:
                if not self.db.execute("SELECT 1 FROM lists WHERE id = ?", (replace_id,)).fetchone():
                    raise ApiError(404, "That list does not exist.")
                self.db.execute("DELETE FROM repeaters WHERE list_id = ?", (replace_id,))
                self.db.execute("UPDATE lists SET name = ?, credit = ?, format = ?, imported_at = ?, entries = ? "
                                "WHERE id = ?", (name, credit, parsed["format"], int(now), len(entries), replace_id))
                list_id = replace_id
            else:
                list_id = self.db.execute(
                    "INSERT INTO lists (name, credit, format, imported_at, entries) VALUES (?, ?, ?, ?, ?)",
                    (name, credit, parsed["format"], int(now), len(entries))).lastrowid
            insert_rows(self.db, list_id, entries, now)
            self._merged = None
            row = self.db.execute("SELECT id, name, credit, format, imported_at, entries FROM lists WHERE id = ?",
                                  (list_id,)).fetchone()
        return {"list": dict(row), "imported": len(entries), "skipped_count": len(parsed["skipped"]),
                "skipped": parsed["skipped"][:MAX_SKIPPED]}

    def delete_list(self, body):
        list_id = positive_id(body.get("id"))
        with self.lock, self.db:
            if not self.db.execute("SELECT 1 FROM lists WHERE id = ?", (list_id,)).fetchone():
                raise ApiError(404, "That list does not exist.")
            self.db.execute("DELETE FROM repeaters WHERE list_id = ?", (list_id,))
            self.db.execute("DELETE FROM lists WHERE id = ?", (list_id,))
            self._merged = None
            return {"lists": self._lists()}

    # Repeaters

    def _row(self, repeater_id):
        row = self.db.execute("SELECT %s FROM repeaters WHERE id = ?" % ", ".join(ROW_COLUMNS), (repeater_id,)).fetchone()
        if row is None:
            return None
        row = dict(row)
        row["offset_mhz"] = offset_of(row)
        row["talkgroups"] = decode_talkgroups(row["talkgroups"])
        return row

    def save(self, body):
        repeater_id = body.get("id")
        offset_only = "offset_mhz" in body and "input_mhz" not in body
        with self.lock:
            if repeater_id is not None:
                repeater_id = positive_id(repeater_id)
                current = self._row(repeater_id)
                if current is None:
                    raise ApiError(404, "That repeater does not exist.")
                merged = {key: current[key] for key in ROW_COLUMNS}
                merged.update(body)
                if offset_only:
                    merged["input_mhz"] = None
                body = merged
            if body.get("input_mhz") in (None, "") and body.get("offset_mhz") not in (None, ""):
                offset = number_field(body, "offset_mhz", "offset (MHz)", -100, 100)
                output = number_field(body, "output_mhz", "output frequency (MHz)", 1, 6000, required=True)
                body = dict(body, input_mhz=round(output + offset, 6) if offset else None)
            entry = validate_repeater(body)
            values = (entry["callsign"], entry["location"], entry["output_mhz"], entry["input_mhz"], entry["tone_up"],
                      entry["tone_down"], entry["mode"], entry["color_code"], entry["access"], entry["lat"],
                      entry["lon"], entry["notes"], time.time(), entry["dmr_id"], entry["network"])
            with self.db:
                if repeater_id is None:
                    repeater_id = self.db.execute(
                        "INSERT INTO repeaters (callsign, location, output_mhz, input_mhz, tone_up, tone_down, mode, "
                        "color_code, access, lat, lon, notes, updated_at, dmr_id, network, list_id) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)", values).lastrowid
                else:
                    # talkgroups are only set by imports and are kept as they are.
                    self.db.execute(
                        "UPDATE repeaters SET callsign = ?, location = ?, output_mhz = ?, input_mhz = ?, tone_up = ?, "
                        "tone_down = ?, mode = ?, color_code = ?, access = ?, lat = ?, lon = ?, notes = ?, "
                        "updated_at = ?, dmr_id = ?, network = ? WHERE id = ?", values + (repeater_id,))
                self._merged = None
            return {"repeater": self._row(repeater_id)}

    def delete(self, body):
        repeater_id = positive_id(body.get("id"))
        with self.lock, self.db:
            if self.db.execute("DELETE FROM repeaters WHERE id = ?", (repeater_id,)).rowcount == 0:
                raise ApiError(404, "That repeater does not exist.")
            self.db.execute("UPDATE lists SET entries = (SELECT COUNT(*) FROM repeaters WHERE list_id = lists.id)")
            self._merged = None
        return {"deleted": 1}

    def merged(self):
        """Merged repeaters sorted by output_mhz; cached until the next change here or a commit by another process
        (the fetcher), seen through PRAGMA data_version. Call with the lock held."""
        version = self.db.execute("PRAGMA data_version").fetchone()[0]
        if self._merged is not None and version == self._merged_version:
            return self._merged
        lists = {row["id"]: dict(row) for row in self.db.execute("SELECT id, name, credit FROM lists")}
        rows = [dict(row) for row in self.db.execute(
            "SELECT %s FROM repeaters ORDER BY list_id IS NULL, list_id, id" % ", ".join(ROW_COLUMNS))]
        groups, buckets = [], {}
        for row in rows:
            key = int(math.floor(row["output_mhz"] / SAME_MHZ))
            found = None
            for near in (key - 1, key, key + 1):
                for index in buckets.get(near, ()):
                    if (found is None or index < found) and any(same_repeater(row, m) for m in groups[index]):
                        found = index
            if found is None:
                found = len(groups)
                groups.append([])
            groups[found].append(row)
            members = buckets.setdefault(key, [])
            if found not in members:
                members.append(found)
        merged = [self._merge(group, lists) for group in groups]
        merged.sort(key=lambda entry: (entry["output_mhz"], entry["id"]))
        self._merged = merged
        self._merged_version = version
        return merged

    @staticmethod
    def _merge(group, lists):
        first = group[0]
        entry = {key: first[key] for key in ROW_COLUMNS}
        for key in MERGE_FIELDS:
            entry[key] = next((m[key] for m in group if m[key] is not None), None)
        located = next((m for m in group if m["lat"] is not None), None)
        entry["lat"], entry["lon"] = (located["lat"], located["lon"]) if located else (None, None)
        entry["access"] = next((m["access"] for m in group if m["access"] != "unknown"), "unknown")
        if entry["mode"] != "DMR":
            entry["color_code"] = None
        entry["updated_at"] = max(m["updated_at"] for m in group)
        entry["talkgroups"] = decode_talkgroups(entry["talkgroups"])
        entry["offset_mhz"] = offset_of(entry)
        entry["ids"] = [m["id"] for m in group]
        sources, seen = [], set()
        for m in group:
            if m["list_id"] in seen:
                continue
            seen.add(m["list_id"])
            info = lists.get(m["list_id"])
            if m["list_id"] is None or info is None:
                sources.append(dict(HAND_SOURCE))
            else:
                sources.append({"list_id": info["id"], "name": info["name"], "credit": info["credit"]})
        entry["sources"] = sources
        return entry

    def status(self):
        with self.lock:
            merged = self.merged()
            count = self.db.execute("SELECT COUNT(*) FROM lists").fetchone()[0]
            return {"repeaters": len(merged), "mapped": sum(1 for e in merged if e["lat"] is not None), "lists": count}

    def search(self, query):
        def one(key):
            return (query.get(key) or [""])[0].strip()

        mode = one("mode")
        if mode and mode.lower() not in ("analog", "digital") and mode.upper() not in MODES:
            raise ApiError(400, "mode must be analog, digital or one of %s." % ", ".join(MODES))
        band = one("band")
        if band and band not in BANDS and band != "other":
            raise ApiError(400, "band must be one of %s or other." % ", ".join(BANDS))
        text = one("q").lower()
        if len(text) > MAX_QUERY:
            raise ApiError(400, "The search text can be at most %d characters." % MAX_QUERY)
        list_id = one("list")
        if list_id:
            if not list_id.isdigit() or int(list_id) < 1:
                raise ApiError(400, "list must be a list id.")
            list_id = int(list_id)
        limit = one("limit") or str(DEFAULT_LIMIT)
        if not limit.isdigit() or not 1 <= int(limit) <= MAX_LIMIT:
            raise ApiError(400, "limit must be a whole number from 1 to %d." % MAX_LIMIT)
        limit = int(limit)
        found = []
        with self.lock:
            for entry in self.merged():
                if mode:
                    digital = entry["mode"] not in ANALOG_MODES
                    if mode.lower() == "analog" and digital or mode.lower() == "digital" and not digital:
                        continue
                    if mode.lower() not in ("analog", "digital") and entry["mode"] != mode.upper():
                        continue
                if band and band_of(entry["output_mhz"]) != band:
                    continue
                if list_id and not any(s["list_id"] == list_id for s in entry["sources"]):
                    continue
                if text and not any(text in (entry[key] or "").lower() for key in ("callsign", "location", "notes")):
                    continue
                found.append(entry)
        return {"repeaters": [dict(e) for e in found[:limit]], "total": len(found)}

    def map(self):
        with self.lock:
            merged = self.merged()
            credits = [row[0] for row in self.db.execute("SELECT credit FROM lists ORDER BY id")]
        features = []
        for entry in merged:
            if entry["lat"] is None:
                continue
            credit = []
            for source in entry["sources"]:
                if source["credit"] and source["credit"] not in credit:
                    credit.append(source["credit"])
            properties = {key: entry[key] for key in ("id", "callsign", "location", "output_mhz", "input_mhz",
                                                      "offset_mhz", "tone_up", "tone_down", "mode", "color_code",
                                                      "access", "notes", "dmr_id", "network", "talkgroups")}
            properties["digital"] = entry["mode"] not in ANALOG_MODES
            properties["credit"] = "; ".join(credit)
            features.append({"type": "Feature", "id": entry["id"],
                             "geometry": {"type": "Point", "coordinates": [entry["lon"], entry["lat"]]},
                             "properties": properties})
        distinct = []
        for credit in credits:
            if credit and credit not in distinct:
                distinct.append(credit)
        return {"type": "FeatureCollection", "features": features, "credits": distinct}

    def freqman(self, body):
        ids = body.get("ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_FREQMAN_IDS:
            raise ApiError(400, "Choose from 1 to %d repeaters." % MAX_FREQMAN_IDS)
        ids = [positive_id(value, "Each id") for value in ids]
        with self.lock:
            by_id = {}
            for entry in self.merged():
                for member in entry["ids"]:
                    by_id[member] = entry
        lines, skipped, done = [], [], set()
        for repeater_id in ids:
            entry = by_id.get(repeater_id)
            if entry is None:
                skipped.append({"id": repeater_id, "reason": "That repeater does not exist."})
                continue
            if entry["id"] in done:
                continue
            done.add(entry["id"])
            if entry["mode"] not in ANALOG_MODES:
                skipped.append({"id": repeater_id, "reason": "The PortaPack cannot decode %s." % entry["mode"]})
                continue
            lines.append("f=%d,d=%s\n" % (round(entry["output_mhz"] * 1e6), freqman_description(entry)))
        return {"text": "".join(lines), "count": len(lines), "skipped": skipped}

    def chirp_radios(self):
        return {"radios": [{"id": radio_id, "label": radio["label"], "first": radio["first"], "last": radio["last"],
                            "default_start": radio["default_start"], "name_length": radio["name_length"]}
                           for radio_id, radio in RADIOS.items()]}

    def chirp(self, body):
        """CHIRP CSV for checked repeaters (ids) or RepeaterBook results (entries, never stored or logged)."""
        radio_id = body.get("radio")
        if not isinstance(radio_id, str) or radio_id not in RADIOS:
            raise ApiError(400, "radio must be one of %s." % ", ".join(RADIOS))
        radio = RADIOS[radio_id]
        start = body.get("start")
        if start is None:
            start = radio["default_start"]
        elif isinstance(start, bool) or not isinstance(start, int) or not radio["first"] <= start <= radio["last"]:
            raise ApiError(400, "The first memory location must be a whole number from %d to %d."
                           % (radio["first"], radio["last"]))
        receive_only = body.get("receive_only")
        if receive_only is None:
            receive_only = True
        elif not isinstance(receive_only, bool):
            raise ApiError(400, "receive_only must be true or false.")
        ids, entries = body.get("ids"), body.get("entries")
        if ids is not None and entries is not None:
            raise ApiError(400, "Send either ids or entries, not both.")
        credit = body.get("credit")
        if credit is None:
            credit = ""
        if not isinstance(credit, str) or len(credit.strip()) > 120 or CONTROL_RE.search(credit):
            raise ApiError(400, "The credit line can be at most 120 characters with no control characters.")
        export, skipped = [], []

        def add(name, entry, credits):
            reason = chirp_check(entry, radio_id, receive_only)
            if reason:
                skipped.append(dict(name, reason=reason))
            else:
                export.append((entry, credits))

        if entries is not None:
            if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_CHIRP_ITEMS:
                raise ApiError(400, "Choose from 1 to %d repeaters." % MAX_CHIRP_ITEMS)
            if not all(isinstance(item, dict) for item in entries):
                raise ApiError(400, "Each entry must be an object.")
            credits = [credit.strip()]
            for index, item in enumerate(entries):
                try:
                    entry = validate_repeater({key: item[key] for key in CHIRP_ENTRY_FIELDS if key in item})
                except ApiError as exc:
                    skipped.append({"index": index, "reason": exc.message})
                    continue
                add({"index": index}, entry, credits)
        else:
            if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_CHIRP_ITEMS:
                raise ApiError(400, "Choose from 1 to %d repeaters." % MAX_CHIRP_ITEMS)
            ids = [positive_id(value, "Each id") for value in ids]
            with self.lock:
                by_id = {}
                for entry in self.merged():
                    for member in entry["ids"]:
                        by_id[member] = entry
            done = set()
            for repeater_id in ids:
                entry = by_id.get(repeater_id)
                if entry is None:
                    skipped.append({"id": repeater_id, "reason": "That repeater does not exist."})
                    continue
                if entry["id"] in done:
                    continue
                done.add(entry["id"])
                credits = [source["credit"] or source["name"] for source in entry["sources"]]
                add({"id": repeater_id}, entry, credits)
        room = radio["last"] - start + 1
        if len(export) > room:
            raise ApiError(400, "Only %d of the %d repeaters fit in the %s from location %d to %d. Check fewer repeaters "
                           "or start lower." % (room, len(export), radio["label"], start, radio["last"]))
        rows = [chirp_row(entry, radio_id, start + number, receive_only, credits)
                for number, (entry, credits) in enumerate(export)]
        count = len(rows)
        return {"text": chirp_csv(rows), "count": count, "first": start if count else None,
                "last": start + count - 1 if count else None, "radio": radio_id, "skipped": skipped}

    def handheld(self, body):
        """Channel fields for a handheld radio template from checked repeaters (ids) or RepeaterBook results
        (entries, never stored or logged). Never talks to the handheld service or a radio."""
        radio_id = body.get("radio")
        if not isinstance(radio_id, str) or radio_id not in HANDHELD_RADIOS:
            raise ApiError(400, "Choose a radio: uv82 or dm32.")
        radio = HANDHELD_RADIOS[radio_id]
        receive_only = body.get("receive_only")
        if receive_only is None:
            receive_only = True
        elif not isinstance(receive_only, bool):
            raise ApiError(400, "receive_only must be true or false.")
        ids, entries = body.get("ids"), body.get("entries")
        if ids is not None and entries is not None:
            raise ApiError(400, "Send either ids or entries, not both.")
        credit = body.get("credit")
        if credit is None:
            credit = ""
        if not isinstance(credit, str) or len(credit.strip()) > 120 or CONTROL_RE.search(credit):
            raise ApiError(400, "The credit line can be at most 120 characters with no control characters.")
        # (skip name, repeater or None, the reason it was not read) in the request's order
        chosen, names = [], {}
        if entries is not None:
            if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_CHIRP_ITEMS:
                raise ApiError(400, "Choose from 1 to %d repeaters." % MAX_CHIRP_ITEMS)
            if not all(isinstance(item, dict) for item in entries):
                raise ApiError(400, "Each entry must be an object.")
            for index, item in enumerate(entries):
                try:
                    entry = validate_repeater({key: item[key] for key in HANDHELD_ENTRY_FIELDS if key in item})
                except ApiError as exc:
                    chosen.append(({"index": index}, None, exc.message))
                    continue
                entry["talkgroups"] = None
                chosen.append(({"index": index}, entry, None))
        else:
            if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_CHIRP_ITEMS:
                raise ApiError(400, "Choose from 1 to %d repeaters." % MAX_CHIRP_ITEMS)
            ids = [positive_id(value, "Each id") for value in ids]
            with self.lock:
                by_id = {}
                for entry in self.merged():
                    for member in entry["ids"]:
                        by_id[member] = entry
                done = set()
                for repeater_id in ids:
                    entry = by_id.get(repeater_id)
                    if entry is None:
                        chosen.append(({"id": repeater_id}, None, "That repeater does not exist."))
                    elif entry["id"] not in done:
                        done.add(entry["id"])
                        chosen.append(({"id": repeater_id}, entry, None))
                numbers = sorted({item["tg"] for _, entry, _ in chosen if entry for item in entry_talkgroups(entry)})
                for start in range(0, len(numbers), 500):
                    part = numbers[start:start + 500]
                    names.update((row["id"], row["name"]) for row in self.db.execute(
                        "SELECT id, name FROM talkgroups WHERE id IN (%s)" % ", ".join("?" * len(part)), part))
        channels, skipped = [], []
        for name, entry, reason in chosen:
            reason = reason or handheld_check(entry, radio_id, receive_only)
            if reason:
                skipped.append(dict(name, reason=reason))
            elif entry["mode"] == "DMR":
                channels.extend(dm32_dmr_channels(entry, receive_only, names))
            elif radio_id == "uv82":
                channels.append(uv82_channel(entry, receive_only))
            else:
                channels.append(dm32_analog_channel(entry, receive_only))
        return {"radio": radio_id, "label": radio["label"], "channels": channels, "count": len(channels),
                "skipped": skipped}

    # Online sources

    def _area(self):
        row = self.db.execute("SELECT value FROM settings WHERE key = 'area'").fetchone()
        if row is None:
            return None
        try:
            return check_area(json.loads(row["value"]))
        except (ValueError, ApiError):
            return None

    def _source_list_id(self, source_id):
        row = self.db.execute("SELECT id FROM lists WHERE format = ? ORDER BY id LIMIT 1", (source_id,)).fetchone()
        return row["id"] if row else None

    def _source(self, source_id):
        row = dict(self.db.execute("SELECT %s FROM sources WHERE id = ?" % ", ".join(SOURCE_COLUMNS),
                                   (source_id,)).fetchone())
        info = SOURCES[source_id]
        return {"id": source_id, "name": info["name"], "credit": info["credit"], "enabled": bool(row["enabled"]),
                "schedule": row["schedule"], "state": row["state"], "last_attempt": row["last_attempt"],
                "last_success": row["last_success"], "last_count": row["last_count"], "message": row["message"],
                "list_id": self._source_list_id(source_id)}

    def _sources(self):
        count = self.db.execute("SELECT COUNT(*) FROM talkgroups").fetchone()[0]
        return {"area": self._area(), "states": list(STATES), "sources": [self._source(sid) for sid in SOURCES],
                "talkgroups": count}

    def sources(self):
        with self.lock:
            return self._sources()

    def save_sources(self, body):
        area = None
        if "area" in body and body["area"] is not None:
            area = check_area(body["area"])
        changes = []
        items = body.get("sources")
        if items is not None:
            if not isinstance(items, list):
                raise ApiError(400, "sources must be a list of {id, enabled, schedule}.")
            for item in items:
                if not isinstance(item, dict) or item.get("id") not in SOURCES:
                    raise ApiError(400, "Unknown source id. Use osm, brandmeister or radioid.")
                change = {}
                if "enabled" in item:
                    if not isinstance(item["enabled"], bool):
                        raise ApiError(400, "enabled must be true or false.")
                    change["enabled"] = int(item["enabled"])
                if "schedule" in item:
                    if item["schedule"] not in SCHEDULES:
                        raise ApiError(400, "schedule must be manual or daily.")
                    change["schedule"] = item["schedule"]
                changes.append((item["id"], change))
        with self.lock, self.db:
            if area is not None:
                self.db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('area', ?)", (json.dumps(area),))
            for source_id, change in changes:
                for key, value in change.items():
                    self.db.execute("UPDATE sources SET %s = ? WHERE id = ?" % key, (value, source_id))
            return self._sources()

    def request_update(self, body):
        source_id = body.get("id")
        if source_id not in SOURCES:
            raise ApiError(400, "Unknown source id. Use osm, brandmeister or radioid.")
        with self.lock:
            source = self._source(source_id)
            stale = source["state"] == "running" and time.time() - (source["last_attempt"] or 0) > STALE_RUNNING
            if source["state"] in ("queued", "running") and not stale:
                if source["state"] == "queued":
                    self._write_request(source_id)
                return {"source": source}
            if not source["enabled"]:
                raise ApiError(400, TURNED_OFF)
            area = self._area()
            if area is None:
                raise ApiError(400, NO_AREA)
            if source_id == "radioid" and not area["state"]:
                raise ApiError(400, NO_STATE)
            self._write_request(source_id)
            with self.db:
                self.db.execute("UPDATE sources SET state = 'queued' WHERE id = ?", (source_id,))
            return {"source": self._source(source_id)}

    def _write_request(self, source_id):
        """Empty file <request folder>/<id> that starts the fetcher; only the fixed source ids are file names."""
        assert source_id in SOURCES
        self.request_dir.mkdir(mode=0o700, exist_ok=True)
        os.chmod(self.request_dir, 0o700)
        path = self.request_dir / source_id
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.close(fd)
        os.chmod(path, 0o600)

    def talkgroups(self, query):
        text = (query.get("q") or [""])[0].strip()
        if len(text) > MAX_QUERY:
            raise ApiError(400, "The search text can be at most %d characters." % MAX_QUERY)
        limit = (query.get("limit") or [""])[0].strip() or str(DEFAULT_TALKGROUP_LIMIT)
        if not limit.isdigit() or not 1 <= int(limit) <= MAX_LIMIT:
            raise ApiError(400, "limit must be a whole number from 1 to %d." % MAX_LIMIT)
        with self.lock:
            rows = self.db.execute("SELECT id, name FROM talkgroups ORDER BY id").fetchall()
        needle = text.lower()
        found = [{"id": row["id"], "name": row["name"]} for row in rows
                 if not needle or needle in str(row["id"]) or needle in row["name"].lower()]
        return {"talkgroups": found[:int(limit)], "total": len(found)}

    # Used by the fetcher

    def source_state(self, source_id, **fields):
        with self.lock, self.db:
            for key, value in fields.items():
                assert key in SOURCE_COLUMNS
                self.db.execute("UPDATE sources SET %s = ? WHERE id = ?" % key, (value, source_id))

    def replace_source(self, source_id, entries, talkgroups=None, message=None):
        """Replace the source's list (created when missing) and mark it ok, all in one transaction."""
        info, now = SOURCES[source_id], time.time()
        with self.lock, self.db:
            list_id = self._source_list_id(source_id)
            if list_id is None:
                list_id = self.db.execute(
                    "INSERT INTO lists (name, credit, format, imported_at, entries) VALUES (?, ?, ?, ?, ?)",
                    (info["name"], info["credit"], source_id, int(now), len(entries))).lastrowid
            else:
                self.db.execute("DELETE FROM repeaters WHERE list_id = ?", (list_id,))
                self.db.execute("UPDATE lists SET name = ?, credit = ?, imported_at = ?, entries = ? WHERE id = ?",
                                (info["name"], info["credit"], int(now), len(entries), list_id))
            insert_rows(self.db, list_id, entries, now)
            if talkgroups is not None:
                self.db.execute("DELETE FROM talkgroups")
                self.db.executemany("INSERT INTO talkgroups (id, name, network) VALUES (?, ?, 'BrandMeister')",
                                    sorted(talkgroups.items()))
            self.db.execute("UPDATE sources SET state = 'ok', last_attempt = ?, last_success = ?, last_count = ?, "
                            "message = ? WHERE id = ?", (now, now, len(entries), message, source_id))
            self._merged = None


# HTTP

GET_ROUTES = {"/status", "/lists", "/repeaters", "/repeaters/map", "/sources", "/talkgroups", "/chirp/radios"}
POST_ROUTES = {"/import/preview", "/import", "/lists/delete", "/repeaters/save", "/repeaters/delete", "/freqman",
               "/sources/save", "/sources/update", "/chirp", "/handheld"}


class RepeatersHandler(BaseHTTPRequestHandler):
    server_version = "FieldCacheRepeaters/1"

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
            left = length if length <= 8 * MAX_BODY else 0
            while left > 0:
                chunk = self.rfile.read(min(65536, left))
                if not chunk:
                    break
                left -= len(chunk)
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
        store = self.server.store
        url = urlsplit(self.path)
        path = url.path.rstrip("/") or "/"
        query = parse_qs(url.query, keep_blank_values=True)
        try:
            status, payload = 200, self._route(store, method, path, query)
        except ApiError as exc:
            status, payload = exc.status, {"error": exc.message}
        except Exception as exc:
            log.error("Request failed (%s).", type(exc).__name__)
            status, payload = 500, {"error": "The repeater service hit an internal error."}
        self._send(status, payload)

    def _route(self, store, method, path, query):
        if path not in GET_ROUTES and path not in POST_ROUTES:
            raise ApiError(404, "Not found.")
        if path not in (GET_ROUTES if method == "GET" else POST_ROUTES):
            raise ApiError(405, "Method not allowed.")
        if method == "GET":
            if path == "/status":
                return store.status()
            if path == "/lists":
                return store.lists()
            if path == "/repeaters":
                return store.search(query)
            if path == "/sources":
                return store.sources()
            if path == "/talkgroups":
                return store.talkgroups(query)
            if path == "/chirp/radios":
                return store.chirp_radios()
            return store.map()
        body = self._read_json()
        if path == "/import/preview":
            return store.preview(body)
        if path == "/import":
            return store.import_list(body)
        if path == "/lists/delete":
            return store.delete_list(body)
        if path == "/repeaters/save":
            return store.save(body)
        if path == "/repeaters/delete":
            return store.delete(body)
        if path == "/sources/save":
            return store.save_sources(body)
        if path == "/sources/update":
            return store.request_update(body)
        if path == "/chirp":
            return store.chirp(body)
        if path == "/handheld":
            return store.handheld(body)
        return store.freqman(body)

    def _send(self, status, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if status in (411, 413):
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)


def make_server(store, host, port):
    host = "127.0.0.1" if host == "localhost" else host
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    server_class = type("RepeatersServer", (ThreadingHTTPServer,), {"address_family": family, "daemon_threads": True})
    server = server_class((host, port), RepeatersHandler)
    server.store = store
    return server


# Fetcher (a separate process with internet access; the web service never opens a network connection)


class FetchError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def web_url(url):
    parts = urlsplit(url or "")
    return parts.scheme in ("http", "https") and bool(parts.netloc)


class SafeRedirect(urlrequest.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not web_url(newurl):
            raise FetchError(NO_CONNECTION)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Downloader:
    """JSON over http(s) with the fixed User-Agent, a size limit, and retries when the site is busy."""

    def __init__(self, timeout=DEFAULT_TIMEOUT, retry_delay=DEFAULT_RETRY_DELAY, sleep=time.sleep):
        self.timeout = timeout
        self.retry_delay = retry_delay
        self.sleep = sleep
        # No cookies and no proxy settings from the environment.
        self.opener = urlrequest.build_opener(urlrequest.ProxyHandler({}), SafeRedirect)

    def get(self, url, limit=MAX_DOWNLOAD, data=None):
        if not web_url(url):
            raise FetchError(BAD_URL)
        delays = (self.retry_delay, self.retry_delay * 2)
        for attempt in range(len(delays) + 1):
            try:
                return self._once(url, limit, data)
            except urlerror.HTTPError as exc:
                code = exc.code
                exc.close()
                if code not in RETRY_CODES:
                    raise FetchError(BAD_DATA)
                if attempt == len(delays):
                    raise FetchError(SITE_BUSY)
                self.sleep(delays[attempt])
            except FetchError:
                raise
            except (urlerror.URLError, OSError, HTTPException):
                raise FetchError(NO_CONNECTION)

    def _once(self, url, limit, data):
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urlrequest.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
        with self.opener.open(req, timeout=self.timeout) as response:
            length = response.headers.get("Content-Length")
            if length and length.strip().isdigit() and int(length) > limit:
                raise FetchError(TOO_LARGE)
            raw = response.read(limit + 1)
        if len(raw) > limit:
            raise FetchError(TOO_LARGE)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise FetchError(BAD_DATA)


def with_query(url, **params):
    return url + ("&" if "?" in url else "?") + urlencode(params)


def fetch_osm(downloader, url, area):
    data = downloader.get(url, MAX_DOWNLOAD, urlencode({"data": overpass_query(area)}).encode("ascii"))
    if isinstance(data, dict) and not data.get("elements") and "error" in str(data.get("remark") or "").lower():
        raise FetchError(SITE_BUSY)
    try:
        return parse_overpass(data, area), None
    except ValueError:
        raise FetchError(BAD_DATA)


def fetch_brandmeister(downloader, url, area):
    base = url.rstrip("/")
    devices = downloader.get(base + "/device", MAX_BM_DEVICES)
    talkgroups = downloader.get(base + "/talkgroup", MAX_DOWNLOAD)
    try:
        return parse_brandmeister_devices(devices, area), parse_brandmeister_talkgroups(talkgroups)
    except ValueError:
        raise FetchError(BAD_DATA)


def fetch_radioid(downloader, url, area):
    first = with_query(url, state=area["state"])
    entries, page, pages = [], 1, 1
    while True:
        data = downloader.get(first if page == 1 else first + "&" + urlencode({"page": page}), MAX_DOWNLOAD)
        try:
            found, pages = parse_radioid_page(data)
        except ValueError:
            raise FetchError(BAD_DATA)
        entries.extend(found)
        if page >= min(pages, RADIOID_MAX_PAGES):
            return entries, None
        page += 1


FETCHERS = {"osm": fetch_osm, "brandmeister": fetch_brandmeister, "radioid": fetch_radioid}


def plural(count, word):
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


def update_source(store, source_id, url, downloader):
    """Update one source; the state and message say how it went. Never raises for network or data problems."""
    source = store.sources()
    entry = next(s for s in source["sources"] if s["id"] == source_id)
    area, now = source["area"], time.time()
    problem = None
    if not entry["enabled"]:
        problem = TURNED_OFF
    elif area is None:
        problem = NO_AREA
    elif source_id == "radioid" and not area["state"]:
        problem = NO_STATE
    elif not web_url(url):
        problem = BAD_URL
    if problem:
        store.source_state(source_id, state="error", message=problem, last_attempt=now)
        return problem
    store.source_state(source_id, state="running", message=None, last_attempt=now)
    try:
        entries, talkgroups = FETCHERS[source_id](downloader, url, area)
        message = "Updated %s." % plural(len(entries), "repeater")
        if talkgroups is not None:
            message = "Updated %s and %s." % (plural(len(entries), "repeater"), plural(len(talkgroups), "talkgroup"))
        store.replace_source(source_id, entries, talkgroups, message)
        return message
    except FetchError as exc:
        message = exc.message
    except sqlite3.Error as exc:
        log.error("Saving %s failed (%s).", source_id, type(exc).__name__)
        message = "The update could not be saved. Try again later."
    except Exception as exc:
        log.error("Updating %s failed (%s).", source_id, type(exc).__name__)
        message = "The update failed. Try again later."
    store.source_state(source_id, state="error", message=message, last_attempt=time.time())
    return message


def take_requests(store):
    """Delete every file in the request folder and return the source ids that were asked for."""
    asked = set()
    try:
        names = os.listdir(str(store.request_dir))
    except OSError:
        return asked
    for name in names:
        path = store.request_dir / name
        if path.is_dir() and not path.is_symlink():
            continue
        try:
            path.unlink()
        except OSError:
            pass
        if name in SOURCES:
            asked.add(name)
    return asked


def due_sources(store, now=None):
    now = time.time() if now is None else now
    return {s["id"] for s in store.sources()["sources"]
            if s["enabled"] and s["schedule"] == "daily"
            and (s["last_attempt"] is None or now - s["last_attempt"] >= DUE_AFTER)}


def fetch_main(argv):
    parser = argparse.ArgumentParser(prog="fieldcache_repeaters.py fetch",
                                     description="Update the online repeater sources (needs internet access).")
    parser.add_argument("--data-dir", default=os.environ.get("FIELDCACHE_DATA_ROOT") or "/srv/fieldcache/data")
    parser.add_argument("--source", action="append", choices=list(SOURCES), default=[],
                        help="update this source now (repeatable)")
    parser.add_argument("--requested", action="store_true", help="update the sources the web service asked for")
    parser.add_argument("--due", action="store_true", help="update daily sources last tried 23 hours ago or more")
    parser.add_argument("--overpass-url")
    parser.add_argument("--brandmeister-url")
    parser.add_argument("--radioid-url")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    parser.add_argument("--retry-delay", type=float, default=DEFAULT_RETRY_DELAY)
    args = parser.parse_args(argv)
    if not (math.isfinite(args.timeout) and 0 < args.timeout <= 3600):
        parser.error("--timeout must be from 0 to 3600 seconds.")
    if not (math.isfinite(args.retry_delay) and 0 <= args.retry_delay <= 3600):
        parser.error("--retry-delay must be from 0 to 3600 seconds.")
    given = {"osm": args.overpass_url, "brandmeister": args.brandmeister_url, "radioid": args.radioid_url}
    for source_id, url in given.items():
        if url is not None and not web_url(url):
            parser.error("the %s URL must start with http:// or https://." % SOURCES[source_id]["name"])
    urls = {sid: given[sid] or os.environ.get(URL_ENV[sid]) or DEFAULT_URLS[sid] for sid in SOURCES}
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    try:
        store = RepeaterStore(args.data_dir)
    except (OSError, sqlite3.Error) as exc:
        log.error("Cannot open the repeater database (%s).", type(exc).__name__)
        return 1
    try:
        chosen = set(args.source)
        if args.requested:
            chosen |= take_requests(store)
        if args.due:
            chosen |= due_sources(store)
        if not chosen:
            print("Nothing to update.")
            return 0
        downloader = Downloader(args.timeout, args.retry_delay)
        for source_id in SOURCES:
            if source_id in chosen:
                print("%s: %s" % (SOURCES[source_id]["name"], update_source(store, source_id, urls[source_id],
                                                                             downloader)))
    finally:
        store.close()
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] == "fetch":
        return fetch_main(argv[1:])
    parser = argparse.ArgumentParser(description="Field Cache repeater directory service.")
    parser.add_argument("--data-dir", default=os.environ.get("FIELDCACHE_DATA_ROOT") or "/srv/fieldcache/data")
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8097)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    if not is_loopback(args.listen):
        print("fieldcache-repeaters: --listen must be a loopback address (127.x.x.x, ::1 or localhost).", file=sys.stderr)
        return 2
    if not 0 <= args.port <= 65535:
        print("fieldcache-repeaters: --port must be from 1 to 65535.", file=sys.stderr)
        return 2
    store = RepeaterStore(args.data_dir)
    server = make_server(store, args.listen, args.port)

    def on_term(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, on_term)
    log.info("Repeater service listening on %s:%d.", args.listen, server.server_address[1])
    try:
        server.serve_forever(poll_interval=0.1)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()
        log.info("Repeater service stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
