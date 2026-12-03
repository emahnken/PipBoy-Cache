# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Checks for the DM-32UV read-only protocol, backup file and decoding (runs against the simulated radio).
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import pipboy_dm32 as dm  # noqa: E402


def no_sleep(_seconds):
    pass


class FakePort:
    """Answers each write with the next canned reply (empty when there is none)."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.writes = []
        self.pending = b''

    def reset_input_buffer(self):
        self.pending = b''

    def write(self, data):
        self.writes.append(bytes(data))
        self.pending += self.replies.pop(0) if self.replies else b''

    def read(self, n):
        data, self.pending = self.pending[:n], self.pending[n:]
        return data


def read_error(replies):
    """Run a read against canned replies; return (error sentence, port)."""
    port = FakePort(replies)
    try:
        dm.read_codeplug(port, sleep=no_sleep)
    except dm.DM32Error as exc:
        return str(exc), port
    raise AssertionError('the read did not fail')


HELLO = b'\x06DP570UV'


class AllowlistTests(unittest.TestCase):
    def test_allowed(self):
        for data in (b'PSEARCH', b'PASSSTA', b'SYSINFO', b'\x02', b'\x06',
                     bytes.fromhex('FFFFFFFF0C') + b'PROGRAM',
                     bytes.fromhex('5600000001'), bytes.fromhex('5600000010'),
                     bytes.fromhex('520010000010'), bytes.fromhex('52FF1F000100'),
                     bytes.fromhex('5200800C0010'), bytes.fromhex('52FF8F0C0100')):
            dm.check_outgoing(data)

    def test_refused(self):
        for data in (bytes.fromhex('570010000010'),          # a write
                     bytes.fromhex('560000000C'),             # frame 0C is not read
                     bytes.fromhex('5600000011'),
                     bytes.fromhex('520000000010'),            # below the range
                     bytes.fromhex('520090C80010'),            # past the range
                     bytes.fromhex('520010000100'),            # probe not at +0xFFF
                     bytes.fromhex('520810000010'),            # not a page address
                     bytes.fromhex('520010000008'),            # wrong length
                     b'PSEARCH\x00', b'PROGRAM', b'', b'\x03', 'PSEARCH'):
            with self.assertRaises(dm.ForbiddenBytes, msg=repr(data)):
                dm.check_outgoing(data)


class ReadTests(unittest.TestCase):
    def test_full_read_matches_seed(self):
        radio = dm.SimulatedDM32()
        sleeps, calls = [], []
        codeplug = dm.read_codeplug(radio, lambda done, total: calls.append((done, total)), sleeps.append)
        self.assertEqual(codeplug, dm.seed_codeplug())
        self.assertEqual(sleeps[:2], [0.4, 0.4])
        self.assertEqual(calls[0], (1, 200))
        self.assertEqual(calls[199], (200, 200))
        self.assertEqual(calls[-1], (207, 207))
        self.assertEqual(len(calls), 207)
        for data in radio.writes:
            dm.check_outgoing(data)
            self.assertNotEqual(data[0], 0x57)
        self.assertEqual(radio.writes[0], b'PSEARCH')
        self.assertEqual(sum(1 for w in radio.writes if len(w) == 6 and w[4:] == b'\x00\x10'), 7)

    def test_no_answer(self):
        message, port = read_error([])
        self.assertEqual(message, dm.NO_ANSWER)
        self.assertEqual(port.writes, [b'PSEARCH'])

    def test_not_dm32(self):
        message, _ = read_error([b'\x06UV82\x00\x00\xff'])
        self.assertEqual(message, dm.NOT_DM32 % 'UV82')
        message, _ = read_error([b'\x06' + b'\xff' * 7])
        self.assertEqual(message, dm.NOT_DM32 % '(nothing)')

    def test_refused(self):
        message, port = read_error([HELLO, b'\x15\x00\x00'])
        self.assertEqual(message, dm.REFUSED)
        self.assertEqual(port.writes, [b'PSEARCH', b'PASSSTA'])

    def test_unexpected_frame(self):
        message, _ = read_error([HELLO, b'\x50\x00\x00', b'\x06', b'\x56\x02\x00'])
        self.assertEqual(message, dm.UNEXPECTED)

    def test_layout(self):
        frames = [bytes([0x56, i, 0]) for i in dm.VFRAMES]
        message, port = read_error([HELLO, b'\x50\x00\x00', b'\x06'] + frames)
        self.assertEqual(message, dm.LAYOUT)
        self.assertEqual(len(port.writes), 3 + len(dm.VFRAMES))

    def test_duplicate_block(self):
        seed = dm.seed_codeplug()
        seed['page_ids'][0x003000] = 0x13
        seed['pages'][0x003000] = seed['pages'][0x005000]
        radio = dm.SimulatedDM32(seed)
        with self.assertRaises(dm.DM32Error) as ctx:
            dm.read_codeplug(radio, sleep=no_sleep)
        self.assertEqual(str(ctx.exception), dm.DUPLICATE % 0x13)
        self.assertFalse(any(len(w) == 6 and w[4:] == b'\x00\x10' for w in radio.writes))

    def test_bad_read_header(self):
        radio = dm.SimulatedDM32()
        radio.codeplug['page_ids'].pop(0x0C8000)
        with self.assertRaises(dm.DM32Error) as ctx:
            dm.read_codeplug(radio, sleep=no_sleep)
        self.assertEqual(str(ctx.exception), dm.UNEXPECTED_AT % 0x0C8FFF)

    def test_simulator_ignores_writes(self):
        radio = dm.SimulatedDM32()
        radio.write(bytes.fromhex('570010000010'))
        self.assertEqual(radio.read(10), b'')


class BackupTests(unittest.TestCase):
    def test_round_trip(self):
        seed = dm.seed_codeplug()
        data = dm.dump_codeplug(seed)
        doc = json.loads(data)
        self.assertEqual(doc['format'], 'pipboy-dm32-1')
        self.assertEqual(doc['page_ids']['002000'], '00')
        self.assertEqual(len(doc['pages']['0A0000']), 8192)
        self.assertEqual(data, json.dumps(doc, sort_keys=True, separators=(',', ':')).encode())
        self.assertEqual(dm.load_codeplug(data), seed)

    def test_damaged(self):
        good = json.loads(dm.dump_codeplug(dm.seed_codeplug()))

        def changed(edit):
            doc = json.loads(json.dumps(good))
            edit(doc)
            return json.dumps(doc).encode()

        bad = [b'not json', b'[]',
               changed(lambda d: d.update(format='pipboy-dm32-2')),
               changed(lambda d: d['pages'].update({'0A0000': d['pages']['0A0000'][:-2]})),
               changed(lambda d: d['pages'].update({'0A0800': d['pages'].pop('0A0000')})),
               changed(lambda d: d['page_ids'].update({'0A0000': 'FF'})),
               changed(lambda d: d['page_ids'].pop('0A0000')),
               changed(lambda d: d['page_ids'].update({'0A0000': '68'})),
               changed(lambda d: d.update(end=0x09FFFF))]
        for data in bad:
            with self.assertRaises(ValueError, msg=data[:60]):
                dm.load_codeplug(data)


class DecodeTests(unittest.TestCase):
    def setUp(self):
        self.result = dm.decode_codeplug(dm.seed_codeplug())

    def test_summary(self):
        r = self.result
        self.assertEqual((r['model'], r['firmware'], r['known_firmware']), ('DP570UV', 'DM32.NRFB.01.050', True))
        self.assertIsNone(r['warning'])
        self.assertEqual(r['missing'], [])
        self.assertEqual(r['info'][-1], {'name': 'Contact capacity', 'value': '50000'})
        self.assertEqual(r['info'][2], {'name': 'Build date', 'value': '2022-06-27'})

    def test_channels(self):
        channels = self.result['channels']
        self.assertEqual(self.result['channel_count'], 7)
        self.assertEqual([c['number'] for c in channels], [1, 2, 3, 5, 6, 85, 86])
        first, rpt, wx, dmr, dcs, ch85, ch86 = channels
        self.assertEqual((first['name'], first['rx_mhz'], first['power'], first['bandwidth'], first['scan']),
                         ('SIMPLEX 2M', '146.52000', 'High', '25 kHz', True))
        self.assertEqual((rpt['tx_mhz'], rpt['tx_tone'], rpt['power']), ('146.34000', '100.0', 'Medium'))
        self.assertTrue(wx['receive_only'])
        self.assertEqual((dmr['mode'], dmr['color_code'], dmr['time_slot'], dmr['talk_group']),
                         ('Digital', 1, 2, 'Worldwide'))
        self.assertEqual((dcs['rx_tone'], dcs['tx_tone'], dcs['bandwidth']), ('D023N', 'D754I', '12.5 kHz'))
        self.assertIsNone(dcs['color_code'])
        self.assertEqual((ch85['name'], ch85['rx_mhz']), ('CH85 BLOCK2', '145.50000'))
        self.assertEqual((ch86['color_code'], ch86['time_slot'], ch86['talk_group']), (3, 1, None))
        self.assertEqual(first['squelch'], 3)

    def test_zones_talk_groups_ids(self):
        self.assertEqual(self.result['zones'], [{'number': 1, 'name': 'Home', 'channels': [1, 2, 3, 5]},
                                                {'number': 2, 'name': 'Digital', 'channels': [5, 86]}])
        self.assertEqual(self.result['talk_groups'], [
            {'index': 1, 'name': 'Local', 'number': 2, 'call_type': 'Group Call'},
            {'index': 2, 'name': 'Worldwide', 'number': 91, 'call_type': 'Group Call'},
            {'index': 3, 'name': 'Parrot', 'number': 9990, 'call_type': 'Private Call'}])
        self.assertEqual(self.result['radio_ids'], [{'index': 1, 'id': 1234567, 'name': 'PIPBOY'}])

    def test_missing_parts(self):
        seed = dm.seed_codeplug()
        del seed['pages'][0x005000]
        del seed['pages'][0x0A0000]
        seed['vframes']['01'] = b'DM32.99'
        r = dm.decode_codeplug(seed)
        self.assertEqual(r['missing'], ['channels', 'radio IDs'])
        self.assertEqual(r['channel_count'], 5)
        self.assertFalse(r['known_firmware'])
        self.assertEqual(r['warning'], 'This radio reported firmware DM32.99. PipBoy-Cache was tested with '
                         'DM32.NRFB.01.050 and DM32.01.01.046; check the channels against the radio. Some parts '
                         "of the radio's memory were not in this backup: channels, radio IDs.")

    def test_decode_tone(self):
        self.assertIsNone(dm.decode_tone(0xFF, 0xFF))
        self.assertIsNone(dm.decode_tone(0x00, 0x00))
        self.assertEqual(dm.decode_tone(0x70, 0x06), '67.0')
        self.assertEqual(dm.decode_tone(0x00, 0x10), '100.0')
        self.assertEqual(dm.decode_tone(0x22, 0x16), '162.2')
        self.assertEqual(dm.decode_tone(0x23, 0x80), 'D023N')
        self.assertEqual(dm.decode_tone(0x54, 0xC7), 'D754I')

    def test_decode_freq(self):
        self.assertEqual(dm.decode_freq(bytes.fromhex('00206514')), '146.52000')
        self.assertEqual(dm.decode_freq(bytes.fromhex('00000005')), '50.00000')
        self.assertIsNone(dm.decode_freq(b'\xff\xff\xff\xff'))
        self.assertIsNone(dm.decode_freq(bytes.fromhex('0020651A')))


if __name__ == '__main__':
    unittest.main()
