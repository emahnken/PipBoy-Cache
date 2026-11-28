#!/usr/bin/env bash
# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Create and maintain the device's local certificate authority and HTTPS identity.

set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
command_name="${1-}"
reload=false
if [[ $# -lt 1 || $# -gt 2 || ! "$command_name" =~ ^(ensure|renew-server|renew-authority|status)$ || ( $# -eq 2 && "$2" != --reload ) ]]; then
  echo 'Usage: manage_tls.sh <ensure|renew-server|renew-authority|status> [--reload]' >&2
  exit 2
fi
[[ ${2-} != --reload ]] || reload=true
declare -A saved_tls=()
for name in ${!PREPPERCACHE_TLS_@}; do saved_tls["$name"]="${!name}"; done
ENV_FILE="${PREPPERCACHE_ENV_FILE:-$REPO_ROOT/config/preppercache.env}"
source "$REPO_ROOT/scripts/load_env.sh"
if [[ -f "$ENV_FILE" ]]; then load_preppercache_env "$ENV_FILE"; fi
for name in "${!saved_tls[@]}"; do printf -v "$name" '%s' "${saved_tls[$name]}"; done
TLS_DIR="${PREPPERCACHE_TLS_DIR:-/etc/preppercache/tls}"
PUBLIC_DIR="${PREPPERCACHE_TLS_PUBLIC_DIR:-/srv/preppercache/tls-public}"
server_days="${PREPPERCACHE_TLS_SERVER_DAYS:-820}"
authority_days="${PREPPERCACHE_TLS_AUTHORITY_DAYS:-3650}"
renew_days="${PREPPERCACHE_TLS_RENEW_DAYS:-60}"
for value in "$server_days" "$authority_days" "$renew_days"; do
  [[ "$value" =~ ^[0-9]+$ ]] || { echo 'Certificate lifetimes must be whole days.' >&2; exit 1; }
done
(( server_days <= 825 )) || server_days=825

# Python only handles public metadata and name normalization, never private keys.
metadata() {
python3 - "$@" <<'PY'
import datetime, ipaddress, json, re, subprocess, sys

def openssl(*args):
    return subprocess.check_output(['openssl', *args], stderr=subprocess.DEVNULL, text=True).strip()
def names(cert):
    text = openssl('x509', '-in', cert, '-noout', '-ext', 'subjectAltName')
    result = []
    for kind, value in re.findall(r'(DNS|IP Address):([^,\s]+)', text):
        result.append(str(ipaddress.ip_address(value)) if kind == 'IP Address' else value.lower())
    return result
if sys.argv[1] == 'names':
    result = []
    for value in re.split(r'[,\s]+', sys.argv[2]):
        value = value.strip().lower()
        if not value:
            continue
        try:
            value = str(ipaddress.ip_address(value))
        except ValueError:
            if len(value) > 253 or not re.fullmatch(r'[a-z0-9.-]+', value) or re.fullmatch(r'(?:[0-9]+\.){3}[0-9]+', value):
                continue
        if value not in result:
            result.append(value)
    for value in result:
        try:
            ipaddress.ip_address(value)
            kind = 'IP'
        except ValueError:
            kind = 'DNS'
        print(kind + ':' + value)
elif sys.argv[1] == 'sans':
    try:
        print('\n'.join(sorted(names(sys.argv[2]))))
    except Exception:
        sys.exit(1)
else:
    try:
        now = datetime.datetime.now(datetime.timezone.utc)
        def certificate(path):
            dates = openssl('x509', '-in', path, '-noout', '-startdate', '-enddate').splitlines()
            dates = [datetime.datetime.strptime(x.split('=', 1)[1], '%b %d %H:%M:%S %Y %Z').replace(tzinfo=datetime.timezone.utc) for x in dates]
            return {'fingerprint_sha256': openssl('x509', '-in', path, '-noout', '-fingerprint', '-sha256').split('=', 1)[1],
                    'not_before': dates[0].strftime('%Y-%m-%dT%H:%M:%SZ'),
                    'not_after': dates[1].strftime('%Y-%m-%dT%H:%M:%SZ'),
                    'days_left': int((dates[1] - now).total_seconds() // 86400)}
        authority = certificate(sys.argv[2] + '/authority.crt')
        authority['subject'] = openssl('x509', '-in', sys.argv[2] + '/authority.crt', '-noout', '-subject', '-nameopt', 'oneline,-space_eq').split('=', 1)[1].strip()
        server = certificate(sys.argv[2] + '/server.crt')
        server['names'] = names(sys.argv[2] + '/server.crt')
        print(json.dumps({'present': True, 'authority': authority, 'server': server}))
    except Exception:
        print(json.dumps({'present': False}))
PY
}

if [[ "$command_name" == status ]]; then
  if [[ -d "$TLS_DIR" ]]; then exec 9<"$TLS_DIR"; flock -s 9; fi
  metadata status "$TLS_DIR"
  exit 0
fi
umask 077
mkdir -p "$TLS_DIR"
exec 9<"$TLS_DIR"
flock -x 9
chmod 0750 "$TLS_DIR"
mkdir -p "$PUBLIC_DIR"
chmod 0755 "$PUBLIC_DIR"
work="$(mktemp -d "$TLS_DIR/.work.XXXXXXXX")"
public_work="$(mktemp -d "$PUBLIC_DIR/.work.XXXXXXXX")"
trap 'rm -rf "$work" "$public_work"' EXIT

wanted="${PREPPERCACHE_TLS_NAMES:-}"
if [[ -z "$wanted" ]]; then
  host="$(hostname 2>/dev/null || true)"
  configured="${PREPPERCACHE_HOSTNAME:-}"
  wanted="localhost,127.0.0.1,$host,${host:+$host.local},$configured,${configured:+$configured.local},${PREPPERCACHE_HOST_IP:-},${PREPPERCACHE_AP_ADDRESS:-},${PREPPERCACHE_HOST_IP_LIST:-},$(hostname -I 2>/dev/null || true),${PREPPERCACHE_TLS_EXTRA_NAMES:-}"
fi
mapfile -t entries < <(metadata names "$wanted")
if [[ ${#entries[@]} -eq 0 ]]; then echo 'No valid certificate names were configured.' >&2; exit 1; fi
sans="$(IFS=,; echo "${entries[*]}")"
cn="${entries[0]#*:}"
for entry in "${entries[@]}"; do
  if [[ "$entry" == DNS:* ]]; then cn="${entry#*:}"; break; fi
done
pair_matches() {
  openssl x509 -in "$TLS_DIR/$1.crt" -noout -pubkey > "$work/cert.pub" 2>/dev/null &&
  openssl pkey -in "$TLS_DIR/$1.key" -pubout > "$work/key.pub" 2>/dev/null &&
  cmp -s "$work/cert.pub" "$work/key.pub"
}
changed=false
if [[ "$command_name" == renew-authority ]] || ! pair_matches authority; then
  openssl ecparam -name prime256v1 -genkey -noout -out "$work/authority.key"
  suffix="$(openssl rand -hex 4)"; suffix="${suffix^^}"
  openssl req -new -x509 -sha256 -key "$work/authority.key" -out "$work/authority.crt" -days "$authority_days" \
    -subj "/O=PipBoy-Cache/CN=PipBoy-Cache Authority $suffix" \
    -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' -addext 'keyUsage=critical,keyCertSign,cRLSign' -addext 'subjectKeyIdentifier=hash'
  chmod 0600 "$work/authority.key"; chmod 0644 "$work/authority.crt"
  mv "$work/authority.key" "$TLS_DIR/authority.key"
  mv "$work/authority.crt" "$TLS_DIR/authority.crt"
  changed=true
  echo 'Created certificate authority.'
fi
wanted_set="$(printf '%s\n' "${entries[@]#*:}" | sort)"
if [[ "$changed" == true || "$command_name" == renew-server ]] ||
   ! pair_matches server ||
   ! openssl verify -CAfile "$TLS_DIR/authority.crt" "$TLS_DIR/server.crt" >/dev/null 2>&1 ||
   ! openssl x509 -in "$TLS_DIR/server.crt" -checkend "$((renew_days * 86400))" -noout >/dev/null 2>&1 ||
   [[ "$(metadata sans "$TLS_DIR/server.crt" 2>/dev/null || true)" != "$wanted_set" ]]; then
  openssl ecparam -name prime256v1 -genkey -noout -out "$work/server.key"
  openssl req -new -sha256 -key "$work/server.key" -out "$work/server.csr" -subj "/O=PipBoy-Cache/CN=$cn"
  cat > "$work/extensions" <<EOF
basicConstraints=CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=$sans
authorityKeyIdentifier=keyid,issuer
EOF
  openssl x509 -req -sha256 -in "$work/server.csr" -CA "$TLS_DIR/authority.crt" -CAkey "$TLS_DIR/authority.key" \
    -set_serial "0x$(openssl rand -hex 16)" -days "$server_days" -extfile "$work/extensions" -out "$work/server.crt" 2>/dev/null
  chmod 0600 "$work/server.key"; chmod 0644 "$work/server.crt"
  mv "$work/server.key" "$TLS_DIR/server.key"
  mv "$work/server.crt" "$TLS_DIR/server.crt"
  changed=true
  echo "Issued server certificate for ${#entries[@]} names."
fi
# Repair permissions without changing metadata on already correct files.
for file in authority.key server.key authority.crt server.crt; do
  mode=644
  [[ "$file" != *.key ]] || mode=600
  if [[ "$(stat -c %a "$TLS_DIR/$file")" != "$mode" ]]; then chmod "$mode" "$TLS_DIR/$file"; fi
done
[[ "$changed" == true ]] || echo 'Certificates are up to date.'
cp "$TLS_DIR/authority.crt" "$public_work/authority.crt"
metadata status "$TLS_DIR" > "$public_work/authority.json"
chmod 0644 "$public_work/authority.crt" "$public_work/authority.json"
for file in authority.crt authority.json; do
  if ! cmp -s "$public_work/$file" "$PUBLIC_DIR/$file"; then mv "$public_work/$file" "$PUBLIC_DIR/$file"; fi
  if [[ "$(stat -c %a "$PUBLIC_DIR/$file")" != 644 ]]; then chmod 0644 "$PUBLIC_DIR/$file"; fi
done
if [[ "$reload" == true && "$changed" == true ]] && command -v systemctl >/dev/null && command -v nginx >/dev/null; then
  if systemctl is-active --quiet nginx 2>/dev/null; then systemctl reload nginx >/dev/null 2>&1 || true; fi
fi
