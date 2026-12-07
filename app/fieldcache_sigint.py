#!/usr/bin/env python3
# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# PortaPack (Mayhem) sigint service: one USB serial console, allowlisted commands only, local JSON API.

import argparse
import glob
import ipaddress
import json
import logging
import math
import os
import re
import signal
import socket
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import zlib
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import parse_qs, urlsplit

log = logging.getLogger("fieldcache-sigint")

DEFAULT_SETTINGS = {
    "enabled": False,
    "serial_port": "auto",
    "aircraft_import": False,
    "aircraft_retention_hours": 24,
}
MAX_BODY = 128 * 1024
MAX_PATH = 200
MAX_SIZED_FILES = 200
MAX_FREQMAN_BYTES = 64 * 1024
# Longest console line (without the line ending) the real PortaPack survives: an 87-character line froze
# Mayhem v2.4.0, 55-character lines are known good (docs/sigint.md).
MAX_LINE_LENGTH = 56
# Paths the service sends after a command word; "filesize " is the longest prefix, so this fits every command.
MAX_CONSOLE_PATH = MAX_LINE_LENGTH - len("filesize ")
PATH_TOO_LONG = "That path is too long for the PortaPack console (at most %d characters)." % MAX_CONSOLE_PATH
# Bytes per fwrite line: "fwrite " plus 48 hex digits is 55 characters.
FWRITE_CHUNK = 24
FWRITE_RE = re.compile(r"^fwrite (?:[0-9A-F]{2})+$")
BLOCK = 4096
BACKOFF = (5, 10, 30, 60)
REFRESH_INTERVAL = 15
BAUD = 115200
HACKRF_VID = 0x1D50
PROMPT = b"ch> "
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
SERIAL_RE = re.compile(r"^/dev/[A-Za-z0-9._/-]+$")
FREQMAN_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
FREQMAN_TEXT_RE = re.compile(r"^[\x20-\x7e\r\n\t]*$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
TEMP_SUFFIX = ".sigint-tmp"
ADSB_LOG = "/LOGS/ADSB.TXT"
ADSB_COMMANDS = ("filesize", "fopen", "fseek", "frb", "fclose")
ADSB_CHUNK = 65536
ADSB_MAX_BACKLOG = 262144
ADSB_INTERVAL = 5
ADSB_PRUNE_INTERVAL = 3600
MAX_TRACK_POINTS = 2000
ICAO_RE = re.compile(r"^[0-9A-Fa-f]{6}$")
ADSB_STAMP_RE = re.compile(r"^(\d{14}) (?=[0-9A-Fa-f]{14})")
ADSB_RAW_RE = re.compile(r"^(?:[0-9A-Fa-f]{28}|[0-9A-Fa-f]{14})(?:\s+|$)")
CALLSIGN_RE = re.compile(r"^[A-Z0-9]{2,8}$")
INT_RE = re.compile(r"^[+-]?\d{1,9}$")
AIRCRAFT_FIELDS = ("icao", "callsign", "squawk", "alt_ft", "lat", "lon", "heading", "speed_kt", "speed_type", "vrate",
                   "last_seen", "position_time")

# The only console commands this service may ever send. Anything that can transmit,
# flash, reset or delete is absent on purpose; check_command enforces this list.
ALLOWED_COMMANDS = frozenset({
    "help", "info", "sysinfo", "rtcget", "rtcset",
    "ls", "filesize", "fopen", "fseek", "fclose", "frb", "fwrite", "ftruncate", "crc32",
    "gotgps", "screenshot", "mkdir",
})
# Commands allowed only as these exact lines (mkdir may only create the frequency list folder).
EXACT_LINES = {"mkdir": frozenset({"mkdir /FREQMAN"})}
COPY_COMMANDS = ("ls", "filesize", "fopen", "fseek", "frb", "fclose", "crc32")
FILE_CHANGED = ("The file changed while it was being copied (an app on the PortaPack is still writing it). "
                "Stop that app and copy again.")
UPLOAD_COMMANDS = ("ls", "filesize", "fopen", "fseek", "ftruncate", "fwrite", "fclose", "crc32", "mkdir")
# mkdir runs only when /FREQMAN is missing, so firmware without it can still replace lists in an existing folder.
UPLOAD_REQUIRED = tuple(name for name in UPLOAD_COMMANDS if name != "mkdir")
# fwrite and ftruncate only ever touch frequency lists.
WRITABLE_PREFIX = "/FREQMAN/"
FREQMAN_DIR = "/FREQMAN"
FREQMAN_MKDIR_FAILED = "The PortaPack could not create the FREQMAN folder."
FREQMAN_NOT_SAVED = "The frequency list did not save correctly on the PortaPack. Try again."


def _crc32_table():
    table = []
    for byte in range(256):
        crc = byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7 if crc & 0x80000000 else crc << 1) & 0xFFFFFFFF
        table.append(crc)
    return tuple(table)


CRC32_TABLE = _crc32_table()


def mayhem_crc32(data, crc=0):
    """CRC-32/BZIP2 (poly 0x04C11DB7, MSB first, init and final XOR 0xFFFFFFFF), what Mayhem's crc32 prints.

    Chains like zlib.crc32: pass the previous result as crc (0 to start)."""
    table = CRC32_TABLE
    crc ^= 0xFFFFFFFF
    for byte in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ table[(crc >> 24) ^ byte]
    return crc ^ 0xFFFFFFFF


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class ForbiddenCommand(Exception):
    pass


class LineTooLong(ForbiddenCommand):
    pass


class ConsoleError(Exception):
    pass


class ConsoleTimeout(ConsoleError):
    pass


class JobCanceled(Exception):
    pass


def check_command(line):
    """Raise ForbiddenCommand unless line is one clean console command from ALLOWED_COMMANDS."""
    if not isinstance(line, str) or not line:
        raise ForbiddenCommand("Empty command.")
    if CONTROL_RE.search(line) or ";" in line:
        raise ForbiddenCommand("The command contains a control character or a semicolon.")
    if len(line) > MAX_LINE_LENGTH:
        # A longer line freezes the real PortaPack until it is power cycled.
        raise LineTooLong("The line is too long for the PortaPack console (%d characters, at most %d)."
                          % (len(line), MAX_LINE_LENGTH))
    word = line.split(" ", 1)[0]
    if word not in ALLOWED_COMMANDS:
        raise ForbiddenCommand("The command %r is not allowed." % word[:32])
    if word in EXACT_LINES and line not in EXACT_LINES[word]:
        raise ForbiddenCommand("The command %r is only allowed as %s." % (word, ", ".join(sorted(EXACT_LINES[word]))))
    if word == "fwrite" and not FWRITE_RE.match(line):
        raise ForbiddenCommand("fwrite takes one even-length argument of uppercase hex digits.")
    return line


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_setting(key, value):
    """Return the normalized value of one setting, or raise ApiError(400)."""
    if key == "enabled":
        if not isinstance(value, bool):
            raise ApiError(400, "enabled must be true or false.")
    elif key == "serial_port":
        if not isinstance(value, str) or not (value == "auto" or (len(value) <= MAX_PATH and SERIAL_RE.match(value) and ".." not in value)):
            raise ApiError(400, "serial_port must be auto or a device path under /dev/.")
    elif key == "aircraft_import":
        if not isinstance(value, bool):
            raise ApiError(400, "aircraft_import must be true or false.")
    elif key == "aircraft_retention_hours":
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 168:
            raise ApiError(400, "aircraft_retention_hours must be a whole number from 1 to 168.")
    else:
        raise ApiError(400, "Unknown setting: %s." % key)
    return value


def validate_settings(updates, current):
    if not isinstance(updates, dict):
        raise ApiError(400, "Settings must be a JSON object.")
    unknown = sorted(set(updates) - set(DEFAULT_SETTINGS))
    if unknown:
        raise ApiError(400, "Unknown setting: %s." % unknown[0])
    result = dict(current)
    for key, value in updates.items():
        result[key] = check_setting(key, value)
    return result


def check_sd_path(value):
    """Return a normalized absolute SD card path, or raise ApiError(400)."""
    if not isinstance(value, str) or not value:
        raise ApiError(400, "Enter a path on the SD card.")
    if len(value) > MAX_PATH:
        raise ApiError(400, "The path is longer than %d characters." % MAX_PATH)
    if not value.startswith("/"):
        raise ApiError(400, "The path must start with /.")
    if ".." in value:
        raise ApiError(400, "The path cannot contain \"..\".")
    if CONTROL_RE.search(value) or ";" in value:
        raise ApiError(400, "The path contains characters that are not allowed.")
    if "//" in value:
        raise ApiError(400, "The path has an empty folder name.")
    # The console joins arguments with single spaces, so these could not be reached.
    if "  " in value or value.endswith(" "):
        raise ApiError(400, "The path cannot contain double or trailing spaces.")
    return value.rstrip("/") or "/"


def check_console_path(path):
    """Raise ApiError(400) when path would make a console line longer than the PortaPack survives."""
    if len(path) > MAX_CONSOLE_PATH:
        raise ApiError(400, PATH_TOO_LONG)
    return path


def check_body(body, allowed):
    if not isinstance(body, dict):
        raise ApiError(400, "Request body must be a JSON object.")
    unknown = sorted(set(body) - set(allowed))
    if unknown:
        raise ApiError(400, "Unknown field: %s." % unknown[0])
    return body


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def join_sd(folder, name):
    return (folder.rstrip("/") + "/" + name) if folder != "/" else "/" + name


def safe_filename(name):
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", name).strip(".") or "download"
    return cleaned[:100]


def _adsb_int(value):
    return int(value) if INT_RE.match(value) else None


def _adsb_float(value):
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def parse_adsb_line(line):
    """Parse one /LOGS/ADSB.TXT line (docs/sigint.md, Aircraft overlay) into a dict, or None for garbage."""
    if not isinstance(line, str):
        return None
    line = line.strip()
    when = None
    match = ADSB_STAMP_RE.match(line)
    if match:
        try:
            when = time.mktime(time.strptime(match.group(1), "%Y%m%d%H%M%S"))
        except (ValueError, OverflowError):
            return None
        line = line[match.end():]
    match = ADSB_RAW_RE.match(line)
    if not match:
        return None
    result = {"time": when, "icao": None, "squawk": None, "callsign": None, "alt_ft": None, "lat": None,
              "lon": None, "heading": None, "speed_kt": None, "speed_type": None, "vrate": None, "sil": None}
    tokens = line[match.end():].split()
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if ":" not in token:
            if result["callsign"] is None and CALLSIGN_RE.match(token):
                result["callsign"] = token
            continue
        key, value = token.split(":", 1)
        # Tolerate "Spd: 450" (a space after the colon) as well as "Spd:450".
        if not value and index < len(tokens) and ":" not in tokens[index]:
            value = tokens[index]
            index += 1
        if key == "ICAO":
            if result["icao"] is None and ICAO_RE.match(value):
                result["icao"] = value.upper()
        elif key == "Squawk":
            if re.fullmatch(r"\d{4}", value):
                result["squawk"] = value
        elif key == "Alt":
            alt = _adsb_int(value)
            # Alt:0 can mean an undecoded altitude, so it is stored as unknown.
            result["alt_ft"] = alt if alt and -2000 <= alt <= 100000 else None
        elif key in ("Lat", "Lon"):
            result[key.lower()] = _adsb_float(value)
        elif key == "Hdg":
            heading = _adsb_float(value)
            result["heading"] = int(heading) if heading is not None and 0 <= heading < 360 else None
        elif key in ("Spd", "IAS", "TAS"):
            speed = _adsb_int(value)
            if speed is not None and 0 <= speed <= 4000:
                result["speed_kt"] = speed
                result["speed_type"] = {"Spd": "ground", "IAS": "ias", "TAS": "tas"}[key]
        elif key == "Vrate":
            result["vrate"] = _adsb_int(value)
        elif key == "Sil":
            result["sil"] = _adsb_int(value)
    if result["icao"] is None:
        return None
    lat, lon = result["lat"], result["lon"]
    if lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180:
        result["lat"] = result["lon"] = None
    return result


# Console


class MayhemConsole:
    """The Mayhem USB serial console dialect (docs/sigint.md). All device I/O goes through here."""

    def __init__(self, port, timeout=10.0):
        self.port = port
        self.timeout = timeout
        self.lock = threading.RLock()
        self.echo = True
        self.open_path = None
        self._buf = bytearray()

    def _write_line(self, line):
        # The one choke point: every line written to the device passes the allowlist here.
        check_command(line)
        self.port.write(line.encode("utf-8") + b"\r\n")

    def _read_some(self, size=None):
        if size is None:
            size = max(1, min(int(getattr(self.port, "in_waiting", 0) or 0), 65536))
        return self.port.read(size)

    def _read_until(self, markers, timeout=None):
        """Return (bytes before the first marker, marker); the timeout restarts whenever bytes arrive."""
        limit = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + limit
        while True:
            best = None
            for marker in markers:
                index = self._buf.find(marker)
                if index >= 0 and (best is None or index < best[0]):
                    best = (index, marker)
            if best:
                index, marker = best
                data = bytes(self._buf[:index])
                del self._buf[:index + len(marker)]
                return data, marker
            if time.monotonic() > deadline:
                raise ConsoleTimeout("The PortaPack did not answer.")
            data = self._read_some()
            if data:
                self._buf += data
                deadline = time.monotonic() + limit

    def _read_exact(self, size):
        deadline = time.monotonic() + self.timeout
        while len(self._buf) < size:
            if time.monotonic() > deadline:
                raise ConsoleTimeout("The PortaPack did not answer.")
            data = self._read_some(size - len(self._buf))
            if data:
                self._buf += data
                deadline = time.monotonic() + self.timeout
        data = bytes(self._buf[:size])
        del self._buf[:size]
        return data

    def drain(self):
        """Drop anything the device printed before we started (banner, old prompt)."""
        with self.lock:
            time.sleep(getattr(self.port, "settle_time", 0.2))
            reset = getattr(self.port, "reset_input_buffer", None)
            if reset:
                reset()
            self._buf.clear()

    @staticmethod
    def _lines(raw):
        return [line.rstrip("\r") for line in raw.decode("utf-8", "replace").split("\n") if line.strip()]

    @staticmethod
    def _check(lines):
        for line in lines:
            if line.startswith(("Error calling", "no open file", "file already open", "usage", "Usage")) \
                    or re.fullmatch(r"\S+\?", line):
                raise ConsoleError(line[:200])
        return lines

    def _ok(self, lines):
        self._check(lines)
        if "ok" not in [line.strip() for line in lines]:
            raise ConsoleError("The PortaPack gave an unexpected reply.")
        return lines

    def run(self, line, timeout=None):
        """Send one command and return its output lines (echo removed)."""
        with self.lock:
            self._write_line(line)
            raw, _ = self._read_until((PROMPT,), timeout)
        lines = self._lines(raw)
        self.echo = bool(lines) and lines[0].strip() == line
        if self.echo:
            lines = lines[1:]
        return lines

    def help(self):
        text = " ".join(self.run("help")).replace("Commands:", " ")
        return set(re.findall(r"\b[a-z][a-z0-9_]*\b", text))

    def info_version(self):
        for line in self.run("info"):
            if "version" in line.lower() and ":" in line:
                return line.split(":", 1)[1].strip()[:64] or None
        return None

    def sysinfo(self):
        for line in self.run("sysinfo"):
            match = re.match(r"\s*uptime\s*:\s*(.+)", line, re.I)
            if match:
                return match.group(1).strip()[:64]
        return None

    def rtcget(self):
        """Return the device clock as a local-time epoch."""
        lines = self._check(self.run("rtcget"))
        for line in lines:
            match = re.search(r"(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d)", line)
            if match:
                parts = [int(x) for x in match.groups()]
                return time.mktime(tuple(parts) + (0, 0, -1))
        raise ConsoleError("The PortaPack did not report its clock.")

    def rtcset(self, when):
        self._ok(self.run("rtcset %d %d %d %d %d %d" % tuple(when[:6])))

    def ls(self, path):
        entries = []
        for line in self._check(self.run("ls %s" % path)):
            if line.strip() == "ok":
                continue
            if line.endswith("/"):
                entries.append((line[:-1], True))
            else:
                entries.append((line, False))
        return entries

    def mkdir(self, path):
        # check_command allows only "mkdir /FREQMAN". Reply assumed "ok" (not yet seen on hardware).
        self._ok(self.run("mkdir %s" % path))

    def filesize(self, path):
        """Return the size in bytes, or None when the file does not exist."""
        try:
            lines = self._ok(self.run("filesize %s" % path))
        except ConsoleError as exc:
            if str(exc).startswith("Error calling"):
                return None
            raise
        for line in lines:
            if line.strip().isdigit():
                return int(line.strip())
        raise ConsoleError("The PortaPack did not report a file size.")

    def fopen(self, path):
        with self.lock:
            try:
                self._ok(self.run("fopen %s" % path))
            except ConsoleError as exc:
                if str(exc) != "file already open":
                    raise
                self.fclose()
                self._ok(self.run("fopen %s" % path))
            self.open_path = path

    def fseek(self, offset):
        self._ok(self.run("fseek %d" % offset))

    def fclose(self):
        with self.lock:
            try:
                self._ok(self.run("fclose"))
            except ConsoleError as exc:
                if str(exc) != "no open file":
                    raise
            self.open_path = None

    def _require_writable(self):
        if not (self.open_path or "").startswith(WRITABLE_PREFIX):
            raise ForbiddenCommand("Writing is only allowed for frequency lists.")

    def ftruncate(self):
        with self.lock:
            self._require_writable()
            self._ok(self.run("ftruncate"))

    def frb(self, size):
        """Read exactly size raw bytes from the open file."""
        with self.lock:
            self._write_line("frb %d" % size)
            try:
                if self.echo:
                    self._read_until((b"\r\n",))
                data = self._read_exact(size)
                tail, _ = self._read_until((PROMPT,))
            except ConsoleTimeout:
                # A short reply means the device printed an error instead of data.
                pending = bytes(self._buf)
                if PROMPT in pending:
                    self._buf.clear()
                    self._check(self._lines(pending.split(PROMPT)[0]))
                raise
        if tail.strip() != b"ok":
            raise ConsoleError("The PortaPack sent a short or broken block.")
        return data

    def fwrite(self, data):
        """Write one chunk (at most FWRITE_CHUNK bytes) to the open file as uppercase hex (frequency lists only).

        Never fwb: on Mayhem v2.4.0 raw binary writes freeze the PortaPack."""
        with self.lock:
            self._require_writable()
            self._ok(self.run("fwrite " + bytes(data).hex().upper()))

    def crc32(self, path, timeout=None):
        for line in self._check(self.run("crc32 %s" % path, timeout)):
            match = re.search(r"CRC32:\s*0x([0-9A-Fa-f]{1,8})", line)
            if match:
                return int(match.group(1), 16)
        raise ConsoleError("The PortaPack did not report a CRC32.")

    def gotgps(self, lat, lon, alt=None):
        line = "gotgps %.6f %.6f" % (lat, lon)
        if alt is not None:
            line += " %d" % round(alt)
        self._ok(self.run(line))

    def screenshot(self):
        for line in self._check(self.run("screenshot", timeout=30)):
            match = re.match(r"\s*generated\s+(/.+)$", line)
            if match:
                return match.group(1).strip()
        raise ConsoleError("The PortaPack did not report a screenshot file.")


# Simulator


def _sim_wav(samples=4000, rate=8000):
    data = bytes((128 + int(60 * math.sin(i / 4.0))) & 0xFF for i in range(samples))
    return (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, 1, rate, rate, 1, 8) + b"data" + struct.pack("<I", len(data)) + data)


SIM_CENTER = (38.8977, -77.0365)
# A received line longer than this freezes the simulator (the real device froze on 87; the service stays within 56).
SIM_MAX_LINE = 64
SIM_ADSB_BACKLOG = 20
SIM_ADSB_CATCH_UP = 120
SIM_ADSB_MAX = 4 * 1024 * 1024
# Five aircraft near the demo center: two airliners, a general aviation aircraft without a callsign (IAS),
# one that never reports a position, and one that always reports Alt:0. Distances are nautical miles.
SIM_AIRCRAFT = (
    {"icao": "A4F2B1", "callsign": "AAL1234", "squawk": "4521", "alt": 35000, "climb": 0, "speed": 450,
     "speed_key": "Spd", "type": 1, "leg": 40, "radius": 8, "rotate": 20, "east": 0, "north": 8, "phase": 0},
    {"icao": "A6C3E9", "callsign": "UAL587", "squawk": "3317", "alt": 24000, "climb": 1500, "speed": 320,
     "speed_key": "Spd", "type": 1, "leg": 30, "radius": 6, "rotate": 125, "east": -8, "north": -6, "phase": 25},
    {"icao": "A12F45", "callsign": None, "squawk": "1200", "alt": 4500, "climb": 300, "speed": 110,
     "speed_key": "IAS", "type": 3, "leg": 8, "radius": 2, "rotate": 60, "east": 6, "north": -4, "phase": 3},
    {"icao": "A8D3B9", "callsign": "EJA512", "squawk": None, "alt": 41000, "climb": 0, "speed": None},
    {"icao": "AC07D2", "callsign": "MEDVC1", "squawk": "0321", "alt": 0, "climb": 0, "speed": 90,
     "speed_key": "Spd", "type": 1, "leg": 4, "radius": 1.5, "rotate": 300, "east": -3, "north": 3, "phase": 1},
)


def _racetrack(distance, leg, radius):
    """Point (east, north) and unit direction on a loop of two straight legs joined by two half turns."""
    turn = math.pi * radius
    s = distance % (2 * leg + 2 * turn)
    if s < leg:
        return (-leg / 2 + s, -radius), (1.0, 0.0)
    s -= leg
    if s < turn:
        a = -math.pi / 2 + s / radius
        return (leg / 2 + radius * math.cos(a), radius * math.sin(a)), (-math.sin(a), math.cos(a))
    s -= turn
    if s < leg:
        return (leg / 2 - s, radius), (-1.0, 0.0)
    s -= leg
    a = math.pi / 2 + s / radius
    return (-leg / 2 + radius * math.cos(a), radius * math.sin(a)), (-math.sin(a), math.cos(a))


def sim_adsb_line(plane, when, clock_offset=0.0):
    """One /LOGS/ADSB.TXT line for a simulated aircraft at server time when (int), stamped with the device clock."""
    icao = plane["icao"]
    seed = zlib.crc32(("%s %d" % (icao, when)).encode("ascii"))
    stamp = time.strftime("%Y%m%d%H%M%S", time.localtime(when + clock_offset))
    swing = math.sin(when / 300.0)
    alt = plane["alt"] and int(round((plane["alt"] + plane["climb"] * swing) / 25.0)) * 25
    if seed % 5 == 0:
        # A short (56-bit) frame: surveillance replies carry only the ICAO and an altitude or squawk.
        raw = "5D%s%06X" % (icao, seed & 0xFFFFFF) + " " * 14
        field = "Squawk:%s" % plane["squawk"] if plane["squawk"] and seed % 2 else "Alt:%d" % alt
        return "%s %s ICAO:%s %s\r\n" % (stamp, raw, icao, field)
    raw = "8D%s%020X" % (icao, (seed * 0x9E3779B97F4A7C15) % (1 << 80))
    parts = ["%s %s ICAO:%s" % (stamp, raw, icao)]
    if plane["squawk"]:
        parts.append("Squawk:%s" % plane["squawk"])
    if plane["callsign"]:
        parts.append(plane["callsign"])
    parts.append("Alt:%d" % alt)
    if plane["speed"]:
        knots = plane["speed"] + seed % 7 - 3
        (east, north), (dx, dy) = _racetrack(plane["speed"] * (when / 3600.0 + plane["phase"] / 60.0),
                                             plane["leg"], plane["radius"])
        turn = math.radians(plane["rotate"])
        cos_t, sin_t = math.cos(turn), math.sin(turn)
        east, north = plane["east"] + east * cos_t - north * sin_t, plane["north"] + east * sin_t + north * cos_t
        dx, dy = dx * cos_t - dy * sin_t, dx * sin_t + dy * cos_t
        lat = SIM_CENTER[0] + north / 60.0
        lon = SIM_CENTER[1] + east / (60.0 * math.cos(math.radians(lat)))
        heading = int(round(math.degrees(math.atan2(dx, dy)))) % 360
        vrate = int(round(plane["climb"] * math.cos(when / 300.0) / 5.0 / 64.0)) * 64
        parts.append("Lat:%.7f Lon:%.7f" % (lat, lon))
        parts.append("Type:%d Hdg:%d %s:%d Vrate:%d" % (plane["type"], heading, plane["speed_key"], knots, vrate))
        if plane["callsign"]:
            parts.append("Sil:3")
    return " ".join(parts) + "\r\n"


class SimulatedPortaPack:
    """A fake serial port with a fake Mayhem ChibiOS shell and an in-memory SD card."""

    # What help prints, like the real device (including commands this service refuses).
    HELP_COMMANDS = ("help", "exit", "sysinfo", "rtcget", "rtcset", "ls", "filesize", "fopen", "fseek", "fclose",
                     "frb", "fwb", "fread", "fwrite", "ftruncate", "unlink", "mkdir", "crc32", "gotgps", "screenshot",
                     "sendpocsag", "appstart", "applist", "button", "touch", "keyboard", "reboot")
    # No boot banner to wait out before drain() clears the input.
    settle_time = 0.0

    def __init__(self, speed=200000, timeout=2.0, freqman=True):
        self.speed = max(1, int(speed))
        self.timeout = timeout
        self._cond = threading.Condition()
        self._in = bytearray()
        self._out = deque()
        self._head_start = None
        self._head_sent = 0
        # Like the real device: fwb data or an over-long line freezes it until it is power cycled (recreated).
        self.locked = False
        self._fwb_waiting = False
        self.closed = False
        self.booted = time.time()
        self.clock_offset = 3600.0
        self.open_path = None
        self.pos = 0
        self.screenshots = 0
        self.gps = None
        self.received = []
        self.dirs = {"/", "/CAPTURES", "/CAPTURES/My Folder", "/AUDIO", "/FREQMAN", "/SCREENSHOTS", "/LOGS",
                     "/APRS", "/ADSB"}
        self.files = {
            "/CAPTURES/TEST_433.C16": bytearray((i * 7 + 3) % 251 for i in range(50000)),
            "/CAPTURES/BIG.C16": bytearray((bytes(range(256)) * 3907)[:1000000]),
            "/CAPTURES/My Folder/note 1.TXT": bytearray(b"Folder and file names with spaces work.\n"),
            "/AUDIO/REC_0001.WAV": bytearray(_sim_wav()),
            "/FREQMAN/EMERGENCY.TXT": bytearray(b"f=146520000,d=Calling\nf=162550000,d=NOAA WX\n"
                                                b"f=156800000,d=Marine 16\n"),
            "/LOGS/APP.TXT": bytearray(b"Mayhem simulator started.\n"),
        }
        if not freqman:
            # Like the first real SD card: no /FREQMAN folder at all.
            self.dirs.discard(FREQMAN_DIR)
            self.files = {path: data for path, data in self.files.items() if not path.startswith(WRITABLE_PREFIX)}
        # The ADS-B app runs from boot and appends to /LOGS/ADSB.TXT once a second (lines are added on access).
        self.adsb_running = True
        self._adsb_tick = int(time.time()) - SIM_ADSB_BACKLOG

    # Serial port interface

    def write(self, data):
        with self._cond:
            if self.closed:
                raise OSError("The simulated port is closed.")
            self._in += bytes(data)
            self._process()
            self._cond.notify_all()
        return len(data)

    def read(self, size=1):
        deadline = time.monotonic() + self.timeout
        with self._cond:
            while True:
                if self.closed:
                    raise OSError("The simulated port is closed.")
                data, retry = self._take(size)
                if data:
                    return data
                left = deadline - time.monotonic()
                if left <= 0:
                    return b""
                self._cond.wait(min(left, retry) if retry else left)

    @property
    def in_waiting(self):
        with self._cond:
            if not self._out:
                return 0
            data, throttled = self._out[0]
            if not throttled:
                return len(data) - self._head_sent
            return max(0, self._allowed(len(data)))

    def reset_input_buffer(self):
        with self._cond:
            self._out.clear()
            self._head_start = None
            self._head_sent = 0

    def close(self):
        with self._cond:
            self.closed = True
            self._cond.notify_all()

    def reopen(self):
        """Plug the simulated device back in (the SD card, an open file and a lockup survive, like the real one)."""
        with self._cond:
            self.closed = False
            self._in.clear()
            self._out.clear()
            self._head_start = None
            self._head_sent = 0

    # Output queue: (bytes, throttled) segments; throttled ones are released at self.speed.

    def _emit(self, data, throttled=False):
        if data:
            self._out.append((bytes(data), throttled))

    def _allowed(self, length):
        if self._head_start is None:
            self._head_start = time.monotonic()
        return min(length - self._head_sent, int((time.monotonic() - self._head_start) * self.speed) - self._head_sent)

    def _take(self, size):
        if not self._out:
            return b"", None
        data, throttled = self._out[0]
        count = min(size, len(data) - self._head_sent)
        if throttled:
            count = min(count, self._allowed(len(data)))
            if count <= 0:
                return b"", 0.005
        chunk = data[self._head_sent:self._head_sent + count]
        self._head_sent += count
        if self._head_sent >= len(data):
            self._out.popleft()
            self._head_start = None
            self._head_sent = 0
        return chunk, None

    # Shell

    def _lock_up(self):
        self.locked = True
        self._in.clear()
        self._out.clear()
        self._head_start = None
        self._head_sent = 0

    def _process(self):
        while True:
            if self.locked:
                # Frozen: the console reads nothing and answers nothing.
                self._in.clear()
                return
            if self._fwb_waiting and self._in:
                # Mayhem v2.4.0 freezes as soon as fwb's raw data arrives.
                self._lock_up()
                return
            index = self._in.find(b"\n")
            if index < 0:
                if len(self._in) > SIM_MAX_LINE + 1:
                    self._lock_up()
                return
            raw = bytes(self._in[:index]).rstrip(b"\r")
            del self._in[:index + 1]
            if len(raw) > SIM_MAX_LINE:
                self._lock_up()
                return
            self._command(raw.decode("utf-8", "replace"))

    def _reply(self, *lines):
        self._emit("".join(line + "\r\n" for line in lines).encode("utf-8") + PROMPT)

    def _adsb_append(self):
        now = int(time.time())
        first = max(self._adsb_tick + 1, now - SIM_ADSB_CATCH_UP)
        self._adsb_tick = now
        if not self.adsb_running or first > now:
            return
        data = self.files.setdefault(ADSB_LOG, bytearray())
        for when in range(first, now + 1):
            for plane in SIM_AIRCRAFT:
                data += sim_adsb_line(plane, when, self.clock_offset).encode("ascii")
        # Keep memory bounded on long runs; never while a file is open (that would move the read position).
        if len(data) > SIM_ADSB_MAX and self.open_path is None:
            del data[:data.find(b"\n", len(data) // 2) + 1]

    def _command(self, line):
        self._adsb_append()
        self._emit(line.encode("utf-8") + b"\r\n")
        words = line.split()
        if not words:
            self._emit(PROMPT)
            return
        self.received.append(line)
        cmd, args = words[0], words[1:]
        if cmd == "fwb":
            # Answered like the real device, which then freezes on the data (see _process).
            self._cmd_fwb(" ".join(args), args)
            return
        # The simulator refuses anything else off the allowlist, so a service bug cannot hide here.
        handler = getattr(self, "_cmd_" + cmd, None)
        if cmd not in ALLOWED_COMMANDS or cmd not in self.HELP_COMMANDS or handler is None:
            self._reply("%s?" % cmd)
            return
        handler(" ".join(args), args)

    @staticmethod
    def _parent(path):
        return path.rsplit("/", 1)[0] or "/"

    def _cmd_help(self, arg, args):
        names = list(self.HELP_COMMANDS)
        self._reply("Commands: " + " ".join(names[:13]), "  " + " ".join(names[13:]))

    def _cmd_sysinfo(self, arg, args):
        up = int(time.time() - self.booted)
        self._reply("M0 heap: 23412 bytes free", "M4 heap: 8120 bytes free",
                    "uptime: %dd %02d:%02d:%02d" % (up // 86400, up // 3600 % 24, up // 60 % 60, up % 60))

    def _cmd_rtcget(self, arg, args):
        self._reply("Current time: " + time.strftime(TIME_FORMAT, time.localtime(time.time() + self.clock_offset)))

    def _cmd_rtcset(self, arg, args):
        try:
            parts = [int(x) for x in args]
            if len(parts) != 6:
                raise ValueError
            when = time.mktime(tuple(parts) + (0, 0, -1))
        except (ValueError, OverflowError):
            self._reply("usage: rtcset YYYY MM DD HH MM SS")
            return
        self.clock_offset = when - time.time()
        self._reply("ok")

    def _cmd_ls(self, arg, args):
        path = arg.rstrip("/") or "/"
        if path not in self.dirs:
            self._reply("Error calling f_opendir: 5 No path")
            return
        lines = [d.rsplit("/", 1)[1] + "/" for d in sorted(self.dirs) if d != "/" and self._parent(d) == path]
        lines += [f.rsplit("/", 1)[1] for f in self.files if self._parent(f) == path]
        self._reply(*lines)

    def _cmd_mkdir(self, arg, args):
        path = arg.rstrip("/")
        if not path.startswith("/") or path in self.dirs or path in self.files:
            self._reply("Error calling f_mkdir: 8 Exist")
            return
        if self._parent(path) not in self.dirs:
            self._reply("Error calling f_mkdir: 5 No path")
            return
        self.dirs.add(path)
        self._reply("ok")

    def _cmd_filesize(self, arg, args):
        if arg not in self.files:
            self._reply("Error calling f_stat: 4 No file")
            return
        self._reply(str(len(self.files[arg])), "ok")

    def _cmd_fopen(self, arg, args):
        if self.open_path is not None:
            self._reply("file already open")
            return
        if arg in self.dirs or self._parent(arg) not in self.dirs:
            self._reply("Error calling f_open: 5 No path")
            return
        self.files.setdefault(arg, bytearray())
        self.open_path = arg
        # Like Mayhem v2.4.0: fopen leaves the position at the end of the file, so readers must fseek first.
        self.pos = len(self.files[arg])
        self._reply("ok")

    def _open_file(self):
        if self.open_path is None:
            self._reply("no open file")
            return None
        return self.files[self.open_path]

    def _cmd_fclose(self, arg, args):
        if self._open_file() is not None:
            self.open_path = None
            self._reply("ok")

    def _cmd_fseek(self, arg, args):
        if self._open_file() is not None:
            self.pos = max(0, int(arg)) if arg.isdigit() else 0
            self._reply("ok")

    def _cmd_ftruncate(self, arg, args):
        data = self._open_file()
        if data is not None:
            del data[self.pos:]
            self._reply("ok")

    def _cmd_frb(self, arg, args):
        data = self._open_file()
        if data is None:
            return
        size = int(arg) if arg.isdigit() else 0
        chunk = bytes(data[self.pos:self.pos + size])
        self.pos += len(chunk)
        self._emit(chunk, throttled=True)
        self._emit(b"\r\nok\r\n" + PROMPT if len(chunk) == size else PROMPT)

    def _cmd_fwb(self, arg, args):
        if self._open_file() is None:
            return
        size = int(arg) if arg.isdigit() else 0
        self._emit(b"send %d bytes\r\n" % size)
        self._fwb_waiting = True

    def _cmd_fwrite(self, arg, args):
        # Like cmd_sd_write in Mayhem v2.4.0 (usb_serial_shell_filesystem.cpp).
        usage = "usage: fwrite 0123456789ABCDEF"
        if len(args) != 1:
            self._reply(usage)
            return
        data = self._open_file()
        if data is None:
            return
        text = args[0]
        if len(text) % 2 or any(c not in "0123456789ABCDEF" for c in text):
            self._reply(usage)
            return
        chunk = bytes.fromhex(text)
        data[self.pos:self.pos + len(chunk)] = chunk
        self.pos += len(chunk)
        self._reply("ok")

    def _cmd_crc32(self, arg, args):
        if arg not in self.files:
            self._reply("Error calling f_open: 4 No file")
            return
        self._reply("CRC32: 0x%08X" % mayhem_crc32(self.files[arg]))

    def _cmd_gotgps(self, arg, args):
        try:
            values = [float(x) for x in args]
            if len(values) < 2:
                raise ValueError
        except ValueError:
            self._reply("usage: gotgps <lat> <lon> [altitude] [speed] [satinuse]")
            return
        self.gps = values
        self._reply("ok")

    def _cmd_screenshot(self, arg, args):
        while True:
            self.screenshots += 1
            path = "/SCREENSHOTS/SCR_%04d.PNG" % self.screenshots
            if path not in self.files:
                break
        self.files[path] = bytearray(b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4)
        self._reply("generated " + path)


# Service


class SigintService:
    def __init__(self, data_dir, simulate=False, sim_speed=200000, sim_freqman=True):
        self.simulate = bool(simulate)
        self.sim_speed = sim_speed
        self.sim_freqman = bool(sim_freqman)
        self.sigint_dir = Path(data_dir) / "sigint"
        self.sigint_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(self.sigint_dir, 0o700)
        except OSError:
            pass
        self.copies_dir = self.sigint_dir / "copies"
        self.copies_dir.mkdir(mode=0o700, exist_ok=True)
        self.settings_path = self.sigint_dir / "settings.json"
        self.mesh_url = os.environ.get("FIELDCACHE_MESH_URL", "http://127.0.0.1:8095").rstrip("/")
        self.lock = threading.RLock()
        self.settings = self.load_settings()
        self.console = None
        self.port = None
        self.connected = False
        self.device = None
        self.firmware_version = None
        self.uptime = None
        self.clock_offset = None
        self.commands = []
        self.last_error = None
        self.last_connect = None
        self.job = None
        self._job_ids = 0
        self._cancel = threading.Event()
        self._sim = None
        self._generation = 0
        self._lost = False
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._threads = []
        self.aircraft_db_path = self.sigint_dir / "aircraft.db"
        self.aircraft_state_path = self.sigint_dir / "aircraft_import.json"
        self.db_lock = threading.Lock()
        self._db = self._open_aircraft_db()
        self._import_lock = threading.Lock()
        self._aircraft_wake = threading.Event()
        self._adsb_skip = False
        stored = self._load_import_state()
        self.adsb = {"last_check": None, "last_import": None, "offset": stored.get("offset"),
                     "log_size": stored.get("log_size"), "lines_imported": 0, "skipped_bytes": 0, "error": None}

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

    def save_settings(self, settings):
        self._write_json(self.settings_path, settings)

    def _write_json(self, path, data):
        fd, tmp = tempfile.mkstemp(prefix="." + path.stem + "-", suffix=".tmp", dir=str(self.sigint_dir))
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def get_settings(self):
        with self.lock:
            return dict(self.settings)

    def update_settings(self, updates):
        with self.lock:
            new = validate_settings(updates, self.settings)
            self.save_settings(new)
            reconnect = any(new[key] != self.settings[key] for key in ("enabled", "serial_port"))
            self.settings = new
            if reconnect:
                self._generation += 1
                self._wake.set()
            self._aircraft_wake.set()
            return dict(new)

    # Status

    def _busy(self):
        return self.job is not None and self.job["state"] == "running"

    def status(self):
        with self.lock:
            device_time = None
            if self.connected and self.clock_offset is not None:
                device_time = time.strftime(TIME_FORMAT, time.localtime(time.time() + self.clock_offset))
            return {
                "enabled": self.settings["enabled"], "simulate": self.simulate, "connected": self.connected,
                "serial_port": self.settings["serial_port"], "device": self.device,
                "firmware_version": self.firmware_version, "uptime": self.uptime, "device_time": device_time,
                "server_time": time.strftime(TIME_FORMAT, time.localtime()), "commands": list(self.commands),
                "last_error": self.last_error, "last_connect": self.last_connect, "busy": self._busy(),
            }

    # Device access helpers

    def _console_for(self, needed=()):
        with self.lock:
            console = self.console if self.connected else None
            commands = set(self.commands)
        if console is None:
            raise ApiError(503, "The PortaPack is not connected.")
        for name in needed:
            if name not in commands:
                raise ApiError(503, "This PortaPack firmware does not offer the %s command." % name)
        return console

    def _mark_lost(self, console):
        with self.lock:
            if console is self.console:
                self._lost = True
        self._wake.set()

    def _device(self, console, func, *args, missing=None):
        """Run one console call and turn device problems into API errors."""
        try:
            return func(*args)
        except LineTooLong:
            raise ApiError(400, PATH_TOO_LONG)
        except ForbiddenCommand:
            raise ApiError(400, "That request needs a command that is not allowed.")
        except (ConsoleTimeout, OSError):
            self._mark_lost(console)
            raise ApiError(502, "The PortaPack did not answer.")
        except ConsoleError as exc:
            if missing:
                raise ApiError(404, missing)
            raise ApiError(502, "The PortaPack reported an error: %s" % exc)

    def _refresh(self, console):
        uptime = console.sysinfo()
        offset = console.rtcget() - time.time()
        with self.lock:
            if console is self.console:
                self.uptime, self.clock_offset = uptime, offset

    # Clock, GPS, screenshot

    def clock_sync(self):
        console = self._console_for(("rtcset", "rtcget"))
        self._device(console, console.rtcset, time.localtime())
        self._device(console, self._refresh, console)
        return self.status()

    def send_gps(self, body):
        check_body(body, ("source", "lat", "lon", "alt"))
        source = body.get("source")
        if source == "manual":
            lat, lon, alt = _number(body.get("lat")), _number(body.get("lon")), body.get("alt")
            if lat is None or not -90 <= lat <= 90:
                raise ApiError(400, "lat must be a number from -90 to 90.")
            if lon is None or not -180 <= lon <= 180:
                raise ApiError(400, "lon must be a number from -180 to 180.")
        elif source == "mesh":
            lat, lon, alt = self._mesh_position()
        else:
            raise ApiError(400, "source must be mesh or manual.")
        if alt is not None:
            alt = _number(alt)
            if alt is None or not -1000 <= alt <= 100000:
                raise ApiError(400, "alt must be a number of meters from -1000 to 100000.")
        console = self._console_for(("gotgps",))
        self._device(console, console.gotgps, lat, lon, alt)
        return {"sent": {"lat": lat, "lon": lon, "alt": alt}}

    def _mesh_position(self):
        try:
            with urlrequest.urlopen(self.mesh_url + "/nodes", timeout=5) as resp:
                data = json.loads(resp.read(4 * 1024 * 1024).decode("utf-8"))
        except (urlerror.URLError, OSError, ValueError):
            raise ApiError(502, "The mesh radio service is not reachable.")
        nodes = data.get("nodes") if isinstance(data, dict) else None
        local = next((n for n in nodes or [] if isinstance(n, dict) and n.get("is_local") is True), None)
        lat = _number(local.get("lat")) if local else None
        lon = _number(local.get("lon")) if local else None
        if lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180:
            raise ApiError(409, "The mesh radio does not have a position yet.")
        return lat, lon, _number(local.get("alt"))

    def screenshot(self):
        console = self._console_for(("screenshot",))
        return {"path": self._device(console, console.screenshot)}

    # SD card browsing

    def list_files(self, path):
        check_console_path(path)
        console = self._console_for(("ls",))
        entries = self._device(console, console.ls, path, missing="That folder does not exist on the SD card.")
        entries.sort(key=lambda e: (not e[1], e[0].lower(), e[0]))
        result, sized = [], 0
        for name, is_dir in entries:
            size = None
            full = join_sd(path, name)
            # A file whose path is too long for the console is listed without a size.
            if not is_dir and sized < MAX_SIZED_FILES and "filesize" in self.commands and len(full) <= MAX_CONSOLE_PATH:
                sized += 1
                size = self._device(console, console.filesize, full)
            result.append({"name": name, "type": "dir" if is_dir else "file", "size": size})
        return {"path": path, "entries": result}

    def _remote_file_size(self, console, path):
        """Return the size of an existing SD file, or raise 404 (never fopen a file that may be missing)."""
        if path == "/":
            raise ApiError(400, "Choose a file, not a folder.")
        folder, name = path.rsplit("/", 1)
        missing = "That file does not exist on the SD card."
        entries = self._device(console, console.ls, folder or "/", missing=missing)
        if (name, False) not in entries:
            if (name, True) in entries:
                raise ApiError(400, "Choose a file, not a folder.")
            raise ApiError(404, missing)
        size = self._device(console, console.filesize, path)
        if size is None:
            raise ApiError(404, missing)
        return size

    # Jobs

    def _new_job(self, kind, path, total):
        self._job_ids += 1
        self.job = {"id": self._job_ids, "kind": kind, "path": path, "state": "running", "bytes_done": 0,
                    "bytes_total": total, "error": None, "started": time.time(), "finished": None}
        self._cancel.clear()
        return self.job

    def _end_job(self, job, state, error=None):
        with self.lock:
            job["state"], job["error"], job["finished"] = state, error, time.time()

    def get_job(self):
        with self.lock:
            return {"job": dict(self.job) if self.job else None}

    def cancel_job(self):
        with self.lock:
            if not self._busy():
                raise ApiError(409, "No copy is running.")
            if self.job["kind"] != "copy":
                raise ApiError(409, "A frequency list upload cannot be canceled.")
            self._cancel.set()
            return {"job": dict(self.job)}

    def start_copy(self, body):
        check_body(body, ("path",))
        path = check_console_path(check_sd_path(body.get("path")))
        local = self.copy_local_path(path)
        console = self._console_for(COPY_COMMANDS)
        with self.lock:
            if self._busy():
                raise ApiError(409, "Another copy or upload is running.")
            size = self._remote_file_size(console, path)
            job = self._new_job("copy", path, size)
            thread = threading.Thread(target=self._run_copy, args=(job, console, path, size, local),
                                      name="sigint-copy", daemon=True)
            thread.start()
            return {"job": dict(job)}

    def _run_copy(self, job, console, path, size, local):
        tmp = local.parent / ("." + local.name + TEMP_SUFFIX)
        opened = False
        try:
            local.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as out:
                console.fopen(path)
                opened = True
                console.fseek(0)
                done = 0
                while done < size:
                    if self._cancel.is_set():
                        raise JobCanceled()
                    block = console.frb(min(BLOCK, size - done))
                    out.write(block)
                    done += len(block)
                    with self.lock:
                        job["bytes_done"] = done
                console.fclose()
                opened = False
            crc = 0
            with open(tmp, "rb") as handle:
                for chunk in iter(lambda: handle.read(65536), b""):
                    crc = mayhem_crc32(chunk, crc)
            # An app (for example ADS-B) may still be appending; crc32 would then cover more than was read.
            self._check_unchanged(console, path, size)
            if console.crc32(path, timeout=10 + size / 100000) != crc:
                self._check_unchanged(console, path, size)
                raise ConsoleError("The copy does not match the file on the PortaPack (CRC32 mismatch).")
            os.replace(tmp, local)
            self._end_job(job, "done")
            log.info("Copied %s (%d bytes).", path, size)
        except JobCanceled:
            self._end_job(job, "canceled")
        except (ConsoleTimeout, OSError) as exc:
            if not isinstance(exc, ConsoleTimeout) and exc.filename:
                message = "Could not save the copy (%s)." % (exc.strerror or type(exc).__name__)
            else:
                message = "The PortaPack did not answer."
                self._mark_lost(console)
            self._end_job(job, "failed", message)
        except (ConsoleError, ForbiddenCommand) as exc:
            self._end_job(job, "failed", str(exc)[:300])
        except Exception as exc:
            log.error("The copy failed (%s).", type(exc).__name__)
            self._end_job(job, "failed", "The copy failed.")
        finally:
            if opened:
                try:
                    console.fclose()
                except Exception:
                    pass
            try:
                tmp.unlink()
            except OSError:
                pass

    @staticmethod
    def _check_unchanged(console, path, size):
        """Raise a ConsoleError when the SD file no longer has the size it had when the copy started."""
        if console.filesize(path) != size:
            raise ConsoleError(FILE_CHANGED)

    # Local copies

    def copy_local_path(self, sd_path):
        """Map an SD path into the copies folder; refuse anything that would leave it."""
        if sd_path == "/":
            raise ApiError(400, "Choose a file, not a folder.")
        root = self.copies_dir.resolve()
        target = (root / sd_path.lstrip("/")).resolve()
        if target == root or root not in target.parents:
            raise ApiError(400, "That path is outside the copies folder.")
        return target

    def list_copies(self):
        root = self.copies_dir.resolve()
        copies = []
        for dirpath, dirnames, filenames in os.walk(root):
            for name in filenames:
                if name.startswith(".") and name.endswith(TEMP_SUFFIX):
                    continue
                full = Path(dirpath) / name
                try:
                    info = full.lstat()
                except OSError:
                    continue
                if not full.is_file() or full.is_symlink():
                    continue
                copies.append({"path": "/" + full.relative_to(root).as_posix(), "size": info.st_size,
                               "time": info.st_mtime})
        copies.sort(key=lambda c: (-c["time"], c["path"]))
        return {"copies": copies}

    def existing_copy(self, value):
        path = self.copy_local_path(check_sd_path(value))
        if not path.is_file():
            raise ApiError(404, "That copy does not exist.")
        return path

    def delete_copy(self, body):
        check_body(body, ("path",))
        path = self.existing_copy(body.get("path"))
        path.unlink()
        root = self.copies_dir.resolve()
        parent = path.parent
        while parent != root and root in parent.parents:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
        return self.list_copies()

    # Frequency lists

    def freqman_files(self):
        console = self._console_for(("ls", "filesize"))
        try:
            entries = console.ls("/FREQMAN")
        except ForbiddenCommand:
            raise ApiError(400, "That request needs a command that is not allowed.")
        except (ConsoleTimeout, OSError):
            self._mark_lost(console)
            raise ApiError(502, "The PortaPack did not answer.")
        except ConsoleError:
            return {"files": []}
        files = []
        for name, is_dir in sorted(entries, key=lambda e: e[0].lower()):
            if not is_dir and name.upper().endswith(".TXT"):
                full = WRITABLE_PREFIX + name
                # A list whose path is too long for the console is shown without a size.
                size = self._device(console, console.filesize, full) if len(full) <= MAX_CONSOLE_PATH else None
                files.append({"name": name, "size": size})
        return {"files": files}

    def upload_freqman(self, body):
        check_body(body, ("name", "text"))
        name, text = body.get("name"), body.get("text")
        if not isinstance(name, str) or not FREQMAN_NAME_RE.match(name):
            raise ApiError(400, "The name must be 1 to 32 letters, digits, _ or -.")
        if not isinstance(text, str):
            raise ApiError(400, "Enter the frequency list text.")
        if not FREQMAN_TEXT_RE.match(text):
            raise ApiError(400, "The frequency list may only contain printable ASCII text.")
        data = text.encode("ascii")
        if len(data) > MAX_FREQMAN_BYTES:
            raise ApiError(400, "The frequency list is larger than 64 KB.")
        path = check_console_path("/FREQMAN/%s.TXT" % name)
        console = self._console_for(UPLOAD_REQUIRED)
        with self.lock:
            if self._busy():
                raise ApiError(409, "Another copy or upload is running.")
            job = self._new_job("upload", path, len(data))
        try:
            with console.lock:
                self._ensure_freqman_dir(console)
                self._device(console, console.fopen, path)
                try:
                    self._device(console, console.fseek, 0)
                    self._device(console, console.ftruncate)
                    # Short uppercase hex lines only: raw binary writes and long lines freeze the real PortaPack.
                    for start in range(0, len(data), FWRITE_CHUNK):
                        self._device(console, console.fwrite, data[start:start + FWRITE_CHUNK])
                        with self.lock:
                            job["bytes_done"] = min(len(data), start + FWRITE_CHUNK)
                finally:
                    try:
                        console.fclose()
                    except Exception:
                        pass
                size = self._device(console, console.filesize, path)
                crc = self._device(console, console.crc32, path) if size == len(data) else None
                if crc != mayhem_crc32(data):
                    log.warning("Frequency list %s did not verify (size %s of %d).", path, size, len(data))
                    raise ApiError(502, FREQMAN_NOT_SAVED)
        except ApiError as exc:
            self._end_job(job, "failed", exc.message)
            raise
        except Exception:
            self._end_job(job, "failed", "The upload failed.")
            raise
        self._end_job(job, "done")
        log.info("Saved frequency list %s (%d bytes).", path, len(data))
        return self.freqman_files()

    def _has_freqman_dir(self, console):
        entries = self._device(console, console.ls, "/")
        return any(is_dir and name.upper() == FREQMAN_DIR[1:] for name, is_dir in entries)

    def _ensure_freqman_dir(self, console):
        """Create /FREQMAN once when the SD card has none (fopen cannot create folders), then confirm with ls."""
        if self._has_freqman_dir(console):
            return
        self._console_for(("mkdir",))
        try:
            console.mkdir(FREQMAN_DIR)
        except ForbiddenCommand:
            raise ApiError(400, "That request needs a command that is not allowed.")
        except (ConsoleTimeout, OSError):
            self._mark_lost(console)
            raise ApiError(502, "The PortaPack did not answer.")
        except ConsoleError as exc:
            log.warning("mkdir %s failed: %s", FREQMAN_DIR, exc)
        if not self._has_freqman_dir(console):
            raise ApiError(502, FREQMAN_MKDIR_FAILED)
        log.info("Created %s on the PortaPack.", FREQMAN_DIR)

    # Aircraft (ADS-B log import)

    def _open_aircraft_db(self):
        path = self.aircraft_db_path
        for attempt in (1, 2):
            db = None
            try:
                db = sqlite3.connect(str(path), timeout=10, check_same_thread=False)
                os.chmod(path, 0o600)
                db.executescript(
                    "CREATE TABLE IF NOT EXISTS aircraft (icao TEXT PRIMARY KEY, callsign TEXT, squawk TEXT,"
                    " alt_ft INTEGER, lat REAL, lon REAL, heading INTEGER, speed_kt INTEGER, speed_type TEXT,"
                    " vrate INTEGER, last_seen REAL, position_time REAL);"
                    "CREATE TABLE IF NOT EXISTS positions (icao TEXT, time REAL, lat REAL, lon REAL, alt_ft INTEGER);"
                    "CREATE UNIQUE INDEX IF NOT EXISTS positions_point ON positions (icao, time, lat, lon);"
                    "CREATE INDEX IF NOT EXISTS positions_time ON positions (time);"
                    "CREATE INDEX IF NOT EXISTS aircraft_seen ON aircraft (last_seen);")
                return db
            except sqlite3.DatabaseError as exc:
                if db is not None:
                    db.close()
                if attempt == 2:
                    raise
                # A damaged database only holds recent aircraft; set it aside and start fresh.
                log.error("aircraft.db is unreadable (%s); starting a new one.", exc)
                os.replace(path, path.with_name("aircraft.db.bad"))

    def _aircraft_db(self):
        if self._db is None:
            raise ApiError(503, "The aircraft database is closed.")
        return self._db

    def _load_import_state(self):
        try:
            stored = json.loads(self.aircraft_state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.error("Could not read aircraft_import.json, starting over: %s", exc)
            return {}
        result = {}
        for key in ("offset", "log_size"):
            value = stored.get(key) if isinstance(stored, dict) else None
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                result[key] = value
        return result

    def _save_import_state(self, offset, log_size):
        try:
            self._write_json(self.aircraft_state_path, {"offset": offset, "log_size": log_size})
        except OSError as exc:
            log.error("Could not save the ADS-B import position: %s", exc)

    def aircraft_import_status(self):
        with self.lock:
            state = {"enabled": self.settings["aircraft_import"]}
            state.update(self.adsb)
            return state

    def import_aircraft_now(self):
        console = self._console_for(ADSB_COMMANDS)
        with self.lock:
            if self._busy():
                raise ApiError(409, "A copy or upload is running. Try again when it finishes.")
        self._check_adsb(console)
        return self.aircraft_import_status()

    def _check_adsb(self, console):
        """One import check; problems are reported in the import status instead of raised."""
        with self._import_lock:
            now = time.time()
            error = None
            try:
                self._import_adsb(console, now)
            except (ConsoleTimeout, OSError):
                self._mark_lost(console)
                error = "The PortaPack did not answer."
            except (ConsoleError, ForbiddenCommand) as exc:
                error = "Reading %s failed: %s" % (ADSB_LOG, str(exc)[:200])
            except (sqlite3.Error, ApiError) as exc:
                error = "Could not save the aircraft (%s)." % (getattr(exc, "message", None) or exc)
            with self.lock:
                self.adsb["last_check"] = now
                if error is not None:
                    if error != self.adsb["error"]:
                        log.error("ADS-B import: %s", error)
                    self.adsb["error"] = error

    def _import_adsb(self, console, now):
        with console.lock:
            # filesize never creates the file; fopen would, so it is only used when the log exists.
            size = console.filesize(ADSB_LOG)
            if size is None:
                with self.lock:
                    self.adsb["log_size"] = None
                    self.adsb["error"] = "There is no ADS-B log on the SD card yet. Start the ADS-B app on the PortaPack."
                return
            with self.lock:
                offset, skip, clock_offset = self.adsb["offset"], self._adsb_skip, self.clock_offset or 0.0
            skipped = 0
            if offset is not None and size - offset > ADSB_MAX_BACKLOG:
                # Skip a long backlog after a gap so live aircraft show right away.
                skipped = max(0, size - ADSB_CHUNK) - offset
            if offset is None or size < offset or skipped:
                # First check, the log was replaced, or a skip: start near the end and drop the first partial line.
                offset = max(0, size - ADSB_CHUNK)
                skip = offset > 0
            data = b""
            if size > offset:
                count = min(ADSB_CHUNK, size - offset)
                blocks = []
                console.fopen(ADSB_LOG)
                try:
                    console.fseek(offset)
                    done = 0
                    while done < count:
                        block = console.frb(min(BLOCK, count - done))
                        blocks.append(block)
                        done += len(block)
                finally:
                    try:
                        console.fclose()
                    except Exception:
                        pass
                data = b"".join(blocks)
        start = 0
        if skip:
            newline = data.find(b"\n")
            start = len(data) if newline < 0 else newline + 1
            skip = newline < 0
        end = data.rfind(b"\n") + 1
        if end <= start:
            end = start
            if end == 0 and len(data) >= ADSB_CHUNK:
                # One line longer than a whole check: drop it and the rest of that line.
                end, skip = len(data), True
        records = []
        for raw in data[start:end].split(b"\n"):
            record = parse_adsb_line(raw.decode("ascii", "replace"))
            if record is not None:
                when = now if record["time"] is None else record["time"] - clock_offset
                record["time"] = min(when, now + 60)
                records.append(record)
        if records:
            self._store_aircraft(records)
        offset += end
        with self.lock:
            self._adsb_skip = skip
            changed = (offset, size) != (self.adsb["offset"], self.adsb["log_size"])
            self.adsb.update(offset=offset, log_size=size, error=None)
            self.adsb["lines_imported"] += len(records)
            self.adsb["skipped_bytes"] += skipped
            if records:
                self.adsb["last_import"] = now
        if skipped:
            log.info("Skipped %d KB of old ADS-B log.", skipped // 1024)
        if changed:
            self._save_import_state(offset, size)

    def _store_aircraft(self, records):
        columns = ", ".join(AIRCRAFT_FIELDS)
        with self.db_lock:
            db = self._aircraft_db()
            with db:
                rows = {}
                for record in records:
                    icao, when = record["icao"], record["time"]
                    row = rows.get(icao)
                    if row is None:
                        found = db.execute("SELECT %s FROM aircraft WHERE icao = ?" % columns, (icao,)).fetchone()
                        row = dict(zip(AIRCRAFT_FIELDS, found)) if found else dict.fromkeys(AIRCRAFT_FIELDS)
                        row["icao"] = icao
                        rows[icao] = row
                    # A line updates only the fields it has.
                    for key in ("callsign", "squawk", "alt_ft", "heading", "vrate"):
                        if record[key] is not None:
                            row[key] = record[key]
                    if record["speed_kt"] is not None:
                        row["speed_kt"], row["speed_type"] = record["speed_kt"], record["speed_type"]
                    if record["lat"] is not None:
                        row["lat"], row["lon"], row["position_time"] = record["lat"], record["lon"], when
                        db.execute("INSERT OR IGNORE INTO positions (icao, time, lat, lon, alt_ft) VALUES (?, ?, ?, ?, ?)",
                                   (icao, when, record["lat"], record["lon"], row["alt_ft"]))
                    row["last_seen"] = max(row["last_seen"] or 0, when)
                db.executemany("INSERT OR REPLACE INTO aircraft (%s) VALUES (%s)" % (columns, ", ".join("?" * len(AIRCRAFT_FIELDS))),
                               [tuple(row[key] for key in AIRCRAFT_FIELDS) for row in rows.values()])

    def prune_aircraft(self):
        with self.lock:
            cutoff = time.time() - self.settings["aircraft_retention_hours"] * 3600
        with self.db_lock:
            db = self._aircraft_db()
            with db:
                db.execute("DELETE FROM positions WHERE time < ?", (cutoff,))
                db.execute("DELETE FROM aircraft WHERE last_seen < ?", (cutoff,))

    def list_aircraft(self, max_age=300):
        columns = ", ".join(AIRCRAFT_FIELDS)
        with self.db_lock:
            rows = self._aircraft_db().execute(
                "SELECT %s FROM aircraft WHERE last_seen >= ? ORDER BY last_seen DESC, icao" % columns,
                (time.time() - max_age,)).fetchall()
        return {"aircraft": [dict(zip(AIRCRAFT_FIELDS, row)) for row in rows], "import": self.aircraft_import_status()}

    def aircraft_tracks(self, icao=None, since=None):
        if since is None:
            since = time.time() - 3600
        tracks = {}
        with self.db_lock:
            db = self._aircraft_db()
            if icao:
                names = [icao]
            else:
                names = [row[0] for row in db.execute("SELECT DISTINCT icao FROM positions WHERE time >= ? ORDER BY icao",
                                                      (since,))]
            for name in names:
                points = db.execute("SELECT time, lat, lon, alt_ft FROM positions WHERE icao = ? AND time >= ?"
                                    " ORDER BY time DESC, rowid DESC LIMIT ?", (name, since, MAX_TRACK_POINTS)).fetchall()
                if points:
                    tracks[name] = [list(point) for point in reversed(points)]
        return {"tracks": tracks}

    def _aircraft_loop(self):
        next_prune = 0.0
        while not self._stop.is_set():
            now = time.time()
            if now >= next_prune:
                next_prune = now + ADSB_PRUNE_INTERVAL
                try:
                    self.prune_aircraft()
                except (sqlite3.Error, ApiError) as exc:
                    log.error("Pruning old aircraft failed: %s", getattr(exc, "message", None) or exc)
            with self.lock:
                console = self.console if self.connected else None
                run = self.settings["aircraft_import"] and console is not None and not self._busy() \
                    and all(name in self.commands for name in ADSB_COMMANDS)
            if run:
                self._check_adsb(console)
            self._aircraft_wake.wait(ADSB_INTERVAL)
            self._aircraft_wake.clear()

    # Connection

    def _open(self, settings):
        if self.simulate:
            if self._sim is None:
                self._sim = SimulatedPortaPack(speed=self.sim_speed, freqman=self.sim_freqman)
            self._sim.reopen()
            return self._sim, "simulator"
        try:
            import serial
        except ImportError:
            raise RuntimeError("The pyserial package is not installed (python3-serial).")
        device = settings["serial_port"]
        if device == "auto":
            device = find_portapack()
            if device is None:
                raise RuntimeError("No PortaPack was found (no /dev/ttyACM* device).")
        try:
            return serial.Serial(device, BAUD, timeout=2, write_timeout=5), device
        except (OSError, ValueError, serial.SerialException) as exc:
            raise RuntimeError("Could not open %s (%s)." % (device, getattr(exc, "strerror", None) or exc))

    def _probe(self, console):
        console.drain()
        words = console.help()
        firmware = console.info_version() if "info" in words else None
        uptime = console.sysinfo() if "sysinfo" in words else None
        offset = console.rtcget() - time.time() if "rtcget" in words else None
        return sorted(words & ALLOWED_COMMANDS), firmware, uptime, offset

    @staticmethod
    def _close_port(port):
        try:
            port.close()
        except Exception:
            pass

    def _manager_loop(self):
        failures = 0
        while not self._stop.is_set():
            with self.lock:
                settings = dict(self.settings)
                generation = self._generation
                wanted = self.simulate or settings["enabled"]
            if not wanted:
                self._wake.wait(60)
                self._wake.clear()
                continue
            port = None
            try:
                port, device = self._open(settings)
                console = MayhemConsole(port)
                commands, firmware, uptime, offset = self._probe(console)
            except Exception as exc:
                if port is not None:
                    self._close_port(port)
                delay = BACKOFF[min(failures, len(BACKOFF) - 1)]
                failures += 1
                message = str(exc)[:300] or type(exc).__name__
                if isinstance(exc, ConsoleError):
                    message = "The device did not answer like a Mayhem console (%s)" % message
                with self.lock:
                    self.last_error = message
                log.error("PortaPack connection failed: %s Retrying in %d s.", message, delay)
                self._wake.wait(delay)
                self._wake.clear()
                continue
            with self.lock:
                stale = self._stop.is_set() or generation != self._generation
                if not stale:
                    self.console, self.port, self.device, self.connected, self._lost = console, port, device, True, False
                    self.commands, self.firmware_version, self.uptime, self.clock_offset = commands, firmware, uptime, offset
                    self.last_error, self.last_connect = None, time.time()
            if stale:
                self._close_port(port)
                continue
            failures = 0
            log.info("Connected to the PortaPack (%s).", device)
            next_refresh = time.time() + REFRESH_INTERVAL
            while True:
                with self.lock:
                    if self._stop.is_set() or generation != self._generation or self._lost:
                        lost = self._lost
                        break
                now = time.time()
                if now >= next_refresh:
                    try:
                        self._refresh(console)
                    except (ConsoleTimeout, OSError):
                        self._mark_lost(console)
                    except ConsoleError as exc:
                        log.error("Reading the PortaPack status failed: %s", exc)
                    next_refresh = now + REFRESH_INTERVAL
                self._wake.wait(max(0.1, min(5.0, next_refresh - now)))
                self._wake.clear()
            with self.lock:
                self.console, self.port, self.device, self.connected = None, None, None, False
                self.commands, self.uptime, self.clock_offset = [], None, None
                if lost:
                    self.last_error = "The connection to the PortaPack was lost."
            self._close_port(port)
            if lost:
                log.error("The connection to the PortaPack was lost. Retrying in %d s.", BACKOFF[0])
                failures = 1
                self._wake.wait(BACKOFF[0])
                self._wake.clear()
            else:
                log.info("Disconnected from the PortaPack.")

    def start(self):
        for target, name in ((self._manager_loop, "sigint-manager"), (self._aircraft_loop, "sigint-aircraft")):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self):
        self._stop.set()
        self._cancel.set()
        self._wake.set()
        self._aircraft_wake.set()
        for thread in self._threads:
            thread.join(timeout=5)
        with self.lock:
            port, self.port, self.console, self.connected = self.port, None, None, False
        if port is not None:
            self._close_port(port)
        with self.db_lock:
            db, self._db = self._db, None
        if db is not None:
            db.close()


def find_portapack():
    """First /dev/ttyACM* with the HackRF/OpenMoko USB vendor, else the first /dev/ttyACM*."""
    try:
        from serial.tools import list_ports
        for info in sorted(list_ports.comports(), key=lambda p: p.device):
            if info.vid == HACKRF_VID and info.device.startswith("/dev/ttyACM"):
                return info.device
    except Exception:
        pass
    devices = sorted(glob.glob("/dev/ttyACM*"))
    return devices[0] if devices else None


# HTTP API


class FileResponse:
    def __init__(self, path, filename):
        self.path = path
        self.filename = filename


GET_ROUTES = ("/status", "/settings", "/job", "/copies", "/copies/download", "/files", "/freqman", "/aircraft",
              "/aircraft/tracks")
POST_ROUTES = ("/settings", "/clock/sync", "/copy", "/job/cancel", "/copies/delete", "/freqman", "/gps", "/screenshot",
               "/aircraft/import")


def query_int(query, name, default, low=None, high=None):
    """Return one whole-number query parameter, the default when it is missing or blank, or raise ApiError(400)."""
    value = (query.get(name) or [""])[0]
    if value == "":
        return default
    if not re.fullmatch(r"-?\d{1,12}", value):
        raise ApiError(400, "%s must be a whole number." % name)
    number = int(value)
    if (low is not None and number < low) or (high is not None and number > high):
        raise ApiError(400, "%s must be from %d to %d." % (name, low, high))
    return number


class SigintHandler(BaseHTTPRequestHandler):
    server_version = "FieldCacheSigint/1"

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
        query = parse_qs(url.query, keep_blank_values=True)
        try:
            status, payload = 200, self._route(service, method, path, query)
        except ApiError as exc:
            status, payload = exc.status, {"error": exc.message}
        except Exception as exc:
            log.error("Request failed (%s).", type(exc).__name__)
            status, payload = 500, {"error": "The sigint service hit an internal error."}
        if isinstance(payload, FileResponse):
            self._send_file(payload)
        else:
            self._send(status, payload)

    def _route(self, service, method, path, query):
        if path not in GET_ROUTES and path not in POST_ROUTES:
            raise ApiError(404, "Not found.")
        if path not in (GET_ROUTES if method == "GET" else POST_ROUTES):
            raise ApiError(405, "Method not allowed.")
        if method == "GET":
            if path == "/status":
                return service.status()
            if path == "/settings":
                return service.get_settings()
            if path == "/job":
                return service.get_job()
            if path == "/copies":
                return service.list_copies()
            if path == "/copies/download":
                local = service.existing_copy((query.get("path") or [""])[0])
                return FileResponse(local, safe_filename(local.name))
            if path == "/files":
                return service.list_files(check_sd_path((query.get("path") or ["/"])[0] or "/"))
            if path == "/aircraft":
                return service.list_aircraft(query_int(query, "max_age", 300, 10, 86400))
            if path == "/aircraft/tracks":
                icao = (query.get("icao") or [""])[0]
                if icao and not ICAO_RE.match(icao):
                    raise ApiError(400, "icao must be 6 hexadecimal digits.")
                return service.aircraft_tracks(icao.upper() or None, query_int(query, "since", None))
            return service.freqman_files()
        body = self._read_json()
        if path == "/settings":
            return service.update_settings(body)
        if path == "/clock/sync":
            return service.clock_sync()
        if path == "/copy":
            return service.start_copy(body)
        if path == "/job/cancel":
            return service.cancel_job()
        if path == "/copies/delete":
            return service.delete_copy(body)
        if path == "/freqman":
            return service.upload_freqman(body)
        if path == "/gps":
            return service.send_gps(body)
        if path == "/aircraft/import":
            return service.import_aircraft_now()
        return service.screenshot()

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

    def _send_file(self, response):
        try:
            handle = open(response.path, "rb")
            size = os.fstat(handle.fileno()).st_size
        except OSError:
            self._send(404, {"error": "That copy does not exist."})
            return
        with handle:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % response.filename)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            left = size
            while left > 0:
                chunk = handle.read(min(65536, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)


def make_server(service, host, port):
    host = "127.0.0.1" if host == "localhost" else host
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    server_class = type("SigintServer", (ThreadingHTTPServer,), {"address_family": family, "daemon_threads": True})
    server = server_class((host, port), SigintHandler)
    server.service = service
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="Field Cache PortaPack (Mayhem) sigint service.")
    parser.add_argument("--data-dir", default=os.environ.get("FIELDCACHE_DATA_ROOT") or "/srv/fieldcache/data")
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8096)
    parser.add_argument("--simulate", action="store_true", help="use a simulated PortaPack instead of the USB device")
    parser.add_argument("--sim-speed", type=int, default=200000, metavar="BYTES_PER_SECOND")
    parser.add_argument("--simulate-no-freqman", action="store_true",
                        help="with --simulate: the simulated SD card has no /FREQMAN folder")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    if not is_loopback(args.listen):
        print("fieldcache-sigint: --listen must be a loopback address (127.x.x.x, ::1 or localhost).", file=sys.stderr)
        return 2
    if not 0 <= args.port <= 65535:
        print("fieldcache-sigint: --port must be from 1 to 65535.", file=sys.stderr)
        return 2
    if args.sim_speed <= 0:
        print("fieldcache-sigint: --sim-speed must be greater than zero.", file=sys.stderr)
        return 2
    if args.simulate_no_freqman and not args.simulate:
        print("fieldcache-sigint: --simulate-no-freqman needs --simulate.", file=sys.stderr)
        return 2
    service = SigintService(args.data_dir, simulate=args.simulate, sim_speed=args.sim_speed,
                            sim_freqman=not args.simulate_no_freqman)
    server = make_server(service, args.listen, args.port)

    def on_term(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, on_term)
    service.start()
    log.info("Sigint service listening on %s:%d%s.", args.listen, server.server_address[1],
             " (simulation)" if args.simulate else "")
    try:
        server.serve_forever(poll_interval=0.1)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        service.stop()
        log.info("Sigint service stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
