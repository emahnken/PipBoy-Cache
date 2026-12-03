# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Checks for the pipboy-handheld UV-82 service (runs against the simulated radio, no pyserial needed).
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

spec = importlib.util.spec_from_file_location('pipboy_handheld', Path(__file__).resolve().parents[1] / 'app/pipboy_handheld.py')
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
    ('Display', 'Power-on message', 'PIPBOY / CACHE'), ('Display', 'Factory message', 'SIM0001'),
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
                             'radios': [{'id': 'uv82', 'label': 'Baofeng UV-82'}], 'job': None, 'backups': 0,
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


if __name__ == '__main__':
    unittest.main()
