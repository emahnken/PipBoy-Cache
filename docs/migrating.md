# Move an existing device to Field Cache

Use this guide for a device installed under the PipBoy-Cache or PrepperCache names. Keep shell access to the device during migration.

## Get the new code and preview

Do not update the device's current source folder (`/opt/preppercache/src`) yourself. The old services still run from it, and they break if they find the new code there before the migration. Put the new code in a separate folder instead:

```bash
sudo git clone https://github.com/emahnken/PipBoy-Cache.git /root/fieldcache-new
cd /root/fieldcache-new
```

From that folder, preview every step without changing anything:

```bash
sudo bash scripts/migrate_to_fieldcache.sh --dry-run
```

The script refuses to run while a map or content download job is running. Let the job finish before trying again.

If you already ran `git pull` in `/opt/preppercache/src`, you can still run the script from there. It warns you and continues. An old certificate renewal timer may have created `/etc/fieldcache/tls` or `/srv/fieldcache/tls-public` in the meantime. The script moves those leftovers to `/root/fieldcache-stray-<date>/` and keeps the device's own certificates.

## Run the migration

From the same folder, run:

```bash
sudo bash scripts/migrate_to_fieldcache.sh
```

The script does the following:

1. Before changing anything, saves a backup archive at `/root/fieldcache-migration-backup-<date>.tar.gz`. It includes the old code folder `/opt/preppercache`, the data and configuration folders (without map files), service files, nginx site, hotspot settings, and account files. The script records the backup's name, the old services that were enabled, and the hotspot setting in `/root/fieldcache-migration.state`. If you run the script again, it uses this first backup and does not make another one.
2. Stops the old services. Moves `/opt/preppercache` to `/opt/fieldcache`, `/srv/preppercache` to `/srv/fieldcache`, and `/etc/preppercache` to `/etc/fieldcache`. Links at the old paths remain in v2.0.0 and will be removed in a later release.
3. Updates `/opt/fieldcache/src` to the new code. If both folders are git checkouts, it uses git and records the old commit. Otherwise it copies the files. Your `config/*.env` files stay as they are.
4. Mounts external drives that are mounted under `/media/preppercache/<drive>` again at `/media/fieldcache/<drive>`.
5. Writes `config/fieldcache.env` from `config/preppercache.env` and keeps a copy of the old file. Renames `PREPPERCACHE_` and `PIPBOY_` settings to `FIELDCACHE_` and updates old paths, including drive folders under `/media`.
6. Changes the hotspot name to `Field-Cache` only if it is still the old default, `PipBoy-Cache`. Custom names stay as they are.
7. Renames the service accounts `pipboy-mesh`, `pipboy-sigint`, `pipboy-handheld`, and `pipboy-repeaters` to `fieldcache-mesh`, `fieldcache-sigint`, `fieldcache-handheld`, and `fieldcache-repeaters`. User IDs stay the same, so file ownership is kept.
8. Changes the hostname to `fieldcache` only if it is still `pipboy` or `preppercache`. A custom hostname stays, and the hostname setting in `config/fieldcache.env` follows it.
9. Reinstalls the services under their new names and removes the old services.

When it finishes, the script prints the new address, the backup filename, and the commands to undo the migration.

## New address

If the hostname changed, the old address (`https://pipboy.local/` or `https://preppercache.local/`) stops working. Use `https://fieldcache.local/` or the device's IP address. Update your bookmarks.

## Certificates and sign-in

The certificate authority is kept. Phones and computers that already trust the device keep working. The server certificate is reissued.

To create a new **Field Cache Authority** instead, use:

```bash
sudo bash scripts/migrate_to_fieldcache.sh --new-authority
```

With this option, every phone and computer must install the new authority certificate from the device's `/trust/` page again.

Everyone must sign in to **Settings** again because the admin cookie name changed.

Browsers keep appearance, map layer, mesh filter, and offline map choices for each address. They carry over only when you open the device at the same address as before, for example its IP address. At a new address, such as `https://fieldcache.local/`, they start from the defaults.

## Undo the migration

If the migration stops partway, or when it finishes, it prints these commands with your backup filename and old services filled in. To fill them in yourself, read the values the script recorded:

```bash
grep -E '^(BACKUP|ENABLED_UNITS|AP_ENABLED|OLD_COMMIT|CODE_UPDATED_FIRST)=' /root/fieldcache-migration.state
```

The undo stops and disables the new services, removes the new nginx site and hotspot DHCP file, and deletes `/opt/fieldcache`. The backup holds all of the old `/opt/preppercache`. It then moves the data and configuration folders back to their old names and extracts the backup over `/`. That restores the old code, settings, service files, nginx site, hotspot settings, accounts and hostname file. Finally it turns the old services back on. Run these as root:

```bash
systemctl stop 'fieldcache-*.timer' 'fieldcache-*.path' 'fieldcache-*.service'
for unit in $(systemctl list-unit-files --no-legend 'fieldcache-*' | awk '{print $1}'); do systemctl disable "$unit"; done
rm -f /etc/nginx/sites-enabled/fieldcache.conf /etc/dnsmasq.d/fieldcache-ap.conf
for name in opt srv etc; do
  if [ -L "/$name/preppercache" ]; then unlink "/$name/preppercache"; fi
done
rm -rf /opt/fieldcache
for name in srv etc; do
  if [ -d "/$name/fieldcache" ] && [ ! -e "/$name/preppercache" ]; then mv "/$name/fieldcache" "/$name/preppercache"; fi
done
tar -xzpf /root/fieldcache-migration-backup-<date>.tar.gz -C /
rm -f /opt/preppercache/src/config/fieldcache.env
for name in srv etc; do
  if [ -e "/$name/fieldcache" ]; then mv "/$name/fieldcache" "/root/fieldcache-undo-left-$name"; fi
done
systemctl daemon-reload
systemctl enable --now <units from ENABLED_UNITS>
systemctl reload nginx
mv /root/fieldcache-migration.state /root/fieldcache-migration.state.undone
```

Replace `<date>` with the date in your backup filename (the `BACKUP` line). Replace `<units from ENABLED_UNITS>` with the list on the `ENABLED_UNITS` line. If that line is empty, skip the `systemctl enable --now` command.

Also run these if they apply:

- If `AP_ENABLED=1`, restart the hotspot with `systemctl restart hostapd dnsmasq`. Run it after `systemctl enable --now`.
- If `CODE_UPDATED_FIRST=1`, you ran `git pull` in the old source folder before migrating, so the backup holds the new code. After the `tar` command, put the old code back with `git -C /opt/preppercache/src reset --hard <OLD_COMMIT>`. If `OLD_COMMIT` is empty, find the commit from before your pull with `git -C /opt/preppercache/src reflog`.
- If the hostname changed, the backup brings back the old `/etc/hostname`, but the running hostname stays `fieldcache` until the next restart. Run `hostname pipboy` (or `hostname preppercache`) to change it now.

## Devices in a Proxmox container

Proxmox sets a container's hostname from the container's own settings each time it starts. If the device is a Proxmox LXC container, also change its hostname to `fieldcache` in Proxmox (**Container → DNS → Hostname**). Otherwise it goes back to the old name after a restart. If `hostnamectl` fails inside the container, the script writes `/etc/hostname` directly, warns you, and continues.
