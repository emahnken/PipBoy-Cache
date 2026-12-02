#!/usr/bin/env python3
# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Repeater directory service: imports the admin's own repeater lists (CHIRP or other CSV), local JSON API.

import argparse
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

log = logging.getLogger("pipboy-repeaters")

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


# Store

ROW_COLUMNS = ("id", "list_id", "callsign", "location", "output_mhz", "input_mhz", "tone_up", "tone_down", "mode",
               "color_code", "access", "lat", "lon", "notes", "updated_at")
MERGE_FIELDS = ("callsign", "location", "input_mhz", "tone_up", "tone_down", "color_code", "notes")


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
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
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
            """)
        self._merged = None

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
            self.db.executemany(
                "INSERT INTO repeaters (list_id, callsign, location, output_mhz, input_mhz, tone_up, tone_down, mode, "
                "color_code, access, lat, lon, notes, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(list_id, e["callsign"], e["location"], e["output_mhz"], e["input_mhz"], e["tone_up"], e["tone_down"],
                  e["mode"], e["color_code"], e["access"], e["lat"], e["lon"], e["notes"], now) for e in entries])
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
                      entry["lon"], entry["notes"], time.time())
            with self.db:
                if repeater_id is None:
                    repeater_id = self.db.execute(
                        "INSERT INTO repeaters (callsign, location, output_mhz, input_mhz, tone_up, tone_down, mode, "
                        "color_code, access, lat, lon, notes, updated_at, list_id) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)", values).lastrowid
                else:
                    self.db.execute(
                        "UPDATE repeaters SET callsign = ?, location = ?, output_mhz = ?, input_mhz = ?, tone_up = ?, "
                        "tone_down = ?, mode = ?, color_code = ?, access = ?, lat = ?, lon = ?, notes = ?, "
                        "updated_at = ? WHERE id = ?", values + (repeater_id,))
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
        """Merged repeaters sorted by output_mhz; cached until the next change. Call with the lock held."""
        if self._merged is not None:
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
                                                      "access", "notes")}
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


# HTTP

GET_ROUTES = {"/status", "/lists", "/repeaters", "/repeaters/map"}
POST_ROUTES = {"/import/preview", "/import", "/lists/delete", "/repeaters/save", "/repeaters/delete", "/freqman"}


class RepeatersHandler(BaseHTTPRequestHandler):
    server_version = "PipBoyRepeaters/1"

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


def main(argv=None):
    parser = argparse.ArgumentParser(description="PipBoy-Cache repeater directory service.")
    parser.add_argument("--data-dir", default=os.environ.get("PREPPERCACHE_DATA_ROOT") or "/srv/preppercache/data")
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8097)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    if not is_loopback(args.listen):
        print("pipboy-repeaters: --listen must be a loopback address (127.x.x.x, ::1 or localhost).", file=sys.stderr)
        return 2
    if not 0 <= args.port <= 65535:
        print("pipboy-repeaters: --port must be from 1 to 65535.", file=sys.stderr)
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
