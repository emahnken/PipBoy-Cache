# Mesh radio (Cardputer ADV + Meshtastic)

Status: built. Without a radio, it can be tested end to end with the
service's `--simulate` mode.

Field Cache talks to an M5Stack Cardputer ADV fitted with the Cap LoRa-1262
(SX1262 LoRa radio plus GPS) running stock Meshtastic firmware. The Cardputer
stays a normal Meshtastic node: people can still use it as a handheld, and it
works with any other Meshtastic radio. Field Cache adds a map of the mesh, a
message log and a browser compose box.

## Decisions (November 30, 2026)

- Firmware: stock Meshtastic. No custom firmware.
- Link: Wi-Fi (Meshtastic TCP API, port 4403) and USB serial are both supported.
  Development and testing use Wi-Fi, because the Proxmox test container has no
  USB passthrough. USB matters on the Raspberry Pi.
- First features: device status, nodes on the offline map, track history, a
  message log with sending, and an admin choice of which nodes are tracked and
  which may be messaged.

## Parts

```
 Cardputer ADV (Meshtastic) --Wi-Fi TCP 4403 or USB serial--> fieldcache-mesh service
                                                               |  SQLite: nodes, positions, messages
                                                               |  HTTP on 127.0.0.1:8095 (local only)
 browser --HTTPS--> nginx --/api/--> portal --admin check--> /api/mesh/* proxied to fieldcache-mesh
```

1. **`app/fieldcache_mesh.py`** (new service, `fieldcache-mesh.service`). Holds the one
   connection to the radio through the Debian package `python3-meshtastic`
   (2.6 in Debian 13), reconnects with backoff, and records what it hears.
   Runs as its own unprivileged user in the `dialout` group, never as root.
   `--simulate` replaces the radio with a few fake moving nodes so the rest of
   the system can be built and tested without hardware.
2. **Portal routes** in `app/fieldcache_portal.py`: `/api/mesh/*` is
   forwarded to the service only for a signed-in admin. Location history and
   messages are personal data, so nothing under `/api/mesh/` is public until
   user accounts exist.
3. **Mesh page** Settings → Comms → Mesh (`/admin/#comms/mesh`), implemented
   in `web/admin/comms-mesh.js`: connection settings and status, the node list
   with Track and Message switches, and the message log with a compose box.
   `#comms/mesh?node=<num>` highlights that node. The old address `/mesh/`
   (`web/mesh/index.html`) is kept as a redirect, carrying `?node=` along.
4. **Map layer** in `web/maps/index.html`: tracked nodes as markers (name, last
   heard, battery, signal), with an optional "Movement history" line for each tracked node. The layer appears
   only when the admin is signed in.
   While the mesh radio is turned off or not connected, the "Mesh radios" switches
   are grayed out, the layer is hidden, and a note under them says why.
5. **Installer** `scripts/install_mesh_service.sh`: installs the package,
   creates the user and data folder, writes the systemd unit.

## Stored data (`$FIELDCACHE_DATA_ROOT/mesh/`)

- `settings.json`: `enabled`, `transport` (`tcp` or `serial`), `host`, `port`
  (default 4403), `serial_port` (default `auto`), `retention_days` (default 30),
  `show_untracked` (default false). With `auto`, the service picks the one USB
  serial port that may be a radio and never picks a PortaPack, which belongs to
  the sigint service. If more than one port could be the radio, it asks for the
  port instead of guessing.
- `mesh.db` (SQLite):
  - `nodes`: number, id, long and short name, hardware model, last heard,
    SNR, RSSI, hops, battery, latest position, `tracked`, `messaging`.
  - `positions`: node, time, latitude, longitude, altitude, satellites.
    Written only for tracked nodes; pruned after `retention_days`.
  - `messages`: time, from, to, channel index, text, direction (in or out),
    delivery state.

## Service API (127.0.0.1:8095, JSON)

| Method | Path | Purpose |
|---|---|---|
| GET | `/status` | connected or not, transport, local node, firmware version, region, channel names, last error |
| GET | `/nodes` | all heard nodes with flags and latest position |
| POST | `/nodes/<num>` | set `tracked` and/or `messaging` |
| GET | `/tracks?node=&since=` | position history for tracked nodes |
| GET | `/messages?since=&limit=` | message log |
| POST | `/send` | `{to: "broadcast" or node number, channel, text}`; direct messages only to nodes with `messaging` on; text at most 200 bytes |
| POST | `/check` | ask the radio to answer (see "Radio check" below) |
| GET/POST | `/settings` | read or change `settings.json`; a change reconnects |

The portal exposes the same paths under `/api/mesh` (for example
`GET /api/mesh/status`). Errors are `{"error": "<plain sentence>"}`.

### Response shapes

- `GET /status` -> `{"enabled", "simulate", "connected", "transport": "tcp"|"serial",
  "target": "host:port" | serial path | null, "local_node": {"num", "id", "long_name",
  "short_name", "hw_model"} | null, "firmware_version", "region",
  "channels": [{"index", "name", "role": "PRIMARY"|"SECONDARY"}], "last_error",
  "last_connect": epoch | null, "last_rx": epoch | null, "last_check": check result | null,
  "node_count"}`
- `GET /nodes` -> `{"nodes": [{"num", "id": "!hex", "long_name", "short_name",
  "hw_model", "last_heard", "snr", "rssi", "hops_away", "battery", "lat", "lon", "alt",
  "position_time", "tracked", "messaging", "is_local"}]}` (unknown values are null)
- `POST /nodes/<num>` with `{"tracked"?: bool, "messaging"?: bool}` -> the updated
  node; 400 for a non-boolean or no field; 404 for an unknown node.
- `GET /tracks?node=<num>&since=<epoch>` -> `{"tracks": {"<num>": [[time, lat, lon,
  alt], ...]}}`; `node` optional (all tracked nodes); `since` defaults to 24 hours
  ago; at most 5,000 points per node, oldest first.
- `GET /messages?since=<epoch>&limit=<n>` -> `{"messages": [{"id", "time", "from",
  "from_name", "to": num | "broadcast", "channel", "text", "direction": "in"|"out",
  "delivery": "received"|"sent"|"delivered"|"failed"}]}`, oldest first; `limit`
  defaults to 200, at most 1,000.
- `POST /send` with `{"to": "broadcast" | num, "channel": 0-7 (default 0), "text"}`
  -> `{"message": {...}}`; 400 for empty text or more than 200 UTF-8 bytes; 403 for a
  direct message to a node whose `messaging` flag is off; 503 when not connected.
- `GET /settings` -> `{"enabled": false, "transport": "tcp", "host": "", "port": 4403,
  "serial_port": "auto", "retention_days": 30, "show_untracked": false}` (defaults);
  `POST /settings` with any subset -> the full settings; 400 for unknown keys or bad
  values.
- `POST /check` -> `{"time", "ok": bool, "source": "manual"|"auto", "message", "ms": int | null}`
  (always 200; `ok` false when not connected or when the radio did not answer).
- Request bodies above 16 KB get 413.

### Radio check

A Wi-Fi link to the radio can die without the library noticing (for example after
the radio restarts or leaves Wi-Fi): the status keeps saying "Connected" while the
library's heartbeat fails with `BrokenPipeError` in the log. The check catches this:

- It asks the radio for its device information (an admin request to the local node,
  handled by the radio itself and never sent over the air) and waits up to 15 seconds
  for the answer.
- If the radio does not answer, the service drops the connection and reconnects, and
  the reason shows as the last error.
- The **Check radio** button on the Mesh page runs it on demand. The service also runs
  it on its own when nothing has come from the radio for 5 minutes.
- The page shows "Last heard from radio" (any packet, or an answered check) and the
  last check result. The portal allows the check 25 seconds instead of the usual 5.

## Security rules

- Channel encryption keys (PSKs) are never read out, stored, logged or sent to
  the browser. Only channel names and indexes are shown. Later, keys can come
  from the radio-key vault, but that is a separate step.
- The service listens on 127.0.0.1 only. The portal enforces the admin check.
- Message text is stored unencrypted in `mesh.db` on the device, the same as
  on the radio. Retention applies to positions now and can extend to messages.
- No firmware flashing, region or channel changes from Field Cache in this
  first version; those stay on the radio or the Meshtastic app.

## Radio setup for testing (done by hand on the Cardputer)

1. Region set to `US`, Meshtastic up to date.
2. Network: Wi-Fi on, joined to the same network as the server; note its IP
   address. (On ESP32 Meshtastic, Wi-Fi turns Bluetooth off.)
3. GPS on, with a position broadcast interval suitable for tracking.
