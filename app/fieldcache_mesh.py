#!/usr/bin/env python3
# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Meshtastic radio service: one radio connection, SQLite log, local JSON API.

import argparse
import ipaddress
import itertools
import json
import logging
import math
import os
import random
import re
import signal
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

log = logging.getLogger("fieldcache-mesh")

DEFAULT_SETTINGS = {
    "enabled": False,
    "transport": "tcp",
    "host": "",
    "port": 4403,
    "serial_port": "auto",
    "retention_days": 30,
    "show_untracked": False,
}
# Changing any of these closes the radio connection and reconnects.
CONNECTION_KEYS = ("enabled", "transport", "host", "port", "serial_port")
MAX_BODY = 16 * 1024
MAX_TEXT_BYTES = 200
MAX_TRACK_POINTS = 5000
BACKOFF = (5, 10, 30, 60)
MERGE_INTERVAL = 30
# Radio check: ask the radio itself for its device information (a local admin request that is
# never sent over the air) and wait this long for the answer.
CHECK_TIMEOUT = 15
# Check automatically when nothing has come from the radio for this long. A dead Wi-Fi link
# can look connected until something is written to it.
AUTO_CHECK_INTERVAL = 300
PRUNE_INTERVAL = 3600
BROADCAST_NUM = 0xFFFFFFFF
PORTNUMS = {1: "TEXT_MESSAGE_APP", 3: "POSITION_APP", 4: "NODEINFO_APP", 5: "ROUTING_APP", 67: "TELEMETRY_APP"}
CHANNEL_ROLES = {0: "DISABLED", 1: "PRIMARY", 2: "SECONDARY"}
HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?)*\.?$")
SERIAL_RE = re.compile(r"^/dev/[A-Za-z0-9._/-]+$")
NODE_ID_RE = re.compile(r"^![0-9a-f]{8}$")

# USB vendor of the HackRF and PortaPack (Great Scott Gadgets). The sigint service owns those
# ports, and opening one as a mesh radio disconnects the PortaPack.
PORTAPACK_VID = 0x1D50

SIM_LOCAL_NUM = 0x0CA7F00D
SIM_CENTER = (38.8977, -77.0365)
SIM_NODES = (
    {"num": 0x0CA70001, "long": "Ridge Runner", "short": "RDGR", "hw": "M5STACK_CARDPUTER_ADV",
     "battery": 87, "snr": 9.5, "rssi": -71, "hops": 0, "radius": 0.0030, "period": 600.0, "phase": 0.0},
    {"num": 0x0CA70002, "long": "Base Camp", "short": "BASE", "hw": "HELTEC_V3",
     "battery": 64, "snr": 4.25, "rssi": -94, "hops": 1, "radius": 0.0015, "period": 900.0, "phase": 2.1},
    {"num": 0x0CA70003, "long": "Trail Scout", "short": "SCT", "hw": "T_ECHO",
     "battery": 41, "snr": -3.5, "rssi": -112, "hops": 2, "radius": 0.0045, "period": 1200.0, "phase": 4.2},
)
SIM_TEXTS = ("Checking in.", "All quiet here.", "Heading to the rally point.", "Signal check, how copy?",
             "Water resupply done.", "Back at camp.")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _int(value):
    value = _number(value)
    return int(value) if value is not None else None


def _text(value, limit=64):
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:limit] if value else None


def _enum_name(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value[:64] or None
    return str(value)[:64]


def node_id(num):
    return "!%08x" % (num & 0xFFFFFFFF)


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def valid_host(host):
    if not host:
        return True
    if len(host) > 253:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return bool(HOST_RE.match(host))


def check_setting(key, value):
    """Return the normalized value of one setting, or raise ApiError(400)."""
    if key in ("enabled", "show_untracked"):
        if not isinstance(value, bool):
            raise ApiError(400, "%s must be true or false." % key)
    elif key == "transport":
        if value not in ("tcp", "serial"):
            raise ApiError(400, "transport must be tcp or serial.")
    elif key == "host":
        if not isinstance(value, str) or not valid_host(value.strip()):
            raise ApiError(400, "host must be an IP address or a host name.")
        value = value.strip()
    elif key == "port":
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
            raise ApiError(400, "port must be a whole number from 1 to 65535.")
    elif key == "serial_port":
        if not isinstance(value, str) or not (value == "auto" or (len(value) <= 200 and SERIAL_RE.match(value) and ".." not in value)):
            raise ApiError(400, "serial_port must be auto or a device path under /dev/.")
    elif key == "retention_days":
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 3650:
            raise ApiError(400, "retention_days must be a whole number from 1 to 3650.")
    else:
        raise ApiError(400, "Unknown setting: %s." % key)
    return value


def validate_settings(updates, current):
    """Return a new settings dict with updates applied, or raise ApiError(400)."""
    if not isinstance(updates, dict):
        raise ApiError(400, "Settings must be a JSON object.")
    unknown = sorted(set(updates) - set(DEFAULT_SETTINGS))
    if unknown:
        raise ApiError(400, "Unknown setting: %s." % unknown[0])
    result = dict(current)
    for key, value in updates.items():
        result[key] = check_setting(key, value)
    if result["enabled"] and result["transport"] == "tcp" and not result["host"]:
        raise ApiError(400, "Enter the radio host before enabling the TCP connection.")
    return result


class MeshStore:
    """SQLite storage for nodes, positions and messages. One connection, one lock."""

    NODE_COLUMNS = ("id", "long_name", "short_name", "hw_model", "last_heard", "snr", "rssi", "hops_away",
                    "battery", "lat", "lon", "alt", "position_time")

    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        with self.lock, self.db:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS nodes (
                    num INTEGER PRIMARY KEY, id TEXT, long_name TEXT, short_name TEXT, hw_model TEXT,
                    last_heard REAL, snr REAL, rssi REAL, hops_away INTEGER, battery REAL,
                    lat REAL, lon REAL, alt REAL, position_time REAL,
                    tracked INTEGER NOT NULL DEFAULT 0, messaging INTEGER NOT NULL DEFAULT 0,
                    is_local INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, node INTEGER NOT NULL, time REAL NOT NULL,
                    lat REAL NOT NULL, lon REAL NOT NULL, alt REAL, sats INTEGER);
                CREATE INDEX IF NOT EXISTS positions_node_time ON positions (node, time);
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL NOT NULL, from_num INTEGER, to_num INTEGER,
                    channel INTEGER NOT NULL DEFAULT 0, text TEXT NOT NULL, direction TEXT NOT NULL,
                    delivery TEXT NOT NULL, error TEXT, packet_id INTEGER);
                CREATE INDEX IF NOT EXISTS messages_time ON messages (time);
            """)

    def close(self):
        with self.lock:
            self.db.close()

    def _ensure_node(self, num):
        self.db.execute("INSERT OR IGNORE INTO nodes (num, id) VALUES (?, ?)", (num, node_id(num)))

    def update_node(self, num, fields):
        """Create the node if needed and set known columns; last_heard only moves forward."""
        with self.lock, self.db:
            self._ensure_node(num)
            sets, values = [], []
            for key, value in fields.items():
                if key not in self.NODE_COLUMNS or value is None:
                    continue
                if key == "last_heard":
                    sets.append("last_heard = MAX(COALESCE(last_heard, 0), ?)")
                else:
                    sets.append("%s = ?" % key)
                values.append(value)
            if sets:
                self.db.execute("UPDATE nodes SET %s WHERE num = ?" % ", ".join(sets), values + [num])

    def set_position(self, num, lat, lon, alt, sats, when, record):
        """Set the latest position; add a track point when record is true and the node is tracked."""
        with self.lock, self.db:
            self._ensure_node(num)
            self.db.execute("UPDATE nodes SET lat = ?, lon = ?, alt = ?, position_time = ? WHERE num = ?",
                            (lat, lon, alt, when, num))
            if record:
                self.db.execute("INSERT INTO positions (node, time, lat, lon, alt, sats) "
                                "SELECT ?, ?, ?, ?, ?, ? FROM nodes WHERE num = ? AND tracked = 1",
                                (num, when, lat, lon, alt, sats, num))

    def set_local(self, num):
        with self.lock, self.db:
            self._ensure_node(num)
            self.db.execute("UPDATE nodes SET is_local = (num = ?)", (num,))

    def set_flags(self, num, flags):
        with self.lock, self.db:
            if not self.db.execute("SELECT 1 FROM nodes WHERE num = ?", (num,)).fetchone():
                return None
            for key in ("tracked", "messaging"):
                if key in flags:
                    self.db.execute("UPDATE nodes SET %s = ? WHERE num = ?" % key, (1 if flags[key] else 0, num))
        return self.get_node(num)

    @staticmethod
    def _node_dict(row):
        node = {key: row[key] for key in ("num", "id", "long_name", "short_name", "hw_model", "last_heard", "snr",
                                          "rssi", "hops_away", "battery", "lat", "lon", "alt", "position_time")}
        node["tracked"] = bool(row["tracked"])
        node["messaging"] = bool(row["messaging"])
        node["is_local"] = bool(row["is_local"])
        return node

    def get_node(self, num):
        with self.lock:
            row = self.db.execute("SELECT * FROM nodes WHERE num = ?", (num,)).fetchone()
        return self._node_dict(row) if row else None

    def list_nodes(self):
        with self.lock:
            rows = self.db.execute("SELECT * FROM nodes ORDER BY is_local DESC, last_heard DESC, num").fetchall()
        return [self._node_dict(row) for row in rows]

    def remote_node_count(self):
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM nodes WHERE is_local = 0").fetchone()[0]

    def tracks(self, node, since):
        with self.lock:
            if node is None:
                nums = [row[0] for row in self.db.execute("SELECT num FROM nodes WHERE tracked = 1 ORDER BY num")]
            else:
                nums = [node]
            result = {}
            for num in nums:
                rows = self.db.execute(
                    "SELECT time, lat, lon, alt FROM (SELECT id, time, lat, lon, alt FROM positions "
                    "WHERE node = ? AND time >= ? ORDER BY time DESC, id DESC LIMIT ?) ORDER BY time, id",
                    (num, since, MAX_TRACK_POINTS)).fetchall()
                result[str(num)] = [[r[0], r[1], r[2], r[3]] for r in rows]
        return result

    def add_message(self, when, from_num, to_num, channel, text, direction, delivery, error=None, packet_id=None):
        with self.lock, self.db:
            cur = self.db.execute(
                "INSERT INTO messages (time, from_num, to_num, channel, text, direction, delivery, error, packet_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (when, from_num, to_num, channel, text, direction, delivery, error, packet_id))
            msg_id = cur.lastrowid
        return self.get_message(msg_id)

    def mark_delivery(self, packet_id, from_num, delivered):
        """Apply a routing reply to an outgoing direct message that is still marked sent."""
        with self.lock, self.db:
            if delivered:
                self.db.execute("UPDATE messages SET delivery = 'delivered' WHERE packet_id = ? AND direction = 'out' "
                                "AND delivery = 'sent' AND to_num = ?", (packet_id, from_num))
            else:
                self.db.execute("UPDATE messages SET delivery = 'failed' WHERE packet_id = ? AND direction = 'out' "
                                "AND delivery = 'sent'", (packet_id,))

    _MESSAGE_SELECT = ("SELECT m.*, COALESCE(n.long_name, n.short_name, n.id) AS from_name FROM messages m "
                       "LEFT JOIN nodes n ON n.num = m.from_num ")

    @staticmethod
    def _message_dict(row):
        return {
            "id": row["id"], "time": row["time"], "from": row["from_num"], "from_name": row["from_name"],
            "to": "broadcast" if row["to_num"] is None else row["to_num"], "channel": row["channel"],
            "text": row["text"], "direction": row["direction"], "delivery": row["delivery"],
        }

    def get_message(self, msg_id):
        with self.lock:
            row = self.db.execute(self._MESSAGE_SELECT + "WHERE m.id = ?", (msg_id,)).fetchone()
        return self._message_dict(row) if row else None

    def messages(self, since, limit):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM (" + self._MESSAGE_SELECT + "WHERE m.time > ? ORDER BY m.time DESC, m.id DESC LIMIT ?) "
                "ORDER BY time, id", (since, limit)).fetchall()
        return [self._message_dict(row) for row in rows]

    def prune(self, retention_days):
        cutoff = time.time() - retention_days * 86400
        with self.lock, self.db:
            return self.db.execute("DELETE FROM positions WHERE time < ?", (cutoff,)).rowcount


class SimInterface:
    """Stand-in for a Meshtastic interface: a fake local node and three moving remote nodes."""

    def __init__(self, service, interval):
        self.service = service
        self.interval = max(0.05, float(interval))
        self.started = time.time()
        self.rng = random.Random(SIM_LOCAL_NUM)
        self.packet_ids = itertools.count(self.rng.randrange(1, 0x7FFFFFFF))
        self.myInfo = SimpleNamespace(my_node_num=SIM_LOCAL_NUM)
        self.metadata = SimpleNamespace(firmware_version="sim")
        self.localNode = SimpleNamespace(
            localConfig=SimpleNamespace(lora=SimpleNamespace(region="US")),
            channels=[SimpleNamespace(index=0, role=1, settings=SimpleNamespace(name="")),
                      SimpleNamespace(index=1, role=2, settings=SimpleNamespace(name="Ops")),
                      SimpleNamespace(index=2, role=0, settings=SimpleNamespace(name=""))])
        self.nodesByNum = {SIM_LOCAL_NUM: {"num": SIM_LOCAL_NUM, "lastHeard": int(self.started), "user": {
            "id": node_id(SIM_LOCAL_NUM), "longName": "FieldCache Sim", "shortName": "FCSM", "hwModel": "M5STACK_CARDPUTER_ADV"}}}
        for node in SIM_NODES:
            self.nodesByNum[node["num"]] = {"num": node["num"], "user": {
                "id": node_id(node["num"]), "longName": node["long"], "shortName": node["short"], "hwModel": node["hw"]}}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="mesh-sim", daemon=True)
        self._thread.start()

    def getMyNodeInfo(self):
        return self.nodesByNum[SIM_LOCAL_NUM]

    def close(self):
        self._stop.set()

    def _packet(self, node, decoded, to=BROADCAST_NUM):
        return {"from": node["num"], "to": to, "channel": 0, "rxTime": int(time.time()),
                "rxSnr": round(node["snr"] + self.rng.uniform(-1, 1), 2), "rxRssi": node["rssi"] + self.rng.randint(-3, 3),
                "hopStart": 3, "hopLimit": 3 - node["hops"], "decoded": decoded}

    def _position(self, node, now):
        angle = node["phase"] + 2 * math.pi * (now - self.started) / node["period"]
        lat = SIM_CENTER[0] + node["radius"] * math.sin(angle)
        lon = SIM_CENTER[1] + node["radius"] * math.cos(angle) / math.cos(math.radians(SIM_CENTER[0]))
        return {"portnum": "POSITION_APP", "position": {
            "latitudeI": int(round(lat * 1e7)), "longitudeI": int(round(lon * 1e7)),
            "altitude": 20 + node["hops"] * 5, "satsInView": 7 + node["hops"], "time": int(now)}}

    def _telemetry(self, node, now):
        battery = max(5, node["battery"] - int((now - self.started) / 600))
        return {"portnum": "TELEMETRY_APP", "telemetry": {"deviceMetrics": {"batteryLevel": battery, "voltage": 3.9}}}

    def _run(self):
        for node in SIM_NODES:
            self.service.handle_packet(self._packet(node, {"portnum": "NODEINFO_APP", "user": dict(self.nodesByNum[node["num"]]["user"])}))
        next_telemetry = 0.0
        next_text = time.time() + 30
        while not self._stop.is_set():
            now = time.time()
            for node in SIM_NODES:
                self.service.handle_packet(self._packet(node, self._position(node, now)))
            if now >= next_telemetry:
                for node in SIM_NODES:
                    self.service.handle_packet(self._packet(node, self._telemetry(node, now)))
                next_telemetry = now + 60
            if now >= next_text:
                node = self.rng.choice(SIM_NODES)
                self.service.handle_packet(self._packet(node, {"portnum": "TEXT_MESSAGE_APP", "text": self.rng.choice(SIM_TEXTS)}))
                next_text = now + 60
            self._stop.wait(self.interval)

    def ping(self, timeout):
        if self._stop.is_set():
            raise BrokenPipeError("simulator closed")
        return self.metadata.firmware_version

    def sendText(self, text, destinationId="^all", wantAck=False, channelIndex=0):
        packet_id = next(self.packet_ids)
        if wantAck and destinationId in self.nodesByNum and destinationId != SIM_LOCAL_NUM:
            ack = {"from": destinationId, "to": SIM_LOCAL_NUM, "channel": channelIndex,
                   "decoded": {"portnum": "ROUTING_APP", "requestId": packet_id, "routing": {"errorReason": "NONE"}}}
            timer = threading.Timer(1.0, lambda: None if self._stop.is_set() else self.service.handle_packet(ack))
            timer.daemon = True
            timer.start()
        return SimpleNamespace(id=packet_id)


def _guard_reads(iface):
    """Make a closed TCP connection end the library's reader.

    When the radio closes the connection, recv() returns no bytes. The meshtastic 2.6
    reader treats that like "nothing yet" and loops forever at full CPU, so the
    connection looks alive and is never reported lost. Raising here ends the reader,
    which reports the connection lost, and the service reconnects.
    """
    read = iface._readBytes

    def guarded(length):
        data = read(length)
        if data is not None and len(data) == 0:
            raise ConnectionResetError("the radio closed the connection")
        return data

    iface._readBytes = guarded


def find_mesh_port(ports=None, likely_vids=None, never_vids=None):
    """Device path of the one USB serial port that may hold the mesh radio, for USB port "auto".

    Chooses like the meshtastic library does (ports from known radio makers first, then any
    other USB serial port it does not rule out) but never picks a PortaPack. The library's own
    search takes the PortaPack when it is the only serial device, which fights the sigint service
    for the port. The arguments are for tests; by default the system's ports and the library's
    vendor lists are used.
    """
    if ports is None:
        from serial.tools import list_ports
        import meshtastic.util
        ports = list_ports.comports()
        likely_vids, never_vids = meshtastic.util.whitelistVids, meshtastic.util.blacklistVids
    usb = [port for port in ports if port.vid is not None and port.vid != PORTAPACK_VID]
    devices = (sorted({port.device for port in usb if port.vid in likely_vids})
               or sorted({port.device for port in usb if port.vid not in never_vids}))
    if not devices:
        raise RuntimeError("No Meshtastic radio was found.")
    if len(devices) > 1:
        raise RuntimeError("More than one USB serial device was found (%s). Enter the radio's port "
                           "in the mesh radio's USB port setting." % ", ".join(devices))
    return devices[0]


class MeshService:
    def __init__(self, data_dir, simulate=False, sim_interval=10):
        self.simulate = bool(simulate)
        self.sim_interval = sim_interval
        self.mesh_dir = Path(data_dir) / "mesh"
        self.mesh_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(self.mesh_dir, 0o700)
        except OSError:
            pass
        self.settings_path = self.mesh_dir / "settings.json"
        self.lock = threading.RLock()
        self.settings = self.load_settings()
        self.store = MeshStore(self.mesh_dir / "mesh.db")
        self.iface = None
        self.connected = False
        self.last_error = None
        self.last_connect = None
        self.last_rx = None
        self.last_check = None
        self._check_lock = threading.Lock()
        self._lost_reason = None
        self.local_node = None
        self.firmware_version = None
        self.region = None
        self.channels = []
        self._generation = 0
        self._lost = False
        self._subscribed = False
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._threads = []
        self.prune()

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
        if settings["enabled"] and settings["transport"] == "tcp" and not settings["host"]:
            settings["enabled"] = False
        return settings

    def save_settings(self, settings):
        fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=str(self.mesh_dir))
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(settings, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.settings_path)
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
            reconnect = any(new[key] != self.settings[key] for key in CONNECTION_KEYS)
            self.settings = new
            if reconnect:
                self._generation += 1
                self._wake.set()
            return dict(new)

    # Packets from the radio (real or simulated)

    def handle_packet(self, packet):
        self.last_rx = time.time()
        try:
            self._handle_packet(packet)
        except Exception as exc:
            log.error("Could not process a packet (%s).", type(exc).__name__)

    def _handle_packet(self, packet):
        if not isinstance(packet, dict):
            return
        num = _int(packet.get("from"))
        if num is None or not 0 < num < BROADCAST_NUM:
            return
        now = time.time()
        fields = {"last_heard": now, "snr": _number(packet.get("rxSnr")), "rssi": _number(packet.get("rxRssi"))}
        hop_start, hop_limit = _int(packet.get("hopStart")), _int(packet.get("hopLimit"))
        if hop_start is not None and hop_limit is not None and hop_start >= hop_limit:
            fields["hops_away"] = hop_start - hop_limit
        decoded = packet.get("decoded")
        decoded = decoded if isinstance(decoded, dict) else {}
        portnum = decoded.get("portnum")
        if isinstance(portnum, int) and not isinstance(portnum, bool):
            portnum = PORTNUMS.get(portnum)
        if portnum == "NODEINFO_APP":
            fields.update(self._user_fields(decoded.get("user")))
        elif portnum == "TELEMETRY_APP":
            telemetry = decoded.get("telemetry")
            metrics = telemetry.get("deviceMetrics") if isinstance(telemetry, dict) else None
            if isinstance(metrics, dict):
                fields["battery"] = _number(metrics.get("batteryLevel"))
        self.store.update_node(num, fields)

        if portnum == "TEXT_MESSAGE_APP":
            text = decoded.get("text")
            if not isinstance(text, str):
                payload = decoded.get("payload")
                text = payload.decode("utf-8", "replace") if isinstance(payload, (bytes, bytearray)) else None
            if text:
                to = _int(packet.get("to"))
                channel = _int(packet.get("channel")) or 0
                rx_time = _number(packet.get("rxTime"))
                when = rx_time if rx_time and abs(rx_time - now) < 86400 else now
                self.store.add_message(when, num, None if to in (None, BROADCAST_NUM) else to,
                                       channel if 0 <= channel <= 7 else 0, text[:1000], "in", "received")
        elif portnum == "POSITION_APP":
            position = self._position_fields(decoded.get("position"), packet.get("rxTime"), now)
            if position:
                self.store.set_position(num, *position, record=True)
        elif portnum == "ROUTING_APP":
            request_id = _int(decoded.get("requestId"))
            routing = decoded.get("routing")
            reason = routing.get("errorReason") if isinstance(routing, dict) else None
            if request_id:
                self.store.mark_delivery(request_id, num, reason in (None, "NONE", 0))

    @staticmethod
    def _user_fields(user):
        if not isinstance(user, dict):
            return {}
        fields = {"long_name": _text(user.get("longName")), "short_name": _text(user.get("shortName"), 8),
                  "hw_model": _enum_name(user.get("hwModel"))}
        if isinstance(user.get("id"), str) and NODE_ID_RE.match(user["id"]):
            fields["id"] = user["id"]
        return fields

    @staticmethod
    def _position_fields(position, rx_time, now):
        """Return (lat, lon, alt, sats, time) from a position dict, or None without a usable fix."""
        if not isinstance(position, dict):
            return None
        lat, lon = _number(position.get("latitudeI")), _number(position.get("longitudeI"))
        if lat is not None and lon is not None:
            lat, lon = lat * 1e-7, lon * 1e-7
        else:
            lat, lon = _number(position.get("latitude")), _number(position.get("longitude"))
        if lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180 or (lat == 0 and lon == 0):
            return None
        when = _number(position.get("time")) or _number(rx_time)
        if not when or when < 1500000000 or when > now + 86400:
            when = now
        return lat, lon, _number(position.get("altitude")), _int(position.get("satsInView")), when

    def merge_nodes(self, nodes_by_num):
        if not isinstance(nodes_by_num, dict):
            return
        now = time.time()
        for num, info in list(nodes_by_num.items()):
            num = _int(num)
            if num is None or not 0 < num < BROADCAST_NUM or not isinstance(info, dict):
                continue
            fields = self._user_fields(info.get("user"))
            last_heard = _number(info.get("lastHeard"))
            if last_heard and last_heard <= now + 86400:
                fields["last_heard"] = last_heard
            fields["snr"] = _number(info.get("snr"))
            hops = _int(info.get("hopsAway"))
            fields["hops_away"] = hops if hops is not None and hops >= 0 else None
            metrics = info.get("deviceMetrics")
            if isinstance(metrics, dict):
                fields["battery"] = _number(metrics.get("batteryLevel"))
            self.store.update_node(num, fields)
            position = self._position_fields(info.get("position"), None, now)
            if position:
                known = self.store.get_node(num)
                if not known or known["position_time"] is None or position[4] > known["position_time"]:
                    self.store.set_position(num, *position, record=False)

    # Device information

    def _sync_from_iface(self, iface):
        local_num = None
        try:
            info = iface.getMyNodeInfo()
        except Exception:
            info = None
        if isinstance(info, dict):
            local_num = _int(info.get("num"))
        if local_num is None:
            local_num = _int(getattr(getattr(iface, "myInfo", None), "my_node_num", None))
        firmware = getattr(getattr(iface, "metadata", None), "firmware_version", None)
        local_cfg = getattr(getattr(iface, "localNode", None), "localConfig", None)
        region = self._region_name(getattr(local_cfg, "lora", None))
        channels = self._channel_list(getattr(getattr(iface, "localNode", None), "channels", None))
        self.merge_nodes(getattr(iface, "nodesByNum", None))
        local = None
        if local_num:
            if isinstance(info, dict):
                self.store.update_node(local_num, self._user_fields(info.get("user")))
            self.store.set_local(local_num)
            node = self.store.get_node(local_num)
            local = {key: node[key] for key in ("num", "id", "long_name", "short_name", "hw_model")}
        with self.lock:
            self.local_node = local
            self.firmware_version = firmware if isinstance(firmware, str) and firmware else self.firmware_version
            self.region = region or self.region
            if channels:
                self.channels = channels

    @staticmethod
    def _region_name(lora):
        if lora is None:
            return None
        value = getattr(lora, "region", None)
        if value is None:
            return None
        try:
            return lora.DESCRIPTOR.fields_by_name["region"].enum_type.values_by_number[value].name
        except Exception:
            return str(value)

    @staticmethod
    def _channel_list(channels):
        # Only the index, name and role are read; key material is never touched.
        result = []
        try:
            items = list(channels or [])
        except TypeError:
            return result
        for position, channel in enumerate(items):
            role_value = getattr(channel, "role", None)
            try:
                role = channel.DESCRIPTOR.fields_by_name["role"].enum_type.values_by_number[role_value].name
            except Exception:
                role = CHANNEL_ROLES.get(role_value, role_value if isinstance(role_value, str) else None)
            if role not in ("PRIMARY", "SECONDARY"):
                continue
            index = _int(getattr(channel, "index", None))
            index = position if index is None else index
            name = getattr(getattr(channel, "settings", None), "name", "")
            name = name.strip()[:64] if isinstance(name, str) else ""
            if not name:
                name = "Primary" if role == "PRIMARY" else "Channel %d" % index
            result.append({"index": index, "name": name, "role": role})
        return result

    # Status, sending, queries

    def _target(self, settings):
        if self.simulate:
            return None
        if settings["transport"] == "serial":
            return settings["serial_port"]
        if not settings["host"]:
            return None
        host = "[%s]" % settings["host"] if ":" in settings["host"] else settings["host"]
        return "%s:%d" % (host, settings["port"])

    def status(self):
        with self.lock:
            settings = dict(self.settings)
            result = {
                "enabled": settings["enabled"], "simulate": self.simulate, "connected": self.connected,
                "transport": settings["transport"], "target": self._target(settings),
                "local_node": dict(self.local_node) if self.local_node else None,
                "firmware_version": self.firmware_version, "region": self.region,
                "channels": [dict(ch) for ch in self.channels], "last_error": self.last_error,
                "last_connect": self.last_connect, "last_rx": self.last_rx,
                "last_check": dict(self.last_check) if self.last_check else None,
            }
        result["node_count"] = self.store.remote_node_count()
        return result

    def send(self, body):
        if not isinstance(body, dict):
            raise ApiError(400, "Request body must be a JSON object.")
        unknown = sorted(set(body) - {"to", "channel", "text"})
        if unknown:
            raise ApiError(400, "Unknown field: %s." % unknown[0])
        to = body.get("to", "broadcast")
        if to != "broadcast":
            if isinstance(to, bool) or not isinstance(to, int) or not 0 < to < BROADCAST_NUM:
                raise ApiError(400, "to must be \"broadcast\" or a node number.")
        channel = body.get("channel", 0)
        if isinstance(channel, bool) or not isinstance(channel, int) or not 0 <= channel <= 7:
            raise ApiError(400, "channel must be a whole number from 0 to 7.")
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "Enter a message to send.")
        if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
            raise ApiError(400, "The message is longer than %d bytes." % MAX_TEXT_BYTES)
        direct = to != "broadcast"
        if direct:
            node = self.store.get_node(to)
            if node is None:
                raise ApiError(404, "That node has not been heard.")
            if not node["messaging"]:
                raise ApiError(403, "Messaging is turned off for that node.")
        with self.lock:
            iface = self.iface if self.connected else None
            local = self.local_node["num"] if self.local_node else None
        if iface is None:
            raise ApiError(503, "The radio is not connected.")
        delivery, error, packet_id = "sent", None, None
        try:
            sent = iface.sendText(text, destinationId=to if direct else "^all", wantAck=direct, channelIndex=channel)
            packet_id = _int(getattr(sent, "id", None))
        except Exception as exc:
            delivery, error = "failed", str(exc)[:200] or type(exc).__name__
            log.error("Sending a message failed (%s).", type(exc).__name__)
        message = self.store.add_message(time.time(), local, to if direct else None, channel, text, "out",
                                         delivery, error, packet_id)
        return {"message": message}

    def set_node_flags(self, num, body):
        if not isinstance(body, dict):
            raise ApiError(400, "Request body must be a JSON object.")
        unknown = sorted(set(body) - {"tracked", "messaging"})
        if unknown:
            raise ApiError(400, "Unknown field: %s." % unknown[0])
        if not body:
            raise ApiError(400, "Send tracked or messaging.")
        for key, value in body.items():
            if not isinstance(value, bool):
                raise ApiError(400, "%s must be true or false." % key)
        node = self.store.set_flags(num, body)
        if node is None:
            raise ApiError(404, "That node has not been heard.")
        return node

    def prune(self):
        removed = self.store.prune(self.get_settings()["retention_days"])
        if removed:
            log.info("Pruned %d old positions.", removed)

    # Radio check

    @staticmethod
    def _probe(iface, timeout):
        """Ask the radio for its device metadata and wait for the answer; return the firmware version."""
        if hasattr(iface, "ping"):
            return iface.ping(timeout)
        try:
            from meshtastic.protobuf import admin_pb2
        except ImportError:
            from meshtastic import admin_pb2
        answered = threading.Event()
        reply = {}

        def on_response(packet):
            reply["packet"] = packet
            answered.set()

        request = admin_pb2.AdminMessage()
        request.get_device_metadata_request = True
        iface.localNode._sendAdmin(request, wantResponse=True, onResponse=on_response)
        if not answered.wait(timeout):
            raise TimeoutError("no answer")
        decoded = reply["packet"].get("decoded") if isinstance(reply["packet"], dict) else None
        admin = decoded.get("admin") if isinstance(decoded, dict) else None
        meta = admin.get("getDeviceMetadataResponse") if isinstance(admin, dict) else None
        firmware = meta.get("firmwareVersion") if isinstance(meta, dict) else None
        return firmware if isinstance(firmware, str) and firmware else None

    def check(self, source="manual"):
        """Verify the radio answers. On no answer, drop the connection so the service reconnects."""
        with self._check_lock:
            with self.lock:
                iface = self.iface if self.connected else None
                enabled = self.simulate or self.settings["enabled"]
            started = time.time()
            if iface is None:
                ok, firmware = False, None
                message = ("The mesh radio is turned off in the settings below." if not enabled
                           else "Not connected to the radio. The service keeps retrying.")
            else:
                try:
                    firmware = self._probe(iface, CHECK_TIMEOUT)
                    ok, message = True, "The radio answered."
                except TimeoutError:
                    ok, firmware = False, None
                    message = "The radio did not answer within %d seconds." % CHECK_TIMEOUT
                except Exception as exc:
                    ok, firmware = False, None
                    message = "Could not send to the radio (%s)." % type(exc).__name__
            finished = time.time()
            result = {"time": finished, "ok": ok, "source": source, "message": message,
                      "ms": int(round((finished - started) * 1000)) if iface is not None else None}
            with self.lock:
                self.last_check = result
                if ok:
                    self.last_rx = finished
                    if firmware:
                        self.firmware_version = firmware
                elif iface is not None and iface is self.iface:
                    self._lost = True
                    self._lost_reason = message + " Reconnecting."
                    self._wake.set()
            if ok:
                log.info("Radio check (%s): answered in %d ms.", source, result["ms"])
            else:
                log.error("Radio check (%s) failed: %s", source, message)
            return dict(result)

    # Radio connection

    def _open(self, settings):
        if self.simulate:
            return SimInterface(self, self.sim_interval)
        try:
            from pubsub import pub
            if settings["transport"] == "serial":
                import meshtastic.serial_interface
            else:
                import meshtastic.tcp_interface
        except ImportError:
            raise RuntimeError("The meshtastic package is not installed (python3-meshtastic).")
        if not self._subscribed:
            pub.subscribe(self._on_receive, "meshtastic.receive")
            pub.subscribe(self._on_lost, "meshtastic.connection.lost")
            self._subscribed = True
        try:
            if settings["transport"] == "serial":
                dev = find_mesh_port() if settings["serial_port"] == "auto" else settings["serial_port"]
                return meshtastic.serial_interface.SerialInterface(devPath=dev)
            if not settings["host"]:
                raise RuntimeError("Enter the radio's IP address in the mesh radio settings.")
            # Open the socket here with a timeout (the library's own connect can hang for minutes)
            # and hand it to the library. The radio accepts one API client at a time and resets
            # a second connection made right after a test connection, so connect only once.
            try:
                sock = socket.create_connection((settings["host"], settings["port"]), timeout=10)
            except OSError as exc:
                raise RuntimeError("Could not reach the radio at %s (%s)." % (
                    self._target(settings), exc.strerror or type(exc).__name__))
            sock.settimeout(None)
            iface = meshtastic.tcp_interface.TCPInterface(
                hostname=settings["host"], portNumber=settings["port"], connectNow=False)
            iface.socket = sock
            _guard_reads(iface)
            try:
                iface.connect()
            except BaseException:
                try:
                    iface.close()
                except Exception:
                    sock.close()
                raise
            return iface
        except SystemExit:
            raise RuntimeError("No Meshtastic radio was found.")

    def _on_receive(self, packet, interface):
        self.handle_packet(packet)

    def _on_lost(self, interface):
        with self.lock:
            if interface is not None and interface is not self.iface:
                return
            self._lost = True
        self._wake.set()

    def _close_iface(self, iface):
        try:
            iface.close()
        except Exception:
            pass

    def _radio_loop(self):
        failures = 0
        quick_losses = 0
        while not self._stop.is_set():
            with self.lock:
                settings = dict(self.settings)
                generation = self._generation
                wanted = self.simulate or settings["enabled"]
            if not wanted:
                self._wake.wait(60)
                self._wake.clear()
                continue
            try:
                iface = self._open(settings)
            except Exception as exc:
                delay = BACKOFF[min(failures, len(BACKOFF) - 1)]
                failures += 1
                with self.lock:
                    self.last_error = str(exc)[:300] or type(exc).__name__
                log.error("Radio connection failed: %s Retrying in %d s.", self.last_error, delay)
                self._wake.wait(delay)
                self._wake.clear()
                continue
            try:
                self._sync_from_iface(iface)
            except Exception as exc:
                log.error("Reading the node list failed (%s).", type(exc).__name__)
            with self.lock:
                if self._stop.is_set() or generation != self._generation:
                    stale = True
                else:
                    stale = False
                    self.iface, self.connected, self._lost, self._lost_reason = iface, True, False, None
                    self.last_error, self.last_connect = None, time.time()
            if stale:
                self._close_iface(iface)
                continue
            failures = 0
            connected_at = time.time()
            log.info("Connected to the radio (%s).", "simulator" if self.simulate else self._target(settings))
            next_merge = time.time() + MERGE_INTERVAL
            while True:
                with self.lock:
                    if self._stop.is_set() or generation != self._generation or self._lost:
                        lost = self._lost
                        break
                now = time.time()
                if now >= next_merge:
                    try:
                        self._sync_from_iface(iface)
                    except Exception as exc:
                        log.error("Reading the node list failed (%s).", type(exc).__name__)
                    next_merge = now + MERGE_INTERVAL
                with self.lock:
                    quiet_since = max(self.last_rx or 0, self.last_connect or 0,
                                      (self.last_check or {}).get("time") or 0)
                if now - quiet_since >= AUTO_CHECK_INTERVAL:
                    self.check("auto")
                    continue
                self._wake.wait(max(0.1, min(5.0, next_merge - now)))
                self._wake.clear()
            with self.lock:
                self.iface, self.connected = None, False
                if lost:
                    self.last_error = self._lost_reason or "The connection to the radio was lost."
                    self._lost_reason = None
            self._close_iface(iface)
            if lost:
                # The radio drops a connection made too soon after the last one, so wait
                # longer each time a connection dies within a minute.
                quick_losses = quick_losses + 1 if time.time() - connected_at < 60 else 0
                delay = BACKOFF[min(quick_losses, len(BACKOFF) - 1)]
                log.error("The connection to the radio was lost. Retrying in %d s.", delay)
                failures = 1
                self._wake.wait(delay)
                self._wake.clear()
            else:
                log.info("Disconnected from the radio.")

    def _prune_loop(self):
        while not self._stop.wait(PRUNE_INTERVAL):
            try:
                self.prune()
            except Exception as exc:
                log.error("Pruning positions failed (%s).", type(exc).__name__)

    def start(self):
        for target, name in ((self._radio_loop, "mesh-radio"), (self._prune_loop, "mesh-prune")):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self):
        self._stop.set()
        self._wake.set()
        for thread in self._threads:
            thread.join(timeout=5)
        with self.lock:
            iface, self.iface, self.connected = self.iface, None, False
        if iface is not None:
            self._close_iface(iface)


def _query_int(query, name, default, low, high, clamp_high=False):
    values = query.get(name)
    if not values or values[0] == "":
        return default
    try:
        value = int(values[0])
    except ValueError:
        raise ApiError(400, "%s must be a whole number." % name)
    if clamp_high and value > high:
        value = high
    if not low <= value <= high:
        raise ApiError(400, "%s is out of range." % name)
    return value


class MeshHandler(BaseHTTPRequestHandler):
    server_version = "FieldCacheMesh/1"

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
        query = parse_qs(url.query)
        try:
            status, payload = 200, self._route(service, method, path, query)
        except ApiError as exc:
            status, payload = exc.status, {"error": exc.message}
        except Exception as exc:
            log.error("Request failed (%s).", type(exc).__name__)
            status, payload = 500, {"error": "The mesh service hit an internal error."}
        self._send(status, payload)

    def _route(self, service, method, path, query):
        node_match = re.fullmatch(r"/nodes/(\d{1,10})", path)
        known = path in ("/status", "/nodes", "/tracks", "/messages", "/send", "/settings", "/check") or node_match
        if not known:
            raise ApiError(404, "Not found.")
        allowed = {"/status": ("GET",), "/nodes": ("GET",), "/tracks": ("GET",), "/messages": ("GET",),
                   "/send": ("POST",), "/check": ("POST",), "/settings": ("GET", "POST")}.get(path, ("POST",))
        if method not in allowed:
            raise ApiError(405, "Method not allowed.")
        if path == "/status":
            return service.status()
        if path == "/nodes":
            return {"nodes": service.store.list_nodes()}
        if path == "/tracks":
            node = _query_int(query, "node", None, 1, BROADCAST_NUM - 1)
            since = _query_int(query, "since", int(time.time()) - 86400, 0, 2 ** 40)
            return {"tracks": service.store.tracks(node, since)}
        if path == "/messages":
            since = _query_int(query, "since", 0, 0, 2 ** 40)
            limit = _query_int(query, "limit", 200, 1, 1000, clamp_high=True)
            return {"messages": service.store.messages(since, limit)}
        if path == "/settings":
            if method == "GET":
                return service.get_settings()
            return service.update_settings(self._read_json())
        if path == "/send":
            return service.send(self._read_json())
        if path == "/check":
            return service.check("manual")
        return service.set_node_flags(int(node_match.group(1)), self._read_json())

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
    server_class = type("MeshServer", (ThreadingHTTPServer,), {"address_family": family, "daemon_threads": True})
    server = server_class((host, port), MeshHandler)
    server.service = service
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="Field Cache Meshtastic radio service.")
    parser.add_argument("--data-dir", default=os.environ.get("FIELDCACHE_DATA_ROOT") or "/srv/fieldcache/data")
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8095)
    parser.add_argument("--simulate", action="store_true", help="use fake moving nodes instead of a radio")
    parser.add_argument("--sim-interval", type=float, default=10.0, metavar="SECONDS")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    if not is_loopback(args.listen):
        print("fieldcache-mesh: --listen must be a loopback address (127.x.x.x, ::1 or localhost).", file=sys.stderr)
        return 2
    if not 0 <= args.port <= 65535:
        print("fieldcache-mesh: --port must be from 1 to 65535.", file=sys.stderr)
        return 2
    if not args.sim_interval > 0:
        print("fieldcache-mesh: --sim-interval must be greater than zero.", file=sys.stderr)
        return 2
    service = MeshService(args.data_dir, simulate=args.simulate, sim_interval=args.sim_interval)
    server = make_server(service, args.listen, args.port)

    def on_term(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, on_term)
    service.start()
    log.info("Mesh service listening on %s:%d%s.", args.listen, server.server_address[1],
             " (simulation)" if args.simulate else "")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        service.stop()
        service.store.close()
        log.info("Mesh service stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
