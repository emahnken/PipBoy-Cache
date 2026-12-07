#!/usr/bin/env python3
# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# RepeaterBook search with the owner's own API token (phase 3): a radio-programming tool. The portal asks
# RepeaterBook live and hands the results to the open Settings page; nothing here stores or maps them.

import email.utils
import json
import math
import os
import re
import ssl
import threading
import time
from http.client import HTTPException
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import quote, urlencode, urlsplit

import fieldcache_repeaters as rep

STATES = (
    ("Alabama", "01"), ("Alaska", "02"), ("Arizona", "04"), ("Arkansas", "05"), ("California", "06"),
    ("Colorado", "08"), ("Connecticut", "09"), ("Delaware", "10"), ("District of Columbia", "11"),
    ("Florida", "12"), ("Georgia", "13"), ("Hawaii", "15"), ("Idaho", "16"), ("Illinois", "17"),
    ("Indiana", "18"), ("Iowa", "19"), ("Kansas", "20"), ("Kentucky", "21"), ("Louisiana", "22"),
    ("Maine", "23"), ("Maryland", "24"), ("Massachusetts", "25"), ("Michigan", "26"), ("Minnesota", "27"),
    ("Mississippi", "28"), ("Missouri", "29"), ("Montana", "30"), ("Nebraska", "31"), ("Nevada", "32"),
    ("New Hampshire", "33"), ("New Jersey", "34"), ("New Mexico", "35"), ("New York", "36"),
    ("North Carolina", "37"), ("North Dakota", "38"), ("Ohio", "39"), ("Oklahoma", "40"), ("Oregon", "41"),
    ("Pennsylvania", "42"), ("Rhode Island", "44"), ("South Carolina", "45"), ("South Dakota", "46"),
    ("Tennessee", "47"), ("Texas", "48"), ("Utah", "49"), ("Vermont", "50"), ("Virginia", "51"),
    ("Washington", "53"), ("West Virginia", "54"), ("Wisconsin", "55"), ("Wyoming", "56"),
)
STATE_NAMES = {state_id: name for name, state_id in STATES}
MODES = ("any", "analog", "DMR", "NXDN", "P25", "tetra")
BANDS = ("any",) + tuple(rep.BANDS)
SERVICES = ("amateur", "gmrs")
CREDIT = "Data courtesy of RepeaterBook.com"
LINK = "https://www.repeaterbook.com"
DETAILS_URL = "https://www.repeaterbook.com/repeaters/details.php?state_id=%s&ID=%s"
DEFAULT_URL = "https://www.repeaterbook.com/api/export.php"
URL_ENV = "FIELDCACHE_REPEATERBOOK_URL"
APP_NAME = "Field Cache"

TIMEOUT = 30
MAX_REPLY = 5 * 1024 * 1024
MAX_RESULTS = 1000
MIN_INTERVAL = 10.0
DEFAULT_RETRY_AFTER = 60
MAX_RETRY_AFTER = 3600
CITY_RE = re.compile(r"[A-Za-z0-9 .'-]{1,40}")
CALLSIGN_RE = re.compile(r"[A-Z0-9%]{1,10}")
ON_WORDS = frozenset({"yes", "true", "1", "on"})

NOT_ALLOWED = "The RepeaterBook address is not allowed."
REJECTED = "RepeaterBook rejected the token. Check it on repeaterbook.com."
INACTIVE = "RepeaterBook says this token is no longer active."
SCOPE = "This token is not allowed to use RepeaterBook's North America data."
UA_MISMATCH = "RepeaterBook says the User-Agent does not match the one registered with this token."
REDIRECTED = "RepeaterBook redirected the request, so it was stopped."
UNREADABLE = "RepeaterBook sent a reply Field Cache could not read."
UNREACHABLE = "No internet connection, or RepeaterBook could not be reached."
TEST_OK = "RepeaterBook accepted the token."
CODE_ERRORS = {
    "auth_missing": REJECTED, "auth_invalid": REJECTED,
    "auth_inactive": INACTIVE, "auth_revoked": INACTIVE,
    "auth_scope_denied": SCOPE, "ua_mismatch": UA_MISMATCH,
}

# Reply keys after normalize_header (lower case, letters and digits only); the first present wins.
FIELD_KEYS = {
    "output_mhz": ("frequency",),
    "input_mhz": ("inputfreq", "inputfrequency"),
    "tone_up": ("pl", "plctcssuplink", "uplinktone", "ctcss"),
    "tone_down": ("tsq", "plctcsstsqdownlink", "downlinktone"),
    "callsign": ("callsign",),
    "location": ("nearestcity", "location", "city", "landmark"),
    "state": ("state",),
    "lat": ("lat", "latitude"),
    "lon": ("long", "lon", "longitude"),
    "access": ("use", "usemembership"),
    "status": ("operationalstatus",),
    "color_code": ("dmrcolorcode",),
    "dmr_id": ("dmrid",),
    "notes": ("notes",),
    "last_update": ("lastupdate",),
    "state_id": ("stateid",),
    "rptr_id": ("rptrid", "repeaterid"),
}
# Capability flags in the order `mode` prefers them.
CAPABILITIES = (
    ("FM", ("fmanalog", "analogcapable")),
    ("DMR", ("dmr", "dmrcapable")),
    ("DSTAR", ("dstar", "dstarcapable")),
    ("FUSION", ("systemfusion", "yaesusystemfusioncapable")),
    ("P25", ("apcop25", "p25capable")),
    ("NXDN", ("nxdn", "nxdncapable")),
    ("OTHER", ("m17", "tetra", "tetracapable")),
)


class RepeaterBookError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def seconds_text(seconds):
    return "%d second%s" % (seconds, "" if seconds == 1 else "s")


# Throttle: at most one request per MIN_INTERVAL, and nothing until Retry-After has passed after a 429.

_throttle_lock = threading.Lock()
_last_request = None
_blocked_until = 0.0


def reset_repeaterbook_throttle():
    """Clear both limits (tests only)."""
    global _last_request, _blocked_until
    with _throttle_lock:
        _last_request, _blocked_until = None, 0.0


def take_turn():
    """Claim the next request slot, or raise 429 with how long to wait."""
    global _last_request
    with _throttle_lock:
        now = time.monotonic()
        wait = _blocked_until - now
        if _last_request is not None:
            wait = max(wait, _last_request + MIN_INTERVAL - now)
        if wait > 0:
            raise RepeaterBookError(429, "Wait %s before asking RepeaterBook again." % seconds_text(max(1, math.ceil(wait))))
        _last_request = now


def block_for(seconds):
    global _blocked_until
    with _throttle_lock:
        _blocked_until = max(_blocked_until, time.monotonic() + seconds)


def retry_after(value):
    value = (value or "").strip()
    seconds = None
    if value.isdigit():
        seconds = int(value)
    elif value:
        try:
            seconds = math.ceil(email.utils.parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            seconds = None
    if seconds is None:
        seconds = DEFAULT_RETRY_AFTER
    return min(MAX_RETRY_AFTER, max(1, seconds))


# Input


def state_list():
    return [{"name": name, "id": state_id} for name, state_id in sorted(STATES)]


def options():
    return {"states": state_list(), "modes": list(MODES), "bands": list(BANDS), "services": list(SERVICES),
            "credit": CREDIT, "link": LINK}


def validate_search(body):
    """Clean search options from the browser's JSON, or raise RepeaterBookError(400)."""
    if not isinstance(body, dict):
        raise RepeaterBookError(400, "Send a JSON object.")
    state = body.get("state")
    if not isinstance(state, str) or state not in STATE_NAMES:
        raise RepeaterBookError(400, "Choose a state from the list.")
    service = body.get("service")
    if service not in SERVICES:
        raise RepeaterBookError(400, "service must be amateur or gmrs.")
    mode = body.get("mode")
    mode = "any" if mode in (None, "") else mode
    if mode not in MODES:
        raise RepeaterBookError(400, "mode must be one of %s." % ", ".join(MODES))
    band = body.get("band")
    band = "any" if band in (None, "") else band
    if band not in BANDS:
        raise RepeaterBookError(400, "band must be one of %s." % ", ".join(BANDS))
    city = body.get("city")
    if city is not None:
        if not isinstance(city, str):
            raise RepeaterBookError(400, "The city must be text.")
        city = city.strip()
        if city and not CITY_RE.fullmatch(city):
            raise RepeaterBookError(400, "The city can have up to 40 letters, digits, spaces, periods, apostrophes "
                                         "and hyphens.")
    callsign = body.get("callsign")
    if callsign is not None:
        if not isinstance(callsign, str):
            raise RepeaterBookError(400, "The call sign must be text.")
        callsign = callsign.strip().upper()
        if callsign and not CALLSIGN_RE.fullmatch(callsign):
            raise RepeaterBookError(400, "The call sign can have up to 10 letters, digits and %.")
    include_off_air = body.get("include_off_air")
    if include_off_air is None:
        include_off_air = False
    if not isinstance(include_off_air, bool):
        raise RepeaterBookError(400, "include_off_air must be true or false.")
    return {"state": state, "service": service, "mode": mode, "band": band, "city": city or None,
            "callsign": callsign or None, "include_off_air": include_off_air}


def search_query(options):
    query = [("state_id", options["state"])]
    if options["mode"] != "any":
        query.append(("mode", options["mode"]))
    if options["city"]:
        query.append(("city", options["city"]))
    if options["callsign"]:
        query.append(("callsign", options["callsign"]))
    if options["service"] == "gmrs":
        query.append(("stype", "gmrs"))
    return query


def search_purpose(options):
    return "RepeaterBook search: %s" % STATE_NAMES[options["state"]]


# Request


def base_url():
    """The export address, read at request time so tests can point it at a local server."""
    url = os.environ.get(URL_ENV) or DEFAULT_URL
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        raise RepeaterBookError(500, NOT_ALLOWED) from None
    if not host or parts.username is not None or parts.password is not None:
        raise RepeaterBookError(500, NOT_ALLOWED)
    if parts.scheme == "https" or (parts.scheme == "http" and host in ("127.0.0.1", "localhost")):
        return url
    raise RepeaterBookError(500, NOT_ALLOWED)


def build_url(query, base=None):
    base = base or base_url()
    return base + ("&" if "?" in base else "?") + urlencode(query, quote_via=quote)


class _Redirected(Exception):
    pass


class _RefuseRedirects(urlrequest.HTTPRedirectHandler):
    """Every 3xx is an error: the token is never sent anywhere else."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise _Redirected()


def opener_for(url):
    handlers = [_RefuseRedirects(), urlrequest.HTTPSHandler(context=ssl.create_default_context())]
    if rep.is_loopback(urlsplit(url).hostname or ""):
        handlers.append(urlrequest.ProxyHandler({}))
    return urlrequest.build_opener(*handlers)


def read_capped(response):
    raw = response.read(MAX_REPLY + 1)
    if len(raw) > MAX_REPLY:
        raise RepeaterBookError(502, UNREADABLE)
    return raw


def decode(raw):
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return None


def error_code(payload):
    if isinstance(payload, dict):
        for key in ("code", "error"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip().lower() in CODE_ERRORS.keys() | {"rate_limited"}:
                return value.strip().lower()
    return None


def rate_limited(headers):
    seconds = retry_after(headers.get("Retry-After") if headers is not None else None)
    block_for(seconds)
    return RepeaterBookError(429, "RepeaterBook asked us to slow down. Try again in %s." % seconds_text(seconds))


def fetch(url, token, user_agent):
    """GET one export URL and return the decoded JSON reply, or raise RepeaterBookError with the browser's message."""
    req = urlrequest.Request(url, method="GET", headers={
        "X-RB-App-Token": token, "User-Agent": user_agent, "Accept": "application/json"})
    try:
        try:
            with opener_for(url).open(req, timeout=TIMEOUT) as response:
                status, headers, raw = response.status, response.headers, read_capped(response)
        except urlerror.HTTPError as exc:
            with exc:
                status, headers = exc.code, exc.headers
                try:
                    raw = read_capped(exc)
                except (OSError, HTTPException):
                    raw = b""
    except _Redirected:
        raise RepeaterBookError(502, REDIRECTED) from None
    except RepeaterBookError:
        raise
    except (OSError, HTTPException, ValueError):
        raise RepeaterBookError(502, UNREACHABLE) from None
    payload = decode(raw)
    code = error_code(payload)
    if code == "rate_limited" or (code is None and status == 429):
        raise rate_limited(headers)
    if code:
        raise RepeaterBookError(502, CODE_ERRORS[code])
    if 300 <= status < 400:
        raise RepeaterBookError(502, REDIRECTED)
    if status == 401:
        raise RepeaterBookError(502, REJECTED)
    if status == 403:
        raise RepeaterBookError(502, SCOPE)
    if status != 200 or payload is None:
        raise RepeaterBookError(502, UNREADABLE)
    return payload


def ask(query, credentials):
    """One throttled request. credentials() -> (token, user_agent) is called only once the throttle allows it."""
    url = build_url(query)
    take_turn()
    token, user_agent = credentials()
    return fetch(url, token, user_agent)


def check_token(credentials):
    ask([("callsign", "W1AW")], credentials)
    return {"ok": True, "message": TEST_OK}


def search(options, credentials):
    rows = results_of(ask(search_query(options), credentials))
    repeaters = parse_results(rows, options["band"], options["include_off_air"])
    return {"repeaters": repeaters, "total": len(rows), "count": len(repeaters), "credit": CREDIT, "link": LINK}


# Parsing


def results_of(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        rows = payload.get("results")
        if rows is None and payload.get("status") != "error":
            return []
        if isinstance(rows, list):
            return rows
    raise RepeaterBookError(502, UNREADABLE)


def text_of(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, str)):
        return str(value).strip()
    return ""


def normalized(row):
    cells = {}
    for key, value in row.items():
        if isinstance(key, str):
            cells.setdefault(rep.normalize_header(key), text_of(value))
    return cells


def first(cells, field):
    for key in FIELD_KEYS[field]:
        if cells.get(key):
            return cells[key]
    return ""


def parse_status(text):
    word = re.sub(r"[^a-z]", "", text.lower())
    if word in ("onair", "on"):
        return "on-air"
    if word in ("offair", "off"):
        return "off-air"
    return "unknown"


def parse_row(row):
    """One returned repeater from a RepeaterBook result row, or None without a valid output frequency."""
    if not isinstance(row, dict):
        return None
    cells = normalized(row)
    output = rep.parse_freq(first(cells, "output_mhz"))
    if output is None:
        return None
    modes = []
    for mode, keys in CAPABILITIES:
        if mode not in modes and any(cells.get(key, "").lower() in ON_WORDS for key in keys):
            modes.append(mode)
    entry = {"callsign": rep.clean_callsign(first(cells, "callsign")), "output_mhz": output,
             "input_mhz": rep.parse_freq(first(cells, "input_mhz"))}
    entry["offset_mhz"] = rep.offset_of(entry)
    entry["tone_up"] = rep.loose_tone(first(cells, "tone_up"))
    entry["tone_down"] = rep.loose_tone(first(cells, "tone_down"))
    location, state = first(cells, "location"), first(cells, "state")
    if location and state:
        location = "%s, %s" % (location, state)
    entry["location"] = rep.clean_text(location, rep.TEXT_LIMITS["location"])
    lat, lon = rep.parse_number(first(cells, "lat")), rep.parse_number(first(cells, "lon"))
    if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
        entry["lat"], entry["lon"] = lat, lon
    else:
        entry["lat"] = entry["lon"] = None
    entry["mode"] = modes[0] if modes else "FM"
    entry["modes"] = modes
    entry["color_code"] = rep.parse_color_code(first(cells, "color_code"))
    entry["dmr_id"] = rep.whole_number(first(cells, "dmr_id"), 1, rep.MAX_DMR_ID)
    entry["access"] = rep.parse_access(first(cells, "access"))
    entry["status"] = parse_status(first(cells, "status"))
    entry["notes"] = rep.clean_text(first(cells, "notes"), rep.TEXT_LIMITS["notes"])
    entry["last_update"] = rep.clean_text(first(cells, "last_update"), 20)
    state_id, rptr_id = first(cells, "state_id"), first(cells, "rptr_id")
    linkable = state_id.isascii() and state_id.isdigit() and rptr_id.isascii() and rptr_id.isdigit()
    entry["rb_link"] = DETAILS_URL % (state_id, rptr_id) if linkable else None
    if entry["mode"] in rep.ANALOG_MODES:
        entry["freqman"] = "f=%d,d=%s" % (round(output * 1e6), rep.freqman_description(entry))
        entry["freqman_skip"] = None
    else:
        entry["freqman"] = None
        entry["freqman_skip"] = "The PortaPack cannot decode %s." % entry["mode"]
    return entry


def parse_results(rows, band="any", include_off_air=False):
    low, high = rep.BANDS.get(band, (None, None))
    repeaters = []
    for row in rows:
        entry = parse_row(row)
        if entry is None or (entry["status"] == "off-air" and not include_off_air):
            continue
        if low is not None and not low <= entry["output_mhz"] <= high:
            continue
        repeaters.append(entry)
    repeaters.sort(key=lambda entry: entry["output_mhz"])
    return repeaters[:MAX_RESULTS]
