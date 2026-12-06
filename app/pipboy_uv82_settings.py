"""Baofeng UV-82 radio settings: decode and change them in a backup image.

Standard library only. This module never talks to the radio; the handheld
service writes the SETTINGS_ADDRESSES blocks of the image this module returns.
Layout and rules: docs/handheld.md "UV-82 settings".
"""

IMAGE_SIZE = 0x1948
LEGACY_IMAGE_SIZE = 0x1848

# Radio addresses of the 16-byte blocks a settings write may send.
SETTINGS_ADDRESSES = (0x0E20, 0x0E30, 0x0E40, 0x1EE0)

TEXT_LENGTH = 7
NAME_CHARACTERS = frozenset('ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 !@#$%^&*()+-=[]:";\'<>?,./')

LED_CHOICES = ['Off', 'Blue', 'Orange', 'Purple']
DISPLAY_CHOICES = ['Channel', 'Name', 'Frequency']


def _choice(key, group, label, offset, choices, help_text, mask=0xFF):
    return {'key': key, 'group': group, 'label': label, 'help': help_text, 'kind': 'choice',
            'offset': offset, 'mask': mask, 'choices': list(choices)}


def _bool(key, group, label, offset, help_text):
    return {'key': key, 'group': group, 'label': label, 'help': help_text, 'kind': 'bool',
            'offset': offset}


def _text(key, group, label, offset, help_text):
    return {'key': key, 'group': group, 'label': label, 'help': help_text, 'kind': 'text',
            'offset': offset, 'max_length': TEXT_LENGTH}


SETTINGS = (
    _choice('squelch', 'Basic', 'Squelch level', 0x0E28, [str(n) for n in range(10)],
            'How strong a signal must be before you hear it. Higher levels block more noise but '
            'can cut off weak stations; 3 to 5 is typical. 0 leaves the squelch open.'),
    _choice('battery_saver', 'Basic', 'Battery saver', 0x0E2B, ['Off', '1:1', '1:2', '1:3', '1:4'],
            'Lets the receiver sleep between checks for a signal. Higher ratios save more battery '
            'but can miss the start of a call.'),
    _bool('beep', 'Basic', 'Key beep', 0x0E30, 'Beeps when you press a key.'),
    _choice('tot', 'Basic', 'Transmit timeout', 0x0E31,
            ['%d s' % (15 * (v + 1)) for v in range(40)] + ['Off'],
            'Stops transmitting after this long if PTT stays pressed, so a stuck button does not '
            'keep the radio on the air. 60 to 180 seconds is common.'),
    _choice('voice', 'Basic', 'Voice prompts', 0x0E36, ['Off', 'English', 'Chinese'],
            'Speaks menu items and channel changes aloud.'),
    _bool('roger', 'Basic', 'Roger beep', 0x0E4F,
          'Sends a short tone when you let go of PTT, so others know you have finished.'),
    _bool('auto_lock', 'Basic', 'Automatic key lock', 0x0E40,
          'Locks the keypad after a short time without a key press, so settings are not changed '
          'by accident.'),
    _choice('vox', 'Scan and receive', 'VOX', 0x0E2C, ['Off'] + [str(n) for n in range(1, 11)],
            'Transmits by itself when you speak, without pressing PTT. 1 is the most sensitive. '
            'Off is safest: VOX can put the radio on the air by accident.'),
    _bool('dual_watch', 'Scan and receive', 'Dual watch', 0x0E2F,
          'Listens to both the A and B channels and switches to whichever has a signal.'),
    _choice('scan_resume', 'Scan and receive', 'Scan resume', 0x0E3A,
            ['Time (TO)', 'Carrier (CO)', 'Search (SE)'],
            'What scanning does after it stops on a signal: Time waits a few seconds and moves '
            'on, Carrier waits until the signal ends, Search stops scanning.', mask=0x03),
    _bool('ste', 'Scan and receive', 'Squelch tail elimination', 0x0E4B,
          'Removes the short burst of noise at the end of a transmission. It works only when '
          'the other radio or repeater uses it too.'),
    _choice('display_a', 'Display', 'Display mode A', 0x0E3D, DISPLAY_CHOICES,
            'What the top line shows: the channel number, its name or its frequency.'),
    _choice('display_b', 'Display', 'Display mode B', 0x0E3E, DISPLAY_CHOICES,
            'What the bottom line shows: the channel number, its name or its frequency.'),
    _choice('led_standby', 'Display', 'Standby light color', 0x0E45, LED_CHOICES,
            'Screen light color while the radio is idle.'),
    _choice('led_rx', 'Display', 'Receive light color', 0x0E46, LED_CHOICES,
            'Screen light color while a signal is received.'),
    _choice('led_tx', 'Display', 'Transmit light color', 0x0E47, LED_CHOICES,
            'Screen light color while transmitting.'),
    _choice('power_on_display', 'Display', 'Power-on display', 0x0E4E, ['Full', 'Message'],
            'What the radio shows while it starts: a full screen test, or your power-on message.'),
    _text('power_on_line1', 'Display', 'Power-on message line 1', 0x1828,
          'First line of the power-on message. Up to 7 letters, digits, spaces or symbols.'),
    _text('power_on_line2', 'Display', 'Power-on message line 2', 0x182F,
          'Second line of the power-on message. Up to 7 letters, digits, spaces or symbols.'),
)

SETTINGS_BY_KEY = {s['key']: s for s in SETTINGS}


class SettingsError(ValueError):
    """A change the radio settings cannot take; the message is shown to the owner."""


def block_offset(address):
    """Return the image offset of the 16-byte block at radio `address`."""
    if address < 0x1800:
        return address + 8
    return address - 0x1EC0 + 0x1808


def _check_image(image):
    if len(image) not in (IMAGE_SIZE, LEGACY_IMAGE_SIZE):
        raise ValueError('A UV-82 image is 0x%X or 0x%X bytes, not 0x%X.'
                         % (IMAGE_SIZE, LEGACY_IMAGE_SIZE, len(image)))


def _text_of(data):
    chars = [' ' if b in (0x00, 0xFF) else (chr(b) if 0x20 <= b <= 0x7E else '?') for b in data]
    return ''.join(chars).rstrip(' ')


def _decode_one(setting, image):
    entry = {k: setting[k] for k in ('key', 'group', 'label', 'help', 'kind')}
    offset = setting['offset']
    if setting['kind'] == 'text':
        entry['value'] = _text_of(image[offset:offset + TEXT_LENGTH])
        entry['raw'] = None
        entry['max_length'] = TEXT_LENGTH
        return entry
    if setting['kind'] == 'bool':
        number = image[offset]
        known = number in (0, 1)
        value = bool(number) if known else None
    else:
        number = image[offset] & setting['mask']
        known = number < len(setting['choices'])
        value = setting['choices'][number] if known else None
    entry['value'] = value
    entry['raw'] = None if known else '0x%02X' % number
    if setting['kind'] == 'choice':
        entry['choices'] = list(setting['choices'])
    return entry


def decode(image):
    """Return one dict per SETTINGS entry, in order, decoded from a UV-82 image.

    Each dict has key, group, label, help, kind, value and raw, plus choices
    (choice settings) or max_length 7 (text settings). Raises ValueError when
    the image is neither IMAGE_SIZE nor LEGACY_IMAGE_SIZE bytes."""
    _check_image(image)
    return [_decode_one(setting, image) for setting in SETTINGS]


def _clean_text(value):
    """Return the text to store, or None when the value cannot be stored."""
    if not isinstance(value, str):
        return None
    text = value.strip(' ').upper()
    if len(text) > TEXT_LENGTH or any(c not in NAME_CHARACTERS for c in text):
        return None
    return text


def _check_value(setting, value):
    label = setting['label']
    if setting['kind'] == 'choice':
        if not isinstance(value, str) or value not in setting['choices']:
            raise SettingsError('Choose a value for %s from the list.' % label)
    elif setting['kind'] == 'bool':
        if not isinstance(value, bool):
            raise SettingsError('%s must be on or off.' % label)
    elif _clean_text(value) is None:
        raise SettingsError('%s can have up to 7 letters, digits, spaces or these symbols: '
                            '!@#$%%^&*()+-=[]:";\'<>?,./' % label)


def _check_changes(changes):
    if not isinstance(changes, dict) or not changes:
        raise SettingsError('Choose at least one setting to change.')
    for key in changes:
        if key not in SETTINGS_BY_KEY:
            raise SettingsError('Unknown setting: %s.' % key)
    for setting in SETTINGS:
        if setting['key'] in changes:
            _check_value(setting, changes[setting['key']])


def _store(setting, value, image):
    offset = setting['offset']
    if setting['kind'] == 'text':
        data = _clean_text(value).encode('ascii').ljust(TEXT_LENGTH, b'\xff')
        image[offset:offset + TEXT_LENGTH] = data
    elif setting['kind'] == 'bool':
        image[offset] = 1 if value else 0
    else:
        mask = setting['mask']
        image[offset] = (image[offset] & ~mask & 0xFF) | setting['choices'].index(value)


def apply(image, changes):
    """Return a new image with each change in `changes` (key to value) written.

    Only the bytes (or bits) of the changed settings differ from `image`, which
    is never modified. Raises SettingsError with the owner's sentence, and
    ValueError when the image size is wrong."""
    _check_image(image)
    _check_changes(changes)
    new = bytearray(image)
    for setting in SETTINGS:
        if setting['key'] in changes:
            _store(setting, changes[setting['key']], new)
    return bytes(new)


def changed_keys(before, after):
    """Return the keys whose decoded value differs between two images, in SETTINGS order."""
    pairs = zip(decode(before), decode(after))
    return [old['key'] for old, new in pairs if old['value'] != new['value']]
