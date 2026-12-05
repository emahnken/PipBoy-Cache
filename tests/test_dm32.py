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
        self.assertEqual(len(dm.WRITABLE_IDS), 57)
        for block_id in (0x01, 0x02, 0x11, 0x42, 0x43, 0x44, 0x65, 0x67):
            self.assertNotIn(block_id, dm.WRITABLE_IDS)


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
        for pages, expected in (({0x01: b'\xff' * 4095 + b'\x01'}, LIVE_IDS), ({0x44: SEED_PAGES[0x44]}, LIVE_IDS),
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
        for number, sentence in ((5, dm.NOT_ANALOG), (4, 'Channel 4 is empty.'), (87, 'Channel 87 is empty.')):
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
            dm.remove_channel(SEED_PAGES, 86)
        self.assertEqual(str(ctx.exception), dm.NOT_ANALOG)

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


if __name__ == '__main__':
    unittest.main()
