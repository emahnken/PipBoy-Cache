#!/usr/bin/env bash
# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Move a device installed as PipBoy-Cache or PrepperCache to the Field Cache names.
# Usage: sudo bash /root/fieldcache-new/scripts/migrate_to_fieldcache.sh [--dry-run] [--new-authority]
# Run it from a separate copy of the new code; it updates the device's source folder itself.
# See docs/migrating.md. Set FIELDCACHE_MIGRATE_ROOT to run against a test tree.

set -Eeuo pipefail

DRY_RUN=0
NEW_AUTHORITY=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --new-authority) NEW_AUTHORITY=1 ;;
    -h|--help)
      echo "Usage: sudo bash scripts/migrate_to_fieldcache.sh [--dry-run] [--new-authority]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      echo "Usage: sudo bash scripts/migrate_to_fieldcache.sh [--dry-run] [--new-authority]" >&2
      exit 2
      ;;
  esac
done

TEST_MODE=0
R=""
if [[ -n "${FIELDCACHE_MIGRATE_ROOT:-}" ]]; then
  if [[ ! -d "$FIELDCACHE_MIGRATE_ROOT" ]]; then
    echo "FIELDCACHE_MIGRATE_ROOT is not a folder: $FIELDCACHE_MIGRATE_ROOT" >&2
    exit 1
  fi
  R="$(cd "$FIELDCACHE_MIGRATE_ROOT" && pwd -P)"
  if [[ "$R" == / ]]; then
    echo "FIELDCACHE_MIGRATE_ROOT must not be /." >&2
    exit 1
  fi
  TEST_MODE=1
fi

# Every filesystem path goes through p so test mode never touches the real /.
p() { printf '%s%s' "$R" "$1"; }

OLD_OPT="$(p /opt/preppercache)"; NEW_OPT="$(p /opt/fieldcache)"
OLD_SRV="$(p /srv/preppercache)"; NEW_SRV="$(p /srv/fieldcache)"
OLD_ETC="$(p /etc/preppercache)"; NEW_ETC="$(p /etc/fieldcache)"
UNIT_DIR="$(p /etc/systemd/system)"
NGINX_AVAILABLE="$(p /etc/nginx/sites-available/preppercache.conf)"
NGINX_ENABLED="$(p /etc/nginx/sites-enabled/preppercache.conf)"
NEW_NGINX_AVAILABLE="$(p /etc/nginx/sites-available/fieldcache.conf)"
OLD_DNSMASQ="$(p /etc/dnsmasq.d/preppercache-ap.conf)"
HOSTS_FILE="$(p /etc/hosts)"
FSTAB="$(p /etc/fstab)"
STAMP="$(date +%Y%m%d-%H%M%S)"
STATE_FILE="$(p /root)/fieldcache-migration.state"
NEW_BACKUP="$(p /root)/fieldcache-migration-backup-$STAMP.tar.gz"
STRAY_DIR="$(p /root)/fieldcache-stray-$STAMP"
NEW_SRC="$NEW_OPT/src"
NEW_ENV="$NEW_SRC/config/fieldcache.env"
OLD_ENV_NAME="preppercache.env"
ACCOUNTS=(mesh sigint handheld repeaters)
OLD_HOSTNAMES=(pipboy preppercache)

# Old unit name -> new unit name. Timers and paths come first so they stop before their services.
OLD_UNITS=(
  preppercache-tls-renew.timer pipboy-repeaters-fetch.timer pipboy-repeaters-fetch.path
  preppercache-portal.service preppercache-kiwix.service preppercache-tls-renew.service
  preppercache-ap-network.service preppercache-gpio.service
  pipboy-mesh.service pipboy-sigint.service pipboy-handheld.service
  pipboy-repeaters.service pipboy-repeaters-fetch.service
)

STEP="preparing"
CHANGED=0
# What the first run recorded in $STATE_FILE; a resumed run reuses it.
BACKUP=""
BACKUP_WRITTEN=0
OLD_COMMIT=""
ENABLED_UNITS=""
AP_ENABLED=0
CODE_UPDATED_FIRST=0
OLD_HOST=""

say() { printf '%s\n' "$*"; }
step() { STEP="$1"; printf '\n==> Step %s\n' "$1"; }
warn() { printf 'Warning: %s\n' "$*" >&2; }
die() {
  printf 'Error: %s\n' "$*" >&2
  if [[ "$CHANGED" == 1 ]]; then
    printf 'The migration stopped at step %s. Nothing was rolled back automatically.\n' "$STEP" >&2
    print_undo >&2
  fi
  exit 1
}

# Run a command that changes the system, or describe it in a dry run.
run() {
  if [[ "$DRY_RUN" == 1 ]]; then
    printf '  would run: %s\n' "$*"
  else
    "$@"
  fi
}

read_state() {
  local key value
  [[ -f "$STATE_FILE" ]] || return 1
  while IFS='=' read -r key value; do
    case "$key" in
      BACKUP) BACKUP="$value" ;;
      OLD_COMMIT) [[ "$value" =~ ^[0-9a-f]*$ ]] && OLD_COMMIT="$value" ;;
      ENABLED_UNITS) [[ "$value" =~ ^[A-Za-z0-9@._\ -]*$ ]] && ENABLED_UNITS="$value" ;;
      AP_ENABLED) [[ "$value" == 1 ]] && AP_ENABLED=1 ;;
      CODE_UPDATED_FIRST) [[ "$value" == 1 ]] && CODE_UPDATED_FIRST=1 ;;
    esac
  done < "$STATE_FILE"
  [[ -n "$BACKUP" && -f "$BACKUP" ]] && BACKUP_WRITTEN=1
  return 0
}

write_state() {
  (umask 077; cat > "$STATE_FILE" <<EOF
BACKUP=$BACKUP
OLD_COMMIT=$OLD_COMMIT
ENABLED_UNITS=$ENABLED_UNITS
AP_ENABLED=$AP_ENABLED
CODE_UPDATED_FIRST=$CODE_UPDATED_FIRST
EOF
  )
}

# The same commands as "Undo the migration" in docs/migrating.md, with this device's values.
print_undo() {
  local root="${R:-/}"
  if [[ "$BACKUP_WRITTEN" != 1 ]]; then
    cat <<EOF

No backup archive from the first run was found${BACKUP:+ ($BACKUP is missing)}, so the old code
cannot be restored from an archive. See docs/migrating.md before undoing anything by hand.
EOF
    return 0
  fi
  cat <<EOF

To undo, run these commands as root (see docs/migrating.md):

  systemctl stop 'fieldcache-*.timer' 'fieldcache-*.path' 'fieldcache-*.service'
  for unit in \$(systemctl list-unit-files --no-legend 'fieldcache-*' | awk '{print \$1}'); do systemctl disable "\$unit"; done
  rm -f $R/etc/nginx/sites-enabled/fieldcache.conf $R/etc/dnsmasq.d/fieldcache-ap.conf
  for name in opt srv etc; do
    if [ -L "$R/\$name/preppercache" ]; then unlink "$R/\$name/preppercache"; fi
  done
  rm -rf $R/opt/fieldcache
  for name in srv etc; do
    if [ -d "$R/\$name/fieldcache" ] && [ ! -e "$R/\$name/preppercache" ]; then mv "$R/\$name/fieldcache" "$R/\$name/preppercache"; fi
  done
  tar -xzpf $BACKUP -C $root
EOF
  if [[ "$CODE_UPDATED_FIRST" == 1 ]]; then
    if [[ -n "$OLD_COMMIT" ]]; then
      say "  git -C $R/opt/preppercache/src reset --hard $OLD_COMMIT"
    else
      say "  # The backup holds code that was already updated. Put the old code back with"
      say "  # git -C $R/opt/preppercache/src reset --hard <commit before your git pull> (see git reflog)."
    fi
  fi
  cat <<EOF
  rm -f $R/opt/preppercache/src/config/fieldcache.env
  for name in srv etc; do
    if [ -e "$R/\$name/fieldcache" ]; then mv "$R/\$name/fieldcache" "$R/root/fieldcache-undo-left-\$name"; fi
  done
  systemctl daemon-reload
EOF
  if [[ -n "$ENABLED_UNITS" ]]; then
    say "  systemctl enable --now $ENABLED_UNITS"
  else
    say "  # No old services were enabled, so none need systemctl enable --now."
  fi
  if [[ "$AP_ENABLED" == 1 ]]; then
    say "  systemctl restart hostapd dnsmasq"
  fi
  say "  systemctl reload nginx"
  if [[ -n "$OLD_HOST" ]] && is_old_hostname "$OLD_HOST"; then
    say "  hostname $OLD_HOST"
  fi
  say "  mv $STATE_FILE $STATE_FILE.undone"
}

on_error() {
  local status=$?
  trap - ERR
  printf '\nThe migration stopped: step %s failed (exit %s) while running: %s\n' "$STEP" "$status" "$BASH_COMMAND" >&2
  if [[ "$CHANGED" == 1 ]]; then
    echo "Some changes were already made. Nothing was rolled back automatically." >&2
    print_undo >&2
  else
    echo "Nothing on the device was changed." >&2
  fi
  exit "$status"
}
trap on_error ERR

unit_present() { [[ -e "$UNIT_DIR/$1" || -L "$UNIT_DIR/$1" ]]; }

new_unit_name() {
  local unit="$1"
  unit="${unit/#preppercache-/fieldcache-}"
  printf '%s' "${unit/#pipboy-/fieldcache-}"
}

# Run a repository script with the new settings file, except in test mode.
run_repo_script() {
  local script="$1"; shift
  if [[ "$TEST_MODE" == 1 ]]; then
    say "TEST MODE: would run $script${*:+ $*}"
  elif [[ "$DRY_RUN" == 1 ]]; then
    say "  would run: FIELDCACHE_ENV_FILE=$NEW_ENV bash $NEW_SRC/scripts/$script${*:+ $*}"
  else
    FIELDCACHE_ENV_FILE="$NEW_ENV" bash "$NEW_SRC/scripts/$script" "$@"
  fi
}

current_hostname() {
  local name
  name="$(hostname)"
  name="${name%%.*}"
  printf '%s' "${name,,}"
}

is_old_hostname() {
  local name
  for name in "${OLD_HOSTNAMES[@]}"; do [[ "$1" == "$name" ]] && return 0; done
  return 1
}

is_git_checkout() {
  command -v git >/dev/null && [[ -e "$1/.git" ]] &&
    git -c safe.directory='*' -C "$1" rev-parse --verify -q HEAD >/dev/null 2>&1
}

# A folder holding only tls/ or tls-public/ is what an old renewal timer creates when it
# runs the new manage_tls.sh before the migration.
is_stray_folder() {
  local dir="$1" entry
  [[ -d "$dir" && ! -L "$dir" ]] || return 1
  while IFS= read -r -d '' entry; do
    case "${entry#"$dir"/}" in
      tls|tls-public) [[ -d "$entry" && ! -L "$entry" ]] || return 1 ;;
      *) return 1 ;;
    esac
  done < <(find "$dir" -mindepth 1 -maxdepth 1 -print0)
  return 0
}

# Leftovers that show an earlier migration did not finish.
find_leftovers() {
  local name unit x
  for name in srv etc; do
    if [[ -d "$R/$name/preppercache" && ! -L "$R/$name/preppercache" ]]; then
      printf '%s\n' "/$name/preppercache is still a real folder"
    fi
  done
  if [[ ! -f "$NEW_SRC/scripts/migrate_fieldcache_env.py" ]]; then printf '%s\n' "/opt/fieldcache/src still has the old code"; fi
  if [[ ! -f "$NEW_ENV" ]]; then printf '%s\n' "config/fieldcache.env is missing"; fi
  for unit in "${OLD_UNITS[@]}"; do
    if unit_present "$unit"; then printf '%s\n' "old unit $unit is still installed"; fi
  done
  if [[ -e "$NGINX_AVAILABLE" || -L "$NGINX_ENABLED" || -e "$NGINX_ENABLED" ]]; then
    printf '%s\n' "old nginx site preppercache.conf is still installed"
  fi
  for x in "${ACCOUNTS[@]}"; do
    if getent passwd "pipboy-$x" >/dev/null 2>&1 && ! getent passwd "fieldcache-$x" >/dev/null 2>&1; then
      printf '%s\n' "account pipboy-$x is not renamed yet"
    fi
  done
  if is_old_hostname "$(current_hostname)"; then
    printf '%s\n' "hostname is still $(current_hostname)"
  fi
}

# ---------------------------------------------------------------------------
step "1: checking the current install"
[[ "$(id -u)" == 0 ]] || die "Please run as root: sudo bash scripts/migrate_to_fieldcache.sh"
[[ "$DRY_RUN" == 0 ]] || say "DRY RUN: nothing will be changed."
[[ "$TEST_MODE" == 0 ]] || say "TEST MODE: using $R as the root folder."
command -v python3 >/dev/null || die "python3 is required."
command -v tar >/dev/null || die "tar is required."

RESUME=0
if [[ -d "$NEW_OPT" && ! -L "$NEW_OPT" ]] && { [[ ! -e "$OLD_OPT" ]] || [[ -L "$OLD_OPT" ]]; }; then
  mapfile -t leftovers < <(find_leftovers)
  if [[ ${#leftovers[@]} -eq 0 ]]; then
    say "Already migrated: $(p /opt/fieldcache) is in place and nothing is left to do."
    exit 0
  fi
  say "Already migrated, but an earlier run did not finish:"
  printf '  - %s\n' "${leftovers[@]}"
  say "Finishing the remaining steps."
  RESUME=1
elif [[ -d "$OLD_OPT" && ! -L "$OLD_OPT" ]]; then
  if [[ -e "$NEW_OPT" || -L "$NEW_OPT" ]]; then
    die "Both $OLD_OPT and $NEW_OPT exist. Move one aside by hand, then run this again."
  fi
  say "Found an old install at $OLD_OPT. It will move to $NEW_OPT."
else
  die "No install found: neither $OLD_OPT nor $NEW_OPT is a folder. Nothing to migrate."
fi

# The code this script runs from is the new code. The device's source folder (LIVE_SRC) is
# updated from it after the backup, unless it is the same folder.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
for needed in migrate_fieldcache_env.py install_portal_service.sh install_nginx_site.sh manage_tls.sh; do
  [[ -f "$HERE/scripts/$needed" ]] || die "$HERE is not a complete copy of the Field Cache code ($needed is missing)."
done
LIVE_SRC="$OLD_OPT/src"
[[ "$RESUME" == 0 ]] || LIVE_SRC="$NEW_SRC"
SAME_CODE=0
if [[ -d "$LIVE_SRC" && "$HERE" == "$(cd "$LIVE_SRC" && pwd -P)" ]]; then
  SAME_CODE=1
  if [[ "$RESUME" == 0 ]]; then
    warn "this script runs from the device's own source folder, so its code was updated before the migration.
  The old services were still running the new code. The recommended way is to run the script
  from a separate copy (see docs/migrating.md). Continuing."
  fi
else
  [[ -f "$HERE/app/fieldcache_portal.py" ]] ||
    die "$HERE is not a complete copy of the Field Cache code (app/fieldcache_portal.py is missing)."
  say "Running from $HERE. The device's source folder $LIVE_SRC will be updated from it after the backup."
fi
STATE_FOUND=0
if read_state; then STATE_FOUND=1; fi

# Each old folder must be movable with a plain rename on the same filesystem.
STRAYS=()
for name in opt srv etc; do
  old="$R/$name/preppercache"; new="$R/$name/fieldcache"
  if [[ -d "$old" && ! -L "$old" ]]; then
    if [[ -e "$new" || -L "$new" ]]; then
      if [[ "$name" != opt ]] && is_stray_folder "$new"; then
        say "/$name/fieldcache holds only certificate files an old renewal timer created. It will be moved to $STRAY_DIR/$name."
        STRAYS+=("$name")
      else
        die "Both $old and $new exist. Move one aside by hand, then run this again."
      fi
    fi
    if [[ "$(stat -c %d "$old")" != "$(stat -c %d "$R/$name")" ]]; then
      die "$old is a separate mount point. Move it by hand (and update /etc/fstab), then run this again."
    fi
  fi
done

OLD_HOST="$(current_hostname)"
say "Current hostname: $OLD_HOST"

# Settings are read from fieldcache.env once it exists, otherwise from the old file.
OLD_ENV_FILE="$LIVE_SRC/config/$OLD_ENV_NAME"
[[ -f "$OLD_ENV_FILE" ]] || OLD_ENV_FILE="$LIVE_SRC/config/$OLD_ENV_NAME.pre-fieldcache"
HELPER="$HERE/scripts/migrate_fieldcache_env.py"
env_value() {
  local file key="$1" old_key
  for file in "$NEW_ENV" "$OLD_ENV_FILE"; do
    [[ -f "$file" ]] || continue
    for old_key in "$key" "${key/#FIELDCACHE_/PREPPERCACHE_}" "${key/#FIELDCACHE_/PIPBOY_}"; do
      python3 "$HELPER" --get "$old_key" "$file" 2>/dev/null && return 0
    done
    return 0
  done
}

# ---------------------------------------------------------------------------
step "2: checking for running map or content jobs"
if [[ -d "$OLD_SRV" && ! -L "$OLD_SRV" ]]; then DATA_DIR="$OLD_SRV/data"; else DATA_DIR="$NEW_SRV/data"; fi
for job in map-sync-state.json apply-state.json; do
  file="$DATA_DIR/$job"
  [[ -f "$file" ]] || continue
  if ! status="$(python3 - "$file" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as handle:
    data = json.load(handle)
print(str(data.get("status", "")).lower() if isinstance(data, dict) else "")
PY
)"; then
    die "Could not read $file. Check that no job is running, move the file aside, then run this again."
  fi
  case "$status" in
    running|queued|cancelling)
      die "A job is $status ($file). Let it finish, then run this again. Nothing was changed."
      ;;
  esac
done
say "No map or content job is running."

# ---------------------------------------------------------------------------
step "3: saving a backup"
PRESENT_OLD_UNITS=()
for unit in "${OLD_UNITS[@]}"; do
  if unit_present "$unit"; then PRESENT_OLD_UNITS+=("$unit"); fi
done
if [[ "$STATE_FOUND" == 1 ]]; then
  # One backup per migration: a resumed or repeated run reuses the first one.
  if [[ "$BACKUP_WRITTEN" == 1 ]]; then
    say "Using the backup from the first run: $BACKUP (recorded in $STATE_FILE)."
  else
    warn "$STATE_FILE names the backup $BACKUP, but that file is missing. No new backup is made."
  fi
elif [[ "$RESUME" == 1 ]]; then
  warn "no record of the first run's backup was found ($STATE_FILE is missing).
  The old install was already moved, so a new backup could not restore it, and none is made.
  If you need to undo, use the backup the first run printed, if there was one."
else
  backup_items=()
  add_item() {
    local path="$1"
    if [[ -e "$R$path" || -L "$R$path" ]]; then backup_items+=("${path#/}"); fi
  }
  # The old code and web folders are small; map assets (www/maps), /maps and /library are left out.
  add_item /opt/preppercache
  add_item /etc/preppercache
  for unit in "${OLD_UNITS[@]}"; do
    add_item "/etc/systemd/system/$unit"
    add_item "/etc/systemd/system/$unit.d"
  done
  add_item /etc/nginx/sites-available/preppercache.conf
  add_item /etc/nginx/sites-enabled/preppercache.conf
  add_item /etc/dnsmasq.d/preppercache-ap.conf
  add_item /etc/hostapd/hostapd.conf
  add_item /etc/default/hostapd
  for file in passwd group shadow gshadow hostname hosts fstab; do add_item "/etc/$file"; done
  add_item /srv/preppercache
  [[ "$(env_value FIELDCACHE_AP_ENABLED)" == 1 ]] && AP_ENABLED=1
  if is_git_checkout "$LIVE_SRC"; then
    if [[ "$SAME_CODE" == 1 ]]; then
      # The code was pulled before the migration; ORIG_HEAD is the commit before that pull.
      OLD_COMMIT="$(git -c safe.directory='*' -C "$LIVE_SRC" rev-parse --verify -q ORIG_HEAD 2>/dev/null || true)"
    else
      OLD_COMMIT="$(git -c safe.directory='*' -C "$LIVE_SRC" rev-parse HEAD)"
    fi
  fi
  [[ "$SAME_CODE" == 1 ]] && CODE_UPDATED_FIRST=1
  if [[ "$DRY_RUN" == 1 ]]; then
    say "Would save a backup to $NEW_BACKUP (mode 0600) containing (without /srv/preppercache/www/maps):"
    printf '  /%s\n' "${backup_items[@]}"
    say "Would record the backup and the enabled old services in $STATE_FILE."
  else
    for unit in "${PRESENT_OLD_UNITS[@]}"; do
      if [[ "$(systemctl is-enabled "$unit" 2>/dev/null || true)" == enabled ]]; then
        ENABLED_UNITS="${ENABLED_UNITS:+$ENABLED_UNITS }$unit"
      fi
    done
    install -d -m 0700 "$(p /root)"
    tar_status=0
    (umask 077; tar --warning=no-file-changed --exclude=srv/preppercache/www/maps --exclude=__pycache__ \
      -czf "$NEW_BACKUP" -C "${R:-/}" "${backup_items[@]}") || tar_status=$?
    if [[ "$tar_status" -gt 1 ]]; then
      rm -f "$NEW_BACKUP"
      die "Could not write the backup archive $NEW_BACKUP (tar exit $tar_status). Nothing was changed."
    fi
    chmod 0600 "$NEW_BACKUP"
    BACKUP="$NEW_BACKUP"
    BACKUP_WRITTEN=1
    write_state
    say "Saved backup: $BACKUP"
    say "Recorded the backup and the enabled old services (${ENABLED_UNITS:-none}) in $STATE_FILE"
  fi
fi

# ---------------------------------------------------------------------------
step "4: stopping the old services"
CHANGED=1
[[ "$DRY_RUN" == 0 ]] || CHANGED=0
if [[ ${#PRESENT_OLD_UNITS[@]} -eq 0 ]]; then
  say "No old services are installed."
fi
for unit in "${PRESENT_OLD_UNITS[@]}"; do
  say "Stopping and disabling $unit"
  run systemctl stop "$unit" || true
  run systemctl disable "$unit" || true
done

# ---------------------------------------------------------------------------
step "5: moving folders to the new names"
for name in "${STRAYS[@]}"; do
  say "Moving the leftover /$name/fieldcache aside to $STRAY_DIR/$name"
  run install -d -m 0700 "$STRAY_DIR"
  run mv "$R/$name/fieldcache" "$STRAY_DIR/$name"
done
for name in opt srv etc; do
  old="$R/$name/preppercache"; new="$R/$name/fieldcache"
  need_link=0
  if [[ -d "$old" && ! -L "$old" ]]; then
    say "Moving /$name/preppercache to /$name/fieldcache ($new)"
    run mv "$old" "$new"
    need_link=1
  elif [[ -d "$new" ]]; then
    say "/$name/fieldcache is already in place."
    if [[ ! -e "$old" && ! -L "$old" ]]; then need_link=1; fi
  else
    say "/$name/preppercache does not exist; skipping."
  fi
  if [[ "$need_link" == 1 ]]; then
    say "Linking /$name/preppercache to /$name/fieldcache for one release."
    run ln -s "$new" "$old"
  fi
done
if [[ "$DRY_RUN" == 0 ]]; then
  LIVE_SRC="$NEW_SRC"
  OLD_ENV_FILE="${OLD_ENV_FILE/#"$OLD_OPT"/$NEW_OPT}"
  if [[ "$SAME_CODE" == 1 ]]; then
    HERE="$NEW_SRC"
    HELPER="$HERE/scripts/migrate_fieldcache_env.py"
    cd "$NEW_SRC"
  fi
fi

# ---------------------------------------------------------------------------
step "6: updating the code in /opt/fieldcache/src"
# Copy the new code over the old, leaving local settings (config/*.env) and folders the new
# code does not have alone. Files the new code dropped are removed from its own folders.
sync_code_tree() {
  python3 - "$1" "$2" <<'PY'
import fnmatch, os, shutil, sys

source, target = sys.argv[1], sys.argv[2]
SKIP = {".git", "__pycache__"}


def kept_local(rel):
    parts = rel.split(os.sep)
    return parts[0] == "config" and len(parts) == 2 and fnmatch.fnmatch(parts[1], "*.env*")


wanted = set()
copied = removed = 0
for folder, dirs, files in os.walk(source):
    dirs[:] = [d for d in dirs if d not in SKIP]
    rel_folder = os.path.relpath(folder, source)
    os.makedirs(os.path.join(target, rel_folder), exist_ok=True)
    for name in files:
        rel = os.path.normpath(os.path.join(rel_folder, name))
        if kept_local(rel):
            continue
        wanted.add(rel)
        destination = os.path.join(target, rel)
        if os.path.isdir(destination) and not os.path.islink(destination):
            shutil.rmtree(destination)
        elif os.path.lexists(destination):
            os.unlink(destination)
        shutil.copy2(os.path.join(folder, name), destination, follow_symlinks=False)
        copied += 1
tops = [d for d in os.listdir(source) if os.path.isdir(os.path.join(source, d)) and d not in SKIP | {"config"}]
for top in tops:
    for folder, dirs, files in os.walk(os.path.join(target, top)):
        dirs[:] = [d for d in dirs if d not in SKIP]
        for name in files:
            rel = os.path.relpath(os.path.join(folder, name), target)
            if rel not in wanted:
                os.unlink(os.path.join(folder, name))
                removed += 1
print(f"Copied {copied} files; removed {removed} files the new code no longer has.")
PY
}
if [[ "$SAME_CODE" == 1 ]]; then
  say "The script runs from $LIVE_SRC, which already has the new code."
elif [[ "$DRY_RUN" == 1 ]]; then
  if is_git_checkout "$LIVE_SRC" && is_git_checkout "$HERE"; then
    say "  would run: git -C $NEW_SRC fetch --no-tags $HERE HEAD"
    say "  would run: git -C $NEW_SRC reset --hard FETCH_HEAD"
  else
    say "Would copy the new code from $HERE over $NEW_SRC (keeping config/*.env)."
  fi
else
  updated=0
  if is_git_checkout "$LIVE_SRC" && is_git_checkout "$HERE"; then
    say "Updating $LIVE_SRC to the code in $HERE with git (old commit ${OLD_COMMIT:-unknown}; local edits are in the backup)"
    if git -c safe.directory='*' -C "$LIVE_SRC" fetch --no-tags "$HERE" HEAD &&
       git -c safe.directory='*' -C "$LIVE_SRC" reset --hard FETCH_HEAD; then
      updated=1
    else
      warn "git could not update $LIVE_SRC; copying the files instead."
    fi
  fi
  if [[ "$updated" == 0 ]]; then
    say "Copying the new code from $HERE over $LIVE_SRC (keeping config/*.env)"
    is_git_checkout "$LIVE_SRC" && warn "$LIVE_SRC is a git checkout; git will show the copied files as local changes."
    sync_code_tree "$HERE" "$LIVE_SRC"
  fi
fi

# ---------------------------------------------------------------------------
step "7: moving external drives to /media/fieldcache"
# The portal mounts drives at /media/<name>/<drive> and keeps no record of them, so a drive
# mounted under the old name is mounted again under the new one.
MOUNTS_FILE=/proc/self/mounts
[[ "$TEST_MODE" == 0 ]] || MOUNTS_FILE="$(p /proc/self/mounts)"
moved_drives=0
if [[ -f "$MOUNTS_FILE" ]]; then
  while read -r device mountpoint _; do
    # /proc/self/mounts writes a space as \040; %b reads octal as \0040.
    mountpoint="$(printf '%b' "${mountpoint//\\/\\0}")"
    device="$(printf '%b' "${device//\\/\\0}")"
    [[ "$mountpoint" =~ ^/media/preppercache/[^/]+$ ]] || continue
    slug="${mountpoint##*/}"
    target="/media/fieldcache/$slug"
    moved_drives=1
    say "Mounting $device at $target instead of $mountpoint"
    if [[ "$TEST_MODE" == 1 ]]; then
      say "TEST MODE: would run umount $mountpoint, then mount $device $target"
    elif [[ "$DRY_RUN" == 1 ]]; then
      say "  would run: umount $mountpoint"
      say "  would run: mount $device $target"
    elif ! umount "$mountpoint"; then
      warn "could not unmount $mountpoint. Mount the drive again from Settings > Storage after the migration."
    else
      mkdir -p "$target"
      if mount "$device" "$target"; then
        rmdir "$mountpoint" 2>/dev/null || true
      else
        warn "could not mount $device at $target. Mount it from Settings > Storage after the migration."
        mount "$device" "$mountpoint" || true
      fi
    fi
  done < "$MOUNTS_FILE"
fi
[[ "$moved_drives" == 1 ]] || say "No external drive is mounted under /media/preppercache."
if [[ -f "$FSTAB" ]] && grep -q '/media/preppercache/' "$FSTAB"; then
  say "Changing /media/preppercache/ to /media/fieldcache/ in /etc/fstab"
  if [[ "$DRY_RUN" == 0 ]]; then
    fstab_tmp="$(mktemp)"
    sed 's#/media/preppercache/#/media/fieldcache/#g' "$FSTAB" > "$fstab_tmp"
    cat "$fstab_tmp" > "$FSTAB"
    rm -f "$fstab_tmp"
  fi
fi

# ---------------------------------------------------------------------------
step "8: writing config/fieldcache.env"
ENV_DIR="$NEW_SRC/config"
OLD_ENV="$ENV_DIR/$OLD_ENV_NAME"
ENV_SOURCE="$OLD_ENV"
if [[ "$DRY_RUN" == 1 && -d "$OLD_OPT" && ! -L "$OLD_OPT" ]]; then
  ENV_SOURCE="$OLD_OPT/src/config/$OLD_ENV_NAME"
fi
if [[ -f "$NEW_ENV" ]]; then
  say "$(p /opt/fieldcache/src/config/fieldcache.env) already exists; leaving it unchanged."
elif [[ -f "$ENV_SOURCE" ]]; then
  if [[ "$DRY_RUN" == 1 ]]; then
    python3 "$HELPER" "$ENV_SOURCE" "$NEW_ENV" --old-hostname "$OLD_HOST" --dry-run
  else
    python3 "$HELPER" "$OLD_ENV" "$NEW_ENV" --old-hostname "$OLD_HOST"
    chown --reference="$OLD_ENV" "$NEW_ENV"
    chmod 0600 "$NEW_ENV"
  fi
elif [[ -f "$OLD_ENV.pre-fieldcache" ]]; then
  say "Writing fieldcache.env from the kept copy $OLD_ENV.pre-fieldcache"
  run python3 "$HELPER" "$OLD_ENV.pre-fieldcache" "$NEW_ENV" --old-hostname "$OLD_HOST"
  run chown --reference="$OLD_ENV.pre-fieldcache" "$NEW_ENV"
else
  die "No settings file found: neither $OLD_ENV nor $NEW_ENV exists."
fi
if [[ -f "$ENV_SOURCE" ]]; then
  if [[ -e "$OLD_ENV.pre-fieldcache" ]]; then
    say "Keeping $ENV_SOURCE; a copy named $OLD_ENV_NAME.pre-fieldcache already exists."
  else
    say "Keeping the old settings as config/$OLD_ENV_NAME.pre-fieldcache"
    run mv "$OLD_ENV" "$OLD_ENV.pre-fieldcache"
  fi
fi
[[ "$DRY_RUN" == 1 ]] || OLD_ENV_FILE="$OLD_ENV.pre-fieldcache"

# ---------------------------------------------------------------------------
step "9: renaming service accounts"
for x in "${ACCOUNTS[@]}"; do
  old="pipboy-$x"; new="fieldcache-$x"
  if getent passwd "$old" >/dev/null 2>&1; then
    if getent passwd "$new" >/dev/null 2>&1; then
      warn "both $old and $new accounts exist; leaving $old alone."
    else
      say "Renaming account $old to $new (same user ID, so file ownership is kept)"
      run usermod -l "$new" "$old"
    fi
  else
    say "Account $old does not exist; skipping (new name would be $new)."
  fi
  if getent group "$old" >/dev/null 2>&1; then
    if getent group "$new" >/dev/null 2>&1; then
      warn "both $old and $new groups exist; leaving $old alone."
    else
      say "Renaming group $old to $new (same group ID)"
      run groupmod -n "$new" "$old"
    fi
  fi
done

# ---------------------------------------------------------------------------
step "10: checking the hostname"
NEW_HOST="$OLD_HOST"
if is_old_hostname "$OLD_HOST"; then
  NEW_HOST=fieldcache
  say "Changing the hostname from $OLD_HOST to fieldcache"
  if [[ "$DRY_RUN" == 1 ]]; then
    say "  would run: hostnamectl set-hostname fieldcache"
  elif ! hostnamectl set-hostname fieldcache; then
    # systemd-hostnamed often fails inside a Proxmox container; set the name directly instead.
    warn "hostnamectl could not change the hostname; writing /etc/hostname directly."
    printf 'fieldcache\n' > "$(p /etc/hostname)"
    if [[ "$TEST_MODE" == 1 ]]; then
      say "TEST MODE: would run hostname fieldcache"
    else
      hostname fieldcache || warn "could not set the running hostname; it changes at the next restart."
    fi
    warn "on a Proxmox container, also change the hostname to fieldcache in Proxmox (Container > DNS > Hostname)."
  fi
  if [[ -f "$HOSTS_FILE" ]]; then
    say "Pointing 127.0.1.1 at fieldcache in /etc/hosts"
    if [[ "$DRY_RUN" == 0 ]]; then
      hosts_tmp="$(mktemp)"
      awk 'BEGIN { done = 0 }
           $1 == "127.0.1.1" { if (!done) print "127.0.1.1\tfieldcache"; done = 1; next }
           { print }
           END { if (!done) print "127.0.1.1\tfieldcache" }' "$HOSTS_FILE" > "$hosts_tmp"
      cat "$hosts_tmp" > "$HOSTS_FILE"
      rm -f "$hosts_tmp"
    fi
  fi
  run systemctl try-restart avahi-daemon.service || true
else
  say "Hostname $OLD_HOST is custom; leaving it unchanged."
fi

# ---------------------------------------------------------------------------
step "11: installing services under the new names"
had() {
  local unit
  for unit in "$@"; do
    unit_present "$unit" && return 0
    unit_present "$(new_unit_name "$unit")" && return 0
  done
  return 1
}
NEED_SERVICES=0
if [[ "$RESUME" == 0 || ${#PRESENT_OLD_UNITS[@]} -gt 0 || -e "$NGINX_AVAILABLE" || -L "$NGINX_ENABLED" ]]; then
  NEED_SERVICES=1
fi
EXPECTED_UNITS=()
HAD_NGINX=0
if [[ -e "$NGINX_AVAILABLE" || -L "$NGINX_ENABLED" || -e "$NEW_NGINX_AVAILABLE" ]]; then HAD_NGINX=1; fi
if [[ "$NEED_SERVICES" == 0 ]]; then
  say "Services already use the new names; skipping reinstall."
else
  say "Installing web pages into $(p /srv/fieldcache)/www"
  run_repo_script install_web_pages.sh
  if had preppercache-portal.service; then
    run_repo_script install_portal_service.sh; EXPECTED_UNITS+=(fieldcache-portal.service)
  fi
  if had preppercache-kiwix.service; then
    run_repo_script install_kiwix_service.sh; EXPECTED_UNITS+=(fieldcache-kiwix.service)
  fi
  if had preppercache-gpio.service; then
    run_repo_script install_gpio_service.sh; EXPECTED_UNITS+=(fieldcache-gpio.service)
  fi
  if had pipboy-mesh.service; then
    say "Installing fieldcache-mesh.service (runs as fieldcache-mesh)"
    run_repo_script install_mesh_service.sh; EXPECTED_UNITS+=(fieldcache-mesh.service)
  fi
  if had pipboy-sigint.service; then
    run_repo_script install_sigint_service.sh; EXPECTED_UNITS+=(fieldcache-sigint.service)
  fi
  if had pipboy-handheld.service; then
    run_repo_script install_handheld_service.sh; EXPECTED_UNITS+=(fieldcache-handheld.service)
  fi
  if had pipboy-repeaters.service; then
    run_repo_script install_repeaters_service.sh
    EXPECTED_UNITS+=(fieldcache-repeaters.service fieldcache-repeaters-fetch.timer fieldcache-repeaters-fetch.path)
  fi
  if [[ "$HAD_NGINX" == 1 ]]; then
    # Both sites claim default_server, so the old one must be disabled before nginx -t runs.
    if [[ -e "$NGINX_ENABLED" || -L "$NGINX_ENABLED" ]]; then
      say "Disabling the old nginx site preppercache.conf"
      run rm -f "$NGINX_ENABLED"
    fi
    run_repo_script install_nginx_site.sh; EXPECTED_UNITS+=(fieldcache-tls-renew.timer)
  fi
  if [[ "$(env_value FIELDCACHE_AP_ENABLED)" == 1 ]]; then
    run_repo_script configure_access_point.sh; EXPECTED_UNITS+=(fieldcache-ap-network.service)
  else
    say "Hotspot is not enabled; skipping configure_access_point.sh."
  fi
fi

# ---------------------------------------------------------------------------
step "12: removing the old services and nginx site"
# The installers copy the new app files; the old-named copies are no longer used (the backup keeps them).
for old_app in "$NEW_OPT"/app/pipboy_*.py "$NEW_OPT"/app/preppercache_*.py; do
  if [[ -f "$old_app" ]]; then
    say "Removing the unused old program file $old_app"
    run rm -f "$old_app"
  fi
done
for unit in "${OLD_UNITS[@]}"; do
  if unit_present "$unit"; then
    say "Removing $UNIT_DIR/$unit"
    run rm -f "$UNIT_DIR/$unit"
  fi
  if [[ -d "$UNIT_DIR/$unit.d" ]]; then run rm -rf "$UNIT_DIR/$unit.d"; fi
done
for file in "$NGINX_ENABLED" "$NGINX_AVAILABLE"; do
  if [[ -e "$file" || -L "$file" ]]; then
    say "Removing $file"
    run rm -f "$file"
  fi
done
if [[ -e "$OLD_DNSMASQ" ]] && [[ "$(env_value FIELDCACHE_AP_ENABLED)" == 1 ]]; then
  say "Removing the old hotspot DHCP file $OLD_DNSMASQ"
  run rm -f "$OLD_DNSMASQ"
fi
run systemctl daemon-reload
if [[ "$HAD_NGINX" == 1 ]] && command -v nginx >/dev/null; then
  run nginx -t
  run systemctl reload nginx
fi

# ---------------------------------------------------------------------------
step "13: updating HTTPS certificates"
TLS_DIR="$(env_value FIELDCACHE_TLS_DIR)"
TLS_DIR="$R${TLS_DIR:-/etc/fieldcache/tls}"
if [[ "$NEW_AUTHORITY" == 1 ]]; then
  for file in authority.crt authority.key; do
    if [[ -e "$TLS_DIR/$file.pre-fieldcache" ]]; then
      say "An earlier $file.pre-fieldcache exists; keeping it."
    elif [[ -e "$TLS_DIR/$file" ]]; then
      say "Moving the old $file aside as $file.pre-fieldcache"
      run mv -f "$TLS_DIR/$file" "$TLS_DIR/$file.pre-fieldcache"
    fi
  done
  say "Creating a new Field Cache Authority and server certificate"
  run_repo_script manage_tls.sh ensure --reload
elif [[ "$NEED_SERVICES" == 1 || "$NEW_HOST" != "$OLD_HOST" ]]; then
  say "Keeping the certificate authority; reissuing the server certificate for $NEW_HOST"
  run_repo_script manage_tls.sh renew-server --reload
else
  say "Certificates already match; nothing to reissue."
fi

# ---------------------------------------------------------------------------
step "14: rebuilding the Kiwix library"
if [[ "$NEED_SERVICES" == 1 ]]; then
  if [[ "$TEST_MODE" == 1 || "$DRY_RUN" == 1 ]]; then
    run_repo_script rebuild_kiwix_library.sh
  elif ! run_repo_script rebuild_kiwix_library.sh; then
    warn "the Kiwix library rebuild reported a problem; check the Content page after migration."
  fi
  if unit_present fieldcache-kiwix.service; then
    run systemctl restart fieldcache-kiwix.service
  fi
else
  say "Kiwix library was already rebuilt."
fi

# ---------------------------------------------------------------------------
step "15: checking the new services"
problems=0
for unit in "${EXPECTED_UNITS[@]}"; do
  if [[ "$DRY_RUN" == 1 ]]; then
    say "Would check that $unit is active."
  elif ! unit_present "$unit"; then
    if [[ "$TEST_MODE" == 1 ]]; then
      say "TEST MODE: $unit was not installed; skipping its check."
    elif [[ "$unit" != fieldcache-gpio.service ]]; then
      warn "$unit was not installed."; problems=1
    fi
  elif systemctl is-active --quiet "$unit"; then
    say "$unit is active."
  else
    warn "$unit is not active."; problems=1
  fi
done
if [[ "$HAD_NGINX" == 1 ]]; then
  if [[ "$TEST_MODE" == 1 ]]; then
    say "TEST MODE: would check https://127.0.0.1/ with curl"
  elif [[ "$DRY_RUN" == 1 ]]; then
    say "Would check that https://127.0.0.1/ answers 200."
  else
    code="$(curl -ksS -o /dev/null -w '%{http_code}' https://127.0.0.1/ || true)"
    if [[ "$code" == 200 ]]; then
      say "https://127.0.0.1/ answers 200."
    else
      warn "https://127.0.0.1/ answered ${code:-nothing}, not 200."; problems=1
    fi
  fi
fi
if [[ "$problems" == 1 ]]; then
  false
fi

trap - ERR
if [[ "$BACKUP_WRITTEN" == 1 ]]; then
  backup_line="$BACKUP (recorded in $STATE_FILE)"
elif [[ "$DRY_RUN" == 1 ]]; then
  backup_line="none (dry run)"
else
  backup_line="none recorded"
fi
cat <<EOF

$( [[ "$DRY_RUN" == 1 ]] && echo "Dry run complete. Nothing was changed." || echo "Migration to Field Cache complete." )
  New address: https://$NEW_HOST.local/ (or the device's IP address)
  Folders: $NEW_OPT, $NEW_SRV, $NEW_ETC (old paths are links for one release)
  Settings: $NEW_ENV
  Backup: $backup_line
  Everyone must sign in to Settings again.
EOF
if [[ "$NEW_HOST" != "$OLD_HOST" ]]; then
  echo "  The old address https://$OLD_HOST.local/ no longer works; use the new address above."
fi
if [[ "$NEW_AUTHORITY" == 1 ]]; then
  echo "  NEW AUTHORITY: every phone and computer must install the new certificate from https://$NEW_HOST.local/trust/ again."
fi
if [[ "$DRY_RUN" == 0 ]]; then
  print_undo
fi
