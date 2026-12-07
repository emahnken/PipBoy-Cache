# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Checks for the fieldcache-handheld UV-82 service (runs against the simulated radio, no pyserial needed).
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib import error, request

spec = importlib.util.spec_from_file_location('fieldcache_handheld', Path(__file__).resolve().parents[1] / 'app/fieldcache_handheld.py')
hh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hh)
hh.log.disabled = True

NOBODY = 'http://127.0.0.1:9'  # no PortaPack or mesh service here
NONE_MSG = 'No programming cable was found. Plug in the cable, or choose its port under Programming cable.'
MANY_MSG = 'More than one programming cable is plugged in. Choose one under Programming cable.'


def bcd(units):
    digits = '%08d' % units
    return bytes(int(digits[i:i + 2], 16) for i in (6, 4, 2, 0))


def record(rx, tx, rx_tone=0, tx_tone=0, low=0, wide=1, scan=1, bcl=0, rx_raw=None, tx_raw=None):
    rx_bytes = rx_raw if rx_raw is not None else bcd(rx)
    tx_bytes = tx_raw if tx_raw is not None else (b'\xff' * 4 if tx is None else bcd(tx))
    return (rx_bytes + tx_bytes + rx_tone.to_bytes(2, 'little') + tx_tone.to_bytes(2, 'little')
            + bytes([0, 0, low, (wide << 6) | (bcl << 3) | (scan << 2)]))


def image_with(channels, names=None, firmware=b'BF82S01', extra=None, size=None):
    image = bytearray(b'\xff' * (size or hh.IMAGE_SIZE))
    image[0:8] = bytes.fromhex('AA307604000520DD')
    for loc, rec in channels.items():
        image[8 + 16 * loc:24 + 16 * loc] = rec
    for loc, name in (names or {}).items():
        image[0x1008 + 16 * loc:0x1008 + 16 * loc + 7] = (name + b'\xff' * 7)[:7]
    image[0x1838:0x1838 + len(firmware)] = firmware
    for offset, data in (extra or {}).items():
        image[offset:offset + len(data)] = data
    return bytes(image)


# Radio 0x1FCF (image 0x1917) is not FF on a radio that reads 0x1FC0 whole without dropping a byte.
WHOLE = {0x1908: bytes(range(0x30, 0x70))}


def settings_of(image):
    return {(s['group'], s['name']): s['value'] for s in hh.decode_image(image)['settings']}


def dcs(code, reverse=False):
    return hh.DTCS_CODES.index(code) + (106 if reverse else 1)


def one(rec, name=b'', **kw):
    decoded = hh.decode_image(image_with({0: rec}, {0: name}, **kw))
    return decoded['channels'][0]


class AllowlistTests(unittest.TestCase):
    def test_allowed(self):
        for data in [bytes([b]) for b in hh.MAGIC_UV82] + [b'\x02', b'\x06', b'S\x1e\x80\x40', b'S\x1e\xc0\x40',
                                                            b'S\x00\x00\x40', b'S\x17\xc0\x40', b'S\x1f\xc0\x40',
                                                            b'S\x1f\x00\x40', b'S\x1f\x80\x40', b'S\x1f\xc0\x10',
                                                            b'S\x1f\xd0\x10', b'S\x1f\xf0\x10']:
            with self.subTest(data=data):
                self.assertEqual(hh.check_outgoing(data), data)

    def test_refused(self):
        for data in [b'X', b'X\x00\x00\x40', b'S\x18\x00\x40', b'S\x00\x00\x10', b'S\x00\x01\x40', b'S\x1e\x80\x40\x06',
                     b'', b'\x02\x06', b'\x07', b'\x00', b'\x50\xbb', b'S\x00\x00', 'S', None, 6, b'S\x1f\x00\x10',
                     b'S\x1e\xc0\x10', b'S\x1f\xe0\x40', b'S\x1f\xc0\x20', b'X\x1f\xc0\x10', b'S\x20\x00\x40']:
            with self.subTest(data=data):
                with self.assertRaises(hh.ForbiddenBytes):
                    hh.check_outgoing(data)

    def test_constants(self):
        self.assertEqual(len(hh.READ_ADDRESSES), 102)
        self.assertEqual(hh.READ_ADDRESSES[:4], (0x1E80, 0x1EC0, 0x1FC0, 0x0000))
        self.assertEqual(hh.READ_ADDRESSES[-4:], (0x17C0, 0x1F00, 0x1F40, 0x1F80))
        self.assertEqual(hh.SMALL_READ_ADDRESSES, (0x1FC0, 0x1FD0, 0x1FE0, 0x1FF0))
        self.assertEqual((hh.IMAGE_SIZE, hh.LEGACY_IMAGE_SIZE), (0x1948, 0x1848))
        self.assertEqual(len(hh.DTCS_CODES), 105)
        self.assertEqual(list(hh.DTCS_CODES), sorted(hh.DTCS_CODES))
        self.assertNotIn(0x58, [hh.ACK, 0x02])


class BrokenRadio(hh.SimulatedUV82):
    """The simulator with one fault: silent, refusing, a bad ident, or a bad header/short block at one address."""

    def __init__(self, fault, addr=None, size=0x40):
        super().__init__()
        self.fault, self.addr, self.size = fault, addr, size
        if size == 0x10:
            self.memory[0x1FCF] = 0xFF  # so the download goes on to the 16-byte reads

    def _reply(self, data):
        if self.fault == 'silent':
            return
        if self.fault == 'refuse' and self.state == 'start':
            return
        if self.fault == 'ident' and self.state == 'ident':
            data = bytes.fromhex('AA0102DD')
        if self.state == 'request' and data[:1] == b'\x58' and (data[1] << 8 | data[2]) == self.addr \
                and data[3] == self.size:
            if self.fault == 'header':
                data = b'\x58\x00\x00' + data[3:]
            elif self.fault == 'short':
                data = data[:9]
        super()._reply(data)


class DroppingRadio(hh.SimulatedUV82):
    """A radio that drops byte 3 when 0x1FC0 is read as one 64-byte block (byte 15 then reads FF)."""

    def _reply(self, data):
        if self.state == 'request' and data[:4] == b'\x58\x1f\xc0\x40':
            block = bytearray(data[4:7] + data[8:] + b'\x00')
            block[15] = 0xFF
            data = data[:4] + bytes(block)
        super()._reply(data)


def requests_of(radio):
    return [(w[1] << 8 | w[2], w[3]) for w in radio.writes if len(w) == 4]


class DownloadTests(unittest.TestCase):
    def test_whole_block_download(self):
        image = image_with({4: record(14652000, None)}, {4: b'SIMPLEX'}, extra=WHOLE)
        radio = hh.SimulatedUV82(image)
        sleeps, progress = [], []
        got = hh.download_image(radio, progress=lambda d, t: progress.append((d, t)), sleep=sleeps.append)
        self.assertEqual(got, image)
        self.assertEqual(len(got), hh.IMAGE_SIZE)
        self.assertEqual(progress, [(n, 102) for n in range(1, 103)])
        self.assertEqual(sleeps[:7], [0.01] * 7)
        self.assertEqual(sleeps.count(0.05), 102)
        for data in radio.writes:
            hh.check_outgoing(data)
            self.assertNotEqual(data[:1], b'\x58')
        self.assertEqual(radio.writes[:7], [bytes([b]) for b in hh.MAGIC_UV82])
        self.assertEqual(requests_of(radio), [(addr, 0x40) for addr in hh.READ_ADDRESSES])
        self.assertEqual(radio.writes.count(b'\x06'), 103)

    def test_dropped_byte(self):
        image = image_with({4: record(14652000, None)}, extra={0x1908: bytes(range(0x30, 0x3F)) + b'\xff'
                                                                      + bytes(range(0x40, 0x70))})
        radio = DroppingRadio(image)
        progress = []
        got = hh.download_image(radio, progress=lambda d, t: progress.append((d, t)), sleep=lambda s: None)
        self.assertEqual(got, image)
        self.assertEqual(requests_of(radio), [(addr, 0x40) for addr in hh.READ_ADDRESSES]
                         + [(addr, 0x10) for addr in hh.SMALL_READ_ADDRESSES])
        self.assertEqual(progress, [(1, 102), (2, 102), (3, 102)] + [(n, 106) for n in range(4, 107)])
        for data in radio.writes:
            hh.check_outgoing(data)

    def test_simulator_download(self):
        # The simulator's radio 0x1FCF is not FF (docs/handheld.md), so it reads the 102-block way.
        radio = hh.SimulatedUV82()
        progress = []
        image = hh.download_image(radio, progress=lambda d, t: progress.append((d, t)), sleep=lambda s: None)
        self.assertEqual(image, hh.seed_image())
        self.assertEqual(image[0x1912:0x1918], bytes.fromhex('000E0F101115'))
        self.assertEqual(progress[-1], (102, 102))
        self.assertEqual(requests_of(radio), [(addr, 0x40) for addr in hh.READ_ADDRESSES])
        for data in radio.writes:
            hh.check_outgoing(data)
            self.assertNotEqual(data[:1], b'\x58')

    def test_legacy_simulator(self):
        image = image_with({4: record(14652000, None)}, size=hh.LEGACY_IMAGE_SIZE)
        got = hh.download_image(hh.SimulatedUV82(image), sleep=lambda s: None)
        self.assertEqual(got[:hh.LEGACY_IMAGE_SIZE], image)
        self.assertEqual(got[hh.LEGACY_IMAGE_SIZE:], b'\xff' * 0x100)

    def test_twelve_byte_ident(self):
        radio = hh.SimulatedUV82()
        radio.ident = bytes.fromhex('AA0102300376040400 0520DD'.replace(' ', ''))
        image = hh.download_image(radio, sleep=lambda s: None)
        self.assertEqual(image[:8], bytes.fromhex('AA307604000520DD'))
        self.assertEqual(image[8:], hh.seed_image()[8:])

    def test_failures(self):
        cases = [
            (BrokenRadio('silent'), hh.NO_ANSWER),
            (BrokenRadio('ident'), hh.UNKNOWN_IDENT),
            (BrokenRadio('refuse'), hh.REFUSED),
            (BrokenRadio('header', 0x1EC0), 'The radio sent an unexpected reply at address 0x1EC0. Try again.'),
            (BrokenRadio('short', 0x0040), 'The radio sent an unexpected reply at address 0x0040. Try again.'),
            (BrokenRadio('header', 0x0A40), 'The radio sent an unexpected reply at address 0x0A40. Try again.'),
            (BrokenRadio('header', 0x1F80), 'The radio sent an unexpected reply at address 0x1F80. Try again.'),
            (BrokenRadio('short', 0x1FC0), 'The radio sent an unexpected reply at address 0x1FC0. Try again.'),
            (BrokenRadio('short', 0x1FD0, 0x10), 'The radio sent an unexpected reply at address 0x1FD0. Try again.'),
            (BrokenRadio('header', 0x1FF0, 0x10), 'The radio sent an unexpected reply at address 0x1FF0. Try again.'),
        ]
        for radio, sentence in cases:
            with self.subTest(fault=radio.fault, addr=radio.addr):
                with self.assertRaises(hh.CloneError) as ctx:
                    hh.download_image(radio, sleep=lambda s: None)
                self.assertEqual(str(ctx.exception), sentence)
                self.assertFalse(any(w[:1] == b'\x58' for w in radio.writes))
        self.assertTrue(hh.NO_ANSWER.startswith('The radio did not answer.'))


class DecodeTests(unittest.TestCase):
    def test_seed(self):
        decoded = hh.decode_image(hh.seed_image())
        self.assertEqual(decoded['firmware'], 'N82-2')
        self.assertTrue(decoded['known_model'])
        self.assertIsNone(decoded['warning'])
        self.assertEqual(decoded['unreadable'], [])
        self.assertEqual([(c['location'], c['name']) for c in decoded['channels']],
                         [(0, 'W7TST'), (1, 'NOAA1'), (2, 'UHF RPT'), (3, 'DCS'), (5, 'XBAND')])

    def test_tone(self):
        c = one(record(14694000, 14634000, tx_tone=1000), b'RPT')
        self.assertEqual((c['rx_mhz'], c['tx_mhz'], c['duplex'], c['offset_mhz']),
                         ('146.940000', '146.340000', '-', '0.600000'))
        self.assertEqual((c['tone_mode'], c['rtone'], c['ctone'], c['cross_mode']), ('Tone', 100.0, None, ''))
        self.assertEqual((c['power'], c['watts'], c['mode'], c['scan'], c['bcl']), ('High', 4.0, 'FM', True, False))
        self.assertEqual(c['dtcs_polarity'], 'NN')
        self.assertEqual(c['notes'], [])

    def test_tsql(self):
        c = one(record(44410000, 44910000, rx_tone=1273, tx_tone=1273, low=1, wide=0, bcl=1))
        self.assertEqual((c['duplex'], c['offset_mhz']), ('+', '5.000000'))
        self.assertEqual((c['tone_mode'], c['rtone'], c['ctone']), ('TSQL', 127.3, 127.3))
        self.assertEqual((c['power'], c['watts'], c['mode'], c['bcl']), ('Low', 1.0, 'NFM', True))

    def test_dtcs(self):
        c = one(record(44600000, 44600000, rx_tone=dcs(23), tx_tone=dcs(23)))
        self.assertEqual((c['duplex'], c['offset_mhz'], c['tone_mode']), ('', '0.000000', 'DTCS'))
        self.assertEqual((c['dtcs'], c['rx_dtcs'], c['dtcs_polarity']), (23, 23, 'NN'))

    def test_cross(self):
        cases = [
            (dict(rx_tone=dcs(754, True)), '->DTCS', dict(rx_dtcs=754, dtcs_polarity='NR')),
            (dict(rx_tone=dcs(25, True), tx_tone=885), 'Tone->DTCS', dict(rtone=88.5, rx_dtcs=25, dtcs_polarity='NR')),
            (dict(rx_tone=dcs(754), tx_tone=dcs(23, True)), 'DTCS->DTCS', dict(dtcs=23, rx_dtcs=754, dtcs_polarity='RN')),
            (dict(rx_tone=1273, tx_tone=1000), 'Tone->Tone', dict(rtone=100.0, ctone=127.3)),
            (dict(rx_tone=885), '->Tone', dict(ctone=88.5, rtone=None)),
            (dict(tx_tone=dcs(23)), 'DTCS->', dict(dtcs=23, rx_dtcs=None)),
        ]
        for tones, cross, fields in cases:
            with self.subTest(cross=cross):
                c = one(record(14600000, 14660000, **tones))
                self.assertEqual((c['tone_mode'], c['cross_mode']), ('Cross', cross))
                for key, value in fields.items():
                    self.assertEqual(c[key], value, key)

    def test_split_and_off(self):
        c = one(record(14550000, 43500000))
        self.assertEqual((c['duplex'], c['offset_mhz'], c['tx_mhz']), ('split', '435.000000', '435.000000'))
        for tx_raw in (b'\xff' * 4, b'\x00' * 4, b'\x00\x0a\x60\x14'):
            with self.subTest(tx=tx_raw.hex()):
                c = one(record(16255000, None, tx_raw=tx_raw))
                self.assertEqual((c['duplex'], c['tx_mhz'], c['offset_mhz']), ('off', None, '0.000000'))
        c = one(record(14600000, 7600000))
        self.assertEqual((c['duplex'], c['offset_mhz']), ('-', '70.000000'))

    def test_empty_and_unreadable(self):
        image = image_with({0: b'\xff' + bytes(range(15)), 1: record(0, 0, rx_raw=b'\x0a\x00\x60\x14'),
                            2: record(14652000, 14652000), 127: record(43350000, 43350000)}, {127: b'LAST'})
        decoded = hh.decode_image(image)
        self.assertEqual([c['location'] for c in decoded['channels']], [2, 127])
        self.assertEqual(decoded['unreadable'], [1])
        self.assertEqual(decoded['channels'][1]['name'], 'LAST')

    def test_bad_tone_and_power(self):
        c = one(record(14500000, 14500000, tx_tone=300, rx_tone=211, low=2))
        self.assertEqual(c['tone_mode'], '')
        self.assertEqual(c['notes'], ['Unknown tone value 0x00D3.', 'Unknown tone value 0x012C.'])
        self.assertEqual((c['power'], c['watts']), ('Unknown', None))
        self.assertEqual(one(record(14500000, 14500000, tx_tone=0xFFFF))['tone_mode'], '')

    def test_names(self):
        for raw, name in ((b'NOAA\x00\x00\x00', 'NOAA'), (b'A\x01B', 'A?B'), (b' X Y', ' X Y'), (b'\xe9ABCDEF', '?ABCDEF'),
                          (b'', '')):
            with self.subTest(raw=raw):
                self.assertEqual(one(record(14652000, None), raw)['name'], name)

    def test_firmware(self):
        self.assertEqual(hh.decode_image(image_with({}, firmware=b'BF82S01 \xff'))['firmware'], 'BF82S01')
        other = hh.decode_image(image_with({}, firmware=b'HN5RV01'))
        self.assertFalse(other['known_model'])
        self.assertEqual(other['warning'], 'This radio reported firmware HN5RV01, which is not a known UV-82 version. '
                                           'Check the channels against the radio before relying on them.')
        self.assertIn('(none)', hh.decode_image(image_with({}, firmware=b''))['warning'])

    def test_wrong_length(self):
        for data in (b'', hh.seed_image()[:-1], hh.seed_image() + b'\x00', hh.seed_image()[:0x1808],
                     hh.seed_image()[:hh.LEGACY_IMAGE_SIZE + 1]):
            with self.assertRaises(ValueError):
                hh.decode_image(data)

    def test_legacy_image(self):
        full = hh.decode_image(hh.seed_image())
        legacy = hh.decode_image(hh.seed_image()[:hh.LEGACY_IMAGE_SIZE])
        self.assertTrue(full['complete'])
        self.assertFalse(legacy['complete'])
        self.assertEqual(legacy['channels'], full['channels'])
        self.assertEqual(legacy['firmware'], 'N82-2')
        self.assertEqual(legacy['settings'], [s for s in full['settings']
                                              if s['group'] not in ('Band limits', 'Squelch thresholds')])


def vfo(side, *values):
    names = ('frequency', 'shift', 'offset', 'receive tone', 'transmit tone', 'power', 'bandwidth', 'step')
    return [('Work mode', 'VFO %s %s' % (side, name), value) for name, value in zip(names, values)]


SEED_SETTINGS = [
    ('Basic', 'Squelch level', '3'), ('Basic', 'Battery saver', '1:3'), ('Basic', 'Backlight timeout', '5'),
    ('Basic', 'Beep', 'On'), ('Basic', 'Timeout timer', '60 sec'), ('Basic', 'Voice prompts', 'English'),
    ('Basic', 'Roger beep (transmit)', 'Off'), ('Basic', 'Roger beep (receive)', 'Off'),
    ('Basic', 'Automatic key lock', 'Off'), ('Basic', 'Keypad lock', 'Off'),
    ('Scan and receive', 'VOX sensitivity', 'Off'), ('Scan and receive', 'Dual watch', 'Off'),
    ('Scan and receive', 'Dual watch transmit priority', 'Off'), ('Scan and receive', 'Scan resume', 'TO'),
    ('Scan and receive', 'Busy channel lockout', 'Off'), ('Scan and receive', 'Squelch tail elimination', 'On'),
    ('Scan and receive', 'Repeater squelch tail elimination', '5'), ('Scan and receive', 'Repeater tail delay', 'Off'),
    ('Scan and receive', 'Alarm mode', 'Site'),
    ('Display', 'Display mode A', 'Name'), ('Display', 'Display mode B', 'Name'), ('Display', 'Standby LED', 'Purple'),
    ('Display', 'Receive LED', 'Blue'), ('Display', 'Transmit LED', 'Orange'), ('Display', 'Power-on display', 'Message'),
    ('Display', 'Power-on message', 'FIELD / CACHE'), ('Display', 'Factory message', 'SIM0001'),
    ('Work mode', 'Active display', 'B'), ('Work mode', 'Work mode', 'Channel'), ('Work mode', 'Channel A', '0'),
    ('Work mode', 'Channel B', '2'),
] + vfo('A', '146.520000 MHz', '-', '0.600 MHz', 'Off', '100.0 Hz', 'High', 'Wide', '25.0 kHz') \
  + vfo('B', '446.000000 MHz', 'Off', '0.000 MHz', 'Off', 'Off', 'Low', 'Narrow', '12.5 kHz') + [
    ('Work mode', 'FM radio preset', '92.3 MHz'),
    ('DTMF', 'PTT-ID', 'Off'), ('DTMF', 'PTT-ID delay', '5'), ('DTMF', 'ANI code', '80808'), ('DTMF', 'ANI ID', 'EOT'),
    ('DTMF', 'Alarm code', '119'), ('DTMF', 'DTMF sidetone', 'DT+ANI'), ('DTMF', 'DTMF speed (on)', '80 ms'),
    ('DTMF', 'DTMF speed (off)', '80 ms'), ('DTMF', 'PTT-ID code 1', '20202'), ('DTMF', 'PTT-ID code 2', '11111'),
    ('Band limits', 'VHF transmit', 'On'), ('Band limits', 'VHF range', '136-174 MHz'),
    ('Band limits', 'UHF transmit', 'On'), ('Band limits', 'UHF range', '400-520 MHz'),
    ('Squelch thresholds', 'VHF squelch levels', '0, 22, 23, 24, 25, 26, 27, 28, 29, 30'),
    ('Squelch thresholds', 'UHF squelch levels', '0, 17, 18, 19, 20, 21, 22, 23, 24, 25'),
]


class SettingsTests(unittest.TestCase):
    def test_seed(self):
        settings = hh.decode_image(hh.seed_image())['settings']
        self.assertEqual([(s['group'], s['name'], s['value']) for s in settings], SEED_SETTINGS)
        self.assertTrue(all(isinstance(s['value'], str) for s in settings))

    def test_blank(self):
        s = settings_of(image_with({}))
        expect = {('Basic', 'Squelch level'): '255', ('Basic', 'Battery saver'): 'Unknown (0xFF)',
                  ('Basic', 'Beep'): 'Unknown (0xFF)', ('Basic', 'Timeout timer'): 'Unknown (0xFF)',
                  ('Scan and receive', 'Scan resume'): 'Unknown (0x03)', ('Display', 'Power-on message'): '(none)',
                  ('Work mode', 'Active display'): 'B', ('Work mode', 'Channel A'): '127',
                  ('Work mode', 'VFO A frequency'): 'Unknown', ('Work mode', 'VFO A shift'): 'Unknown (0x03)',
                  ('Work mode', 'VFO A offset'): 'Unknown', ('Work mode', 'VFO B receive tone'): 'Off',
                  ('Work mode', 'VFO B power'): 'Low', ('Work mode', 'VFO B step'): '50.0 kHz',
                  ('Work mode', 'FM radio preset'): '(none)', ('DTMF', 'ANI code'): '(none)',
                  ('DTMF', 'ANI ID'): 'Both', ('DTMF', 'DTMF speed (on)'): 'Unknown (0xFF)',
                  ('Band limits', 'VHF range'): 'Unknown',
                  ('Squelch thresholds', 'UHF squelch levels'): ', '.join(['255'] * 10)}
        for key, value in expect.items():
            self.assertEqual(s[key], value, key)
        self.assertFalse([key for key in s if key[1].startswith('PTT-ID code')])

    def test_values(self):
        extra = {
            0x0E28: bytes([9, 0, 0, 4, 11, 0, 0, 0, 3, 40, 0, 0, 0, 0, 3]),  # 0x0E28-0x0E36
            0x0E3A: bytes([0x05, 3, 7, 3, 2]),  # scan resume CO, PTT-ID Both, delay 7, display A/B
            0x0E45: bytes([4, 1, 3, 3]),  # LEDs, alarm mode
            0x0E4C: bytes([10, 11]),
            0x0E50: bytes([3]),
            0x0E7E: b'\x85\x7f',
            0x0F10: bytes([1, 4, 6, 0x0A, 0, 0, 0, 0, 0, 5, 0, 0, 0, 0]) + (106).to_bytes(2, 'little')
                    + (300).to_bytes(2, 'little') + bytes.fromhex('00 FF 30 00 70 40'),
            0x0F30: bytes([4, 4, 6, 1, 2, 5, 0, 0, 1, 2, 3, 4, 5, 6, 0xFF, 0xFF]) + (105).to_bytes(2, 'little')
                    + bytes.fromhex('01 FF 10 00 20 80'),
            0x0F56: b'\x00\x00',
            0x0C92: b'\x0e\x0c\x10',
            0x0CB2: b'\x0a\x0b\x11\x1e\x1f',
            0x0CB7: b'\x02\xff\xff\xc8\xc4',
            0x0B08: b'\x0b\x0c\x01\x1f\x05',
            0x0B28: b'\x12\x05\xff\xff\xff',
            0x0BE8: b'\x09\x09\xff\xff\xff',
            0x1818: b'\xff' * 7 + b'ABC\x00   ',
            0x1828: b' HI\x01   ' + b'\xff' * 7,
            0x18A8: bytes(range(10)),
            0x1908: bytes.fromhex('02 01 3A 01 74 00 04 20 04 50'),
        }
        s = settings_of(image_with({}, extra=extra))
        expect = {
            'Squelch level': '9', 'Battery saver': '1:4', 'Backlight timeout': '0', 'Beep': 'Unknown (0x03)',
            'Timeout timer': 'Off', 'Voice prompts': 'Unknown (0x03)', 'Roger beep (receive)': 'Unknown (0x03)',
            'VOX sensitivity': 'Unknown (0x0B)', 'Dual watch': 'Off', 'Scan resume': 'CO', 'PTT-ID': 'Both',
            'PTT-ID delay': '7', 'Display mode A': 'Unknown (0x03)', 'Display mode B': 'Frequency',
            'Standby LED': 'Unknown (0x04)', 'Receive LED': 'Blue', 'Transmit LED': 'Purple',
            'Alarm mode': 'Unknown (0x03)', 'Repeater squelch tail elimination': '10',
            'Repeater tail delay': 'Unknown (0x0B)', 'Channel A': '5', 'Channel B': '127',
            'VFO A frequency': 'Unknown', 'VFO A shift': 'Unknown (0x03)', 'VFO A offset': '50.000 MHz',
            'VFO A receive tone': 'D023R', 'VFO A transmit tone': 'Unknown (0x012C)', 'VFO A power': 'High',
            'VFO A bandwidth': 'Narrow', 'VFO A step': '50.0 kHz',
            'VFO B frequency': '446.125000 MHz', 'VFO B shift': '+', 'VFO B offset': '123.456 MHz',
            'VFO B receive tone': 'Off', 'VFO B transmit tone': 'D754N', 'VFO B power': 'Low',
            'VFO B bandwidth': 'Wide', 'VFO B step': '6.25 kHz', 'FM radio preset': '(none)',
            'Alarm code': 'B#D', 'ANI code': ' *??', 'ANI ID': 'EOT', 'DTMF speed (on)': 'Unknown (0xC8)',
            'DTMF speed (off)': 'Unknown (0xC4)', 'PTT-ID code 1': '*#1', 'PTT-ID code 3': '?5',
            'PTT-ID code 15': '99', 'Power-on message': 'HI?', 'Factory message': 'ABC',
            'VHF transmit': 'Unknown (0x02)', 'VHF range': 'Unknown', 'UHF transmit': 'Off',
            'UHF range': '420-450 MHz', 'VHF squelch levels': '0, 1, 2, 3, 4, 5, 6, 7, 8, 9',
        }
        by_name = {name: value for (group, name), value in s.items()}
        for name, value in expect.items():
            self.assertEqual(by_name[name], value, name)
        self.assertEqual([name for group, name in s if name.startswith('PTT-ID code')],
                         ['PTT-ID code 1', 'PTT-ID code 3', 'PTT-ID code 15'])

    def test_edges(self):
        cases = [
            ({0x0E31: b'\x00'}, ('Basic', 'Timeout timer'), '15 sec'),
            ({0x0E31: b'\x27'}, ('Basic', 'Timeout timer'), '600 sec'),
            ({0x0E31: b'\x29'}, ('Basic', 'Timeout timer'), 'Unknown (0x29)'),
            ({0x0CBA: b'\xc3'}, ('DTMF', 'DTMF speed (on)'), '2000 ms'),
            ({0x0F56: b'\x04\x38'}, ('Work mode', 'FM radio preset'), '108.0 MHz'),
            ({0x1828: b'\xff' * 7 + b'LINE2  '}, ('Display', 'Power-on message'), 'LINE2'),
            ({0x0F1E: b'\xd3\x00'}, ('Work mode', 'VFO A receive tone'), 'Unknown (0x00D3)'),
            ({0x0F20: b'\x85\x05'},('Work mode', 'VFO A transmit tone'), '141.3 Hz'),
        ]
        for extra, key, value in cases:
            with self.subTest(key=key, value=value):
                self.assertEqual(settings_of(image_with({}, extra=extra))[key], value)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dev = Path(self.tmp.name) / 'dev'
        self.dev.mkdir()
        self.service = hh.HandheldService(self.tmp.name, simulate=True, sim_delay=0, dev_root=str(self.dev),
                                          sys_root=str(Path(self.tmp.name) / 'sys'), sigint_url=NOBODY,
                                          mesh_url=NOBODY)
        self.server = hh.make_server(self.service, '127.0.0.1', 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = request.Request('http://127.0.0.1:%d/api/handheld%s' % (self.port, path), data=data, method=method,
                              headers={'Content-Type': 'application/json'})
        try:
            with request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read().decode())
        except error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def wait_job(self):
        for _ in range(200):
            job = self.call('GET', '/job')[1]['job']
            if job and job['state'] != 'running':
                return job
            time.sleep(0.05)
        self.fail('the download did not finish')

    def test_status(self):
        status, s = self.call('GET', '/status')
        self.assertEqual(status, 200)
        self.assertEqual(s, {'serial_port': 'auto', 'device': 'simulated', 'simulate': True, 'radio': 'uv82',
                             'license': 'none', 'radios': [{'id': 'uv82', 'label': 'Baofeng UV-82'},
                                                           {'id': 'dm32', 'label': 'Baofeng DM-32UV'}],
                             'job': None, 'backups': 0,
                             'devices': [], 'auto_device': None, 'auto_problem': NONE_MSG})
        # In simulate mode the device list is still the real one.
        (self.dev / 'ttyUSB0').write_text('')
        s = self.call('GET', '/status')[1]
        self.assertEqual(([d['path'] for d in s['devices']], s['device']), (['/dev/ttyUSB0'], 'simulated'))
        folder = Path(self.tmp.name) / 'handheld'
        if os.name == 'posix':
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)

    def test_download_and_backups(self):
        status, r = self.call('POST', '/download', {})
        self.assertEqual(status, 202)
        self.assertIn(r['job']['state'], ('running', 'done'))
        job = self.wait_job()
        # The simulator's radio 0x1FCF is not FF, so the job is the 102 64-byte reads.
        self.assertEqual((job['state'], job['done'], job['total'], job['error']), ('done', 102, 102, None))
        bid = job['backup_id']
        folder = Path(self.tmp.name) / 'handheld' / 'backups'
        self.assertEqual((folder / (bid + '.img')).read_bytes(), hh.seed_image())
        backups = self.call('GET', '/backups')[1]['backups']
        self.assertEqual(len(backups), 1)
        meta = backups[0]
        self.assertEqual((meta['id'], meta['radio'], meta['label'], meta['firmware'], meta['known_model'],
                          meta['channel_count'], meta['size'], meta['complete']),
                         (bid, 'uv82', 'Baofeng UV-82', 'N82-2', True, 5, 0x1948, True))
        status, s = self.call('GET', '/backups/settings?id=' + bid)
        self.assertEqual(status, 200)
        self.assertEqual((s['backup']['id'], s['complete'], s['note']), (bid, True, None))
        self.assertEqual([(x['group'], x['name'], x['value']) for x in s['settings']], SEED_SETTINGS)
        status, c = self.call('GET', '/backups/channels?id=' + bid)
        self.assertEqual(status, 200)
        self.assertEqual([x['name'] for x in c['channels']], ['W7TST', 'NOAA1', 'UHF RPT', 'DCS', 'XBAND'])
        self.assertEqual((c['unreadable'], c['warning'], c['backup']['id']), ([], None, bid))

        self.call('POST', '/download', {})
        second = self.wait_job()['backup_id']
        self.assertNotEqual(second, bid)
        self.assertEqual([b['id'] for b in self.call('GET', '/backups')[1]['backups']], [second, bid])
        self.assertEqual(self.call('GET', '/status')[1]['backups'], 2)

        self.assertEqual(self.call('POST', '/backups/delete', {'id': bid}), (200, {'deleted': bid}))
        self.assertEqual(self.call('POST', '/backups/delete', {'id': bid}), (404, {'error': 'That backup was not found.'}))
        self.assertFalse(list(folder.glob(bid + '*')))

    def test_legacy_backup(self):
        # A backup and meta file written before phase 5a.2: 0x1848 bytes and no "complete" in the meta.
        folder = Path(self.tmp.name) / 'handheld' / 'backups'
        lid = '20260101-000000'
        (folder / (lid + '.img')).write_bytes(hh.seed_image()[:hh.LEGACY_IMAGE_SIZE])
        (folder / (lid + '.json')).write_text(json.dumps({
            'id': lid, 'created': '2026-01-01T00:00:00', 'radio': 'uv82', 'label': 'Baofeng UV-82',
            'firmware': 'N82-2', 'known_model': True, 'channel_count': 5, 'size': hh.LEGACY_IMAGE_SIZE}))
        meta = self.call('GET', '/backups')[1]['backups'][0]
        self.assertEqual((meta['id'], meta['size'], meta['complete']), (lid, 0x1848, False))
        status, s = self.call('GET', '/backups/settings?id=' + lid)
        self.assertEqual(status, 200)
        self.assertEqual((s['backup']['complete'], s['complete']), (False, False))
        self.assertEqual(s['note'], 'This backup was made before full backups were added. Read the radio again to '
                                    'see its band limits and squelch levels.')
        groups = [x['group'] for x in s['settings']]
        self.assertNotIn('Band limits', groups)
        self.assertNotIn('Squelch thresholds', groups)
        self.assertEqual([(x['group'], x['name'], x['value']) for x in s['settings']],
                         [x for x in SEED_SETTINGS if x[0] not in ('Band limits', 'Squelch thresholds')])
        status, c = self.call('GET', '/backups/channels?id=' + lid)
        self.assertEqual((status, len(c['channels'])), (200, 5))
        # An old meta file next to a full image is complete.
        (folder / (lid + '.img')).write_bytes(hh.seed_image())
        self.assertTrue(self.call('GET', '/backups')[1]['backups'][0]['complete'])

    def test_settings_errors(self):
        self.assertEqual(self.call('GET', '/backups/settings?id=20260101-000000'),
                         (404, {'error': 'That backup was not found.'}))
        for bad in ('../../etc/passwd', 'x', ''):
            with self.subTest(bad=bad):
                status, e = self.call('GET', '/backups/settings?id=' + bad)
                self.assertEqual(status, 400)
                self.assertIn('error', e)
        folder = Path(self.tmp.name) / 'handheld' / 'backups'
        (folder / '20260101-000000.json').write_text('{}')
        (folder / '20260101-000000.img').write_bytes(b'\xff' * 100)
        self.assertEqual(self.call('GET', '/backups/settings?id=20260101-000000'),
                         (500, {'error': 'That backup file is damaged.'}))
        self.assertEqual(self.call('POST', '/backups/settings', {})[0], 405)

    def test_busy(self):
        self.service.sim_delay = 0.02
        self.assertEqual(self.call('POST', '/download', {})[0], 202)
        self.assertEqual(self.call('POST', '/download', {}), (409, {'error': 'A download is already running.'}))
        job = self.call('GET', '/job')[1]['job']
        self.assertTrue(job['state'] != 'running' or job['message'].startswith('Reading block '))
        self.wait_job()

    def test_backup_limit(self):
        folder = Path(self.tmp.name) / 'handheld' / 'backups'
        for i in range(100):
            (folder / ('20260101-000000-%d.json' % (i + 2))).write_text('{}')
        self.assertEqual(self.call('POST', '/download', {}),
                         (400, {'error': 'There are already 100 backups. Delete some first.'}))

    def test_bad_ids(self):
        for bad in ('../../etc/passwd', 'x', '20260101-000000.img', '%2e%2e%2fsettings', '20260101-000000-1234', ''):
            with self.subTest(bad=bad):
                status, e = self.call('GET', '/backups/channels?id=' + bad)
                self.assertIn(status, (400, 404))
                self.assertIn('error', e)
        self.assertEqual(self.call('GET', '/backups/channels?id=20260101-000000'),
                         (404, {'error': 'That backup was not found.'}))
        self.call('POST', '/settings', {'serial_port': 'auto'})
        self.assertEqual(self.call('POST', '/backups/delete', {'id': '../settings'})[0], 400)
        self.assertTrue((Path(self.tmp.name) / 'handheld' / 'settings.json').exists())

    def test_settings(self):
        self.assertEqual(self.call('POST', '/settings', {'bogus': 1}), (400, {'error': 'Unknown setting: bogus'}))
        for body in ({'serial_port': '/etc/passwd'}, {'serial_port': '/dev/../etc/passwd'},
                     {'serial_port': '/dev/' + 'x' * 200}, {'serial_port': 5}, {'radio': 'uv5r'}):
            with self.subTest(body=body):
                status, e = self.call('POST', '/settings', body)
                self.assertEqual(status, 400)
                self.assertIn('error', e)
        status, s = self.call('POST', '/settings', {'serial_port': '/dev/ttyUSB7', 'radio': 'uv82'})
        self.assertEqual((status, s['serial_port'], s['radio']), (200, '/dev/ttyUSB7', 'uv82'))
        saved = json.loads((Path(self.tmp.name) / 'handheld' / 'settings.json').read_text())
        self.assertEqual(saved['serial_port'], '/dev/ttyUSB7')
        self.assertEqual(hh.HandheldService(self.tmp.name).settings['serial_port'], '/dev/ttyUSB7')

    def test_unknown_path(self):
        self.assertEqual(self.call('GET', '/nope')[0], 404)
        self.assertEqual(self.call('GET', '/download')[0], 405)


HAS_SYMLINK = hasattr(os, 'symlink') and os.name == 'posix'
CH340_BY_ID = '/dev/serial/by-id/usb-1a86_USB2.0-Serial-if00-port0'


class FakeTree:
    """A fake /dev and /sys: devices are added with their USB facts and by-id links."""

    def __init__(self, root):
        self.dev, self.sys = Path(root) / 'dev', Path(root) / 'sys'
        (self.dev / 'serial' / 'by-id').mkdir(parents=True)
        (self.sys / 'class' / 'tty').mkdir(parents=True)

    def node(self, name):
        (self.dev / name).write_text('')

    def usb(self, name, bus, vid, pid, product=None, manufacturer=None, acm=False, by_id=None):
        self.node(name)
        folder = self.sys / 'devices' / 'pci0000:00' / 'usb1' / bus
        interface = folder / (bus + ':1.0')
        target = interface if acm else interface / name
        target.mkdir(parents=True, exist_ok=True)
        (folder / 'idVendor').write_text(vid + '\n')
        (folder / 'idProduct').write_text(pid + '\n')
        if product:
            (folder / 'product').write_text(product + '\n')
        if manufacturer:
            (folder / 'manufacturer').write_text(' ' + manufacturer + '\n')
        tty = self.sys / 'class' / 'tty' / name
        tty.mkdir()
        os.symlink(os.path.relpath(target, tty), tty / 'device')
        if by_id:
            os.symlink('../../' + name, self.dev / 'serial' / 'by-id' / by_id)


class FakePeer:
    """A fake PortaPack or mesh service answering GET /status with .reply."""

    def __init__(self, reply):
        peer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                data = json.dumps(peer.reply if self.path == '/status' else {}).encode()
                self.send_response(200 if self.path == '/status' else 404)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.reply = reply
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = 'http://127.0.0.1:%d/' % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def device(path, kind='cable', by_id=None, in_use=None):
    return {'path': path, 'by_id': by_id, 'kind': kind, 'in_use': in_use}


class ChooseAutoTests(unittest.TestCase):
    def test_choices(self):
        cable = device('/dev/ttyUSB0', by_id=CH340_BY_ID)
        mesh = device('/dev/ttyUSB1', 'mesh')
        cases = [
            ([cable, mesh, device('/dev/ttyACM0', 'portapack')], (CH340_BY_ID, None)),
            ([device('/dev/ttyUSB3')], ('/dev/ttyUSB3', None)),
            ([cable, device('/dev/ttyUSB3')], (None, MANY_MSG)),
            ([cable, device('/dev/ttyUSB3', in_use='PortaPack')], (CH340_BY_ID, None)),
            ([device('/dev/ttyUSB0', in_use='Mesh radio'), mesh], (None, NONE_MSG)),
            ([mesh, device('/dev/ttyUSB2', 'other')], (None, NONE_MSG)),
            ([], (None, NONE_MSG)),
        ]
        for devices, want in cases:
            with self.subTest(devices=devices):
                self.assertEqual(tuple(hh.choose_auto(devices)), want)

    def test_chip_table(self):
        for vid, pid, want in (('1a86', '7523', ('CH340', 'cable')), ('067b', '2303', ('Prolific PL2303', 'cable')),
                               ('067b', '23a3', ('Prolific PL2303', 'cable')), ('0403', '6001', ('FTDI', 'cable')),
                               ('0403', '6015', ('FTDI', 'cable')), ('10c4', 'ea60', ('Silicon Labs CP210x', 'mesh')),
                               ('1a86', '55d4', ('CH9102', 'mesh')), ('303a', '1001', ('Espressif', 'mesh')),
                               ('239a', '8029', ('Adafruit nRF52', 'mesh')),
                               ('1d50', '6018', ('HackRF / PortaPack', 'portapack')), ('1a86', '0000', (None, 'other')),
                               ('0403', '6010', (None, 'other')), (None, None, (None, 'other'))):
            with self.subTest(vid=vid, pid=pid):
                self.assertEqual(hh._chip(vid, pid), want)


@unittest.skipUnless(HAS_SYMLINK, 'cable detection needs symlinks')
class DeviceListTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tree = FakeTree(self.tmp.name)
        tree = self.tree
        tree.node('ttyS0')
        tree.usb('ttyUSB0', '1-9', '1a86', '7523', 'USB2.0-Serial', by_id='usb-1a86_USB2.0-Serial-if00-port0')
        tree.usb('ttyUSB1', '1-3', '10C4', 'EA60', 'CP2102 USB to UART Bridge Controller', 'Silicon Labs',
                 by_id='usb-Silicon_Labs_CP2102-if00-port0')
        tree.node('ttyUSB2')
        tree.usb('ttyACM0', '1-5', '1d50', '6018', 'PortaPack Mayhem', 'Great Scott Gadgets', acm=True,
                 by_id='usb-1d50_portapack-if00')

    def tearDown(self):
        self.tmp.cleanup()

    def devices(self):
        return hh.list_serial_devices(dev_root=str(self.tree.dev), sys_root=str(self.tree.sys))

    def test_list(self):
        self.assertEqual(self.devices(), [
            {'path': '/dev/ttyACM0', 'by_id': '/dev/serial/by-id/usb-1d50_portapack-if00', 'vid': '1d50',
             'pid': '6018', 'manufacturer': 'Great Scott Gadgets', 'product': 'PortaPack Mayhem',
             'chip': 'HackRF / PortaPack', 'kind': 'portapack', 'in_use': None,
             'label': 'HackRF / PortaPack PortaPack Mayhem (/dev/ttyACM0)'},
            {'path': '/dev/ttyUSB0', 'by_id': CH340_BY_ID, 'vid': '1a86', 'pid': '7523', 'manufacturer': None,
             'product': 'USB2.0-Serial', 'chip': 'CH340', 'kind': 'cable', 'in_use': None,
             'label': 'CH340 USB2.0-Serial (/dev/ttyUSB0)'},
            {'path': '/dev/ttyUSB1', 'by_id': '/dev/serial/by-id/usb-Silicon_Labs_CP2102-if00-port0', 'vid': '10c4',
             'pid': 'ea60', 'manufacturer': 'Silicon Labs', 'product': 'CP2102 USB to UART Bridge Controller',
             'chip': 'Silicon Labs CP210x', 'kind': 'mesh', 'in_use': None,
             'label': 'Silicon Labs CP210x CP2102 USB to UART Bridge Controller (/dev/ttyUSB1)'},
            {'path': '/dev/ttyUSB2', 'by_id': None, 'vid': None, 'pid': None, 'manufacturer': None, 'product': None,
             'chip': None, 'kind': 'other', 'in_use': None, 'label': 'Unknown chip USB serial device (/dev/ttyUSB2)'},
        ])

    def test_empty_and_missing(self):
        empty = Path(self.tmp.name) / 'empty'
        empty.mkdir()
        self.assertEqual(hh.list_serial_devices(str(empty), str(self.tree.sys)), [])
        self.assertEqual(hh.list_serial_devices(str(empty / 'nope'), str(self.tree.sys)), [])
        # No sysfs at all: the nodes are still listed, as other devices.
        devices = hh.list_serial_devices(str(self.tree.dev), str(empty))
        self.assertEqual([(d['path'], d['kind'], d['vid']) for d in devices],
                         [('/dev/ttyACM0', 'other', None), ('/dev/ttyUSB0', 'other', None),
                          ('/dev/ttyUSB1', 'other', None), ('/dev/ttyUSB2', 'other', None)])

    def test_walk_up_limit(self):
        # idVendor six folders above the tty device folder is too far; five is not.
        tty = self.tree.sys / 'class' / 'tty' / 'ttyUSB5'
        deep = self.tree.sys / 'devices' / 'far' / 'a' / 'b' / 'c' / 'd' / 'e' / 'f'
        deep.mkdir(parents=True)
        (self.tree.sys / 'devices' / 'far' / 'idVendor').write_text('1a86\n')
        tty.mkdir()
        os.symlink(os.path.relpath(deep, tty), tty / 'device')
        self.tree.node('ttyUSB5')
        self.assertEqual(self.devices()[-1]['kind'], 'other')
        (self.tree.sys / 'devices' / 'far' / 'a' / 'idVendor').write_text('1A86\n')
        (self.tree.sys / 'devices' / 'far' / 'a' / 'idProduct').write_text('7523\n')
        self.assertEqual((self.devices()[-1]['vid'], self.devices()[-1]['kind']), ('1a86', 'cable'))

    def pass_through(self, name='usb-1a86_USB2.0-Serial-if00-port7'):
        """A by-id entry that is a node itself, as a Proxmox container gets it; a regular file stands in."""
        (self.tree.dev / 'serial' / 'by-id' / name).write_text('')
        return '/dev/serial/by-id/' + name

    def test_pass_through(self):
        path = self.pass_through()
        # USB facts through the class/tty fallback (the entry is not a character device here).
        folder = self.tree.sys / 'devices' / 'pci0000:00' / 'usb1' / '1-11'
        (folder / '1-11:1.0' / 'ttyUSB7').mkdir(parents=True)
        (folder / 'idVendor').write_text('1a86\n')
        (folder / 'idProduct').write_text('7523\n')
        (folder / 'product').write_text('USB2.0-Serial\n')
        tty = self.tree.sys / 'class' / 'tty' / path.rsplit('/', 1)[1]
        tty.mkdir()
        os.symlink(os.path.relpath(folder / '1-11:1.0' / 'ttyUSB7', tty), tty / 'device')
        devices = self.devices()
        # After the ttyUSB*/ttyACM* nodes; the by-id symlinks of listed nodes are not listed again.
        self.assertEqual([d['path'] for d in devices], ['/dev/ttyACM0', '/dev/ttyUSB0', '/dev/ttyUSB1', '/dev/ttyUSB2', path])
        self.assertEqual(devices[-1], {
            'path': path, 'by_id': path, 'vid': '1a86', 'pid': '7523', 'manufacturer': None,
            'product': 'USB2.0-Serial', 'chip': 'CH340', 'kind': 'cable', 'in_use': None,
            'label': 'CH340 USB2.0-Serial (%s)' % path})
        # Two cables now (ttyUSB0 and the pass-through): no automatic choice until one is in use.
        self.assertEqual(tuple(hh.choose_auto(devices)), (None, MANY_MSG))
        devices = hh.mark_in_use(devices, None, {'enabled': True, 'transport': 'serial', 'target': '/dev/ttyUSB0'},
                                 str(self.tree.dev))
        self.assertEqual(tuple(hh.choose_auto(devices)), (path, None))
        devices = hh.mark_in_use(self.devices(), {'enabled': True, 'device': path}, None, str(self.tree.dev))
        self.assertEqual(devices[-1]['in_use'], 'PortaPack')

    def test_pass_through_only(self):
        # A container with nothing but the passed-through node; no sysfs facts at all.
        for name in ('ttyACM0', 'ttyUSB0', 'ttyUSB1', 'ttyUSB2', 'ttyS0'):
            (self.tree.dev / name).unlink()
        for link in (self.tree.dev / 'serial' / 'by-id').iterdir():
            link.unlink()
        second = self.pass_through('usb-b-if00')
        first = self.pass_through('usb-a-if00')
        devices = self.devices()
        self.assertEqual([(d['path'], d['by_id'], d['kind']) for d in devices],
                         [(first, first, 'other'), (second, second, 'other')])
        self.assertEqual(devices[0]['label'], 'Unknown chip USB serial device (%s)' % first)

    def test_char_device_lookup(self):
        # USB facts come from <sys>/dev/char/<major>:<minor> for a character device, before class/tty.
        path = self.pass_through()
        node = str(self.tree.dev / 'serial' / 'by-id' / path.rsplit('/', 1)[1])
        folder = self.tree.sys / 'devices' / 'pci0000:00' / 'usb1' / '1-11'
        leaf = folder / '1-11:1.0' / 'ttyUSB7' / 'tty' / 'ttyUSB7'
        leaf.mkdir(parents=True)
        (folder / 'idVendor').write_text('0403\n')
        (folder / 'idProduct').write_text('6001\n')
        char = self.tree.sys / 'dev' / 'char'
        char.mkdir(parents=True)
        os.symlink(os.path.relpath(leaf, char), char / '188:250')
        real_stat = os.stat

        def fake_stat(target, *args, **kwargs):
            info = real_stat(target, *args, **kwargs)
            if str(target) == node:
                fields = list(info)
                fields[0] = stat.S_IFCHR | 0o600
                return os.stat_result(fields, {'st_rdev': os.makedev(188, 250)})
            return info

        with mock.patch.object(hh.os, 'stat', fake_stat):
            devices = self.devices()
        self.assertEqual((devices[-1]['path'], devices[-1]['chip'], devices[-1]['kind']), (path, 'FTDI', 'cable'))
        # Without a dev/char entry it falls back to class/tty (none here).
        (char / '188:250').unlink()
        with mock.patch.object(hh.os, 'stat', fake_stat):
            self.assertEqual(self.devices()[-1]['kind'], 'other')

    @unittest.skipUnless(hasattr(os, 'mknod') and hasattr(os, 'geteuid') and os.geteuid() == 0, 'mknod needs root')
    def test_real_char_device(self):
        node = self.tree.dev / 'serial' / 'by-id' / 'usb-1a86_USB2.0-Serial-if00-port9'
        try:
            os.mknod(node, stat.S_IFCHR | 0o600, os.makedev(188, 251))
        except OSError:
            self.skipTest('mknod is not permitted here')
        folder = self.tree.sys / 'devices' / 'pci0000:00' / 'usb1' / '1-12'
        leaf = folder / '1-12:1.0' / 'ttyUSB9' / 'tty' / 'ttyUSB9'
        leaf.mkdir(parents=True)
        (folder / 'idVendor').write_text('1a86\n')
        (folder / 'idProduct').write_text('7523\n')
        char = self.tree.sys / 'dev' / 'char'
        char.mkdir(parents=True)
        os.symlink(os.path.relpath(leaf, char), char / '188:251')
        self.assertEqual((self.devices()[-1]['by_id'], self.devices()[-1]['kind']),
                         ('/dev/serial/by-id/usb-1a86_USB2.0-Serial-if00-port9', 'cable'))

    def test_mark_in_use(self):
        dev = str(self.tree.dev)
        devices = hh.mark_in_use(self.devices(), {'enabled': True, 'device': '/dev/serial/by-id/usb-1d50_portapack-if00'},
                                 {'enabled': True, 'transport': 'serial', 'target': 'auto'}, dev)
        self.assertEqual([d['in_use'] for d in devices], ['PortaPack', None, 'Mesh radio', None])
        devices = hh.mark_in_use(self.devices(), {'enabled': False, 'device': '/dev/ttyACM0'},
                                 {'enabled': True, 'transport': 'serial', 'target': '/dev/ttyUSB2'}, dev)
        self.assertEqual([d['in_use'] for d in devices], [None, None, None, 'Mesh radio'])
        for mesh in ({'enabled': True, 'transport': 'tcp', 'target': 'auto'},
                     {'enabled': 'yes', 'transport': 'serial', 'target': 'auto'},
                     {'enabled': True, 'transport': 'serial', 'target': 'ttyUSB1'}):
            with self.subTest(mesh=mesh):
                devices = hh.mark_in_use(self.devices(), {'enabled': True, 'device': 'ttyACM0'}, mesh, dev)
                self.assertFalse(any(d['in_use'] for d in devices))
        self.assertFalse(any(d['in_use'] for d in hh.mark_in_use(self.devices(), None, None, dev)))


@unittest.skipUnless(HAS_SYMLINK, 'cable detection needs symlinks')
class CableServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tree = FakeTree(self.tmp.name)
        self.tree.usb('ttyUSB0', '1-9', '1a86', '7523', 'USB2.0-Serial', by_id='usb-1a86_USB2.0-Serial-if00-port0')
        self.tree.usb('ttyUSB1', '1-3', '10c4', 'ea60', 'CP2102', by_id='usb-Silicon_Labs_CP2102-if00-port0')
        self.tree.usb('ttyACM0', '1-5', '1d50', '6018', 'PortaPack Mayhem', acm=True, by_id='usb-1d50_portapack-if00')
        self.portapack = FakePeer({'enabled': True, 'device': '/dev/ttyACM0'})
        self.mesh = FakePeer({'enabled': True, 'transport': 'serial', 'target': 'auto'})
        self.opened = []
        self.service = hh.HandheldService(Path(self.tmp.name) / 'data', dev_root=str(self.tree.dev),
                                          sys_root=str(self.tree.sys), sigint_url=self.portapack.url,
                                          mesh_url=self.mesh.url)
        self.service._open_port = self.fake_open

    def tearDown(self):
        self.portapack.stop()
        self.mesh.stop()
        self.tmp.cleanup()

    def fake_open(self, device):
        self.opened.append(device)
        raise hh.CloneError('opened %s' % device)  # stops the job right away; the path is what is checked

    def wait_job(self):
        for _ in range(400):
            job = self.service.get_job()['job']
            if job and job['state'] != 'running':
                return job
            time.sleep(0.05)
        self.fail('the download did not finish')

    def refused(self, port):
        self.service.update_settings({'serial_port': port})
        with self.assertRaises(hh.ApiError) as ctx:
            self.service.start_download({})
        self.assertEqual(ctx.exception.status, 400)
        return ctx.exception.message

    def test_status(self):
        s = self.service.status()
        self.assertEqual([(d['path'], d['in_use']) for d in s['devices']],
                         [('/dev/ttyACM0', 'PortaPack'), ('/dev/ttyUSB0', None), ('/dev/ttyUSB1', 'Mesh radio')])
        self.assertEqual((s['serial_port'], s['device'], s['auto_device'], s['auto_problem'], s['simulate']),
                         ('auto', CH340_BY_ID, CH340_BY_ID, None, False))
        self.assertEqual(self.service.update_settings({'serial_port': '/dev/ttyUSB1'})['device'], '/dev/ttyUSB1')
        self.assertIsNone(self.service.update_settings({'serial_port': '/dev/ttyUSB9'})['device'])
        # A second cable: no automatic choice.
        self.service.update_settings({'serial_port': 'auto'})
        self.tree.usb('ttyUSB3', '1-10', '1a86', '7523', 'USB2.0-Serial')
        s = self.service.status()
        self.assertEqual((s['device'], s['auto_device'], s['auto_problem']), (None, None, MANY_MSG))
        self.assertEqual(self.refused('auto'), MANY_MSG)

    def test_peers_down(self):
        self.portapack.stop()
        self.mesh.reply = {'enabled': True, 'transport': 'serial', 'target': '/dev/ttyUSB0'}
        started = time.time()
        s = self.service.status()
        self.assertLess(time.time() - started, 5)
        self.assertEqual([d['in_use'] for d in s['devices']], [None, 'Mesh radio', None])
        self.assertEqual((s['auto_device'], s['auto_problem']), (None, NONE_MSG))
        self.assertEqual(self.refused('auto'), NONE_MSG)
        self.mesh.stop()
        self.assertFalse(any(d['in_use'] for d in self.service.status()['devices']))

    def test_refused_ports(self):
        portapack = 'That port is in use by the PortaPack. Choose the programming cable instead.'
        mesh = 'That port is in use by the mesh radio. Choose the programming cable instead.'
        self.assertEqual(self.refused('/dev/ttyACM0'), portapack)
        self.assertEqual(self.refused('/dev/serial/by-id/usb-1d50_portapack-if00'), portapack)
        self.assertEqual(self.refused('/dev/ttyUSB1'), mesh)
        self.assertEqual(self.refused('/dev/serial/by-id/usb-Silicon_Labs_CP2102-if00-port0'), mesh)
        self.assertEqual(self.refused('/dev/ttyUSB9'), 'The programming cable /dev/ttyUSB9 was not found.')
        self.assertIsNone(self.service.job)
        self.assertEqual(self.opened, [])

    def test_download_opens_mapped_path(self):
        self.assertEqual(self.service.start_download({})['job']['state'], 'running')
        self.assertEqual(self.wait_job()['state'], 'failed')
        self.service.update_settings({'serial_port': '/dev/ttyUSB0'})
        self.service.start_download({})
        self.assertEqual(self.wait_job()['state'], 'failed')
        self.assertEqual(self.opened, [str(self.tree.dev / 'serial' / 'by-id' / 'usb-1a86_USB2.0-Serial-if00-port0'),
                                       str(self.tree.dev / 'ttyUSB0')])

    def test_pass_through_download(self):
        # The container only has the cable's by-id node: auto picks it and opens the mapped path.
        (self.tree.dev / 'ttyUSB0').unlink()
        (self.tree.dev / 'serial' / 'by-id' / 'usb-1a86_USB2.0-Serial-if00-port0').unlink()
        name = 'usb-1a86_USB2.0-Serial-if00-port0'
        (self.tree.dev / 'serial' / 'by-id' / name).write_text('')
        tty = self.tree.sys / 'class' / 'tty'
        os.rename(tty / 'ttyUSB0', tty / name)
        s = self.service.status()
        self.assertEqual([(d['path'], d['kind'], d['in_use']) for d in s['devices']],
                         [('/dev/ttyACM0', 'portapack', 'PortaPack'), ('/dev/ttyUSB1', 'mesh', 'Mesh radio'),
                          (CH340_BY_ID, 'cable', None)])
        self.assertEqual((s['device'], s['auto_device'], s['auto_problem']), (CH340_BY_ID, CH340_BY_ID, None))
        self.service.start_download({})
        self.assertEqual(self.wait_job()['state'], 'failed')
        self.service.update_settings({'serial_port': CH340_BY_ID})
        self.service.start_download({})
        self.assertEqual(self.wait_job()['state'], 'failed')
        self.assertEqual(self.opened, [str(self.tree.dev / 'serial' / 'by-id' / name)] * 2)


class MissingCableTests(unittest.TestCase):
    def test_missing_cable(self):
        with tempfile.TemporaryDirectory() as tmp:
            dev = Path(tmp) / 'dev'
            dev.mkdir()
            service = hh.HandheldService(tmp, dev_root=str(dev), sys_root=str(Path(tmp) / 'sys'), sigint_url=NOBODY,
                                         mesh_url=NOBODY)
            service.update_settings({'serial_port': '/dev/ttyUSB99-missing'})
            self.assertIsNone(service.status()['device'])
            with self.assertRaises(hh.ApiError) as ctx:
                service.start_download({})
            self.assertEqual((ctx.exception.status, ctx.exception.message),
                             (400, 'The programming cable /dev/ttyUSB99-missing was not found.'))
            service.update_settings({'serial_port': 'auto'})
            with self.assertRaises(hh.ApiError) as ctx:
                service.start_download({})
            self.assertEqual(ctx.exception.message, NONE_MSG)
            self.assertIsNone(service.job)


# Phase 5b: templates and writing

D16 = bytes(range(16))


def rec16(rx, tx, rx_tone=0, tx_tone=0, low=0, wide=1, scan=1, bcl=0, b12=0, pttid=0):
    data = bytearray(record(rx, tx, rx_tone, tx_tone, low, wide, scan, bcl))
    data[12] = b12
    data[15] |= pttid
    return bytes(data)


def name16(name, tail=b'\xff' * 9):
    return (name + b'\xff' * 7)[:7] + tail


class WriteAllowlistTests(unittest.TestCase):
    def test_write_blocks(self):
        self.assertEqual(len(hh.WRITE_ADDRESSES), 256)
        self.assertEqual((hh.WRITE_ADDRESSES[0], hh.WRITE_ADDRESSES[127], hh.WRITE_ADDRESSES[128],
                          hh.WRITE_ADDRESSES[-1]), (0x0000, 0x07F0, 0x1000, 0x17F0))
        for addr in (0x0000, 0x0340, 0x07F0, 0x1000, 0x17F0):
            data = bytes([0x58, addr >> 8, addr & 0xFF, 0x10]) + D16
            self.assertEqual(hh.check_outgoing(data), data)
        # 0x0E20 is a settings block since phase 7 (Phase7ProtocolTests); its neighbors stay refused.
        for data in [b'X\x08\x00\x10' + D16, b'X\x0e\x10\x10' + D16, b'X\x0f\xf0\x10' + D16, b'X\x18\x00\x10' + D16,
                     b'X\x1e\xc0\x10' + D16, b'X\x1f\x00\x10' + D16, b'X\x00\x08\x10' + D16, b'X\x00\x00\x40' + D16 * 4,
                     b'X\x00\x00\x10' + D16[:15], b'X\x00\x00\x10' + D16 + b'\x00', b'X\x00\x00\x10',
                     b'X\x0b\x00\x10' + D16, b'X\x0e\x00\x10' + D16, b'S\x00\x00\x10' + D16]:
            with self.subTest(data=data[:4].hex(), size=len(data)):
                with self.assertRaises(hh.ForbiddenBytes):
                    hh.check_outgoing(data)

    def test_constants(self):
        self.assertEqual(len(hh.TONES), 50)
        self.assertEqual((hh.TONES[0], hh.TONES[12], hh.TONES[-1]), (67.0, 100.0, 254.1))
        self.assertEqual((hh.MAX_TEMPLATES, hh.WRITE_PAUSE), (50, 3.0))
        self.assertTrue(issubclass(hh.ChannelError, ValueError))


class EncodeChannelTests(unittest.TestCase):
    def test_bytes(self):
        old = bytearray(rec16(14652000, 14652000, b12=0x1F, pttid=3, bcl=1))
        old[13], old[14], old[15] = 0x01, 0xE0, old[15] | 0x80
        old = bytes(old) + b'OLDNAME' + bytes(range(9))
        cases = [
            ({'name': 'w7tst', 'rx_mhz': '146.94', 'duplex': '-', 'offset_mhz': '0.6', 'tone_mode': 'Tone',
              'rtone': 100.0}, None, rec16(14694000, 14634000, tx_tone=1000) + name16(b'W7TST')),
            ({'name': 'UHF RPT', 'rx_mhz': '444.100', 'duplex': '+', 'offset_mhz': '5', 'tone_mode': 'TSQL',
              'ctone': 127.3, 'power': 'Low', 'mode': 'NFM', 'scan': False}, None,
             rec16(44410000, 44910000, 1273, 1273, low=1, wide=0, scan=0) + name16(b'UHF RPT')),
            ({'rx_mhz': '446.000', 'tone_mode': 'DTCS', 'dtcs': 23, 'dtcs_polarity': 'NR'}, None,
             rec16(44600000, 44600000, dcs(23, True), dcs(23)) + name16(b'')),
            ({'rx_mhz': '145.5', 'duplex': 'split', 'tx_mhz': '435.0', 'tone_mode': 'Cross',
              'cross_mode': 'Tone->DTCS', 'rtone': 100.0, 'rx_dtcs': 754, 'dtcs_polarity': 'NR'}, None,
             rec16(14550000, 43500000, dcs(754, True), 1000) + name16(b'')),
            ({'rx_mhz': '146.52', 'tone_mode': 'Cross', 'cross_mode': 'DTCS->', 'dtcs': 754, 'dtcs_polarity': 'RN'},
             None, rec16(14652000, 14652000, 0, dcs(754, True)) + name16(b'')),
            ({'rx_mhz': '146.52', 'tone_mode': 'Cross', 'cross_mode': '->Tone', 'ctone': 67.0}, None,
             rec16(14652000, 14652000, 670, 0) + name16(b'')),
            ({'name': 'NOAA1', 'rx_mhz': '162.550', 'duplex': 'off', 'power': 'Low'}, None,
             rec16(16255000, None, low=1) + name16(b'NOAA1')),
            ({'name': 'GMRS 1', 'rx_mhz': '462.5625', 'bcl': True}, None,
             rec16(46256250, 46256250, bcl=1) + name16(b'GMRS 1')),
            ({'name': 'abc  ', 'rx_mhz': '151.820000', 'tone_mode': 'Tone', 'rtone': 100.04}, None,
             rec16(15182000, 15182000, tx_tone=1000) + name16(b'ABC')),
            ({'name': ':";\'<>?', 'rx_mhz': '520'}, None, rec16(52000000, 52000000) + name16(b':";\'<>?')),
            # A filled old record keeps scode and pttid; the old name record keeps bytes 7-15.
            ({'name': 'NEW', 'rx_mhz': '146.52'}, old,
             rec16(14652000, 14652000, b12=0x0F, pttid=3) + b'NEW\xff\xff\xff\xff' + bytes(range(9))),
            ({'name': 'NEW', 'rx_mhz': '146.52'}, b'\xff' * 16 + old[16:],
             rec16(14652000, 14652000) + b'NEW\xff\xff\xff\xff' + bytes(range(9))),
        ]
        for fields, previous, want in cases:
            with self.subTest(fields=fields):
                self.assertEqual(hh.encode_channel(dict(fields), previous).hex(' '), want.hex(' '))

    def test_decodes_back(self):
        got = hh.encode_channel({'name': 'xband', 'rx_mhz': '145.5', 'duplex': 'split', 'tx_mhz': '435',
                                 'tone_mode': 'Cross', 'cross_mode': '->DTCS', 'rx_dtcs': 754, 'dtcs_polarity': 'NR',
                                 'scan': False})
        channel = one(got[:16], got[16:23])
        self.assertEqual((channel['name'], channel['rx_mhz'], channel['tx_mhz'], channel['duplex'],
                          channel['tone_mode'], channel['cross_mode'], channel['rx_dtcs'], channel['dtcs_polarity'],
                          channel['scan']),
                         ('XBAND', '145.500000', '435.000000', 'split', 'Cross', '->DTCS', 754, 'NR', False))

    def test_errors(self):
        name = 'A channel name can have up to 7 letters, digits, spaces or these symbols: !@#$%^&*()+-=[]:";\'<>?,./'
        rx = 'Enter the receive frequency in MHz, for example 146.520.'
        offset = 'Enter the offset in MHz, for example 0.600.'
        tx = 'Enter the transmit frequency in MHz, for example 146.520.'
        step = 'Frequencies must be a multiple of 2.5 kHz or 6.25 kHz.'
        rx_band = 'The receive frequency must be from 136 to 174 MHz or from 400 to 520 MHz.'
        tx_band = 'The transmit frequency must be from 136 to 174 MHz or from 400 to 520 MHz.'
        ok = {'rx_mhz': '146.52'}
        cases = [
            (dict(ok, foo=1), 'Unknown channel field: foo.'),
            (dict(ok, name='12345678'), name), (dict(ok, name='a~'), name), (dict(ok, name=5), name),
            (dict(ok, name='é'), name),
            ({}, rx), ({'rx_mhz': 146.52}, rx), ({'rx_mhz': '146.5200001'}, rx), ({'rx_mhz': ' 146.52'}, rx),
            ({'rx_mhz': '1146.52'}, rx), ({'rx_mhz': None}, rx), ({'rx_mhz': '146.52\n'}, rx),
            (dict(ok, duplex='x'), 'Choose a duplex: none, +, -, split or off.'),
            (dict(ok, duplex='+', offset_mhz='0'), offset), (dict(ok, duplex='-'), offset),
            (dict(ok, offset_mhz='abc'), offset),
            (dict(ok, tx_mhz='x'), tx), (dict(ok, tx_mhz=146.0), tx), (dict(ok, duplex='split'), tx),
            ({'rx_mhz': '146.521'}, step), (dict(ok, duplex='+', offset_mhz='0.6001'), step),
            (dict(ok, duplex='split', tx_mhz='146.5201'), step),
            ({'rx_mhz': '180'}, rx_band), ({'rx_mhz': '135.9975'}, rx_band), ({'rx_mhz': '520.0025'}, rx_band),
            ({'rx_mhz': '173.5', 'duplex': '+', 'offset_mhz': '1.0'}, tx_band),
            ({'rx_mhz': '146.52', 'duplex': 'split', 'tx_mhz': '225.0'}, tx_band),
            (dict(ok, tone_mode='XYZ'), 'Choose a tone mode: none, Tone, TSQL, DTCS or Cross.'),
            (dict(ok, rtone=100.1), 'Choose a CTCSS tone from the list.'),
            (dict(ok, ctone='100.0'), 'Choose a CTCSS tone from the list.'),
            (dict(ok, rtone=True), 'Choose a CTCSS tone from the list.'),
            (dict(ok, dtcs=24), 'Choose a DTCS code from the list.'),
            (dict(ok, rx_dtcs='023'), 'Choose a DTCS code from the list.'),
            (dict(ok, dtcs=True), 'Choose a DTCS code from the list.'),
            (dict(ok, dtcs_polarity='NX'), 'DTCS polarity must be NN, NR, RN or RR.'),
            (dict(ok, cross_mode='Tone'), 'Choose a cross mode from the list.'),
            (dict(ok, power='Med'), 'Power must be High or Low.'),
            (dict(ok, mode='AM'), 'Mode must be FM or NFM.'),
            (dict(ok, scan='yes'), 'Scan and busy channel lockout must be true or false.'),
            (dict(ok, bcl=1), 'Scan and busy channel lockout must be true or false.'),
            # The first failure in the documented order is reported.
            ({'name': 'TOOLONGNAME', 'rx_mhz': 'abc'}, name), ({'rx_mhz': 'abc', 'duplex': 'x'}, rx),
            ({'rx_mhz': '180.0', 'power': 'x'}, rx_band), ({'rx_mhz': '146.521', 'rx_dtcs': 24}, step),
            (dict(ok, mode='x', scan='x'), 'Mode must be FM or NFM.'),
        ]
        for fields, sentence in cases:
            with self.subTest(fields=fields):
                with self.assertRaises(hh.ChannelError) as ctx:
                    hh.encode_channel(fields)
                self.assertEqual(str(ctx.exception), sentence)

    def test_tx_warning(self):
        def warning(tx_mhz):
            return hh.tx_warning({'tx_mhz': tx_mhz})
        self.assertIsNone(warning(None))
        self.assertIsNone(warning('146.940000'))
        self.assertIsNone(warning('144.000000'))
        self.assertIsNone(warning('450.000000'))
        self.assertEqual(warning('462.562500'), 'Transmits on 462.5625 MHz, outside the amateur 2 m and 70 cm '
                                                'bands. Transmit only where you are licensed to.')
        self.assertIn(' 151.820 MHz', warning('151.820000'))
        self.assertIn(' 148.00125 MHz', warning('148.001250'))


class ApplyTemplateTests(unittest.TestCase):
    def test_apply(self):
        image = image_with({0: record(14694000, 14634000), 2: record(44410000, 44910000), 7: record(16255000, None)},
                           {0: b'ONE', 2: b'TWO', 7: b'WX'}, extra={0x0E28: bytes(range(40)), **WHOLE})
        a = rec16(14652000, 14652000) + name16(b'SIMPLEX')
        b = rec16(44500000, 44000000, low=1) + name16(b'RPT', bytes(range(9)))
        want = bytearray(image)
        for loc in range(128):
            want[8 + 16 * loc:24 + 16 * loc] = b'\xff' * 16
            want[0x1008 + 16 * loc:0x1018 + 16 * loc] = b'\xff' * 16
        want[8:24], want[0x1008:0x1018] = a[:16], a[16:]
        want[8 + 16 * 127:24 + 16 * 127], want[0x1008 + 16 * 127:0x1018 + 16 * 127] = b[:16], b[16:]
        self.assertEqual(hh.apply_template(image, {0: a, 127: b}), bytes(want))
        legacy = hh.apply_template(image[:hh.LEGACY_IMAGE_SIZE], {0: a, 127: b})
        self.assertEqual(legacy, bytes(want[:hh.LEGACY_IMAGE_SIZE]))
        self.assertEqual(hh.records_from_image(image).keys(), {0, 2, 7})


class LoggingPort:
    """A port in front of a radio that logs writes and sleeps in one event list."""

    def __init__(self, radio):
        self.radio, self.events = radio, []

    def write(self, data):
        self.events.append(('w', bytes(data)))
        return self.radio.write(data)

    def read(self, size=1):
        return self.radio.read(size)

    def reset_input_buffer(self):
        self.radio.reset_input_buffer()

    def sleep(self, seconds):
        self.events.append(('s', seconds))


class RefusingRadio(hh.SimulatedUV82):
    """The simulator, answering NAK (0x15) to a write at one address and then nothing."""

    def __init__(self, image, addr):
        super().__init__(image)
        self.refuse = addr

    def write(self, data):
        data = bytes(data)
        if len(data) == 20 and data[0] == 0x58 and (data[1] << 8 | data[2]) == self.refuse:
            self.writes.append(data)
            self._reply(b'\x15')
            self.state = 'dead'
            return len(data)
        return super().write(data)


class WriteImageTests(unittest.TestCase):
    def setUp(self):
        self.image = image_with({0: record(14694000, 14634000), 2: record(44410000, 44910000)}, {0: b'ONE', 2: b'TWO'},
                                extra=WHOLE)
        records = hh.records_from_image(self.image)
        records[0] = rec16(14694000, 14634000, tx_tone=1000) + name16(b'ONE')  # channel changed, name the same
        del records[2]                                                          # removed: both blocks
        records[50] = rec16(14652000, 14652000) + name16(b'SIMPLEX')            # added
        self.target = hh.apply_template(self.image, records)
        self.changed = [0x0000, 0x0020, 0x0320, 0x1020, 0x1320]

    def test_changed_blocks_only(self):
        radio = hh.SimulatedUV82(self.image)
        port = LoggingPort(radio)
        progress, seen = [], []

        def make_target(before):
            seen.append(before)
            return self.target

        before, target, written = hh.write_image(port, make_target, progress=lambda *a: progress.append(a),
                                                 sleep=port.sleep)
        self.assertEqual((before, target, written, seen), (self.image, self.target, self.changed, [self.image]))
        self.assertEqual(radio.image(), self.target)
        writes = [(i, data) for i, (kind, data) in enumerate(port.events) if kind == 'w' and data[:1] == b'\x58']
        self.assertEqual([(d[1] << 8 | d[2], len(d)) for _, d in writes], [(a, 20) for a in self.changed])
        for i, data in writes:
            self.assertEqual(port.events[i + 1], ('s', 0.05))
            self.assertEqual(data[4:], self.target[(data[1] << 8 | data[2]) + 8:][:16])
        for data in radio.writes:
            hh.check_outgoing(data)
        self.assertEqual(progress[0], ('before', 1, 102))
        self.assertEqual([p for p in progress if p[0] == 'before'][-1], ('before', 102, 102))
        self.assertEqual([p for p in progress if p[0] == 'write'], [('write', n, 5) for n in range(1, 6)])

    def test_nothing_to_write(self):
        odd = bytearray(self.image)
        odd[0x0E28] ^= 0xFF  # settings differences are ignored
        radio = hh.SimulatedUV82(self.image)
        before, target, written = hh.write_image(radio, lambda before: bytes(odd), sleep=lambda s: None)
        self.assertEqual(written, [])
        self.assertFalse(any(w[:1] == b'\x58' for w in radio.writes))
        self.assertEqual(radio.writes[-1], b'\x06')
        self.assertEqual(radio.image(), self.image)

    def test_make_target_stops(self):
        radio = hh.SimulatedUV82(self.image)

        def stop(before):
            raise hh.CloneError('stop here')
        with self.assertRaises(hh.CloneError) as ctx:
            hh.write_image(radio, stop, sleep=lambda s: None)
        self.assertEqual(str(ctx.exception), 'stop here')
        self.assertFalse(any(w[:1] == b'\x58' for w in radio.writes))

    def test_refused_block(self):
        radio = RefusingRadio(self.image, 0x0020)
        with self.assertRaises(hh.CloneError) as ctx:
            hh.write_image(radio, lambda before: self.target, sleep=lambda s: None)
        self.assertEqual(str(ctx.exception), 'The radio refused the write at address 0x0020.')
        self.assertEqual([w[1] << 8 | w[2] for w in radio.writes if w[:1] == b'\x58'], [0x0000, 0x0020])

    def test_simulator_new_session(self):
        radio = hh.SimulatedUV82(self.image)
        hh.write_image(radio, lambda before: self.target, sleep=lambda s: None)
        # A new magic after the last write starts a new session.
        self.assertEqual(hh.download_image(radio, sleep=lambda s: None), self.target)
        self.assertEqual(hh.SimulatedUV82(self.image).image(), self.image)


class TemplateServiceTests(unittest.TestCase):
    """The template API and a simulated write job over HTTP."""
    setUp, tearDown, call = ServiceTests.setUp, ServiceTests.tearDown, ServiceTests.call

    def wait_job(self):
        # A write reads the radio twice with the real 50 ms pause per block: allow a minute.
        for _ in range(1200):
            job = self.call('GET', '/job')[1]['job']
            if job and job['state'] != 'running':
                return job
            time.sleep(0.05)
        self.fail('the job did not finish')

    def test_templates_and_write(self):
        self.assertEqual(self.call('GET', '/templates'), (200, {'templates': []}))
        self.call('POST', '/download', {})
        job = self.wait_job()
        self.assertEqual((job['kind'], job['stage'], job['written']), ('read', None, None))
        bid = job['backup_id']
        self.assertIsNone(self.call('GET', '/backups')[1]['backups'][0]['note'])

        status, view = self.call('POST', '/templates/create', {'name': ' Field kit ', 'backup_id': bid})
        self.assertEqual(status, 200)
        meta = view['template']
        tid = meta['id']
        self.assertRegex(tid, r'^t\d{8}-\d{6}$')
        self.assertEqual((meta['name'], meta['source_backup'], meta['channel_count'], meta['tx_warnings']),
                         ('Field kit', bid, 5, 0))
        self.assertEqual((view['free'], view['unreadable']), (123, []))
        backup = self.call('GET', '/backups/channels?id=' + bid)[1]
        self.assertEqual([{k: v for k, v in c.items() if k != 'tx_warning'} for c in view['channels']],
                         backup['channels'])
        path = Path(self.tmp.name) / 'handheld' / 'templates' / (tid + '.json')
        saved = json.loads(path.read_text())
        self.assertEqual(saved['records']['0'], (hh.seed_image()[8:24] + hh.seed_image()[0x1008:0x1018]).hex())
        if os.name == 'posix':
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)

        status, view = self.call('POST', '/templates/channel', {'id': tid, 'location': 10,
                                                                'channel': {'name': 'gmrs 1', 'rx_mhz': '462.5625'}})
        self.assertEqual(status, 200)
        added = [c for c in view['channels'] if c['location'] == 10][0]
        self.assertEqual(added['tx_warning'], 'Transmits on 462.5625 MHz, outside the amateur 2 m and 70 cm bands. '
                                              'Transmit only where you are licensed to.')
        self.assertEqual((view['template']['channel_count'], view['template']['tx_warnings']), (6, 1))
        self.assertEqual(self.call('POST', '/templates/channel', {'id': tid, 'location': 11,
                                                                  'channel': {'rx_mhz': '180'}}),
                         (400, {'error': 'The receive frequency must be from 136 to 174 MHz or from 400 to 520 MHz.'}))
        for bad in (128, -1, '1', True, 1.5, None):
            with self.subTest(location=bad):
                self.assertEqual(self.call('POST', '/templates/channel', {'id': tid, 'location': bad,
                                                                          'channel': {'rx_mhz': '146.52'}}),
                                 (400, {'error': 'Choose a channel location from 0 to 127.'}))
        self.assertEqual(self.call('POST', '/templates/remove', {'id': tid, 'location': 7}),
                         (400, {'error': 'Channel location 7 is empty.'}))
        self.assertEqual(self.call('POST', '/templates/remove', {'id': tid, 'location': 1})[0], 200)
        records = json.loads(path.read_text())['records']
        self.call('POST', '/templates/move', {'id': tid, 'from': 0, 'to': 4})
        self.call('POST', '/templates/move', {'id': tid, 'from': 4, 'to': 2})
        moved = json.loads(path.read_text())['records']
        self.assertEqual((moved['2'], moved['4'], '0' in moved), (records['0'], records['2'], False))
        self.assertEqual(self.call('POST', '/templates/move', {'id': tid, 'from': 0, 'to': 3}),
                         (400, {'error': 'Channel location 0 is empty.'}))
        self.assertEqual(self.call('POST', '/templates/rename', {'id': tid, 'name': 'Go kit'})[1]['template']['name'],
                         'Go kit')

        status, r = self.call('POST', '/templates/write', {'id': tid})
        self.assertEqual((status, r['job']['kind'], r['job']['template_id']), (202, 'write', tid))
        self.assertEqual(self.call('POST', '/download', {}), (409, {'error': 'A write to the radio is running.'}))
        job = self.wait_job()
        final = {int(k): bytes.fromhex(v) for k, v in json.loads(path.read_text())['records'].items()}
        target = hh.apply_template(hh.seed_image(), final)
        changed = {a // 16 if a < 0x1000 else (a - 0x1000) // 16 for a in hh.WRITE_ADDRESSES
                   if target[a + 8:a + 24] != hh.seed_image()[a + 8:a + 24]}
        self.assertEqual((job['state'], job['message'], job['written']),
                         ('done', 'Changed %d of 128 channel locations. Reading the radio back matched the template.'
                          % len(changed), len(changed)))
        self.assertEqual(job['backup_id'], job['after_backup_id'])
        notes = {b['id']: b['note'] for b in self.call('GET', '/backups')[1]['backups']}
        self.assertEqual((notes[job['before_backup_id']], notes[job['after_backup_id']]),
                         ('Before writing Go kit', 'After writing Go kit'))
        folder = Path(self.tmp.name) / 'handheld' / 'backups'
        self.assertEqual((folder / (job['after_backup_id'] + '.img')).read_bytes(), target)
        self.assertEqual((folder / (job['before_backup_id'] + '.img')).read_bytes(), hh.seed_image())

        # The simulated radio keeps what was written; writing again changes nothing.
        self.call('POST', '/download', {})
        self.assertEqual((folder / (self.wait_job()['backup_id'] + '.img')).read_bytes(), target)
        self.call('POST', '/templates/write', {'id': tid})
        job = self.wait_job()
        self.assertEqual((job['state'], job['message'], job['written'], job['after_backup_id']),
                         ('done', 'The radio already matches this template. Nothing was written.', 0, None))
        self.assertEqual(job['backup_id'], job['before_backup_id'])

    def test_template_errors(self):
        name = 'Give the template a name of 1 to 40 characters.'
        for bad in ('', '   ', 'x' * 41, 'a\x01b', 5, None):
            with self.subTest(name=bad):
                self.assertEqual(self.call('POST', '/templates/create', {'name': bad}), (400, {'error': name}))
        self.assertEqual(self.call('POST', '/templates/create', {'name': 'x', 'backup_id': '20990101-000000'}),
                         (404, {'error': 'That backup was not found.'}))
        self.assertEqual(self.call('POST', '/templates/create', {'name': 'x', 'extra': 1})[0], 400)
        for bad in ('t20990101-000000', '../x', '20260101-000000', 't2026'):
            with self.subTest(id=bad):
                self.assertEqual(self.call('GET', '/templates/get?id=' + bad),
                                 (404, {'error': 'That template was not found.'}))
        self.assertEqual(self.call('POST', '/templates/write', {'id': 't20990101-000000'}),
                         (404, {'error': 'That template was not found.'}))
        status, view = self.call('POST', '/templates/create', {'name': 'Empty'})
        tid = view['template']['id']
        self.assertEqual((status, view['channels'], view['free'], view['template']['source_backup']),
                         (200, [], 128, None))
        folder = Path(self.tmp.name) / 'handheld'
        (folder / 'templates' / 't20200101-000000.json').write_text('{not json')
        self.assertEqual([t['id'] for t in self.call('GET', '/templates')[1]['templates']], [tid])
        self.assertEqual(self.call('GET', '/templates/get?id=t20200101-000000'),
                         (500, {'error': 'That template file is damaged.'}))
        for i in range(99):
            (folder / 'backups' / ('20000101-%06d.json' % i)).write_text('{}')
        self.assertEqual(self.call('POST', '/templates/write', {'id': tid}),
                         (400, {'error': 'Writing makes two backups. Delete some backups first.'}))
        for i in range(48):
            (folder / 'templates' / ('t20100101-%06d.json' % i)).write_text('{}')
        self.assertEqual(self.call('POST', '/templates/create', {'name': 'one too many'}),
                         (400, {'error': 'There are already 50 templates. Delete some first.'}))
        self.assertEqual(self.call('POST', '/templates/delete', {'id': tid}), (200, {'deleted': tid}))
        self.assertEqual(self.call('POST', '/templates/delete', {'id': tid})[0], 404)

    def test_unknown_firmware(self):
        self.service.sim_image = image_with({0: record(14694000, 14634000)}, {0: b'ONE'}, firmware=b'UV5R-XYZ',
                                            extra=WHOLE)
        tid = self.call('POST', '/templates/create', {'name': 'Empty'})[1]['template']['id']
        self.call('POST', '/templates/write', {'id': tid})
        job = self.wait_job()
        self.assertEqual((job['state'], job['error']),
                         ('failed', 'Field Cache writes only to radios with known UV-82 firmware. This radio reported '
                                    'firmware UV5R-XYZ. Nothing was written.'))
        self.assertTrue(job['before_backup_id'])
        self.assertEqual(self.service.sim_image[8:24], record(14694000, 14634000))


def tx(mhz, mode='FM', location=0, name='T'):
    return {'location': location, 'name': name, 'rx_mhz': '146.520000', 'tx_mhz': mhz, 'mode': mode,
            'duplex': 'split'}


class CheckRulesTests(unittest.TestCase):
    """check_rules rule by rule, at the edges, with exact integer Hz."""

    def rule(self, mhz, mode='FM', license='none'):
        issues = hh.check_rules([tx(mhz, mode)], license)
        self.assertLessEqual(len(issues), 1)
        return issues[0]['rule'] if issues else None

    def test_rules_and_edges(self):
        cases = [
            # (tx, mode, rule with no license, rule with an amateur license)
            ('144.000000', 'FM', 'cw_segment', 'cw_segment'), ('144.097500', 'NFM', 'cw_segment', 'cw_segment'),
            ('144.100000', 'NFM', 'no_license', 'band_edge'), ('144.106000', 'NFM', 'no_license', None),
            ('144.105500', 'NFM', 'no_license', 'band_edge'), ('144.108000', 'FM', 'no_license', None),
            ('144.107500', 'FM', 'no_license', 'band_edge'), ('146.520000', 'FM', 'no_license', None),
            ('147.992000', 'FM', 'no_license', None), ('147.992500', 'FM', 'no_license', 'band_edge'),
            ('147.994000', 'NFM', 'no_license', None), ('147.995000', 'NFM', 'no_license', 'band_edge'),
            ('148.000000', 'FM', 'no_license', 'band_edge'), ('148.002500', 'FM', 'not_amateur', 'not_amateur'),
            ('143.997500', 'FM', 'not_amateur', 'not_amateur'),
            ('420.000000', 'FM', 'no_license', 'band_edge'), ('420.008000', 'FM', 'no_license', None),
            ('449.992000', 'FM', 'no_license', None), ('449.992500', 'FM', 'no_license', 'band_edge'),
            ('450.000000', 'NFM', 'no_license', 'band_edge'), ('419.997500', 'FM', 'not_amateur', 'not_amateur'),
            ('462.550000', 'NFM', 'frs_gmrs', 'frs_gmrs'), ('462.725000', 'FM', 'frs_gmrs', 'frs_gmrs'),
            ('462.737500', 'FM', 'not_amateur', 'not_amateur'), ('467.550000', 'FM', 'frs_gmrs', 'frs_gmrs'),
            ('467.725000', 'FM', 'frs_gmrs', 'frs_gmrs'), ('467.537500', 'FM', 'not_amateur', 'not_amateur'),
            ('151.820000', 'NFM', 'murs', 'murs'), ('154.600000', 'FM', 'murs', 'murs'),
            ('151.830000', 'NFM', 'not_amateur', 'not_amateur'),
            ('162.400000', 'FM', 'noaa', 'noaa'), ('162.550000', 'FM', 'noaa', 'noaa'),
            ('162.562500', 'FM', 'not_amateur', 'not_amateur'),
            ('156.000000', 'FM', 'marine', 'marine'), ('162.025000', 'FM', 'marine', 'marine'),
            ('162.037500', 'FM', 'not_amateur', 'not_amateur'), ('155.997500', 'FM', 'not_amateur', 'not_amateur'),
            ('136.000000', 'FM', 'not_amateur', 'not_amateur'), ('520.000000', 'NFM', 'not_amateur', 'not_amateur'),
        ]
        for mhz, mode, none_rule, ham_rule in cases:
            with self.subTest(tx=mhz, mode=mode):
                self.assertEqual(self.rule(mhz, mode, 'none'), none_rule)
                self.assertEqual(self.rule(mhz, mode, 'amateur'), ham_rule)

    def test_issue_json_and_order(self):
        channels = [tx(None, location=1, name='WX'), tx('151.940000', location=9, name='B'),
                    tx('146.520000', location=2, name='SIMPLEX'), tx('162.400000', location=4, name='A')]
        channels[0]['duplex'] = 'off'
        self.assertEqual(hh.check_rules(channels, 'amateur'), [
            {'location': 9, 'name': 'B', 'tx_mhz': '151.940000', 'rule': 'murs',
             'reason': 'MURS needs a radio certified for MURS (FCC Part 95). The UV-82 is not certified for it.'},
            {'location': 4, 'name': 'A', 'tx_mhz': '162.400000', 'rule': 'noaa',
             'reason': 'NOAA Weather Radio is a broadcast service: listen only.'}])
        issues = hh.check_rules(channels, 'none')
        self.assertEqual([(i['location'], i['rule']) for i in issues], [(9, 'murs'), (2, 'no_license'), (4, 'noaa')])
        self.assertEqual(issues[1]['reason'], 'Transmitting on amateur frequencies needs an amateur radio license '
                                              '(Technician or higher).')
        self.assertEqual(hh.check_rules([], 'none'), [])
        reasons = {
            '144.050000': '144.000-144.100 MHz is for CW (Morse code) only; FM voice is not allowed there.',
            '148.000000': 'Too close to the edge of the amateur band: an FM signal here spills outside it. Keep the '
                          'transmit frequency at least 8 kHz (FM) or 6 kHz (NFM) inside the band.',
            '462.562500': 'FRS and GMRS need a radio certified for those services (FCC Part 95). The UV-82 is not '
                          'certified for them.',
            '157.000000': 'Marine VHF needs a radio certified for marine use.',
            '409.400000': 'Outside the amateur bands. Transmitting here needs a license for that frequency (for example '
                          'business, public safety or government) and a radio certified for it.',
        }
        for mhz, reason in reasons.items():
            with self.subTest(tx=mhz):
                self.assertEqual(hh.check_rules([tx(mhz)], 'amateur')[0]['reason'], reason)


class RulesServiceTests(unittest.TestCase):
    """The license setting, rules in views and POST /templates/receive_only over HTTP."""
    setUp, tearDown, call = ServiceTests.setUp, ServiceTests.tearDown, ServiceTests.call
    wait_job = ServiceTests.wait_job

    def test_license_setting(self):
        self.assertEqual(self.call('GET', '/status')[1]['license'], 'none')
        for bad in ('ham', '', None, 1, True, ['amateur']):
            with self.subTest(license=bad):
                self.assertEqual(self.call('POST', '/settings', {'license': bad}),
                                 (400, {'error': 'The license must be none or amateur.'}))
        status, s = self.call('POST', '/settings', {'license': 'amateur'})
        self.assertEqual((status, s['license']), (200, 'amateur'))
        settings = json.loads((Path(self.tmp.name) / 'handheld' / 'settings.json').read_text())
        self.assertEqual(settings['license'], 'amateur')
        # A new service reads it back; a bad stored value falls back to none.
        again = hh.HandheldService(self.tmp.name, simulate=True, dev_root=str(self.dev), sigint_url=NOBODY,
                                   mesh_url=NOBODY)
        self.assertEqual(again.settings['license'], 'amateur')
        (Path(self.tmp.name) / 'handheld' / 'settings.json').write_text(json.dumps({'license': 'pirate'}))
        again = hh.HandheldService(self.tmp.name, simulate=True, dev_root=str(self.dev), sigint_url=NOBODY,
                                   mesh_url=NOBODY)
        self.assertEqual(again.settings['license'], 'none')

    def test_rules_in_views_and_receive_only(self):
        self.call('POST', '/download', {})
        bid = self.wait_job()['backup_id']
        rules = self.call('GET', '/backups/channels?id=' + bid)[1]['rules']
        # The seed transmits at 0 (146.340), 2 (449.100), 3 (446.000) and 5 (435.000); 1 is receive only.
        self.assertEqual(rules['license'], 'none')
        self.assertEqual([(i['location'], i['name'], i['tx_mhz'], i['rule']) for i in rules['issues']],
                         [(0, 'W7TST', '146.340000', 'no_license'), (2, 'UHF RPT', '449.100000', 'no_license'),
                          (3, 'DCS', '446.000000', 'no_license'), (5, 'XBAND', '435.000000', 'no_license')])
        view = self.call('POST', '/templates/create', {'name': 'Rules', 'backup_id': bid})[1]
        tid = view['template']['id']
        self.assertEqual((view['rules'], view['template']['issues']), (rules, 4))
        self.call('POST', '/templates/channel', {'id': tid, 'location': 10,
                                                 'channel': {'name': 'GMRS', 'rx_mhz': '462.5625', 'mode': 'NFM'}})
        self.call('POST', '/settings', {'license': 'amateur'})
        view = self.call('GET', '/templates/get?id=' + tid)[1]
        self.assertEqual(view['rules'], {'license': 'amateur', 'issues': [
            {'location': 10, 'name': 'GMRS', 'tx_mhz': '462.562500', 'rule': 'frs_gmrs',
             'reason': 'FRS and GMRS need a radio certified for those services (FCC Part 95). The UV-82 is not '
                       'certified for them.'}]})
        self.assertEqual([t['issues'] for t in self.call('GET', '/templates')[1]['templates']], [1])

        path = Path(self.tmp.name) / 'handheld' / 'templates' / (tid + '.json')
        before = json.loads(path.read_text())
        choose = 'Choose the channels to make receive only.'
        where = 'Choose a channel location from 0 to 127.'
        for locations, sentence in (([], choose), ('10', choose), (10, choose), (None, choose), ({'0': 1}, choose),
                                    ([0, 0], choose), (list(range(128)) + [0], choose), ([200], where),
                                    ([-1], where), ([True], where), ([1.5], where), (['0'], where), ([0, None], where),
                                    ([10, 7], 'Channel location 7 is empty.'),
                                    ([7, 10], 'Channel location 7 is empty.')):
            with self.subTest(locations=locations):
                self.assertEqual(self.call('POST', '/templates/receive_only', {'id': tid, 'locations': locations}),
                                 (400, {'error': sentence}))
        self.assertEqual(self.call('POST', '/templates/receive_only', {'id': tid}), (400, {'error': choose}))
        self.assertEqual(self.call('POST', '/templates/receive_only', {'id': tid, 'locations': [0], 'x': 1})[0], 400)
        self.assertEqual(self.call('POST', '/templates/receive_only', {'id': 't20990101-000000', 'locations': [0]}),
                         (404, {'error': 'That template was not found.'}))
        self.assertEqual(json.loads(path.read_text()), before)

        time.sleep(1.1)  # so updated changes
        status, view = self.call('POST', '/templates/receive_only', {'id': tid, 'locations': [10, 0]})
        self.assertEqual(status, 200)
        after = json.loads(path.read_text())
        self.assertNotEqual(after['updated'], before['updated'])
        self.assertEqual(view['template']['updated'], after['updated'])
        for loc in ('0', '10'):
            old = bytes.fromhex(before['records'][loc])
            self.assertEqual(bytes.fromhex(after['records'][loc]), old[:4] + b'\xff' * 4 + old[8:])
        self.assertEqual({k: v for k, v in after['records'].items() if k not in ('0', '10')},
                         {k: v for k, v in before['records'].items() if k not in ('0', '10')})
        channels = {c['location']: c for c in view['channels']}
        self.assertEqual((channels[0]['duplex'], channels[0]['tx_mhz'], channels[0]['name'], channels[0]['rtone']),
                         ('off', None, 'W7TST', 100.0))
        self.assertEqual((channels[10]['duplex'], view['rules']['issues'], view['template']['issues']),
                         ('off', [], 0))
        # Making a receive-only channel receive only again changes nothing in its record.
        self.call('POST', '/templates/receive_only', {'id': tid, 'locations': [1]})
        self.assertEqual(json.loads(path.read_text())['records']['1'], before['records']['1'])
        self.assertEqual(self.call('POST', '/templates/receive_only',
                                   {'id': tid, 'locations': list(range(128))}),
                         (400, {'error': 'Channel location 4 is empty.'}))


def dm32_ch(location, name, rx, tx, tone_mode='', rtone=88.5, ctone=88.5, dtcs=23, rx_dtcs=23, pol='NN', cross='',
            power='High', mode='FM'):
    return {'location': location, 'name': name, 'rx_mhz': rx, 'tx_mhz': tx, 'tone_mode': tone_mode, 'rtone': rtone,
            'ctone': ctone, 'dtcs': dtcs, 'rx_dtcs': rx_dtcs, 'dtcs_polarity': pol, 'cross_mode': cross,
            'power': power, 'mode': mode, 'scan': True, 'bcl': False}


DM32_FIXED_TAIL = ['None', 'Allow TX', 'None', '3', 'Off']


def dm32_row(no, name, rx, tx, power, width, forbid, decode, encode):
    """A DM-32 row written out column by column from the docs."""
    return ','.join([str(no), name, 'Analog', rx, tx, power, width] + DM32_FIXED_TAIL + [forbid] +
                    ['0'] * 8 +['None', 'None', '0', 'Slot 1', '0', 'None', '1', '0', '0', '0', 'None'] +
                    [decode, encode, 'None', 'Carrier/CTC', 'None', 'OFF', '0', '0'])


class Dm32CsvTests(unittest.TestCase):
    """dm32_csv(): the DM-32 CPS channel CSV."""

    def test_dm32_header_and_bands(self):
        self.assertEqual(len(hh.DM32_HEADER), 40)
        self.assertEqual(hh.DM32_HEADER[:3], ('No.', 'Channel Name', 'Channel Type'))
        self.assertEqual(hh.DM32_HEADER[-1], 'PTT ID Display')
        self.assertEqual(hh.DM32_BANDS, ((136000000, 174000000), (400000000, 480000000)))
        text, count, skipped, changes = hh.dm32_csv([])
        self.assertEqual((text, count, skipped, changes), (','.join(hh.DM32_HEADER) + '\r\n', 0, [], []))

    def test_dm32_rows(self):
        channels = [
            dm32_ch(0, 'W7TST', '146.940000', '146.340000', 'Tone', rtone=100.0),
            dm32_ch(1, '', '162.550000', None, power='Low'),
            dm32_ch(2, 'GMRS', '462.562500', '467.562500', 'DTCS', dtcs=754, rx_dtcs=754, pol='NR', mode='NFM'),
            dm32_ch(3, 'X,Y', '446.000000', '446.000000', 'Cross', ctone=67.0, dtcs=23, cross='DTCS->Tone',
                    pol='RN', power='Unknown'),
            dm32_ch(4, 'HI', '500.000000', '500.000000'),
            dm32_ch(5, 'Q"T', '136.000000', '480.000000', 'TSQL', ctone=127.3),
            dm32_ch(6, 'OUT', '146.520000', '520.000000', 'Cross', rtone=88.5, cross='Tone->'),
        ]
        text, count, skipped, changes = hh.dm32_csv(channels, start=5)
        self.assertTrue(text.endswith('\r\n'))
        lines = text.split('\r\n')[:-1]
        self.assertEqual(lines[0], ','.join(hh.DM32_HEADER))
        self.assertEqual(lines[1:], [
            dm32_row(5, 'W7TST', '146.94000', '146.34000', 'High', '25KHz', '1', 'None', '100.0'),
            dm32_row(6, 'CH1', '162.55000', '162.55000', 'Low', '25KHz', '1', 'None', 'None'),
            dm32_row(7, 'GMRS', '462.56250', '467.56250', 'High', '12.5KHz', '1', 'D754I', 'D754N'),
            dm32_row(8, '"X,Y"', '446.00000', '446.00000', 'Low', '25KHz', '1', '67.0', 'D023I'),
            dm32_row(9, '"Q""T"', '136.00000', '480.00000', 'High', '25KHz', '1', '127.3', '127.3'),
            dm32_row(10, 'OUT', '146.52000', '146.52000', 'High', '25KHz', '1', 'None', '88.5'),
        ])
        self.assertEqual(count, 6)
        self.assertEqual(skipped, [{'location': 4, 'name': 'HI',
                                    'reason': "Outside the DM-32's bands (136-174 and 400-480 MHz)."}])
        license_reason = hh.RULE_REASONS['no_license']
        self.assertEqual(changes, [
            {'location': 0, 'name': 'W7TST', 'change': 'Breaks the rules check (%s); exported as receive only.'
             % license_reason},
            {'location': 2, 'name': 'GMRS', 'change': 'Breaks the rules check (%s); exported as receive only.'
             % hh.RULE_REASONS['frs_gmrs']},
            {'location': 3, 'name': 'X,Y', 'change': 'Breaks the rules check (%s); exported as receive only.'
             % license_reason},
            {'location': 5, 'name': 'Q"T', 'change': 'Breaks the rules check (%s); exported as receive only.'
             % hh.RULE_REASONS['not_amateur']},
            {'location': 6, 'name': 'OUT',
             'change': "Transmit frequency outside the DM-32's bands; exported as receive only."},
        ])

    def test_dm32_forbid_off_and_license(self):
        channels = [dm32_ch(0, 'A', '146.520000', '146.520000'), dm32_ch(1, 'B', '148.000000', '148.000000'),
                    dm32_ch(2, 'C', '146.520000', '520.000000')]
        text, count, _, changes = hh.dm32_csv(channels, start=1, forbid_rules=False, license='none')
        rows = text.split('\r\n')[1:-1]
        self.assertEqual([row.split(',')[12] for row in rows], ['0', '0', '1'])
        self.assertEqual([c['location'] for c in changes], [2])
        text, _, _, changes = hh.dm32_csv(channels, license='amateur')
        self.assertEqual([row.split(',')[12] for row in text.split('\r\n')[1:-1]], ['0', '1', '1'])
        self.assertEqual([c['location'] for c in changes], [1, 2])
        self.assertIn('Too close to the edge', changes[0]['change'])

    def test_dm32_filename(self):
        for name, want in (('Field Kit #1', 'field-kit-1-dm32.csv'), ('--!!--', 'template-dm32.csv'),
                           ('ÉÉ', 'template-dm32.csv'), ('a' * 39 + ' b', 'a' * 39 + '-dm32.csv'),
                           ('x' * 50, 'x' * 40 + '-dm32.csv'), ('UHF/VHF  Mix', 'uhf-vhf-mix-dm32.csv')):
            with self.subTest(name=name):
                self.assertEqual(hh.dm32_filename(name), want)


class Dm32ServiceTests(unittest.TestCase):
    """GET /templates/dm32 over HTTP."""
    setUp, tearDown, call = ServiceTests.setUp, ServiceTests.tearDown, ServiceTests.call
    wait_job = ServiceTests.wait_job

    def test_dm32_export(self):
        self.call('POST', '/download', {})
        bid = self.wait_job()['backup_id']
        view = self.call('POST', '/templates/create', {'name': 'Field Kit 1', 'backup_id': bid})[1]
        tid = view['template']['id']
        status, r = self.call('GET', '/templates/dm32?id=' + tid)
        self.assertEqual(status, 200)
        self.assertEqual(set(r), {'filename', 'csv', 'count', 'forbid_tx', 'skipped', 'changes'})
        text, count, skipped, changes = hh.dm32_csv(view['channels'], 1, True, 'none')
        self.assertEqual((r['filename'], r['csv'], r['count'], r['skipped'], r['changes']),
                         ('field-kit-1-dm32.csv', text, count, skipped, changes))
        self.assertEqual(r['forbid_tx'], sum(1 for row in text.split('\r\n')[1:-1] if row.split(',')[12] == '1'))
        self.assertEqual([c['location'] for c in r['changes']], [0, 2, 3, 5])
        r = self.call('GET', '/templates/dm32?id=%s&forbid=0&start=10' % tid)[1]
        self.assertEqual((r['changes'], r['csv'].split('\r\n')[1].split(',')[0]), ([], '10'))
        self.call('POST', '/settings', {'license': 'amateur'})
        r = self.call('GET', '/templates/dm32?id=%s&forbid=1' % tid)[1]
        self.assertEqual(r['csv'], hh.dm32_csv(view['channels'], 1, True, 'amateur')[0])

        start = 'The first channel number must be from 1 to 4000.'
        for bad in ('0', '4001', '-1', '1.5', 'x', '', ' 1', '+1', '99999999999999999999'):
            with self.subTest(start=bad):
                self.assertEqual(self.call('GET', '/templates/dm32?id=%s&start=%s' % (tid, request.quote(bad))),
                                 (400, {'error': start}))
        last = 4001 - count
        self.assertEqual(self.call('GET', '/templates/dm32?id=%s&start=%d' % (tid, last))[0], 200)
        self.assertEqual(self.call('GET', '/templates/dm32?id=%s&start=%d' % (tid, last + 1)),
                         (400, {'error': 'The channels would go past channel 4000. Choose a lower first channel '
                                         'number.'}))
        for bad in ('yes', '', '2', 'true'):
            with self.subTest(forbid=bad):
                self.assertEqual(self.call('GET', '/templates/dm32?id=%s&forbid=%s' % (tid, bad)),
                                 (400, {'error': 'Forbid must be 1 or 0.'}))
        self.assertEqual(self.call('GET', '/templates/dm32?id=t20990101-000000'),
                         (404, {'error': 'That template was not found.'}))
        self.assertEqual(self.call('GET', '/templates/dm32?id=../x'), (404, {'error': 'That template was not found.'}))
        self.assertEqual(self.call('POST', '/templates/dm32', {'id': tid})[0], 405)

        empty = self.call('POST', '/templates/create', {'name': '!!!'})[1]['template']['id']
        self.assertEqual(self.call('GET', '/templates/dm32?id=' + empty),
                         (400, {'error': 'This template has no channels the DM-32 can use.'}))
        self.call('POST', '/templates/channel', {'id': empty, 'location': 3,
                                                 'channel': {'name': 'HI', 'rx_mhz': '500.000'}})
        self.assertEqual(self.call('GET', '/templates/dm32?id=' + empty),
                         (400, {'error': 'This template has no channels the DM-32 can use.'}))
        self.call('POST', '/templates/channel', {'id': empty, 'location': 4, 'channel': {'rx_mhz': '146.520'}})
        r = self.call('GET', '/templates/dm32?id=' + empty)[1]
        self.assertEqual((r['filename'], r['count'], len(r['skipped'])), ('template-dm32.csv', 1, 1))
        self.assertEqual(r['csv'].split('\r\n')[1].split(',')[1], 'CH4')


# Phase 6a: reading the DM-32UV (docs/handheld.md, Phase 6a)

dm32 = hh.fieldcache_dm32
DM32_READ = dm32.read_codeplug
FROM_UV82 = 'That backup is from the Baofeng UV-82.'
FROM_DM32 = 'That backup is from the Baofeng DM-32UV.'
WRITE_FOR_UV82 = 'This template is for the Baofeng UV-82. Choose it under Radio first.'  # phase 6b sentence


def quick_read(port, progress=None):
    """read_codeplug without its pauses, so the tests run fast."""
    return DM32_READ(port, progress, sleep=lambda s: None)


class SilentPort:
    """A port that never answers (a DM-32UV ignoring its first PSEARCH)."""

    def __init__(self):
        self.writes, self.closed = [], False

    def write(self, data):
        self.writes.append(bytes(data))
        return len(data)

    def read(self, n):
        return b''

    def reset_input_buffer(self):
        pass

    def close(self):
        self.closed = True


class Dm32ReadServiceTests(unittest.TestCase):
    """The radio setting, the simulated DM-32UV read job, its backups and /backups/dm32."""
    call, wait_job = ServiceTests.call, ServiceTests.wait_job

    def setUp(self):
        ServiceTests.setUp(self)
        patcher = mock.patch.object(dm32, 'read_codeplug', quick_read)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.folder = Path(self.tmp.name) / 'handheld' / 'backups'

    def tearDown(self):
        ServiceTests.tearDown(self)

    def read_dm32(self):
        self.assertEqual(self.call('POST', '/settings', {'radio': 'dm32'})[0], 200)
        status, r = self.call('POST', '/download', {})
        self.assertEqual((status, r['job']['kind']), (202, 'read'))
        return self.wait_job()

    def read_uv82(self):
        self.call('POST', '/settings', {'radio': 'uv82'})
        self.call('POST', '/download', {})
        return self.wait_job()['backup_id']

    def test_radio_setting(self):
        s = self.call('GET', '/status')[1]
        self.assertEqual((s['radio'], [r['id'] for r in s['radios']]), ('uv82', ['uv82', 'dm32']))
        for bad in ('dm-32', 'DM32', '', 32, None, ['dm32']):
            with self.subTest(radio=bad):
                self.assertEqual(self.call('POST', '/settings', {'radio': bad}),
                                 (400, {'error': 'The radio must be uv82 (Baofeng UV-82) or dm32 (Baofeng DM-32UV).'}))
        status, s = self.call('POST', '/settings', {'radio': 'dm32'})
        self.assertEqual((status, s['radio']), (200, 'dm32'))
        saved = json.loads((Path(self.tmp.name) / 'handheld' / 'settings.json').read_text())
        self.assertEqual(saved['radio'], 'dm32')
        self.assertEqual(hh.HandheldService(self.tmp.name, simulate=True).settings['radio'], 'dm32')

    def test_dm32_read_and_backup(self):
        uv_id = self.read_uv82()
        job = self.read_dm32()
        self.assertEqual((job['state'], job['done'], job['total'], job['error'], job['message']),
                         ('done', 209, 209, None, 'Saved a backup with 7 channels.'))
        bid = job['backup_id']
        self.assertNotEqual(bid, uv_id)
        # Phase 7: simulate mode uses the extended seed (two more live pages: settings 04 and contact index 0B).
        dump = dm32.dump_codeplug(dm32.seed_codeplug(extended=True))
        path = self.folder / (bid + '.dm32')
        self.assertEqual(path.read_bytes(), dump)
        self.assertFalse((self.folder / (bid + '.img')).exists())
        if os.name == 'posix':
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        backups = self.call('GET', '/backups')[1]['backups']
        self.assertEqual([(b['id'], b['radio']) for b in backups], [(bid, 'dm32'), (uv_id, 'uv82')])
        meta = backups[0]
        self.assertEqual(len(meta['created']), 19)
        del meta['created']
        self.assertEqual(meta, {'id': bid, 'radio': 'dm32', 'label': 'Baofeng DM-32UV',
                                'firmware': 'DM32.NRFB.01.050', 'known_model': True, 'channel_count': 7,
                                'size': len(dump), 'complete': True, 'note': None})
        self.assertEqual(self.call('GET', '/status')[1]['backups'], 2)

        status, r = self.call('GET', '/backups/dm32?id=' + bid)
        self.assertEqual(status, 200)
        self.assertEqual(r['backup'], backups[0] | {'created': r['backup']['created']})
        del r['backup']
        self.assertEqual(r, json.loads(json.dumps(dm32.decode_codeplug(dm32.seed_codeplug()))))
        self.assertEqual((len(r['channels']), len(r['zones']), len(r['talk_groups']), len(r['radio_ids'])),
                         (7, 2, 3, 1))

        # The simulated radio lives as long as the service: a second read gives the same backup.
        second = self.read_dm32()['backup_id']
        self.assertEqual((self.folder / (second + '.dm32')).read_bytes(), dump)

    def test_dm32_backup_answers(self):
        uv_id = self.read_uv82()
        bid = self.read_dm32()['backup_id']
        not_found = (404, {'error': 'That backup was not found.'})
        for bad in ('20990101-000000', '../x', 'x', '', bid + '.dm32'):
            with self.subTest(id=bad):
                self.assertEqual(self.call('GET', '/backups/dm32?id=' + request.quote(bad)), not_found)
        self.assertEqual(self.call('GET', '/backups/dm32?id=' + uv_id), (400, {'error': FROM_UV82}))
        for path in ('/backups/channels?id=', '/backups/settings?id='):
            with self.subTest(path=path):
                self.assertEqual(self.call('GET', path + bid), (400, {'error': FROM_DM32}))
                self.assertEqual(self.call('GET', path + uv_id)[0], 200)
        self.assertEqual(self.call('POST', '/backups/dm32', {'id': bid})[0], 405)

        path = self.folder / (bid + '.dm32')
        good = path.read_bytes()
        for damaged in (b'{', b'[]', good.replace(b'fieldcache-dm32-1', b'fieldcache-dm32-9')):
            path.write_bytes(damaged)
            self.assertEqual(self.call('GET', '/backups/dm32?id=' + bid),
                             (500, {'error': 'That backup file is damaged.'}))
        path.write_bytes(good)
        self.assertEqual(self.call('GET', '/backups/dm32?id=' + bid)[0], 200)

    def test_templates_and_write_refused(self):
        uv_id = self.read_uv82()
        self.read_dm32()
        status, view = self.call('POST', '/templates/create', {'name': 'Kit', 'backup_id': uv_id})
        self.assertEqual((status, view['template']['radio'], view['template']['label']),
                         (200, 'uv82', 'Baofeng UV-82'))
        tid = view['template']['id']
        # The radio setting is still dm32: writing is refused before anything is read or sent.
        before = self.call('GET', '/job')[1]['job']
        with mock.patch.object(self.service, '_open_port', side_effect=AssertionError('opened')):
            self.assertEqual(self.call('POST', '/templates/write', {'id': tid}), (400, {'error': WRITE_FOR_UV82}))
            self.assertEqual(self.call('POST', '/templates/write', {'id': 't20990101-000000'}),
                             (404, {'error': 'That template was not found.'}))
        self.assertEqual(self.call('GET', '/job')[1]['job']['id'], before['id'])
        # The UV-82 still writes once it is chosen again.
        self.call('POST', '/settings', {'radio': 'uv82'})
        self.assertEqual(self.call('POST', '/templates/write', {'id': tid})[0], 202)
        self.assertEqual(self.wait_job()['state'], 'done')

    def test_write_job_checks_radio(self):
        # The write job checks the setting again before it opens the port.
        job = self.service._new_job('write', 'Reading the radio before writing: block 0 of 102.', 't20990101-000000')
        self.service.settings['radio'] = 'dm32'
        with mock.patch.object(self.service, '_open_port', side_effect=AssertionError('opened')):
            self.service._run_write(job, 'simulated', 'Kit', {})
        self.assertEqual((job['state'], job['error']), ('failed', WRITE_FOR_UV82))

    def test_delete(self):
        bid = self.read_dm32()['backup_id']
        self.assertEqual(self.call('POST', '/backups/delete', {'id': bid}), (200, {'deleted': bid}))
        self.assertFalse(list(self.folder.glob(bid + '*')))
        self.assertEqual(self.call('POST', '/backups/delete', {'id': bid}), (404, {'error': 'That backup was not found.'}))
        self.assertEqual(self.call('GET', '/backups')[1]['backups'], [])

    def test_ids_and_limit_count_both_kinds(self):
        now = time.localtime()
        base = time.strftime('%Y%m%d-%H%M%S', now)
        (self.folder / (base + '.dm32')).write_bytes(b'')
        self.assertEqual(self.service._free_backup_id(now), base + '-2')
        (self.folder / (base + '.dm32')).unlink()
        for i in range(50):
            (self.folder / ('20260101-000000-%d.json' % (i + 2))).write_text(json.dumps({'radio': 'dm32'}))
            (self.folder / ('20260102-000000-%d.json' % (i + 2))).write_text(json.dumps({'radio': 'uv82'}))
        self.call('POST', '/settings', {'radio': 'dm32'})
        self.assertEqual(self.call('POST', '/download', {}),
                         (400, {'error': 'There are already 100 backups. Delete some first.'}))

    def test_busy(self):
        self.service.sim_dm32.delay = 0.1
        self.call('POST', '/settings', {'radio': 'dm32'})
        status, r = self.call('POST', '/download', {})
        self.assertEqual((status, r['job']['total'], r['job']['done']), (202, 200, 0))
        self.assertEqual(r['job']['message'], 'Reading block 0 of 200.')
        self.assertEqual(self.call('POST', '/download', {}), (409, {'error': 'A download is already running.'}))
        self.assertEqual(self.wait_job()['state'], 'done')


class Dm32ReadJobTests(unittest.TestCase):
    """The DM-32UV read job in-process: the retry, the port settings, closing and the errors."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.service = hh.HandheldService(self.tmp.name, simulate=True, sim_delay=0, sigint_url=NOBODY,
                                          mesh_url=NOBODY)
        patcher = mock.patch.object(dm32, 'read_codeplug', quick_read)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.opened = []

    def run_job(self, ports):
        ports = list(ports)

        def open_port(device, radio='uv82'):
            self.assertEqual((device, radio), ('simulated', 'dm32'))
            port = ports.pop(0)
            self.opened.append((time.monotonic(), port))
            return port

        job = self.service._new_job('read', 'Reading block 0 of 200.', total=200)
        with mock.patch.object(self.service, '_open_port', open_port):
            self.service._run_dm32_download(job, 'simulated')
        return job

    def test_retry_after_no_answer(self):
        silent, radio = SilentPort(), dm32.SimulatedDM32()
        radio.close = mock.Mock()
        job = self.run_job([silent, radio])
        self.assertEqual((job['state'], job['done'], job['total']), ('done', 207, 207))
        self.assertEqual(silent.writes, [b'PSEARCH'])
        self.assertTrue(silent.closed)
        radio.close.assert_called_once_with()
        self.assertGreaterEqual(self.opened[1][0] - self.opened[0][0], 0.39)
        self.assertTrue(job['backup_id'])
        for data in radio.writes:
            dm32.check_outgoing(data)
            self.assertNotEqual(data[:1], b'\x57')

    def test_two_silent_tries_fail(self):
        first, second = SilentPort(), SilentPort()
        job = self.run_job([first, second])
        self.assertEqual((job['state'], job['error'], job['message']),
                         ('failed', dm32.NO_ANSWER, 'The download failed.'))
        self.assertTrue(first.closed and second.closed)
        self.assertEqual(len(self.opened), 2)
        self.assertEqual(self.service.list_backups(), {'backups': []})

    def test_other_errors_do_not_retry(self):
        class WrongRadio(dm32.SimulatedDM32):
            def read(self, n):
                data = super().read(n)
                return data.replace(b'DP570UV', b'UV5R   ')

        job = self.run_job([WrongRadio()])
        self.assertEqual((job['state'], job['error']), ('failed', dm32.NOT_DM32 % 'UV5R'))
        self.assertEqual(len(self.opened), 1)

    def test_forbidden_bytes_and_lost_connection(self):
        with mock.patch.object(dm32, 'read_codeplug', side_effect=dm32.ForbiddenBytes('no')):
            job = self.run_job([SilentPort()])
        self.assertEqual(job['error'], 'The download stopped because of an internal error. Nothing more was sent.')
        with mock.patch.object(dm32, 'read_codeplug', side_effect=OSError('unplugged')):
            job = self.run_job([SilentPort()])
        self.assertEqual(job['error'], hh.DOWNLOAD_LOST)
        with mock.patch.object(self.service, '_save_dm32_backup', side_effect=OSError('disk full')):
            job = self.run_job([dm32.SimulatedDM32()])
        self.assertEqual(job['error'], hh.DOWNLOAD_LOST)

    def test_real_port_settings(self):
        opened = []

        class FakeSerial:
            def __init__(self, *args, **kwargs):
                opened.append((args, kwargs))

        fake = mock.Mock(Serial=FakeSerial, EIGHTBITS=8, PARITY_NONE='N', STOPBITS_ONE=1,
                         SerialException=OSError)
        with mock.patch.dict('sys.modules', {'serial': fake}):
            self.service._open_port('/dev/ttyUSB0', 'dm32')
            self.service._open_port('/dev/ttyUSB0')
        self.assertEqual(opened, [
            (('/dev/ttyUSB0', 115200), {'bytesize': 8, 'parity': 'N', 'stopbits': 1, 'timeout': 5,
                                        'write_timeout': 2}),
            (('/dev/ttyUSB0', 9600), {'bytesize': 8, 'parity': 'N', 'stopbits': 1, 'timeout': 1,
                                      'write_timeout': 2}),
        ])

    def test_no_channel_data_logged(self):
        with self.assertLogs(hh.log, level='INFO') as logs:
            hh.log.disabled = False
            try:
                self.run_job([SilentPort(), dm32.SimulatedDM32()])
            finally:
                hh.log.disabled = True
        text = '\n'.join(logs.output)
        for secret in ('SIMPLEX 2M', 'FIELDCACHE', '1234567', 'Home'):
            self.assertNotIn(secret, text)


# Phase 6b: writing to the DM-32UV (docs/handheld.md, Phase 6b)

DM32_WRITE = dm32.write_pages
SEED_VIEW = json.loads(json.dumps(dm32.decode_codeplug(dm32.seed_codeplug())))
NUMBER = 'Choose a channel number from 1 to 4000.'
WRITE_FOR_DM32 = 'This template is for the Baofeng DM-32UV. Choose it under Radio first.'
FRS_UV82 = 'FRS and GMRS need a radio certified for those services (FCC Part 95). The UV-82 is not certified for them.'


def quick_write(port, pages, expected, progress=None):
    """write_pages without its pauses."""
    return DM32_WRITE(port, pages, expected, progress, sleep=lambda s: None)


def strip_warnings(channels):
    return [{k: v for k, v in channel.items() if k != 'tx_warning'} for channel in channels]


def by_number(view):
    return {channel['number']: channel for channel in view['channels']}


class Dm32TemplateTests(unittest.TestCase):
    """DM-32UV templates over HTTP with the simulated radio: create, edit, import, write and restore."""
    call, wait_job = ServiceTests.call, ServiceTests.wait_job

    def setUp(self):
        ServiceTests.setUp(self)
        for name, quick in (('read_codeplug', quick_read), ('write_pages', quick_write)):
            patcher = mock.patch.object(dm32, name, quick)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.call('POST', '/settings', {'radio': 'dm32', 'license': 'amateur'})
        self.call('POST', '/download', {})
        self.backup_id = self.wait_job()['backup_id']
        status, self.view = self.call('POST', '/templates/create', {'name': 'DM kit', 'backup_id': self.backup_id})
        self.assertEqual(status, 200)
        self.tid = self.view['template']['id']

    def tearDown(self):
        ServiceTests.tearDown(self)

    def uv82_template(self, name, channels):
        tid = self.call('POST', '/templates/create', {'name': name})[1]['template']['id']
        for location, channel in channels:
            self.assertEqual(self.call('POST', '/templates/channel', {'id': tid, 'location': location,
                                                                      'channel': channel})[0], 200)
        return tid

    def test_template_from_backup(self):
        view = self.view
        meta = view['template']
        self.assertEqual({k: meta[k] for k in ('name', 'radio', 'label', 'source_backup', 'channel_count', 'issues',
                                               'tx_warnings')},
                         {'name': 'DM kit', 'radio': 'dm32', 'label': 'Baofeng DM-32UV', 'source_backup': self.backup_id,
                          'channel_count': 7, 'issues': 0, 'tx_warnings': 0})
        self.assertEqual((view['radio'], view['firmware']), ('dm32', 'DM32.NRFB.01.050'))
        self.assertEqual(strip_warnings(view['channels']), SEED_VIEW['channels'])
        for key in ('zones', 'talk_groups', 'radio_ids'):
            self.assertEqual(view[key], SEED_VIEW[key])
        self.assertEqual((view['free_channels'], view['free_zones']), (83, 26))
        self.assertEqual(view['rules'], {'license': 'amateur', 'issues': []})
        # Channel 5 (digital) transmits on 446 MHz, inside 70 cm; the NOAA channel 3 is receive only.
        self.assertEqual([c['number'] for c in view['channels'] if c['tx_warning']], [])
        # Phase 7: the backup's live TEMPLATE_IDS pages (never the settings page 04); context only page 43, which
        # the seed does not have.
        saved = json.loads((Path(self.tmp.name) / 'handheld' / 'templates' / (self.tid + '.json')).read_text())
        self.assertEqual((sorted(saved['pages']), sorted(saved['context']), saved['radio'], saved['firmware']),
                         (['0B', '12', '13', '42', '44', '5C', '67'], [], 'dm32', 'DM32.NRFB.01.050'))
        self.assertIs(view['contacts_editable'], True)
        self.assertEqual(saved['pages']['12'], dm32.page_set(dm32.seed_codeplug())[0x12].hex())
        self.assertEqual(self.call('GET', '/templates/get?id=' + self.tid), (200, view))
        listed = self.call('GET', '/templates')[1]['templates']
        self.assertEqual(listed, [meta])
        # A new empty template is a UV-82 template, as before.
        empty = self.call('POST', '/templates/create', {'name': 'Empty'})[1]['template']
        self.assertEqual((empty['radio'], empty['label']), ('uv82', 'Baofeng UV-82'))

    def test_tx_warning_and_dm32_rules(self):
        status, view = self.call('POST', '/templates/channel', {'id': self.tid, 'channel': {
            'name': 'GMRS', 'rx_mhz': '462.5625', 'bandwidth': '12.5 kHz'}})
        self.assertEqual(status, 200)
        channel = by_number(view)[87]
        self.assertEqual(channel['tx_warning'], hh.TX_WARNING % '462.5625')
        self.assertEqual(view['rules']['issues'], [{
            'location': 87, 'name': 'GMRS', 'tx_mhz': '462.56250', 'rule': 'frs_gmrs',
            'reason': 'FRS and GMRS need a radio certified for those services (FCC Part 95). The DM-32UV is not '
                      'certified for them.'}])
        self.assertEqual(view['template']['issues'], 1)
        murs = hh.check_rules([{'location': 1, 'name': 'M', 'tx_mhz': '151.820', 'mode': 'NFM'}], 'none', 'dm32')
        self.assertEqual(murs[0]['reason'], 'MURS needs a radio certified for MURS (FCC Part 95). The DM-32UV is not '
                                            'certified for it.')
        self.assertEqual(hh.check_rules([{'location': 1, 'name': 'M', 'tx_mhz': '151.820', 'mode': 'NFM'}],
                                        'none')[0]['reason'], hh.RULE_REASONS['murs'])
        status, view = self.call('POST', '/templates/receive_only', {'id': self.tid, 'locations': [87]})
        self.assertEqual((by_number(view)[87]['tx_warning'], view['rules']['issues']), (None, []))

    def test_add_and_change_channel(self):
        new = {'name': 'TEMP 87', 'rx_mhz': '147.000', 'power': 'Low'}
        status, view = self.call('POST', '/templates/channel', {'id': self.tid, 'channel': new, 'zone': 1})
        self.assertEqual(status, 200)
        channel = by_number(view)[87]
        self.assertEqual((channel['name'], channel['rx_mhz'], channel['tx_mhz'], channel['power'], channel['mode']),
                         ('TEMP 87', '147.00000', '147.00000', 'Low', 'Analog'))
        self.assertEqual(view['zones'][0]['channels'], [1, 2, 3, 5, 87])
        self.assertEqual(view['free_channels'], 82)
        self.assertNotEqual(view['template']['updated'], '')
        status, view = self.call('POST', '/templates/channel', {'id': self.tid, 'number': 2, 'channel': {
            'name': 'RPT TWO', 'rx_mhz': '146.940', 'tx_mhz': '146.340', 'rx_tone': '100.0', 'tx_tone': '100.0'}})
        channel = by_number(view)[2]
        self.assertEqual((status, channel['name'], channel['tx_mhz'], channel['rx_tone']),
                         (200, 'RPT TWO', '146.34000', '100.0'))

    def test_channel_refusals(self):
        new = {'name': 'X', 'rx_mhz': '147.000'}
        before = self.call('GET', '/templates/get?id=' + self.tid)[1]
        for bad in ('3', True, 1.5, 0, 4001, None):
            with self.subTest(number=bad):
                self.assertEqual(self.call('POST', '/templates/channel', {'id': self.tid, 'number': bad,
                                                                         'channel': new}),
                                 (400, {'error': NUMBER}))
        cases = [
            ({'location': 3, 'channel': new}, 'Unknown field: location.'),
            ({'number': 2, 'channel': new, 'zone': 1}, 'A zone can be chosen only for a new channel.'),
            ({'number': 2, 'channel': new, 'zone': None}, 'A zone can be chosen only for a new channel.'),
            ({'channel': new, 'zone': '1'}, 'Choose a zone from the list.'),
            ({'channel': new, 'zone': 9}, 'Choose a zone from the list.'),
            ({'channel': dict(new, mode='Digital')}, 'Choose a talk group for a digital channel that can transmit.'),
            ({'channel': dict(new, mode='Digital', color_code=16)}, 'A color code must be from 0 to 15.'),
            ({'number': 4, 'channel': new}, 'Channel 4 is empty.'),
            ({'channel': dict(new, rx_mhz='500.000')},
             'The receive frequency must be from 136 to 174 MHz or from 400 to 480 MHz.'),
            ({'channel': dict(new, bogus=1)}, 'Unknown channel field: bogus.'),
        ]
        for body, sentence in cases:
            with self.subTest(body=body):
                self.assertEqual(self.call('POST', '/templates/channel', dict(body, id=self.tid)),
                                 (400, {'error': sentence}))
        self.assertEqual(self.call('GET', '/templates/get?id=' + self.tid)[1], before)
        # UV-82 templates keep location and refuse number and zone.
        uv = self.uv82_template('UV', [])
        self.assertEqual(self.call('POST', '/templates/channel', {'id': uv, 'number': 1, 'channel': new}),
                         (400, {'error': 'Unknown field: number.'}))

    def test_remove_receive_only_move_export(self):
        self.call('POST', '/templates/channel', {'id': self.tid, 'channel': {'name': 'A', 'rx_mhz': '147.000'},
                                                 'zone': 1})
        status, view = self.call('POST', '/templates/remove', {'id': self.tid, 'number': 87})
        self.assertEqual((status, 87 in by_number(view), view['free_channels']), (200, False, 83))
        self.assertEqual(view['zones'][0]['channels'], [1, 2, 3, 5])
        for number, sentence in ((4, 'Channel 4 is empty.'), ('1', NUMBER), (None, NUMBER)):
            with self.subTest(number=number):
                self.assertEqual(self.call('POST', '/templates/remove', {'id': self.tid, 'number': number}),
                                 (400, {'error': sentence}))
        self.assertEqual(self.call('POST', '/templates/remove', {'id': self.tid, 'location': 1}),
                         (400, {'error': 'Unknown field: location.'}))
        status, view = self.call('POST', '/templates/receive_only', {'id': self.tid, 'locations': [1, 5]})
        self.assertEqual((status, by_number(view)[1]['receive_only'], by_number(view)[5]['receive_only']),
                         (200, True, True))
        for bad, sentence in (([], hh.RECEIVE_ONLY_LOCATIONS), ('1', hh.RECEIVE_ONLY_LOCATIONS), ([0], NUMBER),
                              ([True], NUMBER), ([2, 4], 'Channel 4 is empty.'), ([2, 2], hh.RECEIVE_ONLY_LOCATIONS)):
            with self.subTest(locations=bad):
                self.assertEqual(self.call('POST', '/templates/receive_only', {'id': self.tid, 'locations': bad}),
                                 (400, {'error': sentence}))
        self.assertFalse(by_number(self.call('GET', '/templates/get?id=' + self.tid)[1])[2]['receive_only'])
        self.assertEqual(self.call('POST', '/templates/move', {'id': self.tid, 'from': 1, 'to': 2}),
                         (400, {'error': 'Moving channels works only in UV-82 templates.'}))
        self.assertEqual(self.call('GET', '/templates/dm32?id=' + self.tid),
                         (400, {'error': 'Exporting works only for UV-82 templates.'}))
        status, view = self.call('POST', '/templates/rename', {'id': self.tid, 'name': 'Renamed'})
        self.assertEqual((status, view['template']['name'], view['radio']), (200, 'Renamed', 'dm32'))

    def test_create_refusals_and_damaged_file(self):
        folder = Path(self.tmp.name) / 'handheld' / 'backups'
        path = folder / (self.backup_id + '.dm32')
        good = path.read_bytes()
        path.write_bytes(b'{')
        self.assertEqual(self.call('POST', '/templates/create', {'name': 'X', 'backup_id': self.backup_id}),
                         (500, {'error': 'That backup file is damaged.'}))
        codeplug = dm32.seed_codeplug()
        zones = [page for page, block in codeplug['page_ids'].items() if block == 0x5C][0]
        codeplug['page_ids'][zones] = 0xFF
        del codeplug['pages'][zones]
        path.write_bytes(dm32.dump_codeplug(codeplug))
        self.assertEqual(self.call('POST', '/templates/create', {'name': 'X', 'backup_id': self.backup_id}),
                         (400, {'error': "This backup does not have the radio's channel and zone memory. Read the "
                                         "radio again."}))
        path.write_bytes(good)
        template = Path(self.tmp.name) / 'handheld' / 'templates' / (self.tid + '.json')
        saved = json.loads(template.read_text())
        saved['pages']['12'] = saved['pages']['12'][:-2] + '13'  # byte 0xFFF no longer the id
        template.write_text(json.dumps(saved))
        self.assertEqual(self.call('GET', '/templates/get?id=' + self.tid),
                         (500, {'error': 'That template file is damaged.'}))
        self.assertEqual(self.call('GET', '/templates')[1]['templates'], [])

    def test_import(self):
        uid = self.uv82_template('Trail Kit Long Name', [
            (0, {'name': 'SIMPLX', 'rx_mhz': '146.520', 'tone_mode': 'Tone', 'rtone': 100.0}),
            (1, {'name': 'NOAA', 'rx_mhz': '162.550', 'duplex': 'off'}),
            (2, {'name': 'UHF', 'rx_mhz': '440.000', 'mode': 'NFM', 'power': 'Low', 'tone_mode': 'DTCS', 'dtcs': 23,
                 'rx_dtcs': 23, 'dtcs_polarity': 'NR'}),
            (3, {'name': 'OUT', 'rx_mhz': '500.000'}),
            (4, {'name': 'FRS1', 'rx_mhz': '462.5625', 'mode': 'NFM', 'scan': False}),
            (5, {'name': 'SPLIT', 'rx_mhz': '446.000', 'duplex': 'split', 'tx_mhz': '490.000'}),
            (6, {'name': '', 'rx_mhz': '145.500'}),
        ])
        status, view = self.call('POST', '/templates/import', {'id': self.tid, 'from': uid})
        self.assertEqual(status, 200)
        self.assertEqual(view['import'], {
            'added': 6, 'first_number': 87, 'zones': ['Trail Kit'],
            'skipped': [{'location': 3, 'name': 'OUT', 'reason': hh.DM32_SKIP}],
            'changes': [{'location': 4, 'name': 'FRS1', 'change': hh.DM32_RULES % FRS_UV82},
                        {'location': 5, 'name': 'SPLIT', 'change': hh.DM32_TX_OUT}]})
        got = by_number(view)
        want = [
            ('SIMPLX', '146.52000', '146.52000', False, 'High', '25 kHz', True, None, '100.0'),
            ('NOAA', '162.55000', '162.55000', True, 'High', '25 kHz', True, None, None),
            ('UHF', '440.00000', '440.00000', False, 'Low', '12.5 kHz', True, 'D023I', 'D023N'),
            ('FRS1', '462.56250', '462.56250', True, 'High', '12.5 kHz', False, None, None),
            ('SPLIT', '446.00000', '446.00000', True, 'High', '25 kHz', True, None, None),
            ('CH6', '145.50000', '145.50000', False, 'High', '25 kHz', True, None, None),
        ]
        for k, row in enumerate(want):
            c = got[87 + k]
            self.assertEqual((c['name'], c['rx_mhz'], c['tx_mhz'], c['receive_only'], c['power'], c['bandwidth'],
                              c['scan'], c['rx_tone'], c['tx_tone'], c['mode']), row + ('Analog',))
        self.assertEqual(view['zones'][-1], {'number': 3, 'name': 'Trail Kit', 'channels': list(range(87, 93))})
        self.assertEqual(self.call('GET', '/templates/get?id=' + self.tid)[1]['free_channels'], 77)

    def test_import_refusals_capacity_and_zones(self):
        empty = self.uv82_template('Empty', [])
        big = self.uv82_template('Big Template', [(loc, {'name': 'B%d' % loc, 'rx_mhz': '%.3f' % (146 + loc * 0.01)})
                                                  for loc in range(100)])
        missing = 't20990101-000000'
        for body, answer in (
                ({'id': empty, 'from': empty}, (400, 'Add channels to a DM-32UV template.')),
                ({'id': self.tid, 'from': self.tid}, (400, 'Choose a UV-82 template to add from.')),
                ({'id': missing, 'from': empty}, (404, 'That template was not found.')),
                ({'id': self.tid, 'from': missing}, (404, 'That template was not found.')),
                ({'id': self.tid, 'from': empty}, (400, 'That template has no channels the DM-32 can use.')),
                ({'id': self.tid, 'from': big},
                 (400, 'Only 83 more channels fit in this DM-32UV template; 100 would be added.')),
                ({'id': self.tid, 'from': empty, 'zone': 1}, (400, 'Unknown field: zone.'))):
            with self.subTest(body=body):
                status, r = self.call('POST', '/templates/import', body)
                self.assertEqual((status, r.get('error')), answer)
        self.assertEqual(self.call('GET', '/templates/get?id=' + self.tid)[1], self.view)
        for loc in range(70, 100):
            self.call('POST', '/templates/remove', {'id': big, 'location': loc})
        status, view = self.call('POST', '/templates/import', {'id': self.tid, 'from': big})
        self.assertEqual((status, view['import']['added'], view['import']['first_number'], view['import']['zones']),
                         (200, 70, 87, ['Big Templa', 'Big Temp 2']))
        zones = {zone['name']: zone['channels'] for zone in view['zones']}
        self.assertEqual((zones['Big Templa'], zones['Big Temp 2']), (list(range(87, 151)), list(range(151, 157))))
        self.assertEqual(hh.dm32_zone_names('éé  ', 2), ['Imported', 'Imported 2'])
        # No room for the zones: nothing changes.
        small = self.uv82_template('Small', [(0, {'rx_mhz': '146.520'})])
        pages = dict(self.service._load_template(self.tid)['pages'])
        with mock.patch.object(dm32, 'free_zones', return_value=0):
            self.assertEqual(self.call('POST', '/templates/import', {'id': self.tid, 'from': small}),
                             (400, {'error': 'There is no room for another zone in this DM-32UV template.'}))
        self.assertEqual(self.service._load_template(self.tid)['pages'], pages)

    def test_write_and_restore(self):
        self.call('POST', '/templates/channel', {'id': self.tid, 'channel': {'name': 'NEW', 'rx_mhz': '147.000'},
                                                 'zone': 2})
        self.call('POST', '/templates/receive_only', {'id': self.tid, 'locations': [85]})
        final = self.call('GET', '/templates/get?id=' + self.tid)[1]
        status, r = self.call('POST', '/templates/write', {'id': self.tid})
        self.assertEqual(status, 202)
        job = r['job']
        self.assertEqual({k: job[k] for k in ('kind', 'radio', 'title', 'template_id', 'restore_backup_id', 'stage')},
                         {'kind': 'write', 'radio': 'dm32', 'title': 'Writing DM kit', 'template_id': self.tid,
                          'restore_backup_id': None, 'stage': 'before'})
        self.assertEqual(self.call('POST', '/download', {}), (409, {'error': 'A write to the radio is running.'}))
        job = self.wait_job()
        self.assertEqual((job['state'], job['message'], job['written'], job['stage']),
                         ('done', 'Wrote 3 memory pages. Reading the radio back matched the template.', 3, 'check'))
        metas = {m['id']: m for m in self.call('GET', '/backups')[1]['backups']}
        self.assertEqual((metas[job['before_backup_id']]['note'], metas[job['after_backup_id']]['note']),
                         ('Before writing DM kit', 'After writing DM kit'))
        self.assertEqual(job['backup_id'], job['after_backup_id'])
        after = self.call('GET', '/backups/dm32?id=' + job['after_backup_id'])[1]
        self.assertEqual((after['channels'], after['zones']), (strip_warnings(final['channels']), final['zones']))
        self.assertEqual((after['talk_groups'], after['radio_ids']), (SEED_VIEW['talk_groups'], SEED_VIEW['radio_ids']))
        # The simulated radio moved the written pages; only writable ids were ever sent.
        radio = self.service.sim_dm32
        sent = [data for data in radio.writes if data[:1] == b'\x57']
        self.assertEqual(len(sent), 3)
        self.assertEqual(sorted(data[-1] for data in sent), [0x12, 0x13, 0x5C])
        self.assertEqual(radio.codeplug()['page_ids'][0x020000], 0x00)

        self.call('POST', '/templates/write', {'id': self.tid})
        job = self.wait_job()
        self.assertEqual((job['state'], job['message'], job['written'], job['after_backup_id']),
                         ('done', 'The radio already matches this template. Nothing was written.', 0, None))

        status, r = self.call('POST', '/backups/restore', {'id': self.backup_id})
        self.assertEqual(status, 202)
        self.assertEqual({k: r['job'][k] for k in ('kind', 'title', 'template_id', 'restore_backup_id')},
                         {'kind': 'restore', 'title': 'Restoring backup %s' % self.backup_id, 'template_id': None,
                          'restore_backup_id': self.backup_id})
        self.assertEqual(self.call('POST', '/backups/restore', {'id': self.backup_id}),
                         (409, {'error': 'A write to the radio is running.'}))
        job = self.wait_job()
        self.assertEqual((job['state'], job['message'], job['written']),
                         ('done', 'Wrote 3 memory pages. Reading the radio back matched the backup.', 3))
        metas = {m['id']: m for m in self.call('GET', '/backups')[1]['backups']}
        self.assertEqual((metas[job['before_backup_id']]['note'], metas[job['after_backup_id']]['note']),
                         ('Before restoring %s' % self.backup_id, 'After restoring %s' % self.backup_id))
        after = self.call('GET', '/backups/dm32?id=' + job['after_backup_id'])[1]
        for key in ('channels', 'zones', 'talk_groups', 'radio_ids'):
            self.assertEqual(after[key], SEED_VIEW[key])
        self.call('POST', '/backups/restore', {'id': self.backup_id})
        self.assertEqual(self.wait_job()['message'], 'The radio already matches this backup. Nothing was written.')
        read = self.call('GET', '/job')[1]['job']
        self.assertEqual(read['radio'], 'dm32')

    def test_radio_match_refusals(self):
        uv_template = self.uv82_template('UV', [(0, {'rx_mhz': '146.520'})])
        self.call('POST', '/settings', {'radio': 'uv82'})
        self.call('POST', '/download', {})
        uv_backup = self.wait_job()['backup_id']
        before = self.call('GET', '/job')[1]['job']['id']
        with mock.patch.object(self.service, '_open_port', side_effect=AssertionError('opened')):
            for path, body, answer in (
                    ('/templates/write', {'id': self.tid}, (400, WRITE_FOR_DM32)),
                    ('/templates/write', {'id': 't20990101-000000'}, (404, 'That template was not found.')),
                    ('/backups/restore', {'id': self.backup_id},
                     (400, 'This backup is from the Baofeng DM-32UV. Choose it under Radio first.')),
                    ('/backups/restore', {'id': uv_backup},
                     (400, 'Restoring works with DM-32UV backups. For a UV-82 backup, make a template from it and '
                           'write that.')),
                    ('/backups/restore', {'id': '20990101-000000'}, (404, 'That backup was not found.')),
                    ('/backups/restore', {'id': '../x'}, (404, 'That backup was not found.')),
                    ('/backups/restore', {'id': self.backup_id, 'x': 1}, (400, 'Unknown field: x.'))):
                with self.subTest(path=path, body=body):
                    status, r = self.call('POST', path, body)
                    self.assertEqual((status, r.get('error')), answer)
            self.call('POST', '/settings', {'radio': 'dm32'})
            self.assertEqual(self.call('POST', '/templates/write', {'id': uv_template}),
                             (400, {'error': WRITE_FOR_UV82}))
        self.assertEqual(self.call('GET', '/job')[1]['job']['id'], before)
        # A restore needs room for two backups.
        folder = Path(self.tmp.name) / 'handheld' / 'backups'
        for i in range(97):
            (folder / ('20260101-000000-%d.json' % (i + 2))).write_text(json.dumps({'radio': 'dm32'}))
        self.assertEqual(self.call('POST', '/backups/restore', {'id': self.backup_id}),
                         (400, {'error': 'Writing makes two backups. Delete some backups first.'}))


class RecordingPort:
    """Passes everything to a simulated DM-32UV; answers 57 frames itself when refuse is set."""

    def __init__(self, radio, refuse=None, log=None):
        self.radio, self.refuse, self.log, self.pending = radio, refuse, log, b''
        self.closed = False

    def write(self, data):
        if self.log is not None:
            self.log.append(bytes(data))
        if data[:1] == b'\x57' and self.refuse is not None:
            self.pending = self.refuse
            return len(data)
        return self.radio.write(data)

    def read(self, n):
        if self.pending:
            data, self.pending = self.pending[:n], self.pending[n:]
            return data
        return self.radio.read(n)

    def reset_input_buffer(self):
        self.radio.reset_input_buffer()

    def close(self):
        self.closed = True


class Dm32WriteJobTests(unittest.TestCase):
    """The DM-32UV write job in-process: firmware and page checks, refused writes, retries and closing."""

    def setUp(self):
        Dm32ReadJobTests.setUp(self)
        patcher = mock.patch.object(dm32, 'write_pages', quick_write)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.service.settings['radio'] = 'dm32'
        self.target = dm32.page_set(dm32.seed_codeplug())
        self.target = {block: page for block, page in self.target.items() if block in dm32.WRITABLE_IDS}
        # Channel 1 becomes receive only.
        page = bytearray(self.target[0x12])
        page[0x10 + 0x18] |= 0x08
        self.target[0x12] = bytes(page)
        self.sent = []

    def run_job(self, ports, what='template'):
        ports = list(ports)

        def open_port(device, radio='uv82'):
            self.assertEqual((device, radio), ('simulated', 'dm32'))
            port = ports.pop(0)
            self.opened.append((time.monotonic(), port))
            return port

        job = self.service._new_job('write' if what == 'template' else 'restore', 'Reading.', total=200,
                                    radio='dm32')
        with mock.patch.object(self.service, '_open_port', open_port):
            self.service._run_dm32_write(job, 'simulated', dict(self.target), what, 'Kit')
        return job

    def frames(self):
        return [data for data in self.sent if data[:1] == b'\x57']

    def test_success_three_sessions(self):
        radio = dm32.SimulatedDM32(relocate=True)
        ports = [RecordingPort(radio, log=self.sent) for _ in range(3)]
        job = self.run_job(ports)
        self.assertEqual((job['state'], job['message'], job['written']),
                         ('done', 'Wrote 1 memory pages. Reading the radio back matched the template.', 1))
        self.assertTrue(all(port.closed for port in ports))
        self.assertGreaterEqual(self.opened[1][0] - self.opened[0][0], 0.39)
        self.assertEqual(len(self.frames()), 1)
        allowed = {page: block for page, block in dm32.seed_codeplug()['page_ids'].items()
                   if block in dm32.WRITABLE_IDS}
        dm32.check_write(self.frames()[0], allowed)
        for data in self.sent:
            if data[:1] != b'\x57':
                dm32.check_outgoing(data)
        self.assertNotIn(b'\x01\xf0\xff', b''.join(data[1:4] for data in self.frames()))
        self.assertTrue(dm32.page_set(radio.codeplug())[0x12][0x10 + 0x18] & 0x08)

    def test_untested_firmware(self):
        codeplug = dm32.seed_codeplug()
        codeplug['vframes']['01'] = b'DM32.99.99.999'
        job = self.run_job([RecordingPort(dm32.SimulatedDM32(codeplug), log=self.sent)])
        self.assertEqual(job['error'], 'Field Cache writes only to DM-32UV radios with tested firmware '
                                       '(DM32.NRFB.01.050 or DM32.01.01.046). This radio reported firmware '
                                       'DM32.99.99.999. Nothing was written.')
        self.assertTrue(job['before_backup_id'])
        self.assertEqual((self.frames(), len(self.opened)), ([], 1))
        meta = self.service._read_meta(job['before_backup_id'])
        self.assertEqual(meta['note'], 'Before writing Kit')

    def test_missing_pages(self):
        codeplug = dm32.seed_codeplug()
        for block in (0x13, 0x5C):
            page = [p for p, b in codeplug['page_ids'].items() if b == block][0]
            codeplug['page_ids'][page] = 0xFF
            del codeplug['pages'][page]
        job = self.run_job([RecordingPort(dm32.SimulatedDM32(codeplug), log=self.sent)], what='backup')
        self.assertEqual(job['error'], 'The radio does not have the memory pages 0x13, 0x5C that this backup uses. '
                                       'Nothing was written.')
        self.assertEqual(self.frames(), [])
        self.assertEqual(self.service._read_meta(job['before_backup_id'])['note'], 'Before restoring Kit')

    def test_refused_write(self):
        radio = dm32.SimulatedDM32()
        job = self.run_job([RecordingPort(radio), RecordingPort(radio, refuse=b'\x00', log=self.sent)])
        self.assertEqual(job['error'], dm32.WRITE_REFUSED % 0x020000 + ' The backup made before writing is %s.'
                         % job['before_backup_id'])
        self.assertEqual((len(self.frames()), len(self.opened), job['after_backup_id']), (1, 2, None))

    def test_write_retry_and_read_back_failure(self):
        radio = dm32.SimulatedDM32()
        silent = [SilentPort() for _ in range(3)]
        with mock.patch.object(hh, 'READBACK_RETRY', 0.01):
            job = self.run_job([RecordingPort(radio), SilentPort(), RecordingPort(radio)] + silent)
        self.assertEqual((job['state'], job['written'], job['error']), ('failed', 1, hh.DM32_READBACK_FAILED))
        self.assertTrue(all(port.closed for port in silent))
        self.assertEqual(len(self.opened), 6)

    def test_read_back_differs(self):
        class Forgetful(dm32.SimulatedDM32):
            def _answer_write(self, data):
                return b'\x06'  # says yes, keeps nothing

        job = self.run_job([RecordingPort(Forgetful()) for _ in range(3)])
        self.assertEqual(job['error'], 'Reading the radio back found differences in memory pages 0x12. The backup '
                                       'made before writing is %s.' % job['before_backup_id'])
        self.assertTrue(job['after_backup_id'])

    def test_errors(self):
        job = self.run_job([SilentPort(), SilentPort()])
        self.assertEqual((job['error'], job['before_backup_id']), (dm32.NO_ANSWER, None))
        with mock.patch.object(dm32, 'write_pages', side_effect=dm32.ForbiddenBytes('no')):
            job = self.run_job([dm32.SimulatedDM32(), dm32.SimulatedDM32()])
        self.assertEqual(job['error'], 'The write stopped because of an internal error. Nothing more was sent.')
        with mock.patch.object(dm32, 'write_pages', side_effect=OSError('unplugged')):
            job = self.run_job([dm32.SimulatedDM32(), dm32.SimulatedDM32()])
        self.assertEqual(job['error'], 'The connection to the radio was lost. The backup made before writing is %s.'
                         % job['before_backup_id'])
        self.service.settings['radio'] = 'uv82'
        job = self.run_job([])
        self.assertEqual(job['error'], WRITE_FOR_DM32)

    def test_no_channel_data_logged(self):
        with self.assertLogs(hh.log, level='INFO') as logs:
            hh.log.disabled = False
            try:
                self.run_job([dm32.SimulatedDM32(relocate=True) for _ in range(3)])
            finally:
                hh.log.disabled = True
        text = '\n'.join(logs.output)
        for secret in ('SIMPLEX 2M', 'FIELDCACHE', '1234567', 'Home'):
            self.assertNotIn(secret, text)


# Phase 7: radio settings, digital channels, talk groups, radio IDs and adding many channels (docs/handheld.md,
# Phase 7)

uvset = hh.fieldcache_uv82_settings
UV82_WRITE, UV82_DOWNLOAD = hh.write_image, hh.download_image
BACKUP_FOR_UV82 = 'This backup is from the Baofeng UV-82. Choose it under Radio first.'
BACKUP_FOR_DM32 = 'This backup is from the Baofeng DM-32UV. Choose it under Radio first.'
NO_SETTINGS = "This backup does not have the radio's settings memory. Read the radio again."
SETTINGS_SAME = 'The radio already has these settings. Nothing was written.'
DMR_ID_WARNING = 'Set your own DMR ID under Radio IDs before transmitting on this channel.'
NO_CONTACTS = "This template does not have the radio's contact memory. Make a new template from a fresh backup."
ADD_COUNT = 'Choose 1 to 200 channels to add.'


def quick_uv82_write(port, make_target, progress=None, addresses=hh.WRITE_ADDRESSES):
    """write_image without its pauses."""
    return UV82_WRITE(port, make_target, progress, sleep=lambda s: None, addresses=addresses)


def quick_uv82_download(port, progress=None):
    """download_image without its pauses."""
    return UV82_DOWNLOAD(port, progress, sleep=lambda s: None)


def quick_radios(test):
    """Patch every radio protocol function with its pause-free version for one test."""
    for module, name, quick in ((dm32, 'read_codeplug', quick_read), (dm32, 'write_pages', quick_write),
                                (hh, 'write_image', quick_uv82_write), (hh, 'download_image', quick_uv82_download)):
        patcher = mock.patch.object(module, name, quick)
        patcher.start()
        test.addCleanup(patcher.stop)


class ForgetfulUV82(hh.SimulatedUV82):
    """Answers ACK to writes but keeps nothing."""

    def write(self, data):
        kept = bytes(self.memory)
        size = super().write(data)
        if bytes(data[:1]) == b'\x58':
            self.memory[:] = kept
        return size


class Phase7ProtocolTests(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(hh.MAX_BODY, 131072)
        self.assertEqual(hh.SETTINGS_ADDRESSES, (0x0E20, 0x0E30, 0x0E40, 0x1EE0))
        self.assertEqual(hh.WRITE_KINDS, ('write', 'restore', 'settings'))

    def test_settings_blocks_allowed(self):
        for addr in hh.SETTINGS_ADDRESSES + (0x0000, 0x17F0):
            data = bytes([0x58, addr >> 8, addr & 0xFF, 0x10]) + D16
            self.assertEqual(hh.check_outgoing(data), data)
        for addr in (0x0E10, 0x0E28, 0x0E50, 0x1ED0, 0x1EE8, 0x1EF0, 0x1F00, 0x1828):
            with self.subTest(addr=hex(addr)):
                with self.assertRaises(hh.ForbiddenBytes):
                    hh.check_outgoing(bytes([0x58, addr >> 8, addr & 0xFF, 0x10]) + D16)
        for data in (b'X\x0e\x20\x10' + D16[:15], b'X\x0e\x20\x10' + D16 + b'\x00', b'X\x0e\x20\x20' + D16 * 2):
            with self.assertRaises(hh.ForbiddenBytes):
                hh.check_outgoing(data)

    def test_write_settings_blocks(self):
        image = hh.seed_image()
        radio = hh.SimulatedUV82(image)
        target = bytearray(uvset.apply(image, {'beep': False, 'power_on_line1': 'test'}))
        target[8] ^= 0xFF  # a channel byte: not a settings block, so never written
        before, got, written = hh.write_image(radio, lambda before: bytes(target), sleep=lambda s: None,
                                              addresses=hh.SETTINGS_ADDRESSES)
        self.assertEqual((before, got, written), (image, bytes(target), [0x0E20, 0x1EE0]))
        want = bytearray(image)
        want[0x0E30], want[0x1828:0x182F] = 0, b'TEST\xff\xff\xff'
        self.assertEqual(radio.image(), bytes(want))
        for data in radio.writes:
            hh.check_outgoing(data)
        # The default is still the channel blocks: the settings difference is not written.
        radio = hh.SimulatedUV82(image)
        self.assertEqual(hh.write_image(radio, lambda before: bytes(target), sleep=lambda s: None)[2], [0x0000])

    def test_simulators(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        service = hh.HandheldService(folder.name, simulate=True, sigint_url=NOBODY, mesh_url=NOBODY)
        self.assertTrue({0x04, 0x0B} <= set(dm32.page_set(service.sim_dm32.codeplug())))
        self.assertTrue(service.sim_dm32.relocate)

    def test_dm32_tx_warning(self):
        ids = [{'index': 1, 'id': 1234567, 'name': 'TEST'}, {'index': 2, 'id': 999, 'name': 'LOW'}]
        digital = {'receive_only': False, 'digital': True, 'tx_mhz': '446.00000', 'radio_id': 1}
        self.assertIsNone(hh.dm32_tx_warning(digital, ids))
        self.assertEqual(hh.dm32_tx_warning(dict(digital, radio_id=2), ids), DMR_ID_WARNING)
        self.assertEqual(hh.dm32_tx_warning(dict(digital, radio_id=3), ids), DMR_ID_WARNING)
        self.assertEqual(hh.dm32_tx_warning(dict(digital, radio_id=2, tx_mhz='462.56250'), ids),
                         hh.TX_WARNING % '462.5625' + ' ' + DMR_ID_WARNING)
        self.assertIsNone(hh.dm32_tx_warning(dict(digital, radio_id=2, receive_only=True), ids))
        analog = {'receive_only': False, 'digital': False, 'tx_mhz': '446.00000', 'radio_id': None}
        self.assertIsNone(hh.dm32_tx_warning(analog, []))


class RadioSettingsServiceTests(unittest.TestCase):
    """GET /radio_settings, POST /radio_settings/write and the settings job for both radios, over HTTP."""
    call, wait_job = ServiceTests.call, ServiceTests.wait_job

    def setUp(self):
        ServiceTests.setUp(self)
        quick_radios(self)
        self.folder = Path(self.tmp.name) / 'handheld' / 'backups'

    def tearDown(self):
        ServiceTests.tearDown(self)

    def read(self, radio):
        self.call('POST', '/settings', {'radio': radio})
        self.call('POST', '/download', {})
        return self.wait_job()['backup_id']

    def notes(self, job):
        notes = {meta['id']: meta['note'] for meta in self.call('GET', '/backups')[1]['backups']}
        return notes[job['before_backup_id']], notes[job['after_backup_id']]

    def pages(self, backup_id):
        return dm32.page_set(dm32.load_codeplug((self.folder / (backup_id + '.dm32')).read_bytes()))

    def test_uv82_settings_and_job(self):
        backup = self.read('uv82')
        image = (self.folder / (backup + '.img')).read_bytes()
        status, r = self.call('GET', '/radio_settings?id=' + backup)
        self.assertEqual((status, r['radio'], r['backup']['id']), (200, 'uv82', backup))
        self.assertEqual(r['settings'], json.loads(json.dumps(uvset.decode(image))))
        changes = {'beep': False, 'squelch': '5', 'power_on_line1': 'test'}
        status, r = self.call('POST', '/radio_settings/write', {'id': backup, 'changes': changes})
        self.assertEqual(status, 202)
        self.assertEqual({k: r['job'][k] for k in ('kind', 'radio', 'title', 'template_id', 'restore_backup_id',
                                                   'stage')},
                         {'kind': 'settings', 'radio': 'uv82', 'title': 'Changing radio settings', 'template_id': None,
                          'restore_backup_id': None, 'stage': 'before'})
        job = self.wait_job()
        # Squelch and key beep share the block at 0x0E20; the message line is in the block at 0x1EE0.
        self.assertEqual((job['state'], job['message'], job['written'], job['stage']),
                         ('done', 'Changed 3 settings. Reading the radio back matched.', 2, 'check'))
        self.assertEqual(self.notes(job), ('Before changing settings', 'After changing settings'))
        self.assertEqual(job['backup_id'], job['after_backup_id'])
        target = uvset.apply(image, changes)
        self.assertEqual((self.folder / (job['after_backup_id'] + '.img')).read_bytes(), target)
        self.assertEqual(self.service.sim_image, target)
        # The next change is applied to what the radio holds now, so the earlier ones stay.
        self.call('POST', '/radio_settings/write', {'id': backup, 'changes': {'voice': 'Off'}})
        job = self.wait_job()
        self.assertEqual((job['message'], job['written']), ('Changed 1 setting. Reading the radio back matched.', 1))
        self.assertEqual(uvset.changed_keys(target, self.service.sim_image), ['voice'])
        self.call('POST', '/radio_settings/write', {'id': backup, 'changes': {'voice': 'Off'}})
        job = self.wait_job()
        self.assertEqual((job['state'], job['message'], job['written'], job['after_backup_id']),
                         ('done', SETTINGS_SAME, 0, None))

    def test_dm32_settings_job_and_restore(self):
        backup = self.read('dm32')
        pages = self.pages(backup)
        status, r = self.call('GET', '/radio_settings?id=' + backup)
        self.assertEqual((status, r['radio'], r['backup']['id']), (200, 'dm32', backup))
        self.assertEqual(r['settings'], json.loads(json.dumps(dm32.decode_settings(pages))))
        changes = {'key_tone': False, 'brightness': '2', 'boot_line1': 'TEST'}
        status, r = self.call('POST', '/radio_settings/write', {'id': backup, 'changes': changes})
        self.assertEqual((status, r['job']['kind'], r['job']['radio'], r['job']['title'], r['job']['stage']),
                         (202, 'settings', 'dm32', 'Changing radio settings', 'before'))
        self.assertEqual(self.call('POST', '/radio_settings/write', {'id': backup, 'changes': changes}),
                         (409, {'error': 'A write to the radio is running.'}))
        job = self.wait_job()
        self.assertEqual((job['state'], job['message'], job['written']),
                         ('done', 'Changed 3 settings. Reading the radio back matched.', 1))
        self.assertEqual(self.notes(job), ('Before changing settings', 'After changing settings'))
        before, after = self.pages(job['before_backup_id']), self.pages(job['after_backup_id'])
        self.assertEqual(after[0x04], dm32.apply_settings(before, changes)[0x04])
        self.assertEqual({block for block in set(before) | set(after) if before.get(block) != after.get(block)},
                         {0x04})
        self.assertEqual([data[-1] for data in self.service.sim_dm32.writes if data[:1] == b'\x57'], [0x04])
        self.call('POST', '/radio_settings/write', {'id': backup, 'changes': changes})
        job = self.wait_job()
        self.assertEqual((job['message'], job['written'], job['after_backup_id']), (SETTINGS_SAME, 0, None))
        # Phase 7: a restore writes every live WRITABLE_IDS page of the backup, so the settings come back too.
        self.call('POST', '/backups/restore', {'id': backup})
        job = self.wait_job()
        self.assertEqual((job['state'], job['message'], job['written']),
                         ('done', 'Wrote 1 memory pages. Reading the radio back matched the backup.', 1))
        self.assertEqual(self.pages(job['after_backup_id'])[0x04], pages[0x04])

    def test_refusals(self):
        uv, dm = self.read('uv82'), self.read('dm32')  # the radio setting is now dm32
        last = self.call('GET', '/job')[1]['job']['id']
        good = {'beep': False}
        with mock.patch.object(self.service, '_open_port', side_effect=AssertionError('opened')):
            for path in ('/radio_settings?id=20990101-000000', '/radio_settings?id=../x', '/radio_settings'):
                with self.subTest(path=path):
                    self.assertEqual(self.call('GET', path), (404, {'error': 'That backup was not found.'}))
            for body, answer in (
                    ({'id': '20990101-000000', 'changes': good}, (404, 'That backup was not found.')),
                    ({'id': None, 'changes': good}, (404, 'That backup was not found.')),
                    ({'id': uv, 'changes': good}, (400, BACKUP_FOR_UV82)),
                    ({'id': uv, 'changes': {'nope': 1}}, (400, BACKUP_FOR_UV82)),
                    ({'id': dm, 'changes': {'nope': 1}}, (400, 'Unknown setting: nope.')),
                    ({'id': dm, 'changes': {}}, (400, 'Choose at least one setting to change.')),
                    ({'id': dm}, (400, 'Choose at least one setting to change.')),
                    ({'id': dm, 'changes': {'brightness': '9'}},
                     (400, 'Choose a value for Screen brightness from the list.')),
                    ({'id': dm, 'changes': good, 'x': 1}, (400, 'Unknown field: x.'))):
                with self.subTest(body=body):
                    status, r = self.call('POST', '/radio_settings/write', body)
                    self.assertEqual((status, r.get('error')), answer)
            self.call('POST', '/settings', {'radio': 'uv82'})
            for body, answer in (
                    ({'id': dm, 'changes': {'key_tone': False}}, (400, BACKUP_FOR_DM32)),
                    ({'id': uv, 'changes': {'beep': 1}}, (400, 'Key beep must be on or off.')),
                    ({'id': uv, 'changes': {'power_on_line1': 'TOO LONG'}},
                     (400, 'Power-on message line 1 can have up to 7 letters, digits, spaces or these symbols: '
                           '!@#$%^&*()+-=[]:";\'<>?,./')),
                    ({'id': uv, 'changes': None}, (400, 'Choose at least one setting to change.'))):
                with self.subTest(body=body):
                    status, r = self.call('POST', '/radio_settings/write', body)
                    self.assertEqual((status, r.get('error')), answer)
            self.assertEqual(self.call('GET', '/job')[1]['job']['id'], last)  # no job was started
            # A running job comes first.
            self.service.job = {'id': 99, 'state': 'running', 'kind': 'read'}
            self.assertEqual(self.call('POST', '/radio_settings/write', {'id': 'nope', 'changes': good}),
                             (409, {'error': 'A download is already running.'}))
            self.service.job = {'id': 99, 'state': 'running', 'kind': 'settings'}
            self.assertEqual(self.call('POST', '/radio_settings/write', {'id': 'nope', 'changes': good}),
                             (409, {'error': 'A write to the radio is running.'}))
            self.service.job = None
            # Room for two backups.
            for i in range(97):
                (self.folder / ('20260101-000000-%d.json' % (i + 2))).write_text(json.dumps({'radio': 'dm32'}))
            self.assertEqual(self.call('POST', '/radio_settings/write', {'id': uv, 'changes': good}),
                             (400, {'error': 'Writing makes two backups. Delete some backups first.'}))
        self.assertIsNone(self.service.job)

    def test_missing_and_damaged(self):
        dm = self.read('dm32')
        # A DM-32UV backup without the settings page (made before phase 7).
        (self.folder / (dm + '.dm32')).write_bytes(dm32.dump_codeplug(dm32.seed_codeplug()))
        self.assertEqual(self.call('GET', '/radio_settings?id=' + dm)[1]['settings'], [])
        self.assertEqual(self.call('POST', '/radio_settings/write', {'id': dm, 'changes': {}}),
                         (400, {'error': NO_SETTINGS}))
        (self.folder / (dm + '.dm32')).write_bytes(b'{')
        for method, path, body in (('GET', '/radio_settings?id=' + dm, None),
                                   ('POST', '/radio_settings/write', {'id': dm, 'changes': {'nope': 1}})):
            self.assertEqual(self.call(method, path, body), (500, {'error': 'That backup file is damaged.'}))
        uv = self.read('uv82')
        (self.folder / (uv + '.img')).write_bytes(b'x' * 10)
        self.call('POST', '/settings', {'radio': 'dm32'})  # damaged is checked before the radio
        for method, path, body in (('GET', '/radio_settings?id=' + uv, None),
                                   ('POST', '/radio_settings/write', {'id': uv, 'changes': {'beep': True}})):
            self.assertEqual(self.call(method, path, body), (500, {'error': 'That backup file is damaged.'}))


class SettingsJobTests(unittest.TestCase):
    """The settings job in-process: missing settings memory, read-back differences, firmware and the radio check."""

    frames = Dm32WriteJobTests.frames

    def setUp(self):
        Dm32WriteJobTests.setUp(self)
        quick_radios(self)

    def run_settings(self, ports, changes, radio='dm32'):
        ports = list(ports)

        def open_port(device, which='uv82'):
            self.assertEqual((device, which), ('simulated', radio))
            port = ports.pop(0)
            self.opened.append((time.monotonic(), port))
            return port

        self.service.settings['radio'] = radio
        job = self.service._new_job('settings', 'Reading.', total=200, radio=radio, title=hh.SETTINGS_TITLE)
        run = self.service._run_dm32_settings if radio == 'dm32' else self.service._run_uv82_settings
        with mock.patch.object(self.service, '_open_port', open_port):
            run(job, 'simulated', changes)
        return job

    def test_dm32_without_settings_memory(self):
        job = self.run_settings([RecordingPort(dm32.SimulatedDM32(), log=self.sent)], {'key_tone': False})
        self.assertEqual((job['state'], job['error']),
                         ('failed', 'The radio does not have the memory pages 0x04 that these settings use. Nothing '
                                    'was written.'))
        self.assertEqual((self.frames(), len(self.opened)), ([], 1))
        self.assertEqual(self.service._read_meta(job['before_backup_id'])['note'], 'Before changing settings')

    def test_dm32_read_back_differs(self):
        class Forgetful(dm32.SimulatedDM32):
            def _answer_write(self, data):
                return b'\x06'

        radio = Forgetful(dm32.seed_codeplug(extended=True))
        job = self.run_settings([RecordingPort(radio, log=self.sent) for _ in range(3)], {'key_tone': False})
        self.assertEqual(job['error'], 'Reading the radio back found differences in the settings. The backup made '
                                       'before writing is %s.' % job['before_backup_id'])
        self.assertEqual((job['written'], [frame[-1] for frame in self.frames()]), (1, [0x04]))
        self.assertTrue(job['after_backup_id'])

    def test_dm32_radio_setting_checked_again(self):
        job = self.service._new_job('settings', 'Reading.', total=200, radio='dm32', title=hh.SETTINGS_TITLE)
        self.service.settings['radio'] = 'uv82'
        with mock.patch.object(self.service, '_open_port', side_effect=AssertionError('opened')):
            self.service._run_dm32_settings(job, 'simulated', {'key_tone': False})
        self.assertEqual((job['state'], job['error']), ('failed', BACKUP_FOR_DM32))

    def test_uv82_read_back_differs_and_fails(self):
        radio = ForgetfulUV82()
        job = self.run_settings([radio] * 2, {'beep': False}, 'uv82')
        self.assertEqual(job['error'], 'Reading the radio back found differences in the settings. The backup made '
                                       'before writing is %s.' % job['before_backup_id'])
        self.assertEqual(job['written'], 1)
        job = self.run_settings([hh.SimulatedUV82()] + [SilentPort() for _ in range(3)], {'beep': False}, 'uv82')
        self.assertEqual((job['state'], job['written'], job['error']), ('failed', 1, hh.DM32_READBACK_FAILED))

    def test_uv82_unknown_firmware(self):
        image = bytearray(hh.seed_image())
        image[hh.FIRMWARE_OFFSET:hh.FIRMWARE_OFFSET + 5] = b'XYZ99'
        radio = hh.SimulatedUV82(bytes(image))
        job = self.run_settings([radio], {'beep': False}, 'uv82')
        self.assertEqual(job['error'], hh.WRITE_UNKNOWN_FIRMWARE % 'XYZ99')
        self.assertFalse(any(data[:1] == b'\x58' for data in radio.writes))
        self.assertEqual(self.service._read_meta(job['before_backup_id'])['note'], 'Before changing settings')


class Dm32Phase7TemplateTests(unittest.TestCase):
    """DM-32UV templates with digital channels, talk groups and radio IDs, and adding many channels to a template."""
    call, wait_job = ServiceTests.call, ServiceTests.wait_job
    setUp, tearDown = Dm32TemplateTests.setUp, Dm32TemplateTests.tearDown
    uv82_template = Dm32TemplateTests.uv82_template

    def pages(self, tid=None):
        return self.service._load_template(tid or self.tid)['pages']

    def old_layout(self):
        """Make the template look like one made before phase 7: contacts read only, no contact index."""
        path = Path(self.tmp.name) / 'handheld' / 'templates' / (self.tid + '.json')
        saved = json.loads(path.read_text())
        saved['context'] = {key: saved['pages'].pop(key) for key in ('42', '44', '67')}
        del saved['pages']['0B']
        path.write_text(json.dumps(saved))

    def test_talk_groups(self):
        uv = self.uv82_template('UV', [])
        self.assertEqual(self.call('POST', '/templates/talk_group', {'id': uv, 'name': 'TEST TG', 'number': 3100}),
                         (400, {'error': 'Talk groups are only on the DM-32UV.'}))
        want, index = dm32.add_talk_group(self.pages(), 'TEST TG', 3100)
        status, view = self.call('POST', '/templates/talk_group', {'id': self.tid, 'name': 'TEST TG', 'number': 3100})
        self.assertEqual((status, index, view['talk_group']), (200, 4, 4))
        self.assertEqual(self.pages(), want)
        self.assertEqual(view['talk_groups'][-1], {'index': 4, 'name': 'TEST TG', 'number': 3100,
                                                   'call_type': 'Group Call'})
        self.assertIs(view['contacts_editable'], True)
        # The same number and call type again: found, nothing added.
        status, view = self.call('POST', '/templates/talk_group', {'id': self.tid, 'name': 'OTHER', 'number': 3100})
        self.assertEqual((status, view['talk_group'], len(view['talk_groups']), self.pages()), (200, 4, 4, want))
        status, view = self.call('POST', '/templates/talk_group', {'id': self.tid, 'name': 'TEST PC', 'number': 3100,
                                                                   'call_type': 'Private Call'})
        self.assertEqual((status, view['talk_group'], view['talk_groups'][-1]['call_type']), (200, 5, 'Private Call'))
        before = self.pages()
        for body, sentence in (
                ({'name': ' ', 'number': 1}, 'A talk group name can have 1 to 16 letters, digits, spaces or symbols.'),
                ({'number': 1}, 'A talk group name can have 1 to 16 letters, digits, spaces or symbols.'),
                ({'name': 'X', 'number': 0}, 'A talk group number must be from 1 to 16776415.'),
                ({'name': 'X', 'number': True}, 'A talk group number must be from 1 to 16776415.'),
                ({'name': 'X', 'number': 1, 'call_type': 'All Call'},
                 'The call type must be Group Call or Private Call.'),
                ({'name': 'X', 'number': 1, 'call_type': None}, 'The call type must be Group Call or Private Call.'),
                ({'name': 'X', 'number': 1, 'bogus': 1}, 'Unknown field: bogus.')):
            with self.subTest(body=body):
                self.assertEqual(self.call('POST', '/templates/talk_group', dict(body, id=self.tid)),
                                 (400, {'error': sentence}))
        self.assertEqual(self.pages(), before)
        self.assertEqual(self.call('POST', '/templates/talk_group', {'id': 't20990101-000000', 'name': 'X',
                                                                     'number': 1}),
                         (404, {'error': 'That template was not found.'}))

    def test_radio_ids(self):
        uv = self.uv82_template('UV', [])
        self.assertEqual(self.call('POST', '/templates/radio_id', {'id': uv, 'index': 1, 'dmr_id': 1234567,
                                                                   'name': 'TEST'}),
                         (400, {'error': 'Radio IDs are only on the DM-32UV.'}))
        want = dm32.set_radio_id(self.pages(), 1, 1234567, 'TEST')
        status, view = self.call('POST', '/templates/radio_id', {'id': self.tid, 'index': 1, 'dmr_id': 1234567,
                                                                 'name': ' TEST '})
        self.assertEqual((status, view['radio_ids'], self.pages()),
                         (200, [{'index': 1, 'id': 1234567, 'name': 'TEST'}], want))
        self.assertNotIn('talk_group', view)
        for body, sentence in (
                ({'index': 2, 'dmr_id': 1234567, 'name': 'TEST'}, 'Choose a radio ID from the list.'),
                ({'index': '1', 'dmr_id': 1234567, 'name': 'TEST'}, 'Choose a radio ID from the list.'),
                ({'index': 1, 'dmr_id': 0, 'name': 'TEST'}, 'A DMR ID must be from 1 to 16776415.'),
                ({'index': 1, 'dmr_id': 16776416, 'name': 'TEST'}, 'A DMR ID must be from 1 to 16776415.'),
                ({'index': 1, 'dmr_id': 1234567}, 'A radio ID name can have 1 to 12 letters, digits, spaces or symbols.'),
                ({'index': 1, 'dmr_id': 1234567, 'name': 'X', 'zone': 1}, 'Unknown field: zone.')):
            with self.subTest(body=body):
                self.assertEqual(self.call('POST', '/templates/radio_id', dict(body, id=self.tid)),
                                 (400, {'error': sentence}))
        self.assertEqual(self.pages(), want)

    def test_digital_channels(self):
        dig = {'name': 'DMR TEST', 'rx_mhz': '441.000', 'tx_mhz': '446.000', 'mode': 'Digital', 'color_code': 3,
               'time_slot': 2, 'talk_group': 1, 'radio_id': 1}
        want, number = dm32.add_channel(self.pages(), dict(dig))
        status, view = self.call('POST', '/templates/channel', {'id': self.tid, 'channel': dig})
        self.assertEqual((status, number, self.pages()), (200, 87, want))
        channel = by_number(view)[87]
        self.assertEqual({k: channel[k] for k in ('mode', 'color_code', 'time_slot', 'talk_group_index', 'radio_id',
                                                  'bandwidth', 'tx_warning')},
                         {'mode': 'Digital', 'color_code': 3, 'time_slot': 2, 'talk_group_index': 1, 'radio_id': 1,
                          'bandwidth': '12.5 kHz', 'tx_warning': None})
        # The seed's digital channel 5 can be changed now (phase 6b refused it) ...
        status, view = self.call('POST', '/templates/channel', {'id': self.tid, 'number': 5, 'channel': dict(
            dig, name='DMR TG91', talk_group=3, time_slot=1)})
        channel = by_number(view)[5]
        self.assertEqual((status, channel['mode'], channel['talk_group_index'], channel['time_slot']),
                         (200, 'Digital', 3, 1))
        # ... turned into an analog channel ...
        status, view = self.call('POST', '/templates/channel', {'id': self.tid, 'number': 86, 'channel': {
            'name': 'CH86', 'rx_mhz': '434.000'}})
        channel = by_number(view)[86]
        self.assertEqual((status, channel['mode'], channel['talk_group_index'], channel['radio_id']),
                         (200, 'Analog', None, None))
        # ... and removed, which takes it out of every zone.
        status, view = self.call('POST', '/templates/remove', {'id': self.tid, 'number': 5})
        self.assertEqual((status, 5 in by_number(view)), (200, False))
        self.assertEqual([zone['channels'] for zone in view['zones']], [[1, 2, 3], [86]])
        self.assertEqual(self.call('POST', '/templates/channel', {'id': self.tid, 'channel': dict(dig, talk_group=9)}),
                         (400, {'error': 'Choose a talk group from the list.'}))

    def test_dmr_id_warning(self):
        dig = {'name': 'DMR TEST', 'rx_mhz': '441.000', 'tx_mhz': '446.000', 'mode': 'Digital', 'talk_group': 1}
        self.call('POST', '/templates/channel', {'id': self.tid, 'channel': dig})
        self.call('POST', '/templates/channel', {'id': self.tid, 'channel': dict(dig, name='FAR',
                                                                                 tx_mhz='462.5625')})
        self.call('POST', '/templates/channel', {'id': self.tid, 'channel': dict(dig, name='RX', receive_only=True)})
        status, view = self.call('POST', '/templates/radio_id', {'id': self.tid, 'index': 1, 'dmr_id': 999,
                                                                 'name': 'TEST'})
        warnings = {channel['number']: channel['tx_warning'] for channel in view['channels'] if channel['tx_warning']}
        self.assertEqual(warnings, {5: DMR_ID_WARNING, 86: DMR_ID_WARNING, 87: DMR_ID_WARNING,
                                    88: hh.TX_WARNING % '462.5625' + ' ' + DMR_ID_WARNING})
        self.assertEqual(view['template']['tx_warnings'], 4)
        status, view = self.call('POST', '/templates/radio_id', {'id': self.tid, 'index': 1, 'dmr_id': 1234567,
                                                                 'name': 'TEST'})
        self.assertEqual({c['number']: c['tx_warning'] for c in view['channels'] if c['tx_warning']},
                         {88: hh.TX_WARNING % '462.5625'})

    def test_old_template_contacts_read_only(self):
        self.old_layout()
        status, view = self.call('GET', '/templates/get?id=' + self.tid)
        self.assertEqual((status, view['contacts_editable']), (200, False))
        self.assertEqual((view['talk_groups'], view['radio_ids']), (SEED_VIEW['talk_groups'], SEED_VIEW['radio_ids']))
        dig = {'name': 'D', 'rx_mhz': '441.000', 'mode': 'Digital', 'receive_only': True}
        for path, body, sentence in (
                ('/templates/talk_group', {'name': 'TEST TG', 'number': 3100}, NO_CONTACTS),
                ('/templates/radio_id', {'index': 1, 'dmr_id': 1234567, 'name': 'TEST'},
                 'This template does not have the radio ID memory. Make a new template from a fresh backup.'),
                ('/templates/channel', {'channel': dig}, NO_CONTACTS),
                ('/templates/channel', {'number': 5, 'channel': {'name': 'A', 'rx_mhz': '441.000'}}, NO_CONTACTS)):
            with self.subTest(path=path, body=body):
                self.assertEqual(self.call('POST', path, dict(body, id=self.tid)), (400, {'error': sentence}))
        # Analog channels still work.
        self.assertEqual(self.call('POST', '/templates/channel', {'id': self.tid, 'channel': {
            'name': 'A', 'rx_mhz': '147.000'}})[0], 200)

    def test_add_channels_uv82(self):
        uid = self.uv82_template('UV adds', [(1, {'name': 'KEEP', 'rx_mhz': '146.520'})])
        channels = [{'name': 'RPT%d' % k, 'rx_mhz': '%.3f' % (146.6 + k * 0.015)} for k in range(3)]
        for body, sentence in (
                ({'channels': []}, ADD_COUNT), ({'channels': channels * 67}, ADD_COUNT), ({'channels': 'x'}, ADD_COUNT),
                ({}, ADD_COUNT), ({'channels': [channels[0], 'x']}, ADD_COUNT),
                ({'channels': channels, 'zone': 'Z'}, 'Zones are only on the DM-32UV.'),
                ({'channels': channels, 'zone': None}, 'Zones are only on the DM-32UV.'),
                ({'channels': channels, 'number': 1}, 'Unknown field: number.')):
            with self.subTest(body=body):
                self.assertEqual(self.call('POST', '/templates/add_channels', dict(body, id=uid)),
                                 (400, {'error': sentence}))
        status, view = self.call('POST', '/templates/add_channels', {'id': uid, 'channels': channels})
        self.assertEqual((status, view['added']), (200, {'count': 3, 'locations': [0, 2, 3]}))
        self.assertEqual([(c['location'], c['name']) for c in view['channels']],
                         [(0, 'RPT0'), (1, 'KEEP'), (2, 'RPT1'), (3, 'RPT2')])
        records = self.service._load_template(uid)['records']
        self.assertEqual(records[2], hh.encode_channel(channels[1]))
        big = [{'name': 'B%d' % k, 'rx_mhz': '%.3f' % (440 + k * 0.025)} for k in range(120)]
        status, view = self.call('POST', '/templates/add_channels', {'id': uid, 'channels': big})
        self.assertEqual((status, view['added']['locations']), (200, list(range(4, 124))))
        self.assertEqual(self.call('POST', '/templates/add_channels', {'id': uid, 'channels': channels * 4}),
                         (400, {'error': 'Only 4 more channels fit in this template; 12 would be added.'}))
        self.assertEqual(self.call('POST', '/templates/add_channels', {'id': uid, 'channels': [
            channels[0], {'name': 'X', 'rx_mhz': '1'}]}),
                         (400, {'error': 'Channel 2: The receive frequency must be from 136 to 174 MHz or from 400 to '
                                         '520 MHz.'}))
        self.assertEqual(self.call('GET', '/templates/get?id=' + uid)[1]['template']['channel_count'], 124)

    def test_add_channels_dm32(self):
        channels = [
            {'name': 'RPT A', 'rx_mhz': '146.940', 'tx_mhz': '146.340', 'tx_tone': '100.0', 'receive_only': True},
            {'name': 'DMR A TS1', 'rx_mhz': '442.000', 'tx_mhz': '447.000', 'mode': 'Digital', 'time_slot': 1,
             'talk_group': {'number': 91, 'name': 'Worldwide'}},
            {'name': 'DMR A 3101', 'rx_mhz': '442.000', 'tx_mhz': '447.000', 'mode': 'Digital', 'time_slot': 2,
             'talk_group': {'number': 3101, 'name': 'TEST TG', 'call_type': 'Group Call'}},
            {'name': 'DMR B 3101', 'rx_mhz': '443.000', 'tx_mhz': '448.000', 'mode': 'Digital',
             'talk_group': {'number': 3101, 'name': 'TEST TG'}},
        ]
        want, numbers = self.pages(), []
        for channel in channels:
            channel = dict(channel)
            if 'talk_group' in channel:
                group = channel['talk_group']
                want, channel['talk_group'] = dm32.add_talk_group(want, group['name'], group['number'])
            want, number = dm32.add_channel(want, channel)
            numbers.append(number)
        want, _ = dm32.add_zone(want, 'Rptrs', numbers)
        status, view = self.call('POST', '/templates/add_channels', {'id': self.tid, 'channels': channels,
                                                                     'zone': '  Rptrs  '})
        self.assertEqual((status, view['added']), (200, {'count': 4, 'numbers': [87, 88, 89, 90], 'zones': ['Rptrs'],
                                                         'talk_groups_added': 1}))
        self.assertEqual(self.pages(), want)
        got = by_number(view)
        self.assertEqual([got[n]['talk_group_index'] for n in (88, 89, 90)], [2, 4, 4])
        self.assertEqual(view['zones'][-1], {'number': 3, 'name': 'Rptrs', 'channels': [87, 88, 89, 90]})
        # Without a zone (null or absent) no zone is made.
        for extra in ({'zone': None}, {}):
            status, view = self.call('POST', '/templates/add_channels', dict(extra, id=self.tid,
                                                                             channels=channels[:1]))
            self.assertEqual((status, view['added']['zones'], len(view['zones'])), (200, [], 3))
        # More than 64 channels make two zones; an empty name becomes Repeaters.
        many = [{'name': 'M%d' % k, 'rx_mhz': '%.3f' % (146 + k * 0.005)} for k in range(70)]
        status, view = self.call('POST', '/templates/add_channels', {'id': self.tid, 'channels': many, 'zone': ' é '})
        self.assertEqual((status, view['added']['zones'], view['added']['numbers'][0]),
                         (200, ['Repeaters', 'Repeater 2'], 93))
        zones = {zone['name']: zone['channels'] for zone in view['zones']}
        self.assertEqual((zones['Repeaters'], zones['Repeater 2']), (list(range(93, 157)), list(range(157, 163))))
        free = view['free_channels']
        before = self.pages()
        for body, sentence in (
                ({'channels': []}, ADD_COUNT),
                ({'channels': many[:free + 1]},
                 'Only %d more channels fit in this DM-32UV template; %d would be added.' % (free, free + 1)),
                ({'channels': many[:1], 'zone': 5}, 'Choose a zone from the list.'),
                ({'channels': [many[0], {'name': 'BAD', 'rx_mhz': '999.000'}]},
                 'Channel 2: The receive frequency must be from 136 to 174 MHz or from 400 to 480 MHz.'),
                ({'channels': [dict(channels[1], talk_group={'number': 0, 'name': 'X'})]},
                 'Channel 1: A talk group number must be from 1 to 16776415.'),
                ({'channels': [dict(channels[1], talk_group={'number': 3102, 'name': 'NEW TG'}), many[0],
                               dict(many[1], bogus=1)]}, 'Channel 3: Unknown channel field: bogus.')):
            with self.subTest(body=body):
                self.assertEqual(self.call('POST', '/templates/add_channels', dict(body, id=self.tid)),
                                 (400, {'error': sentence}))
        with mock.patch.object(dm32, 'free_zones', return_value=0):
            self.assertEqual(self.call('POST', '/templates/add_channels', {'id': self.tid, 'channels': many[:1],
                                                                           'zone': 'Z'}),
                             (400, {'error': 'There is no room for another zone in this DM-32UV template.'}))
        self.assertEqual(self.pages(), before)

    def test_write_phase7_template(self):
        self.call('POST', '/templates/talk_group', {'id': self.tid, 'name': 'TEST TG', 'number': 3100})
        self.call('POST', '/templates/radio_id', {'id': self.tid, 'index': 1, 'dmr_id': 1234567, 'name': 'TEST'})
        self.call('POST', '/templates/add_channels', {'id': self.tid, 'channels': [
            {'name': 'DMR TEST', 'rx_mhz': '441.000', 'tx_mhz': '446.000', 'mode': 'Digital', 'talk_group': 4}]})
        final = self.call('GET', '/templates/get?id=' + self.tid)[1]
        self.call('POST', '/templates/write', {'id': self.tid})
        job = self.wait_job()
        # The channel count (12), channel 87 (13), the contact index (0B), TX contacts (42), talk groups (44) and
        # radio IDs (67); never the settings page 04.
        self.assertEqual((job['state'], job['written']), ('done', 6))
        sent = sorted(data[-1] for data in self.service.sim_dm32.writes if data[:1] == b'\x57')
        self.assertEqual(sent, [0x0B, 0x12, 0x13, 0x42, 0x44, 0x67])
        after = self.call('GET', '/backups/dm32?id=' + job['after_backup_id'])[1]
        for key in ('channels', 'zones', 'talk_groups', 'radio_ids'):
            self.assertEqual(after[key], strip_warnings(final[key]) if key == 'channels' else final[key])


if __name__ == '__main__':
    unittest.main()
