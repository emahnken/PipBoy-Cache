"""Password-unlocked, encrypted local radio key storage."""
import copy
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import unicodedata
from datetime import datetime, timezone
from functools import wraps

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives import serialization
    _AVAILABLE = True
except ImportError:
    _AVAILABLE = False


class VaultError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def synchronized(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            if method.__name__ != 'status' and not self.available:
                raise VaultError(503, 'Install python3-cryptography to use the key vault.')
            snapshot = (copy.deepcopy(self._data), self._master, self._error, self._needs_recovery)
            try:
                return method(self, *args, **kwargs)
            except Exception:
                if method.__name__ not in ('unlock', 'status', 'record'):
                    self._data, self._master, self._error, self._needs_recovery = snapshot
                raise
    return call


def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


SERVICE_NAMES = {'repeaterbook': 'RepeaterBook'}
SERVICE_TOKEN_RE = re.compile(r'(rbuapp_|app_)[A-Za-z0-9._-]{8,200}')
USER_AGENT_RE = re.compile(r'[\x20-\x7e]{10,200}')


class KeyVault:
    SCRYPT_N = 32768
    SCRYPT_R = 8
    SCRYPT_P = 1

    def __init__(self, path: Path, audit_path: Path):
        self.path, self.audit_path = Path(path), Path(audit_path)
        self._lock = threading.RLock()
        self._master = None
        self._data = None
        self._error = None
        self._needs_recovery = False
        try:
            data = json.loads(self.path.read_text())
            self._validate_file(data)
            self._data = data
        except FileNotFoundError:
            pass
        except Exception:
            self._error = 'The vault file is damaged or unreadable.'

    @property
    def available(self):
        return _AVAILABLE

    @staticmethod
    def _validate_file(data):
        if not isinstance(data, dict) or data.get('version') != 1:
            raise ValueError
        for name in ('password_wrap', 'recovery_wrap'):
            wrap = data[name]
            params = wrap['scrypt']
            n, r, p = (params[k] for k in ('n', 'r', 'p'))
            if any(type(v) is not int for v in (n, r, p)) or not (2 <= n <= 1048576 and n & (n - 1) == 0 and 1 <= r <= 32 and 1 <= p <= 16 and n*r <= 1048576):
                raise ValueError
            if len(bytes.fromhex(wrap['salt'])) != 16:
                raise ValueError
            KeyVault._validate_cipher(wrap)
        device = data['device_key']
        if any(not isinstance(device[k], str) for k in ('algorithm', 'fingerprint_sha256', 'created_at', 'public_pem')):
            raise ValueError
        KeyVault._validate_cipher(device['private_key'])
        if not isinstance(data['radio_keys'], list) or len(data['radio_keys']) > 255:
            raise ValueError
        ids, slots = set(), set()
        for key in data['radio_keys']:
            if any(not isinstance(key[k], str) for k in ('id', 'label', 'algorithm', 'created_at', 'note')) or type(key['slot']) is not int:
                raise ValueError
            if key['id'] in ids or key['slot'] in slots or not 1 <= key['slot'] <= 255 or key['algorithm'] not in ('aes-128', 'aes-256'):
                raise ValueError
            ids.add(key['id']); slots.add(key['slot'])
            KeyVault._validate_cipher(key['secret'])
        tokens = data.get('service_tokens', {})
        if not isinstance(tokens, dict):
            raise ValueError
        for service, entry in tokens.items():
            if service not in SERVICE_NAMES or any(not isinstance(entry[k], str) for k in ('created_at', 'last4', 'user_agent')):
                raise ValueError
            KeyVault._validate_cipher(entry['secret'])

    @staticmethod
    def _validate_cipher(value):
        if len(bytes.fromhex(value['nonce'])) != 12 or len(bytes.fromhex(value['ciphertext'])) < 16:
            raise ValueError

    def _require(self, unlocked=False):
        if self._error:
            raise VaultError(500, self._error)
        if self._data is None:
            raise VaultError(404, 'Create the key vault first.')
        if unlocked and self._master is None:
            raise VaultError(423, 'Unlock the key vault with the admin password first.')

    @staticmethod
    def _metadata(key):
        return {k: key[k] for k in ('id', 'slot', 'label', 'algorithm', 'created_at', 'note')}

    def _service_tokens(self):
        if not self._data:
            return {}
        return {service: {k: entry[k] for k in ('created_at', 'last4', 'user_agent')}
                for service, entry in self._data.get('service_tokens', {}).items()}

    @synchronized
    def status(self):
        audit = []
        try:
            for line in self.audit_path.read_text().splitlines()[-50:][::-1]:
                try:
                    entry = json.loads(line)
                    if isinstance(entry, dict) and all(isinstance(entry.get(k), str) for k in ('time', 'action', 'detail', 'remote')):
                        audit.append({k: entry[k] for k in ('time', 'action', 'detail', 'remote')})
                except (ValueError, TypeError):
                    pass
        except Exception:
            pass
        device = self._data['device_key'] if self._data else None
        return {'available': self.available, 'exists': self._data is not None or self._error is not None or self.path.exists(),
                'unlocked': self._master is not None, 'needs_recovery': self._needs_recovery, 'error': self._error,
                'device_key': {k: device[k] for k in ('algorithm', 'fingerprint_sha256', 'created_at')} if device else None,
                'radio_keys': [self._metadata(k) for k in sorted(self._data['radio_keys'], key=lambda k: k['slot'])] if self._data else [],
                'service_tokens': self._service_tokens(), 'audit': audit}

    @staticmethod
    def _encrypt(master, value, aad):
        nonce = secrets.token_bytes(12)
        return {'nonce': nonce.hex(), 'ciphertext': AESGCM(master).encrypt(nonce, value, aad).hex()}

    @staticmethod
    def _decrypt(master, value, aad):
        try:
            return AESGCM(master).decrypt(bytes.fromhex(value['nonce']), bytes.fromhex(value['ciphertext']), aad)
        except Exception:
            raise VaultError(500, 'This key could not be decrypted. The vault file may be damaged.') from None

    def _wrap(self, password, master, purpose):
        if not isinstance(password, str) or not password:
            raise VaultError(400, 'Enter a password.')
        salt = secrets.token_bytes(16)
        params = {'n': self.SCRYPT_N, 'r': self.SCRYPT_R, 'p': self.SCRYPT_P}
        try:
            derived = hashlib.scrypt(password.encode(), salt=salt, dklen=32, maxmem=128*1024*1024, **params)
        except (ValueError, UnicodeError):
            raise VaultError(400, 'Enter a valid password.') from None
        return dict(self._encrypt(derived, master, purpose), salt=salt.hex(), scrypt=params)

    def _open(self, password, name):
        try:
            wrap = self._data[name]
            derived = hashlib.scrypt(password.encode(), salt=bytes.fromhex(wrap['salt']), dklen=32, maxmem=128*1024*1024, **wrap['scrypt'])
            master = self._decrypt(derived, wrap, name.encode())
            return master if len(master) == 32 else None
        except Exception:
            return None

    def _save(self):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', dir=self.path.parent, delete=False) as handle:
                temporary = Path(handle.name)
                os.fchmod(handle.fileno(), 0o600)
                json.dump(self._data, handle, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except OSError:
            raise VaultError(500, 'Could not save the key vault. Check device storage.') from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @staticmethod
    def _code():
        raw = ''.join(secrets.choice('0123456789ABCDEFGHJKMNPQRSTVWXYZ') for _ in range(24))
        return '-'.join(raw[i:i+4] for i in range(0, 24, 4))

    @staticmethod
    def _normalize(code):
        return code.replace(' ', '').replace('-', '').upper() if isinstance(code, str) else ''

    def _device(self):
        private = ec.generate_private_key(ec.SECP256R1())
        public = private.public_key()
        der = public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        return {'algorithm': 'ECDSA P-256', 'fingerprint_sha256': ':'.join(f'{b:02X}' for b in hashlib.sha256(der).digest()),
                'created_at': now(), 'public_pem': public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode(),
                'private_key': self._encrypt(self._master, private.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), b'device-private-key')}

    @synchronized
    def create(self, password, *, remote=''):
        if self.status()['exists']:
            raise VaultError(409, 'A key vault already exists.')
        master = secrets.token_bytes(32)
        code = self._code()
        password_wrap = self._wrap(password, master, b'password_wrap')
        recovery_wrap = self._wrap(self._normalize(code), master, b'recovery_wrap')
        self._master = master
        self._data = {'version': 1, 'password_wrap': password_wrap, 'recovery_wrap': recovery_wrap, 'radio_keys': [], 'device_key': self._device()}
        self._save()
        self.record('vault-created', 'Created the key vault.', remote=remote)
        return code

    @synchronized
    def unlock(self, password, *, remote=''):
        if self._error:
            self._needs_recovery = True
            raise VaultError(500, self._error)
        master = self._open(password, 'password_wrap') if self._data else None
        if master:
            self._master = master
            self._needs_recovery = False
            self.record('vault-unlocked', 'Unlocked the key vault.', remote=remote)
            return True
        if self._data:
            self._needs_recovery = True
            self.record('vault-unlock-failed', 'Vault unlock failed.', remote=remote)
        return False

    @synchronized
    def lock(self, *, remote=''):
        self._master = None
        self.record('vault-locked', 'Locked the key vault.', remote=remote)

    @synchronized
    def rewrap(self, old_password, new_password, *, remote=''):
        self._require()
        master = self._open(old_password, 'password_wrap')
        if master is None:
            raise VaultError(403, 'That password does not open the key vault.')
        self._data['password_wrap'] = self._wrap(new_password, master, b'password_wrap')
        self._save()
        self._master = master
        self._needs_recovery = False
        self.record('vault-rewrapped', 'Updated the vault password.', remote=remote)

    @synchronized
    def recover(self, recovery_code, new_password, *, remote=''):
        self._require()
        master = self._open(self._normalize(recovery_code), 'recovery_wrap')
        if master is None:
            raise VaultError(403, 'That recovery code does not open the key vault.')
        code = self._code()
        password_wrap = self._wrap(new_password, master, b'password_wrap')
        recovery_wrap = self._wrap(self._normalize(code), master, b'recovery_wrap')
        self._data.update(password_wrap=password_wrap, recovery_wrap=recovery_wrap)
        self._save()
        self._master = master
        self._needs_recovery = False
        self.record('vault-recovered', 'Recovered the key vault.', remote=remote)
        return code

    @synchronized
    def destroy(self, *, remote=''):
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            raise VaultError(500, 'Could not delete the key vault.') from None
        self._master = self._data = self._error = None
        self._needs_recovery = False
        self.record('vault-destroyed', 'Deleted the key vault.', remote=remote)

    def _validate(self, label, slot, algorithm, note):
        if not isinstance(label, str) or not 1 <= len(label.strip()) <= 32 or any(unicodedata.category(c).startswith('C') for c in label):
            raise VaultError(400, 'Use a label of 1 to 32 characters without control characters.')
        if type(slot) is not int or not 1 <= slot <= 255:
            raise VaultError(400, 'Choose a key slot from 1 to 255.')
        if any(k['slot'] == slot for k in self._data['radio_keys']):
            raise VaultError(400, 'That key slot is already used.')
        if algorithm not in ('aes-256', 'aes-128'):
            raise VaultError(400, 'Choose aes-256 or aes-128.')
        if not isinstance(note, str) or len(note) > 200 or any(unicodedata.category(c).startswith('C') for c in note):
            raise VaultError(400, 'Use a note of at most 200 characters without control characters.')
        if len(self._data['radio_keys']) >= 255:
            raise VaultError(400, 'The vault already contains 255 keys.')
        return label.strip()

    @staticmethod
    def _aad(key):
        return json.dumps([key[k] for k in ('id', 'slot', 'label', 'algorithm')], ensure_ascii=True, separators=(',', ':')).encode()

    def _add(self, label, slot, algorithm, note, raw, action, remote):
        label = self._validate(label, slot, algorithm, note)
        key = dict(id=secrets.token_hex(8), slot=slot, label=label, algorithm=algorithm, note=note, created_at=now())
        key['secret'] = self._encrypt(self._master, raw, self._aad(key))
        self._data['radio_keys'].append(key)
        self._save()
        self.record(action, f'{label}, slot {slot}', remote=remote)
        return self._metadata(key)

    @synchronized
    def generate_radio_key(self, label, slot, algorithm='aes-256', note='', *, remote=''):
        self._require(True)
        self._validate(label, slot, algorithm, note)
        return self._add(label, slot, algorithm, note, secrets.token_bytes(32 if algorithm == 'aes-256' else 16), 'key-generated', remote)

    @synchronized
    def import_radio_key(self, label, slot, key_hex, algorithm=None, note='', *, remote=''):
        self._require(True)
        try:
            if not isinstance(key_hex, str):
                raise ValueError
            cleaned = key_hex.translate(str.maketrans('', '', ' :-'))
            if any(c not in '0123456789abcdefABCDEF' for c in cleaned):
                raise ValueError
            raw = bytes.fromhex(cleaned)
            inferred = {32: 'aes-256', 16: 'aes-128'}[len(raw)]
            if hmac.compare_digest(raw, bytes(len(raw))) or algorithm is not None and algorithm != inferred:
                raise ValueError
        except (ValueError, KeyError):
            raise VaultError(400, 'Enter a nonzero AES key with 32 or 64 hexadecimal digits.') from None
        return self._add(label, slot, algorithm or inferred, note, raw, 'key-imported', remote)

    def _find(self, key_id):
        self._require(True)
        for key in self._data['radio_keys']:
            if key['id'] == key_id:
                return key
        raise VaultError(404, 'That radio key was not found.')

    @synchronized
    def reveal_radio_key(self, key_id, *, remote=''):
        key = self._find(key_id)
        raw = self._decrypt(self._master, key['secret'], self._aad(key))
        self.record('key-revealed', f"{key['label']}, slot {key['slot']}", remote=remote)
        return raw.hex().upper()

    @synchronized
    def delete_radio_key(self, key_id, *, remote=''):
        key = self._find(key_id)
        self._data['radio_keys'].remove(key)
        self._save()
        self.record('key-deleted', f"{key['label']}, slot {key['slot']}", remote=remote)

    @synchronized
    def regenerate_device_key(self, *, remote=''):
        self._require(True)
        self._data['device_key'] = self._device()
        self._save()
        self.record('device-key-regenerated', 'Replaced the device key.', remote=remote)
        return self.status()['device_key']

    @synchronized
    def device_public_pem(self):
        self._require()
        return self._data['device_key']['public_pem']

    @staticmethod
    def _service(service):
        if service not in SERVICE_NAMES:
            raise VaultError(400, 'Unknown service.')
        return SERVICE_NAMES[service]

    @synchronized
    def set_service_token(self, service, token, user_agent, *, remote=''):
        self._require(True)
        name = self._service(service)
        token = token.strip() if isinstance(token, str) else ''
        if not SERVICE_TOKEN_RE.fullmatch(token):
            raise VaultError(400, 'Enter the RepeaterBook token exactly as shown. It starts with rbuapp_ or app_.')
        user_agent = user_agent.strip() if isinstance(user_agent, str) else ''
        if not USER_AGENT_RE.fullmatch(user_agent) or '@' not in user_agent:
            raise VaultError(400, 'Enter the User-Agent registered with RepeaterBook, with the app name and your contact email.')
        entry = {'created_at': now(), 'last4': token[-4:], 'user_agent': user_agent}
        entry['secret'] = self._encrypt(self._master, token.encode('ascii'), b'service-token:' + service.encode())
        self._data.setdefault('service_tokens', {})[service] = entry
        self._save()
        self.record('service-token-saved', f"{name} token ending {entry['last4']}", remote=remote)
        return self._service_tokens()[service]

    @synchronized
    def delete_service_token(self, service, *, remote=''):
        self._require()
        name = self._service(service)
        tokens = self._data.get('service_tokens', {})
        if service not in tokens:
            raise VaultError(404, f'No {name} token is saved.')
        del tokens[service]
        self._save()
        self.record('service-token-deleted', f'Deleted the {name} token.', remote=remote)

    @synchronized
    def service_token_info(self, service):
        self._service(service)
        return self._service_tokens().get(service)

    @synchronized
    def use_service_token(self, service, purpose, *, remote=''):
        self._require(True)
        name = self._service(service)
        entry = self._data.get('service_tokens', {}).get(service)
        if entry is None:
            raise VaultError(404, f'No {name} token is saved.')
        token = self._decrypt(self._master, entry['secret'], b'service-token:' + service.encode()).decode('ascii', 'replace')
        self.record('service-token-used', str(purpose), remote=remote)
        return token, entry['user_agent']

    @synchronized
    def record(self, action, detail, remote=''):
        try:
            entry = json.dumps(dict(time=now(), action=action, detail=detail, remote=remote))
            fd = os.open(self.audit_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, 'a', encoding='utf-8') as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(entry + '\n')
            lines = self.audit_path.read_text().splitlines()
            if len(lines) > 1000:
                self.audit_path.write_text('\n'.join(lines[-1000:]) + '\n')
        except Exception:
            pass
