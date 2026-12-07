#!/usr/bin/env python3
# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Rewrite an old preppercache.env into fieldcache.env without evaluating any value.
"""Usage:
  migrate_fieldcache_env.py OLD NEW [--old-hostname NAME] [--dry-run]
  migrate_fieldcache_env.py --get KEY FILE

The first form writes NEW (mode 0600, owned like OLD) from OLD. It never replaces an
existing NEW file. The second form prints one setting's unquoted value.
"""
import argparse
import os
import re
import sys
import tempfile

OLD_HOSTNAMES = ("pipboy", "preppercache")
NEW_HOSTNAME = "fieldcache"
OLD_SSID = "PipBoy-Cache"
NEW_SSID = "Field-Cache"
EXTRA_NAMES_KEY = "FIELDCACHE_TLS_EXTRA_NAMES"

ASSIGNMENT = re.compile(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)=(.*?)(\r?\n)?$", re.S)
OLD_KEY = re.compile(r"^(?:PREPPERCACHE|PIPBOY)_(?=[A-Za-z0-9_])")
# /media/preppercache/<drive> is where the old portal mounted external drives.
OLD_PATH = re.compile(r"(?<![A-Za-z0-9_./-])(/opt|/srv|/etc|/media)/preppercache(?![A-Za-z0-9_.-])")
OLD_REFERENCE = re.compile(r"\$(\{?)(?:PREPPERCACHE|PIPBOY)_(?=[A-Za-z0-9_])")


def new_key(key):
    return OLD_KEY.sub("FIELDCACHE_", key)


def split_value(raw):
    """Split a raw value into (quote, inner, rest) without interpreting it."""
    if raw[:1] == "'":
        end = raw.find("'", 1)
        if end > 0:
            return "'", raw[1:end], raw[end + 1:]
    elif raw[:1] == '"':
        index = 1
        while index < len(raw):
            if raw[index] == "\\":
                index += 2
                continue
            if raw[index] == '"':
                return '"', raw[1:index], raw[index + 1:]
            index += 1
    match = re.match(r"(\S*)(.*)", raw, re.S)
    return "", match.group(1), match.group(2)


def join_value(quote, inner, rest):
    return f"{quote}{inner}{quote}{rest}"


def rewrite_value(raw):
    raw = OLD_PATH.sub(r"\1/fieldcache", raw)
    quote, inner, rest = split_value(raw)
    if quote != "'":
        inner = OLD_REFERENCE.sub(lambda m: "$" + m.group(1) + "FIELDCACHE_", inner)
    return join_value(quote, inner, rest)


def merge_names(existing, additions):
    names = [name.strip() for name in existing.split(",") if name.strip()]
    seen = {name.lower() for name in names}
    for name in additions:
        if name.lower() not in seen:
            names.append(name)
            seen.add(name.lower())
    return ",".join(names)


def convert(text, old_hostname=""):
    """Return (new_text, notes) for the old env file text."""
    lines = text.splitlines(keepends=True)
    parsed = []
    notes = []
    renamed = []
    path_keys = []
    retired_names = []
    system_hostname = (old_hostname or "").strip().split(".")[0].lower()
    if system_hostname in OLD_HOSTNAMES:
        retired_names.append(system_hostname)

    for line in lines:
        match = ASSIGNMENT.match(line)
        if not match or line.lstrip().startswith("#"):
            parsed.append([line, None])
            continue
        prefix, key, raw, ending = match.group(1), match.group(2), match.group(3), match.group(4) or ""
        key2 = new_key(key)
        if key2 != key:
            renamed.append(f"{key} -> {key2}")
        raw2 = rewrite_value(raw)
        if raw2 != raw:
            path_keys.append(key2)
        quote, inner, rest = split_value(raw2)
        if key2 == "FIELDCACHE_HOSTNAME":
            # The setting follows the system hostname: fieldcache only while the system still
            # uses an old default name; a custom system hostname is kept.
            if system_hostname and system_hostname not in OLD_HOSTNAMES:
                wanted = system_hostname
            elif system_hostname or inner.lower() in OLD_HOSTNAMES:
                wanted = NEW_HOSTNAME
                if inner.lower() in OLD_HOSTNAMES and inner.lower() not in retired_names:
                    retired_names.append(inner.lower())
            else:
                wanted = inner
            if inner != wanted:
                inner = wanted
                notes.append(f"FIELDCACHE_HOSTNAME -> {wanted}")
        elif key2 == "FIELDCACHE_AP_SSID" and inner == OLD_SSID:
            inner = NEW_SSID
            notes.append(f"FIELDCACHE_AP_SSID -> {NEW_SSID}")
        parsed.append([prefix, key2, (quote, inner, rest), ending])

    if retired_names:
        additions = []
        for name in retired_names:
            additions += [name, name + ".local"]
        target = None
        for entry in parsed:
            if entry[1] is not None and entry[1] == EXTRA_NAMES_KEY:
                target = entry
        if target is not None:
            quote, inner, rest = target[2]
            merged = merge_names(inner, additions)
            if merged != inner:
                target[2] = (quote, merged, rest)
                notes.append(f"{EXTRA_NAMES_KEY} keeps {', '.join(additions)}")
        else:
            if parsed and parsed[-1][1] is None and not parsed[-1][0].endswith("\n"):
                parsed[-1][0] += "\n"
            elif parsed and parsed[-1][1] is not None and not parsed[-1][3]:
                parsed[-1][3] = "\n"
            parsed.append(["# Old names kept on the HTTPS certificate after the Field Cache rename.\n", None])
            parsed.append(["", EXTRA_NAMES_KEY, ("", ",".join(additions), ""), "\n"])
            notes.append(f"{EXTRA_NAMES_KEY} keeps {', '.join(additions)}")

    output = []
    for entry in parsed:
        if entry[1] is None:
            output.append(entry[0])
        else:
            prefix, key, value, ending = entry
            output.append(f"{prefix}{key}={join_value(*value)}{ending}")
    if renamed:
        notes.insert(0, f"renames {len(renamed)} settings to FIELDCACHE_: " + ", ".join(renamed))
    if path_keys:
        notes.insert(1 if renamed else 0, "updates old paths in " + ", ".join(path_keys))
    return "".join(output), notes


def read_text(path):
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as handle:
        return handle.read()


def write_new(path, text, reference):
    """Write text to path with mode 0600 and the reference file's owner; never replace path."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, temporary = tempfile.mkstemp(prefix=".fieldcache.env.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        info = os.stat(reference)
        try:
            os.chown(temporary, info.st_uid, info.st_gid)
        except OSError:
            pass
        os.link(temporary, path)
    finally:
        os.unlink(temporary)


def get_value(path, key):
    value = None
    for line in read_text(path).splitlines():
        match = ASSIGNMENT.match(line)
        if match and not line.lstrip().startswith("#") and match.group(2) == key:
            value = split_value(match.group(3))[1]
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description="Write fieldcache.env from an old preppercache.env.")
    parser.add_argument("paths", nargs="*", metavar="OLD NEW")
    parser.add_argument("--old-hostname", default="", help="current system hostname")
    parser.add_argument("--dry-run", action="store_true", help="describe the changes without writing")
    parser.add_argument("--get", metavar="KEY", help="print the value of KEY from the single FILE given")
    args = parser.parse_args(argv)

    if args.get:
        if len(args.paths) != 1:
            parser.error("--get needs exactly one FILE")
        value = get_value(args.paths[0], args.get)
        if value is None:
            return 1
        print(value)
        return 0

    if len(args.paths) != 2:
        parser.error("give the OLD and NEW file paths")
    old, new = args.paths
    if not os.path.isfile(old):
        print(f"Old settings file not found: {old}", file=sys.stderr)
        return 1
    if os.path.lexists(new):
        print(f"{new} already exists; left it unchanged.")
        return 0
    text, notes = convert(read_text(old), args.old_hostname)
    verb = "Would write" if args.dry_run else "Wrote"
    if not args.dry_run:
        write_new(new, text, old)
    print(f"{verb} {new} (mode 0600) from {old}.")
    for note in notes:
        print(f"  - {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
