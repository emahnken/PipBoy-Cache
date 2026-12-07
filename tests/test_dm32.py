# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Checks for the DM-32UV read-only protocol, backup file and decoding (runs against the simulated radio).
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import fieldcache_dm32 as dm  # noqa: E402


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
        seed = dm.seed_codeplug()
        seed['page_ids'].pop(0x0C8000)
        radio = dm.SimulatedDM32(seed)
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
        self.assertEqual(doc['format'], 'fieldcache-dm32-1')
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
               changed(lambda d: d.update(format='fieldcache-dm32-2')),
               changed(lambda d: d['pages'].update({'0A0000': d['pages']['0A0000'][:-2]})),
               changed(lambda d: d['pages'].update({'0A0800': d['pages'].pop('0A0000')})),
               changed(lambda d: d['page_ids'].update({'0A0000': 'FF'})),
               changed(lambda d: d['page_ids'].pop('0A0000')),
               changed(lambda d: d['page_ids'].update({'0A0000': '68'})),
               changed(lambda d: d.update(end=0x09FFFF))]
        for data in bad:
            with self.assertRaises(ValueError, msg=data[:60]):
                dm.load_codeplug(data)


class LegacyBackupTests(unittest.TestCase):
    def test_legacy_backup_is_accepted(self):
        seed = dm.seed_codeplug()
        document = json.loads(dm.dump_codeplug(seed))
        self.assertEqual(document['format'], 'fieldcache-dm32-1')
        document['format'] = 'pipboy-dm32-1'  # legacy backup format
        self.assertEqual(dm.load_codeplug(json.dumps(document).encode()), seed)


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
        self.assertEqual(self.result['radio_ids'], [{'index': 1, 'id': 1234567, 'name': 'FIELDCACHE'}])

    def test_missing_parts(self):
        seed = dm.seed_codeplug()
        del seed['pages'][0x005000]
        del seed['pages'][0x0A0000]
        seed['vframes']['01'] = b'DM32.99'
        r = dm.decode_codeplug(seed)
        self.assertEqual(r['missing'], ['channels', 'radio IDs'])
        self.assertEqual(r['channel_count'], 5)
        self.assertFalse(r['known_firmware'])
        self.assertEqual(r['warning'], 'This radio reported firmware DM32.99. Field Cache was tested with '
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


# ---------------------------------------------------------------------------------------------------------------------
# Phase 6b: writing

SEED_PAGES = dm.page_set(dm.seed_codeplug())
LIVE_IDS = set(SEED_PAGES)
ADDRESS = {block: page for page, block in dm.seed_codeplug()['page_ids'].items() if block not in (0x00, 0xFF)}


def write_frame(addr, data, length=b'\x00\x10', op=0x57):
    return bytes([op]) + addr.to_bytes(3, 'little') + length + data


def edited(block_id, offset, value):
    page = bytearray(SEED_PAGES[block_id])
    page[offset] = value
    return bytes(page)


def channel(pages, number):
    block_id, offset = (0x12, 0x10 + (number - 1) * 48) if number <= 84 else (0x13, (number - 85) * 48)
    return pages[block_id][offset:offset + 48]


def zone(pages, number):
    offset = 16 + (number - 1) * 145
    return pages[0x5C][offset:offset + 145]


class AnsweringPort:
    """Passes everything to a simulated radio but answers each 57 frame with the given bytes."""

    def __init__(self, answer):
        self.radio = dm.SimulatedDM32()
        self.answer = answer
        self.writes = []
        self.pending = None

    def reset_input_buffer(self):
        self.radio.reset_input_buffer()

    def write(self, data):
        self.writes.append(bytes(data))
        if data[:1] == b'\x57':
            self.pending = self.answer
        else:
            self.radio.write(data)

    def read(self, n):
        if self.pending is not None:
            data, self.pending = self.pending[:n], None
            return data
        return self.radio.read(n)


class CheckWriteTests(unittest.TestCase):
    allowed = {0x020000: 0x12, 0x001000: 0x01}

    def test_allowed(self):
        dm.check_write(write_frame(0x020000, SEED_PAGES[0x12]), dict(self.allowed))

    def test_refused(self):
        page = SEED_PAGES[0x12]
        for frame in (write_frame(0x020000, page)[:-1], write_frame(0x020000, page) + b'\x12',
                      write_frame(0x020000, page, op=0x52), write_frame(0x030000, page),
                      write_frame(0x020000, page, length=b'\x01\x00'),
                      write_frame(0x001000, b'\xff' * 4095 + b'\x01'),
                      write_frame(0x020000, page[:-1] + b'\x13'),
                      write_frame(0xFFF001, page)):
            with self.assertRaises(dm.ForbiddenBytes):
                dm.check_write(frame, dict(self.allowed))
        with self.assertRaises(dm.ForbiddenBytes):
            dm.check_write(write_frame(0xFFF001, page), {0xFFF001: 0x12})
        with self.assertRaises(dm.ForbiddenBytes):
            dm.check_outgoing(write_frame(0x020000, page))

    def test_writable_ids(self):
        self.assertEqual(len(dm.WRITABLE_IDS), 62)
        for block_id in (0x04, 0x0B, 0x12, 0x41, 0x42, 0x44, 0x5C, 0x64, 0x67):
            self.assertIn(block_id, dm.WRITABLE_IDS)
        for block_id in (0x01, 0x02, 0x0F, 0x10, 0x11, 0x43, 0x65):
            self.assertNotIn(block_id, dm.WRITABLE_IDS)
        self.assertEqual(dm.TEMPLATE_IDS, dm.WRITABLE_IDS - {0x04})
        self.assertEqual((dm.SETTINGS_ID, dm.CONTACT_INDEX_ID, dm.MAX_DMR_ID), (0x04, 0x0B, 16776415))


class WritePagesTests(unittest.TestCase):
    def test_write_and_read_back(self):
        radio = dm.SimulatedDM32()
        new12, new5c = edited(0x12, 0x100, 0x00), edited(0x5C, 0x200, 0x00)
        calls, sleeps = [], []
        written = dm.write_pages(radio, {0x5C: new5c, 0x12: new12}, LIVE_IDS,
                                 lambda done, total: calls.append((done, total)), sleeps.append)
        self.assertEqual(written, [0x12, 0x5C])
        self.assertEqual(calls, [(1, 2), (2, 2)])
        self.assertEqual(sleeps[-2:], [0.15, 0.15])
        frames = [w for w in radio.writes if w[0] == 0x57]
        self.assertEqual(frames, [write_frame(ADDRESS[0x12], new12), write_frame(ADDRESS[0x5C], new5c)])
        self.assertEqual(radio.writes[-1], frames[-1])
        back = dm.page_set(dm.read_codeplug(radio, sleep=no_sleep))
        self.assertEqual(back, {**SEED_PAGES, 0x12: new12, 0x5C: new5c})

    def test_same_steps_as_read(self):
        reader = dm.SimulatedDM32()
        read_sleeps = []
        dm.read_codeplug(reader, sleep=read_sleeps.append)
        writer = dm.SimulatedDM32()
        write_sleeps = []
        dm.write_pages(writer, {0x12: edited(0x12, 0x100, 0x00)}, LIVE_IDS, sleep=write_sleeps.append)
        scan = len(writer.writes) - 1
        self.assertEqual(writer.writes[:scan], reader.writes[:scan])
        self.assertEqual(write_sleeps[:-1], read_sleeps[:len(write_sleeps) - 1])

    def test_relocate(self):
        radio = dm.SimulatedDM32(relocate=True)
        first = edited(0x12, 0x100, 0x00)
        dm.write_pages(radio, {0x12: first}, LIVE_IDS, sleep=no_sleep)
        codeplug = radio.codeplug()
        self.assertEqual((codeplug['page_ids'][0x003000], codeplug['pages'][0x003000]), (0x12, first))
        self.assertEqual(codeplug['page_ids'][ADDRESS[0x12]], 0x00)
        self.assertNotIn(ADDRESS[0x12], codeplug['pages'])
        second = edited(0x12, 0x101, 0x00)
        dm.write_pages(radio, {0x12: second}, LIVE_IDS, sleep=no_sleep)
        self.assertEqual(int.from_bytes(radio.writes[-1][1:4], 'little'), 0x003000)
        back = dm.page_set(dm.read_codeplug(radio, sleep=no_sleep))
        self.assertEqual(back[0x12], second)
        self.assertEqual(dm.decode_codeplug(dm.read_codeplug(radio, sleep=no_sleep))['channel_count'], 7)

    def test_refused_before_sending(self):
        page = edited(0x12, 0x100, 0x00)
        for pages, expected in (({0x01: b'\xff' * 4095 + b'\x01'}, LIVE_IDS), ({0x43: b'\x00' * 4095 + b'\x43'},
                                                                                LIVE_IDS | {0x43}),
                                ({0x12: page[:-1]}, LIVE_IDS), ({0x12: page[:-1] + b'\x13'}, LIVE_IDS),
                                ({0x12: page}, LIVE_IDS - {0x12})):
            radio = dm.SimulatedDM32()
            with self.assertRaises(dm.ForbiddenBytes):
                dm.write_pages(radio, pages, expected, sleep=no_sleep)
            self.assertEqual(radio.writes, [])
        radio = dm.SimulatedDM32()
        self.assertEqual(dm.write_pages(radio, {}, LIVE_IDS, sleep=no_sleep), [])
        self.assertEqual(radio.writes, [])

    def test_map_changed(self):
        radio = dm.SimulatedDM32()
        with self.assertRaises(dm.DM32Error) as ctx:
            dm.write_pages(radio, {0x12: edited(0x12, 0x100, 0x00)}, LIVE_IDS | {0x20}, sleep=no_sleep)
        self.assertEqual(str(ctx.exception), dm.MAP_CHANGED)
        self.assertFalse(any(w[0] == 0x57 for w in radio.writes))
        self.assertEqual(radio.codeplug(), dm.seed_codeplug())

    def test_write_refused(self):
        for answer in (b'\x15', b''):
            port = AnsweringPort(answer)
            with self.assertRaises(dm.DM32Error) as ctx:
                dm.write_pages(port, {0x12: edited(0x12, 0x100, 0x00), 0x5C: edited(0x5C, 0x200, 0x00)}, LIVE_IDS,
                               sleep=no_sleep)
            self.assertEqual(str(ctx.exception), dm.WRITE_REFUSED % ADDRESS[0x12])
            self.assertEqual(sum(1 for w in port.writes if w[0] == 0x57), 1)

    def test_simulator_refuses_bad_writes(self):
        radio = dm.SimulatedDM32()
        good = write_frame(ADDRESS[0x12], edited(0x12, 0x100, 0x00))
        radio.write(good)
        self.assertEqual(radio.read(1), b'')
        dm.read_codeplug(radio, sleep=no_sleep)
        for frame in (write_frame(ADDRESS[0x01], b'\xff' * 4095 + b'\x01'), good[:-1] + b'\x13'):
            radio.write(frame)
            self.assertEqual(radio.read(1), b'')
        self.assertEqual(radio.codeplug(), dm.seed_codeplug())
        radio.write(good)
        self.assertEqual(radio.read(1), b'\x06')


class PageSetTests(unittest.TestCase):
    def test_codeplug_from_pages(self):
        seed = dm.seed_codeplug()
        codeplug = dm.codeplug_from_pages(SEED_PAGES, seed['vframes'])
        self.assertEqual(codeplug['page_ids'][0x001000], 0x01)
        self.assertEqual(codeplug['page_ids'][0x002000], 0x12)
        self.assertEqual(len(codeplug['page_ids']), 200)
        self.assertEqual(dm.decode_codeplug(codeplug), dm.decode_codeplug(seed))
        self.assertEqual(dm.load_codeplug(dm.dump_codeplug(codeplug)), codeplug)


class FieldTests(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(dm.check_fields({'name': ' A ', 'rx_mhz': '146.52'}),
                         {'name': 'A', 'rx_mhz': '146.52', 'tx_mhz': None, 'receive_only': False, 'scan': False,
                          'power': 'High', 'bandwidth': '25 kHz', 'rx_tone': '', 'tx_tone': ''})
        self.assertEqual(dm.check_fields({'name': 'A', 'rx_mhz': '146.52', 'mode': 'Analog'})['radio_id'], 1)

    def test_errors_in_order(self):
        cases = [({'bogus': 1, 'name': ''}, 'Unknown channel field: bogus.'),
                 ({'name': 'X' * 16}, dm.BAD_NAME), ({'name': 'Café'}, dm.BAD_NAME),
                 ({'rx_mhz': 146.52}, dm.BAD_RX), ({'rx_mhz': '1466.0'}, dm.BAD_RX),
                 ({'tx_mhz': 'x', 'rx_mhz': '100.001'}, dm.BAD_TX), ({'rx_mhz': '146.521'}, dm.BAD_STEP),
                 ({'rx_mhz': '100.0', 'scan': 1}, dm.BAD_RX_BAND),
                 ({'tx_mhz': '500.0', 'receive_only': True}, dm.BAD_TX_BAND),
                 ({'scan': 1, 'power': 'x'}, dm.BAD_BOOL), ({'power': 'high'}, dm.BAD_POWER),
                 ({'bandwidth': '25'}, dm.BAD_WIDTH), ({'rx_tone': '67'}, dm.BAD_TONE),
                 ({'tx_tone': 'D024N'}, dm.BAD_TONE), ({'tx_tone': None}, dm.BAD_TONE)]
        for change, sentence in cases:
            fields = {'name': 'A', 'rx_mhz': '146.52'}
            fields.update(change)
            with self.assertRaises(dm.ChannelError, msg=repr(change)) as ctx:
                dm.check_fields(fields)
            self.assertEqual(str(ctx.exception), sentence)

    def test_accepted(self):
        for change in ({'rx_mhz': '462.5625'}, {'rx_mhz': '480.000'}, {'tx_mhz': '136'},
                       {'rx_tone': '254.1', 'tx_tone': 'D754I'}, {'name': 'X' * 15}):
            fields = {'name': 'A', 'rx_mhz': '146.52'}
            fields.update(change)
            dm.check_fields(fields)

    def test_encoding_round_trips(self):
        self.assertEqual(dm.encode_freq(146520000), bytes.fromhex('00206514'))
        self.assertEqual(dm.encode_freq(462562500), bytes.fromhex('50622546'))
        for hz in (136000000, 174000000, 400000000, 480000000, 446006250):
            self.assertEqual(dm.decode_freq(dm.encode_freq(hz)), '%d.%05d' % (hz // 1000000, hz % 1000000 // 10))
        self.assertEqual(dm.encode_tone(''), b'\xff\xff')
        self.assertEqual(dm.encode_tone('67.0'), b'\x70\x06')
        self.assertEqual(dm.encode_tone('D754I'), b'\x54\xc7')
        tones = ['%.1f' % t for t in dm.TONES] + ['D%03d%s' % (c, p) for c in dm.DCS_CODES for p in 'NI']
        self.assertEqual(len(dm.TONES), 50)
        self.assertEqual(len(set(dm.DCS_CODES)), len(dm.DCS_CODES))
        for tone in tones:
            self.assertEqual(dm.decode_tone(*dm.encode_tone(tone)), tone)


NEW = {'name': 'NEW ONE', 'rx_mhz': '147.000', 'tx_mhz': '147.600', 'power': 'Medium', 'bandwidth': '12.5 kHz',
       'scan': True, 'rx_tone': '100.0', 'tx_tone': 'D754I'}


class EditTests(unittest.TestCase):
    def tearDown(self):
        self.assertEqual(SEED_PAGES, dm.page_set(dm.seed_codeplug()))

    def test_free_space(self):
        self.assertEqual((dm.free_channels(SEED_PAGES), dm.free_zones(SEED_PAGES)), (83, 26))
        no13 = {k: v for k, v in SEED_PAGES.items() if k != 0x13}
        self.assertEqual(dm.free_channels(no13), 0)
        with self.assertRaises(dm.ChannelError) as ctx:
            dm.add_channel(no13, dict(NEW))
        self.assertEqual(str(ctx.exception), dm.NO_CHANNEL_ROOM)

    def test_add_channel(self):
        pages, number = dm.add_channel(SEED_PAGES, dict(NEW), zone=1)
        self.assertEqual(number, 87)
        self.assertEqual(sorted(k for k in pages if pages[k] != SEED_PAGES[k]), [0x12, 0x13, 0x5C])
        rec = channel(pages, 87)
        base = channel(SEED_PAGES, 1)
        self.assertEqual(rec[:16], b'NEW ONE\x00' + b'\xff' * 8)
        self.assertEqual(rec[0x10:0x18], bytes.fromhex('00007014 00007614'))
        self.assertEqual(rec[0x18], 0x01 << 1)
        self.assertEqual(rec[0x19], 0x40)
        self.assertEqual(rec[0x21:0x25], bytes.fromhex('0010 54C7'))
        self.assertEqual(rec[0x1A:0x21], base[0x1A:0x21])
        self.assertEqual(zone(pages, 1)[0x10:0x1B], bytes.fromhex('05 0100 0200 0300 0500 5700'))
        self.assertEqual(zone(pages, 1)[0x1B:], b'\xff' * (145 - 0x1B))
        channels = dm.decode_codeplug(dm.codeplug_from_pages(pages, {}))['channels']
        self.assertEqual((channels[-1]['name'], channels[-1]['tx_tone']), ('NEW ONE', 'D754I'))

    def test_add_channel_errors(self):
        for zone_number in (0, 3, 99, '1'):
            with self.assertRaises(dm.ChannelError) as ctx:
                dm.add_channel(SEED_PAGES, dict(NEW), zone=zone_number)
            self.assertEqual(str(ctx.exception), dm.BAD_ZONE)
        full, zone_number = dm.add_zone(SEED_PAGES, 'Full', list(range(1, 65)))
        with self.assertRaises(dm.ChannelError) as ctx:
            dm.add_channel(full, dict(NEW), zone=zone_number)
        self.assertEqual(str(ctx.exception), dm.ZONE_FULL)

    def test_change_channel(self):
        pages = dm.change_channel(SEED_PAGES, 2, {'name': 'RPT 2', 'rx_mhz': '146.94', 'tx_mhz': '146.34',
                                                  'power': 'Low', 'receive_only': True})
        self.assertEqual([k for k in pages if pages[k] != SEED_PAGES[k]], [0x12])
        decoded = dm.decode_codeplug(dm.codeplug_from_pages(pages, {}))['channels'][1]
        self.assertEqual((decoded['name'], decoded['power'], decoded['receive_only'], decoded['tx_tone']),
                         ('RPT 2', 'Low', True, None))
        for number, sentence in ((4, 'Channel 4 is empty.'), (87, 'Channel 87 is empty.')):
            with self.assertRaises(dm.ChannelError) as ctx:
                dm.change_channel(SEED_PAGES, number, dict(NEW))
            self.assertEqual(str(ctx.exception), sentence)

    def test_remove_channel(self):
        pages = dm.remove_channel(SEED_PAGES, 2)
        self.assertEqual(channel(pages, 2), b'\xff' * 48)
        self.assertEqual(int.from_bytes(pages[0x12][0:2], 'little'), 86)
        self.assertEqual(zone(pages, 1)[0x10:0x17], bytes.fromhex('03 0100 0300 0500'))
        self.assertEqual(zone(pages, 1)[0x17:], b'\xff' * (145 - 0x17))
        self.assertEqual(zone(pages, 2), zone(SEED_PAGES, 2))
        pages, _ = dm.add_channel(SEED_PAGES, {'name': 'X87', 'rx_mhz': '146.52'})
        pages, _ = dm.add_channel(pages, {'name': 'X88', 'rx_mhz': '146.55'}, zone=2)
        pages = dm.remove_channel(dm.remove_channel(pages, 87), 88)
        self.assertEqual(int.from_bytes(pages[0x12][0:2], 'little'), 86)
        self.assertEqual(zone(pages, 2), zone(SEED_PAGES, 2))
        with self.assertRaises(dm.ChannelError) as ctx:
            dm.remove_channel(SEED_PAGES, 4)
        self.assertEqual(str(ctx.exception), 'Channel 4 is empty.')

    def test_forbid_tx(self):
        pages = dm.forbid_tx(SEED_PAGES, [1, 5])
        for number in (1, 5):
            before, after = channel(SEED_PAGES, number), channel(pages, number)
            self.assertEqual(after, before[:0x18] + bytes([before[0x18] | 0x08]) + before[0x19:])
        with self.assertRaises(dm.ChannelError) as ctx:
            dm.forbid_tx(SEED_PAGES, [1, 4])
        self.assertEqual(str(ctx.exception), 'Channel 4 is empty.')

    def test_add_zone(self):
        pages, number = dm.add_zone(SEED_PAGES, '  Trail  ', [1, 2, 3])
        self.assertEqual((number, pages[0x5C][0], pages[0x5C][1:16]), (3, 3, SEED_PAGES[0x5C][1:16]))
        self.assertEqual(zone(pages, 3), b'Trail\x00' + b'\xff' * 10 + bytes.fromhex('03 0100 0200 0300')
                         + b'\xff' * (145 - 0x17))
        for bad in ('', '   ', 'ABCDEFGHIJK', 'Zöne'):
            with self.assertRaises(dm.ChannelError) as ctx:
                dm.add_zone(SEED_PAGES, bad, [1])
            self.assertEqual(str(ctx.exception), dm.BAD_ZONE_NAME)
        full = dict(SEED_PAGES)
        full[0x5C] = bytes([28]) + SEED_PAGES[0x5C][1:]
        self.assertEqual(dm.free_zones(full), 0)
        with self.assertRaises(dm.ChannelError) as ctx:
            dm.add_zone(full, 'Z29', [1])
        self.assertEqual(str(ctx.exception), dm.NO_ZONE_ROOM)


# ---------------------------------------------------------------------------------------------------------------------
# Phase 7: settings, digital channels, talk groups and radio IDs

EXT_PAGES = dm.page_set(dm.seed_codeplug(extended=True))
DIGITAL = {'name': 'DMR NEW', 'rx_mhz': '441.0', 'tx_mhz': '446.0', 'mode': 'Digital', 'color_code': 7,
           'time_slot': 2, 'talk_group': 3, 'power': 'Low'}


def settings_by_key(pages):
    return {entry['key']: entry for entry in dm.decode_settings(pages)}


def contacts(pages, number):
    return pages[0x42][(number - 1) * 2:number * 2]


def talk_group(pages, index):
    offset = 1 + (index - 1) * 24
    return pages[0x44][offset:offset + 24]


class SettingsTests(unittest.TestCase):
    def tearDown(self):
        self.assertEqual(EXT_PAGES, dm.page_set(dm.seed_codeplug(extended=True)))

    def test_table(self):
        self.assertEqual(len(dm.SETTINGS), 26)
        self.assertEqual([s['key'] for s in dm.SETTINGS][:4], ['boot_screen', 'boot_line1', 'boot_line2',
                                                              'auto_power_off'])
        self.assertEqual(dm.SETTINGS[-1]['key'], 'leds_off')
        tot = dm.SETTINGS_BY_KEY['tot']
        self.assertEqual((len(tot['choices']), tot['choices'][1], tot['choices'][-1]), (59, '15 s', '300 s'))
        self.assertEqual(dm.SETTINGS_BY_KEY['menu_exit']['choices'][-1], '60 s')
        self.assertEqual(dm.SETTINGS_BY_KEY['key_tone']['help'], 'Beeps when you press a key.')
        for setting in dm.SETTINGS:
            self.assertIn(setting['kind'], ('choice', 'bool', 'text'))
            self.assertTrue(setting['help'].endswith('.'))

    def test_decode_extended_seed(self):
        got = settings_by_key(EXT_PAGES)
        values = {key: entry['value'] for key, entry in got.items()}
        self.assertEqual(values, {
            'boot_screen': 'Picture', 'boot_line1': 'Welcome', 'boot_line2': 'DM-32UV', 'auto_power_off': 'Off',
            'radio_silent': False, 'key_tone': True, 'sms_alert': True, 'group_call_tone': True,
            'private_call_tone': True, 'call_end_tone': True, 'talk_permit_tone': True, 'startup_sound': True,
            'voice_prompt': True, 'battery_low_alert': True, 'roger_tone': 'Off', 'brightness': '5',
            'backlight_time': '5 s', 'menu_exit': '10 s', 'group_call_match': True, 'private_call_match': True,
            'tot': '120 s', 'tbst': '1750 Hz', 'tail_noise': '55 Hz', 'power_save': '1:4', 'weather_alarm': True,
            'leds_off': False})
        self.assertEqual(set(got['brightness']), {'key', 'group', 'label', 'help', 'kind', 'value', 'raw', 'choices'})
        self.assertEqual(got['boot_line1']['max_length'], 13)
        self.assertNotIn('choices', got['key_tone'])
        self.assertTrue(all(entry['raw'] is None for entry in got.values()))
        self.assertEqual(dm.decode_settings(SEED_PAGES), [])

    def test_decode_unknown_values(self):
        page = bytearray(EXT_PAGES[0x04])
        page[0x31], page[0x21], page[0x01], page[0xA0] = 0x20, 0xF0, 0x80, 0x60
        got = settings_by_key({0x04: bytes(page)})
        self.assertEqual((got['backlight_time']['value'], got['backlight_time']['raw']), (None, '0x20'))
        self.assertEqual((got['roger_tone']['value'], got['roger_tone']['raw']), (None, '0x03'))
        self.assertEqual((got['tot']['value'], got['tot']['raw']), (None, '0x60'))
        self.assertIsNone(got['boot_line1']['value'])
        self.assertEqual(got['boot_line1']['raw'], '0x' + bytes(page[0x01:0x0F]).hex().upper())
        self.assertEqual(got['voice_prompt']['value'], True)

    def test_apply_each_kind(self):
        pages = dm.apply_settings(EXT_PAGES, {'boot_screen': 'Custom message', 'boot_line1': '  Hi  ',
                                              'roger_tone': 'BDC', 'radio_silent': True, 'leds_off': True,
                                              'tail_noise': 'Off', 'tot': 'Off'})
        want = bytearray(EXT_PAGES[0x04])
        want[0x00] = 0x01
        want[0x01:0x0F] = b'Hi' + b'\x00' * 12
        want[0x21] = 0xC0 | 0x20
        want[0x20] = 0xFF
        want[0xA4] = 0x37
        want[0xA5] = 0x20
        want[0xA0] = 0x00
        self.assertEqual(pages[0x04], bytes(want))
        self.assertEqual({k: v for k, v in pages.items() if k != 0x04}, {k: v for k, v in EXT_PAGES.items()
                                                                         if k != 0x04})
        empty = dm.apply_settings(EXT_PAGES, {'boot_line2': ''})
        self.assertEqual(empty[0x04][0x0F:0x1D], b'\x00' * 14)
        back = settings_by_key(dm.apply_settings(EXT_PAGES, {'power_save': '1:1', 'brightness': '1'}))
        self.assertEqual((back['power_save']['value'], back['brightness']['value']), ('1:1', '1'))

    def test_apply_refusals(self):
        for pages, changes, sentence in (
                (SEED_PAGES, {'tot': 'Off'}, dm.NO_SETTINGS),
                (EXT_PAGES, {}, dm.NO_CHANGES), (EXT_PAGES, ['tot'], dm.NO_CHANGES),
                (EXT_PAGES, {'volume': 3, 'tot': 'Nope'}, 'Unknown setting: volume.'),
                (EXT_PAGES, {'tot': 'Nope', 'boot_screen': 'Nope'},
                 'Choose a value for Power-on screen from the list.'),
                (EXT_PAGES, {'brightness': 5}, 'Choose a value for Screen brightness from the list.'),
                (EXT_PAGES, {'key_tone': 1}, 'Key beep must be on or off.'),
                (EXT_PAGES, {'boot_line1': 'x' * 14},
                 'Power-on message line 1 can have up to 13 letters, digits, spaces or symbols.'),
                (EXT_PAGES, {'boot_line2': 'Café'},
                 'Power-on message line 2 can have up to 13 letters, digits, spaces or symbols.')):
            with self.assertRaises(dm.SettingsError, msg=repr(changes)) as ctx:
                dm.apply_settings(pages, changes)
            self.assertEqual(str(ctx.exception), sentence)
        self.assertTrue(issubclass(dm.SettingsError, ValueError))


class DigitalChannelTests(unittest.TestCase):
    def tearDown(self):
        self.assertEqual(EXT_PAGES, dm.page_set(dm.seed_codeplug(extended=True)))

    def test_check_fields_digital(self):
        got = dm.check_fields({'name': 'D', 'rx_mhz': '441.0', 'mode': 'Digital', 'receive_only': True})
        self.assertEqual((got['bandwidth'], got['color_code'], got['time_slot'], got['talk_group'], got['radio_id']),
                         ('12.5 kHz', 1, 1, None, 1))
        base = {'name': 'D', 'rx_mhz': '441.0'}
        for change, sentence in (
                ({'mode': 'FM'}, dm.BAD_MODE), ({'mode': 'Digital', 'color_code': 16}, dm.BAD_COLOR_CODE),
                ({'mode': 'Digital', 'color_code': True}, dm.BAD_COLOR_CODE),
                ({'mode': 'Analog', 'time_slot': 3}, dm.BAD_TIME_SLOT),
                ({'mode': 'Digital', 'talk_group': 170}, dm.BAD_TALK_GROUP),
                ({'mode': 'Digital', 'radio_id': 0}, dm.BAD_RADIO_ID),
                ({'mode': 'Digital', 'talk_group': 1, 'tx_tone': '100.0'}, dm.DIGITAL_TONE),
                ({'mode': 'Digital', 'talk_group': 1, 'bandwidth': '25 kHz'}, dm.DIGITAL_WIDTH),
                ({'mode': 'Digital'}, dm.NO_TALK_GROUP),
                ({'power': 'x', 'mode': 'FM'}, dm.BAD_POWER)):
            with self.assertRaises(dm.ChannelError, msg=repr(change)) as ctx:
                dm.check_fields(dict(base, **change))
            self.assertEqual(str(ctx.exception), sentence)

    def test_add_digital_channel(self):
        pages, number = dm.add_channel(EXT_PAGES, dict(DIGITAL), zone=2)
        self.assertEqual(number, 87)
        base, rec = channel(EXT_PAGES, 5), channel(pages, 87)
        self.assertEqual(rec[0x18], 0x10 | 0x00)
        self.assertEqual(rec[0x19], base[0x19] & 0x03)
        self.assertEqual(rec[0x1D], (base[0x1D] & 0xE0) | 0x10 | 7)
        self.assertEqual(rec[0x2B], 0)
        self.assertEqual(rec[0x21:0x25], b'\xff' * 4)
        self.assertEqual(rec[0x1A:0x1D], base[0x1A:0x1D])
        self.assertEqual(contacts(pages, 87), b'\x01\x03')
        decoded = dm.decode_codeplug(dm.codeplug_from_pages(pages, {}))['channels'][-1]
        self.assertEqual((decoded['mode'], decoded['color_code'], decoded['time_slot'], decoded['talk_group'],
                          decoded['talk_group_index'], decoded['radio_id']), ('Digital', 7, 2, 'Parrot', 3, 1))
        pages, number = dm.add_channel(EXT_PAGES, {'name': 'RX', 'rx_mhz': '441.0', 'mode': 'Digital',
                                                   'receive_only': True})
        self.assertEqual(contacts(pages, number), b'\x01\x00')
        pages, number = dm.add_channel(EXT_PAGES, {'name': 'FM', 'rx_mhz': '146.52'})
        self.assertEqual(contacts(pages, number), b'\x00\x00')
        self.assertEqual(channel(pages, number)[0x18] >> 4, 0)

    def test_page_42_entries(self):
        groups = bytearray(EXT_PAGES[0x44])
        offset = 1 + (169 - 1) * 24
        groups[offset:offset + 24] = b'\x00' + b'TG LAST'.ljust(16, b'\x00') + b'\x00' + (5).to_bytes(3, 'little') \
            + b'\x04\x00\x00'
        pages = dict(EXT_PAGES)
        pages[0x44] = bytes(groups)
        pages, number = dm.add_channel(pages, dict(DIGITAL, talk_group=169))
        self.assertEqual(contacts(pages, number), b'\x01\xa9')
        self.assertEqual({k for k in pages if pages[k] != EXT_PAGES[k]}, {0x12, 0x13, 0x42, 0x44})
        # Contact ids above 255 keep their high bits in the first byte's top nibble.
        self.assertEqual(dm._contact_bytes({'mode': 'Digital', 'talk_group': 0x123}), b'\x11\x23')
        self.assertEqual(dm._contact_bytes({'mode': 'Analog', 'talk_group': 5}), b'\x00\x00')

    def test_digital_refusals(self):
        no42 = {k: v for k, v in EXT_PAGES.items() if k != 0x42}
        no67 = {k: v for k, v in EXT_PAGES.items() if k != 0x67}
        for pages, fields, sentence in ((no42, dict(DIGITAL), dm.NO_CONTACTS), (no67, dict(DIGITAL), dm.NO_CONTACTS),
                                        (EXT_PAGES, dict(DIGITAL, talk_group=4), dm.BAD_TALK_GROUP),
                                        (EXT_PAGES, dict(DIGITAL, radio_id=2), dm.BAD_RADIO_ID),
                                        (EXT_PAGES, dict(DIGITAL, name=''), dm.BAD_NAME)):
            with self.assertRaises(dm.ChannelError, msg=repr(fields)) as ctx:
                dm.add_channel(pages, fields)
            self.assertEqual(str(ctx.exception), sentence)
        with self.assertRaises(dm.ChannelError) as ctx:
            dm.change_channel(no42, 5, {'name': 'NOW FM', 'rx_mhz': '441.0'})
        self.assertEqual(str(ctx.exception), dm.NO_CONTACTS)
        dm.change_channel(no42, 1, {'name': 'STILL FM', 'rx_mhz': '146.52'})
        high = dict(EXT_PAGES)
        high[0x12] = (2047).to_bytes(2, 'little') + EXT_PAGES[0x12][2:]
        with self.assertRaises(dm.ChannelError) as ctx:
            dm.add_channel(high, dict(DIGITAL))
        self.assertEqual(str(ctx.exception), dm.DIGITAL_TOO_HIGH)

    def test_change_and_remove_digital(self):
        before = channel(EXT_PAGES, 5)
        pages = dm.change_channel(EXT_PAGES, 5, {'name': 'DMR TG91', 'rx_mhz': '441.0', 'tx_mhz': '446.0',
                                                 'mode': 'Digital', 'color_code': 2, 'talk_group': 1})
        rec = channel(pages, 5)
        self.assertEqual((rec[0x18] >> 4, rec[0x1D] & 0x1F, contacts(pages, 5)), (1, 0x02, b'\x01\x01'))
        self.assertEqual(rec[0x19] & 0x3F, before[0x19] & 0x3F)
        pages = dm.change_channel(EXT_PAGES, 5, {'name': 'NOW FM', 'rx_mhz': '441.0'})
        rec = channel(pages, 5)
        self.assertEqual((rec[0x18] >> 4, rec[0x1D] & 0x1F, rec[0x2B], contacts(pages, 5)),
                         (0, 0, before[0x2B], b'\x00\x00'))
        fixed = dict(EXT_PAGES)
        page = bytearray(fixed[0x12])
        page[0x10 + 4 * 48 + 0x18] |= 0x30
        fixed[0x12] = bytes(page)
        pages = dm.change_channel(fixed, 5, {'name': 'FIXED FM', 'rx_mhz': '441.0'})
        self.assertEqual(channel(pages, 5)[0x18] >> 4, 2)
        pages = dm.remove_channel(EXT_PAGES, 86)
        self.assertEqual(channel(pages, 86), b'\xff' * 48)
        self.assertEqual(pages[0x42], EXT_PAGES[0x42])
        self.assertEqual(int.from_bytes(pages[0x12][0:2], 'little'), 85)

    def test_decoded_contact_fields(self):
        channels = {c['number']: c for c in dm.decode_codeplug(dm.seed_codeplug())['channels']}
        self.assertEqual((channels[5]['talk_group_index'], channels[5]['radio_id']), (2, 1))
        self.assertEqual((channels[86]['talk_group_index'], channels[86]['radio_id']), (None, 1))
        self.assertEqual((channels[1]['talk_group_index'], channels[1]['radio_id']), (None, None))


class TalkGroupTests(unittest.TestCase):
    def tearDown(self):
        self.assertEqual(EXT_PAGES, dm.page_set(dm.seed_codeplug(extended=True)))

    def test_add_rebuilds_index(self):
        pages, index = dm.add_talk_group(EXT_PAGES, ' Bravo ', 3100)
        self.assertEqual(index, 4)
        self.assertEqual(talk_group(pages, 4), b'\x00Bravo' + b'\x00' * 12 + (3100).to_bytes(3, 'little')
                         + b'\x04\x00\x00')
        index_page = pages[0x0B]
        self.assertEqual(index_page[0:5], bytes.fromhex('0400030001'))
        self.assertEqual(index_page[0x10], 0xF0)
        self.assertEqual(index_page[0x11:0x26], EXT_PAGES[0x0B][0x11:0x26])
        # Names: Bravo, Local, Parrot, Worldwide; numbers: 2, 91, 3100, 9990.
        self.assertEqual(index_page[0x100:0x10A], bytes.fromhex('0440 0140 0330 0240 ffff'))
        self.assertEqual(index_page[0x740:0x74A], bytes.fromhex('0140 0240 0440 0330 ffff'))
        self.assertEqual(sorted(k for k in pages if pages[k] != EXT_PAGES[k]), [0x0B, 0x44])
        private, index = dm.add_talk_group(pages, 'Ninety One', 91, 'Private Call')
        self.assertEqual((index, private[0x0B][2:4]), (5, b'\x03\x00'))
        self.assertEqual(private[0x0B][0x742:0x748], bytes.fromhex('0240 0530 0440'))

    def test_reuse_existing(self):
        pages, index = dm.add_talk_group(EXT_PAGES, 'Other name', 91)
        self.assertEqual((pages, index), (EXT_PAGES, 2))
        self.assertIsNot(pages, EXT_PAGES)
        pages, index = dm.add_talk_group(EXT_PAGES, 'Parrot 2', 9990)
        self.assertEqual(index, 4)

    def test_full_and_refusals(self):
        groups = bytearray(EXT_PAGES[0x44])
        for i in range(4, 170):
            offset = 1 + (i - 1) * 24
            groups[offset:offset + 24] = (b'\x00' + b'TG'.ljust(16, b'\x00') + b'\x00'
                                          + (5000 + i).to_bytes(3, 'little') + b'\x04\x00\x00')
        full = dict(EXT_PAGES)
        full[0x44] = bytes(groups)
        full[0x0B] = dm._contact_index(EXT_PAGES[0x0B], full[0x44])
        self.assertEqual(dm.add_talk_group(full, 'Again', 5169)[1], 169)
        bad_list = dict(EXT_PAGES)
        bad_list[0x0B] = EXT_PAGES[0x0B][:0x100] + bytes.fromhex('024001400330') + EXT_PAGES[0x0B][0x106:]
        for pages, args, sentence in (
                ({k: v for k, v in EXT_PAGES.items() if k != 0x0B}, ('X', 5), dm.NO_CONTACTS),
                (EXT_PAGES, ('', 5), dm.BAD_TALK_GROUP_NAME), (EXT_PAGES, ('x' * 17, 5), dm.BAD_TALK_GROUP_NAME),
                (EXT_PAGES, ('X', 0), dm.BAD_TALK_GROUP_NUMBER), (EXT_PAGES, ('X', True), dm.BAD_TALK_GROUP_NUMBER),
                (EXT_PAGES, ('X', 16776416), dm.BAD_TALK_GROUP_NUMBER),
                (EXT_PAGES, ('X', 5, 'All Call'), dm.BAD_CALL_TYPE),
                (bad_list, ('X', 5), dm.CONTACT_LAYOUT), (full, ('X', 5), dm.TALK_GROUPS_FULL)):
            with self.assertRaises(dm.ChannelError, msg=repr(args)) as ctx:
                dm.add_talk_group(pages, *args)
            self.assertEqual(str(ctx.exception), sentence)


class RadioIdTests(unittest.TestCase):
    def test_set_radio_id(self):
        pages = dm.set_radio_id(EXT_PAGES, 1, 7654321, '  TEST  ')
        self.assertEqual(pages[0x67][0x10:0x20], (7654321).to_bytes(3, 'little') + b'TEST'.ljust(12, b'\x00')
                         + EXT_PAGES[0x67][0x1F:0x20])
        self.assertEqual(pages[0x67][0], EXT_PAGES[0x67][0])
        self.assertEqual(dm.decode_codeplug(dm.codeplug_from_pages(pages, {}))['radio_ids'],
                         [{'index': 1, 'id': 7654321, 'name': 'TEST'}])
        for pages, args, sentence in (({0x12: b''}, (1, 5, 'X'), dm.NO_RADIO_IDS),
                                      (EXT_PAGES, (2, 5, 'X'), dm.BAD_RADIO_ID),
                                      (EXT_PAGES, (True, 5, 'X'), dm.BAD_RADIO_ID),
                                      (EXT_PAGES, (1, 16776416, 'X'), dm.BAD_DMR_ID),
                                      (EXT_PAGES, (1, 1234567, 'x' * 13), dm.BAD_RADIO_ID_NAME),
                                      (EXT_PAGES, (1, 1234567, ' '), dm.BAD_RADIO_ID_NAME)):
            with self.assertRaises(dm.ChannelError, msg=repr(args)) as ctx:
                dm.set_radio_id(pages, *args)
            self.assertEqual(str(ctx.exception), sentence)


class ExtendedSeedTests(unittest.TestCase):
    def test_extended_seed(self):
        seed, ext = dm.seed_codeplug(), dm.seed_codeplug(extended=True)
        self.assertEqual(dm.decode_codeplug(ext), dm.decode_codeplug(seed))
        self.assertEqual((ext['page_ids'][0x0B0000], ext['page_ids'][0x0B1000]), (0x04, 0x0B))
        self.assertEqual((seed['page_ids'][0x0B0000], seed['page_ids'][0x0B1000]), (0xFF, 0xFF))
        self.assertEqual({a: i for a, i in ext['page_ids'].items() if a not in (0x0B0000, 0x0B1000)},
                         {a: i for a, i in seed['page_ids'].items() if a not in (0x0B0000, 0x0B1000)})
        self.assertEqual({a: p for a, p in ext['pages'].items() if a < 0x0B0000}, seed['pages'])
        index_page = ext['pages'][0x0B1000]
        self.assertEqual(index_page, dm._contact_index(index_page, EXT_PAGES[0x44]))
        self.assertEqual(index_page[0x100:0x106], bytes.fromhex('014003300240'))
        settings = ext['pages'][0x0B0000]
        self.assertEqual((settings[0x20], settings[0xA4], settings[0xFFE], settings[0xFFF]), (0x7F, 0x36, 0xFF, 0x04))

    def test_write_settings_to_simulator(self):
        radio = dm.SimulatedDM32(dm.seed_codeplug(extended=True), relocate=True)
        pages = dm.page_set(dm.read_codeplug(radio, sleep=no_sleep))
        changed = dm.apply_settings(pages, {'backlight_time': 'Always on'})
        changed, _ = dm.add_talk_group(changed, 'TG 3100', 3100)
        written = dm.write_pages(radio, {k: changed[k] for k in (0x04, 0x0B, 0x44)}, set(pages), sleep=no_sleep)
        self.assertEqual(written, [0x04, 0x0B, 0x44])
        self.assertEqual(dm.page_set(dm.read_codeplug(radio, sleep=no_sleep)), changed)


if __name__ == '__main__':
    unittest.main()
