"""Tests for the one-time Field Cache migration (env helper and script dry run)."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
from contextlib import redirect_stdout
from io import StringIO
from tempfile import TemporaryDirectory
import unittest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / 'scripts' / 'migrate_to_fieldcache.sh'
HELPER = REPO / 'scripts' / 'migrate_fieldcache_env.py'

spec = importlib.util.spec_from_file_location('migrate_fieldcache_env', HELPER)
helper = importlib.util.module_from_spec(spec)
_write_bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
spec.loader.exec_module(helper)
sys.dont_write_bytecode = _write_bytecode

OLD_ENV = """# Field settings for the old install, preppercache era.
PREPPERCACHE_ROOT=/opt/preppercache
PREPPERCACHE_WEB_ROOT="/srv/preppercache/www"
PREPPERCACHE_TLS_DIR='/etc/preppercache/tls'

PREPPERCACHE_MAP_PMTILES_ROOT=/maps
PREPPERCACHE_NOTE=/opt/preppercache-old/x
KIWIX_LIBRARY_XML=/srv/preppercache/data/kiwix/library.xml
PREPPERCACHE_HOSTNAME=pipboy
PREPPERCACHE_AP_SSID=PipBoy-Cache
PREPPERCACHE_AP_PASSPHRASE='quote me $please'
PIPBOY_MESH_URL=http://127.0.0.1:8095
MESH_PORT=8095
"""


def values(text):
    result = {}
    for line in text.splitlines():
        if '=' in line and not line.startswith('#'):
            key, value = line.split('=', 1)
            result[key] = value
    return result


class EnvHelperTests(unittest.TestCase):
    def convert(self, text, hostname='pipboy'):
        return helper.convert(text, hostname)[0]

    def test_keys_renamed_and_unrelated_kept(self):
        new = values(self.convert(OLD_ENV))
        self.assertEqual(new['FIELDCACHE_MESH_URL'], 'http://127.0.0.1:8095')
        self.assertEqual(new['MESH_PORT'], '8095')
        self.assertEqual(new['FIELDCACHE_MAP_PMTILES_ROOT'], '/maps')
        self.assertFalse([k for k in new if k.startswith(('PREPPERCACHE_', 'PIPBOY_'))])

    def test_path_prefixes_only(self):
        new = values(self.convert(OLD_ENV))
        self.assertEqual(new['FIELDCACHE_ROOT'], '/opt/fieldcache')
        self.assertEqual(new['KIWIX_LIBRARY_XML'], '/srv/fieldcache/data/kiwix/library.xml')
        self.assertEqual(new['FIELDCACHE_NOTE'], '/opt/preppercache-old/x')

    def test_quoting_and_comments_preserved(self):
        text = self.convert(OLD_ENV)
        self.assertIn('FIELDCACHE_WEB_ROOT="/srv/fieldcache/www"\n', text)
        self.assertIn("FIELDCACHE_TLS_DIR='/etc/fieldcache/tls'\n", text)
        self.assertIn("FIELDCACHE_AP_PASSPHRASE='quote me $please'\n", text)
        self.assertTrue(text.startswith('# Field settings for the old install, preppercache era.\n'))
        self.assertEqual(len(text.splitlines()), len(OLD_ENV.splitlines()) + 2)
        self.assertEqual(text.splitlines()[4], '')

    def test_default_names_updated(self):
        new = values(self.convert(OLD_ENV))
        self.assertEqual(new['FIELDCACHE_HOSTNAME'], 'fieldcache')
        self.assertEqual(new['FIELDCACHE_AP_SSID'], 'Field-Cache')
        self.assertEqual(new['FIELDCACHE_TLS_EXTRA_NAMES'], 'pipboy,pipboy.local')

    def test_custom_names_kept(self):
        text = OLD_ENV.replace('HOSTNAME=pipboy', 'HOSTNAME=basecamp').replace('SSID=PipBoy-Cache', 'SSID="Ridge Net"')
        new = values(self.convert(text, 'basecamp'))
        self.assertEqual(new['FIELDCACHE_HOSTNAME'], 'basecamp')
        self.assertEqual(new['FIELDCACHE_AP_SSID'], '"Ridge Net"')
        self.assertNotIn('FIELDCACHE_TLS_EXTRA_NAMES', new)

    def test_external_drive_paths_moved_to_media_fieldcache(self):
        text = OLD_ENV + ('PREPPERCACHE_ZIM_INSTALL_DIR=/media/preppercache/usb-one/library\n'
                          'PREPPERCACHE_MAP_INSTALL_DIR="/media/preppercache/usb-one/maps"\n'
                          'PREPPERCACHE_OTHER=/media/preppercache-old/x\n')
        new = values(self.convert(text))
        self.assertEqual(new['FIELDCACHE_ZIM_INSTALL_DIR'], '/media/fieldcache/usb-one/library')
        self.assertEqual(new['FIELDCACHE_MAP_INSTALL_DIR'], '"/media/fieldcache/usb-one/maps"')
        self.assertEqual(new['FIELDCACHE_OTHER'], '/media/preppercache-old/x')

    def test_hostname_setting_follows_custom_system_hostname(self):
        text = OLD_ENV.replace('HOSTNAME=pipboy', 'HOSTNAME=preppercache')
        new = values(self.convert(text, 'basecamp'))
        self.assertEqual(new['FIELDCACHE_HOSTNAME'], 'basecamp')
        self.assertNotIn('FIELDCACHE_TLS_EXTRA_NAMES', new)
        new = values(self.convert(OLD_ENV.replace('HOSTNAME=pipboy', 'HOSTNAME=ridge'), 'basecamp.lan'))
        self.assertEqual(new['FIELDCACHE_HOSTNAME'], 'basecamp')

    def test_hostname_setting_becomes_fieldcache_with_old_system_hostname(self):
        new = values(self.convert(OLD_ENV.replace('HOSTNAME=pipboy', 'HOSTNAME=basecamp'), 'PipBoy'))
        self.assertEqual(new['FIELDCACHE_HOSTNAME'], 'fieldcache')
        self.assertEqual(new['FIELDCACHE_TLS_EXTRA_NAMES'], 'pipboy,pipboy.local')

    def test_extra_names_merged_without_duplicates(self):
        text = OLD_ENV + 'PREPPERCACHE_TLS_EXTRA_NAMES="ridge.lan,PIPBOY.local"\n'
        new = values(self.convert(text, 'preppercache'))
        self.assertEqual(new['FIELDCACHE_TLS_EXTRA_NAMES'], '"ridge.lan,PIPBOY.local,preppercache,preppercache.local,pipboy"')
        self.assertEqual(self.convert(text, 'preppercache').count('FIELDCACHE_TLS_EXTRA_NAMES='), 1)

    def test_writes_private_file_and_never_overwrites(self):
        with TemporaryDirectory() as tmp:
            old, new = Path(tmp, 'preppercache.env'), Path(tmp, 'fieldcache.env')
            old.write_text(OLD_ENV)
            with redirect_stdout(StringIO()):
                self.assertEqual(helper.main([str(old), str(new), '--old-hostname', 'pipboy']), 0)
            self.assertEqual(stat.S_IMODE(new.stat().st_mode), 0o600)
            self.assertIn('FIELDCACHE_HOSTNAME=fieldcache', new.read_text())
            new.write_text('FIELDCACHE_HOSTNAME=mine\n')
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(helper.main([str(old), str(new), '--old-hostname', 'pipboy']), 0)
            self.assertIn('left it unchanged', output.getvalue())
            self.assertEqual(new.read_text(), 'FIELDCACHE_HOSTNAME=mine\n')
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ['fieldcache.env', 'preppercache.env'])

    def test_get_value(self):
        with TemporaryDirectory() as tmp:
            env = Path(tmp, 'x.env')
            env.write_text("A=1\nB='two words'\n# B=no\n")
            self.assertEqual(helper.get_value(env, 'B'), 'two words')
            self.assertIsNone(helper.get_value(env, 'C'))


STUB = """#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "$STUB_LOG"
case "$(basename "$0")" in
  hostname) cat "$FAKE_ROOT/etc/hostname" ;;
  getent) grep "^$2:" "$FAKE_ROOT/etc/$1" || exit 2 ;;
  id) echo 0 ;;
  systemctl) case "$1" in is-active) exit 3;; esac ;;
esac
exit 0
"""


class MigrateScriptDryRunTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'root'
        src = self.root / 'opt/preppercache/src'
        shutil.copytree(REPO / 'scripts', src / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
        (src / 'config').mkdir()
        (src / 'config/preppercache.env').write_text(OLD_ENV)
        (src / 'config/preppercache.env').chmod(0o600)
        (self.root / 'srv/preppercache/data').mkdir(parents=True)
        (self.root / 'srv/preppercache/www/maps').mkdir(parents=True)
        (self.root / 'srv/preppercache/www/maps/tiles.bin').write_text('large map assets')
        (self.root / 'srv/preppercache/data/map-sync-state.json').write_text(json.dumps({'status': 'succeeded'}))
        (self.root / 'etc/preppercache/tls').mkdir(parents=True)
        (self.root / 'etc/preppercache/tls/authority.key').write_text('key')
        (self.root / 'etc/systemd/system').mkdir(parents=True)
        for unit in ('preppercache-portal.service', 'pipboy-mesh.service'):
            (self.root / 'etc/systemd/system' / unit).write_text('[Unit]\n')
        (self.root / 'etc/hostname').write_text('pipboy\n')
        (self.root / 'etc/hosts').write_text('127.0.1.1 pipboy\n')
        (self.root / 'etc/passwd').write_text('pipboy-mesh:x:997:991::/nonexistent:/usr/sbin/nologin\n')
        (self.root / 'etc/group').write_text('pipboy-mesh:x:991:\n')
        (self.root / 'root').mkdir()
        stubs = self.base / 'stubs'
        stubs.mkdir()
        for name in ('systemctl', 'usermod', 'groupmod', 'hostnamectl', 'nginx', 'hostname', 'getent', 'id',
                     'chown', 'curl'):
            (stubs / name).write_text(STUB)
            (stubs / name).chmod(0o755)
        self.log = self.base / 'calls.log'
        self.env = dict(os.environ, PATH=f"{stubs}:{os.environ['PATH']}", FIELDCACHE_MIGRATE_ROOT=str(self.root),
                        STUB_LOG=str(self.log), FAKE_ROOT=str(self.root))

    def snapshot(self):
        result = {}
        for path in sorted(self.root.rglob('*')):
            info = path.lstat()
            digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() and not path.is_symlink() else ''
            result[str(path.relative_to(self.root))] = (stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode), digest)
        return result

    def run_script(self, *args):
        src = self.root / 'opt/preppercache/src'
        return subprocess.run(['bash', str(src / 'scripts/migrate_to_fieldcache.sh'), *args], cwd=src,
                              env=self.env, capture_output=True, text=True, timeout=120)

    def test_dry_run_changes_nothing(self):
        before = self.snapshot()
        result = self.run_script('--dry-run')
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(self.snapshot(), before)
        calls = self.log.read_text() if self.log.exists() else ''
        for command in ('usermod', 'groupmod', 'hostnamectl', 'chown', 'curl', 'systemctl', 'nginx'):
            self.assertNotRegex(calls, rf'(?m)^{command} ', output)
        for text in ('/opt/fieldcache', '/srv/fieldcache', 'fieldcache-mesh', 'fieldcache.env', 'pipboy.local'):
            self.assertIn(text, output)
        self.assertNotIn('quote me', output)

    def test_full_run_in_test_mode_then_rerun(self):
        result = self.run_script()
        output = result.stdout + result.stderr
        if os.environ.get('MIGRATE_TEST_VERBOSE'):
            print(output, self.log.read_text(), file=sys.stderr)
        self.assertEqual(result.returncode, 0, output)
        for name in ('opt', 'srv', 'etc'):
            self.assertTrue((self.root / name / 'fieldcache').is_dir())
            self.assertTrue((self.root / name / 'preppercache').is_symlink())
        env = self.root / 'opt/fieldcache/src/config/fieldcache.env'
        self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o600)
        self.assertTrue((self.root / 'opt/fieldcache/src/config/preppercache.env.pre-fieldcache').is_file())
        self.assertEqual(list((self.root / 'etc/systemd/system').iterdir()), [])
        self.assertEqual((self.root / 'etc/hosts').read_text(), '127.0.1.1\tfieldcache\n')
        backups = list((self.root / 'root').glob('fieldcache-migration-backup-*.tar.gz'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o600)
        with tarfile.open(backups[0]) as archive:
            names = archive.getnames()
        for wanted in ('opt/preppercache/src/config/preppercache.env', 'etc/preppercache/tls/authority.key',
                       'etc/systemd/system/pipboy-mesh.service', 'etc/passwd', 'srv/preppercache/data/map-sync-state.json'):
            self.assertIn(wanted, names)
        self.assertFalse([name for name in names if 'www/maps' in name])
        calls = self.log.read_text()
        self.assertIn('usermod -l fieldcache-mesh pipboy-mesh\n', calls)
        self.assertIn('hostnamectl set-hostname fieldcache\n', calls)
        self.assertIn('TEST MODE: would run manage_tls.sh renew-server', output)
        # The stubs leave the hostname and accounts as they were, so make them look renamed.
        (self.root / 'etc/hostname').write_text('fieldcache\n')
        (self.root / 'etc/passwd').write_text('fieldcache-mesh:x:997:991::/nonexistent:/usr/sbin/nologin\n')
        (self.root / 'etc/group').write_text('fieldcache-mesh:x:991:\n')
        again = subprocess.run(['bash', str(self.root / 'opt/fieldcache/src/scripts/migrate_to_fieldcache.sh')],
                               cwd=self.root / 'opt/fieldcache/src', env=self.env, capture_output=True, text=True,
                               timeout=120)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn('Already migrated', again.stdout)
        self.assertEqual(sorted(p.name for p in (self.root / 'root').iterdir()),
                         sorted([backups[0].name, 'fieldcache-migration.state']))
        state = (self.root / 'root/fieldcache-migration.state').read_text()
        self.assertIn(f'BACKUP={backups[0]}\n', state)

    def test_resume_reuses_first_backup(self):
        first = self.run_script()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        # Accounts and hostname still look old (the stubs change nothing), so the rerun resumes.
        again = subprocess.run(['bash', str(self.root / 'opt/fieldcache/src/scripts/migrate_to_fieldcache.sh')],
                               cwd=self.root / 'opt/fieldcache/src', env=self.env, capture_output=True, text=True,
                               timeout=120)
        output = again.stdout + again.stderr
        self.assertEqual(again.returncode, 0, output)
        self.assertIn('Finishing the remaining steps', output)
        backups = list((self.root / 'root').glob('fieldcache-migration-backup-*.tar.gz'))
        self.assertEqual(len(backups), 1)
        self.assertIn(f'Using the backup from the first run: {backups[0]}', output)
        self.assertIn(f'tar -xzpf {backups[0]} ', output)

    def test_stray_tls_folders_dry_run(self):
        (self.root / 'etc/fieldcache/tls').mkdir(parents=True)
        (self.root / 'etc/fieldcache/tls/authority.key').write_text('stray')
        (self.root / 'srv/fieldcache/tls-public').mkdir(parents=True)
        before = self.snapshot()
        result = self.run_script('--dry-run')
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(self.snapshot(), before)
        self.assertIn('/etc/fieldcache holds only certificate files', output)
        self.assertIn('/srv/fieldcache holds only certificate files', output)

    def test_other_files_in_new_folder_still_refused(self):
        (self.root / 'etc/fieldcache/tls').mkdir(parents=True)
        (self.root / 'etc/fieldcache/notes.txt').write_text('mine')
        result = self.run_script('--dry-run')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Both', result.stdout + result.stderr)

    def test_external_drive_remount_in_test_mode(self):
        (self.root / 'proc/self').mkdir(parents=True)
        (self.root / 'proc/self/mounts').write_text(
            '/dev/root / ext4 rw 0 0\n/dev/sda1 /media/preppercache/usb\\040one ext4 rw 0 0\n')
        result = self.run_script()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn('TEST MODE: would run umount /media/preppercache/usb one, then mount /dev/sda1 '
                      '/media/fieldcache/usb one', output)
        calls = self.log.read_text()
        self.assertNotRegex(calls, r'(?m)^(u?mount) ')

    def test_hostnamectl_failure_writes_hostname_file(self):
        (self.base / 'stubs/hostnamectl').write_text('#!/usr/bin/env bash\nexit 1\n')
        result = self.run_script()
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual((self.root / 'etc/hostname').read_text(), 'fieldcache\n')
        self.assertIn('Proxmox', output)

    def test_refuses_while_job_running(self):
        (self.root / 'srv/preppercache/data/map-sync-state.json').write_text(json.dumps({'status': 'running'}))
        before = self.snapshot()
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('running', result.stdout + result.stderr)
        self.assertEqual(self.snapshot(), before)


if __name__ == '__main__':
    unittest.main()
