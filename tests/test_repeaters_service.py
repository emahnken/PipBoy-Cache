# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Checks for the pipboy-repeaters directory service: parsers, duplicate merging, API and limits. Made-up data only.
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import unittest
from urllib import error, request

spec = importlib.util.spec_from_file_location('pipboy_repeaters', Path(__file__).resolve().parents[1] / 'app/pipboy_repeaters.py')
rep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rep)
rep.log.disabled = True

CHIRP_HEADER = ('Location,Name,Frequency,Duplex,Offset,Tone,rToneFreq,cToneFreq,DtcsCode,DtcsPolarity,Mode,TStep,Skip,'
                'Comment,URCALL,RPT1CALL,RPT2CALL\n')


def chirp(*rows):
    return CHIRP_HEADER + ''.join(row + '\n' for row in rows)


def generic(header, *rows):
    return header + '\n' + ''.join(row + '\n' for row in rows)


class ValueTests(unittest.TestCase):
    def test_frequencies(self):
        self.assertEqual(rep.parse_freq('146.940000'), 146.94)
        self.assertEqual(rep.parse_freq(' 146.52 MHz '), 146.52)
        self.assertEqual(rep.parse_freq('440100000'), 440.1)
        self.assertEqual(rep.parse_freq('146520'), 146.52)
        self.assertEqual(rep.parse_freq('146520 kHz'), 146.52)
        for bad in ('', 'abc', '0.5', '-146.52', '7000000000000', 'nan', 'inf'):
            with self.subTest(bad=bad):
                self.assertIsNone(rep.parse_freq(bad))

    def test_offsets(self):
        self.assertEqual(rep.parse_offset('+0.6', 146.94), 147.54)
        self.assertEqual(rep.parse_offset('-5', 449.5), 444.5)
        self.assertEqual(rep.parse_offset('600 kHz', 146.0), 146.6)
        self.assertEqual(rep.parse_offset('-600 kHz', 146.94), 146.34)
        self.assertEqual(rep.parse_offset('+', 147.12), 147.72)
        self.assertEqual(rep.parse_offset('-', 224.5), 222.9)
        self.assertEqual(rep.parse_offset('-', 442.0), 437.0)
        self.assertIsNone(rep.parse_offset('+', 52.525))
        self.assertIsNone(rep.parse_offset('', 146.94))
        self.assertIsNone(rep.parse_offset('0', 146.94))
        self.assertIsNone(rep.parse_offset('up', 146.94))

    def test_tones(self):
        for text, want in (('100', '100.0'), ('100.0', '100.0'), ('100.0 Hz', '100.0'), ('PL 100.0', '100.0'),
                           ('67', '67.0'), ('254.1', '254.1'), ('D023', 'D023N'), ('023 DCS', 'D023N'),
                           ('D754I', 'D754I'), ('d023n', 'D023N'), ('CSQ', None), ('none', None), ('0', None), ('', None)):
            with self.subTest(text=text):
                self.assertEqual(rep.parse_tone(text), want)
        for bad in ('300.0', '50', 'D899', 'loud'):
            with self.subTest(bad=bad):
                self.assertRaises(ValueError, rep.parse_tone, bad)
                self.assertIsNone(rep.loose_tone(bad))

    def test_modes_and_access(self):
        for text, want in (('FM', 'FM'), ('Analog', 'FM'), ('DMR', 'DMR'), ('MotoTRBO', 'DMR'), ('D-STAR', 'DSTAR'),
                           ('DSTAR', 'DSTAR'), ('DV', 'DSTAR'), ('Fusion', 'FUSION'), ('YSF', 'FUSION'),
                           ('C4FM', 'FUSION'), ('P25', 'P25'), ('NXDN', 'NXDN'), ('AM', 'AM'), ('NFM', 'NFM'),
                           ('FM, DMR', 'FM'), ('DMR, FM', 'DMR'), ('', 'FM'), ('ATV', 'OTHER')):
            with self.subTest(text=text):
                self.assertEqual(rep.parse_mode(text), want)
        for text, want in (('OPEN', 'open'), ('Closed', 'closed'), ('PRIVATE', 'closed'), ('MEMBERS', 'members'),
                           ('Members Only', 'members'), ('PERMISSION', 'permission'), ('', 'unknown'), ('maybe', 'unknown')):
            with self.subTest(text=text):
                self.assertEqual(rep.parse_access(text), want)

    def test_header_names(self):
        self.assertEqual(rep.normalize_header('Output Freq (MHz)'), 'outputfreq')
        self.assertEqual(rep.normalize_header('Call-Sign'), 'callsign')
        mapping = rep.guess_mapping(['RX Freq', 'TX Freq', 'Shift', 'CTCSS', 'Rx Tone', 'Call Sign', 'City', 'Lat',
                                     'Lng', 'Modes', 'CC', 'Access', 'Remarks'])
        self.assertEqual(mapping, {'output_mhz': 'RX Freq', 'input_mhz': 'TX Freq', 'offset': 'Shift',
                                   'tone_up': 'CTCSS', 'tone_down': 'Rx Tone', 'callsign': 'Call Sign', 'location': 'City',
                                   'lat': 'Lat', 'lon': 'Lng', 'mode': 'Modes', 'color_code': 'CC', 'access': 'Access',
                                   'notes': 'Remarks'})
        mapping = rep.guess_mapping(['Name', 'Downlink', 'Uplink', 'Encode', 'Decode', 'Notes', 'Location'])
        self.assertEqual((mapping['location'], mapping['output_mhz'], mapping['input_mhz'], mapping['tone_up'],
                          mapping['tone_down']), ('Name', 'Downlink', 'Uplink', 'Encode', 'Decode'))

    def test_freqman_description(self):
        self.assertEqual(rep.freqman_description({'callsign': 'N0TEST', 'location': 'Hill, Top'}), 'N0TEST Hill Top')
        self.assertEqual(len(rep.freqman_description({'callsign': 'N0TEST', 'location': 'X' * 80})), 30)
        self.assertEqual(rep.freqman_description({'callsign': None, 'location': 'Café Peak'}), 'Cafe Peak')


class ParserTests(unittest.TestCase):
    def test_chirp_duplex_tone_and_mode_variants(self):
        text = chirp('1,N0AAA,146.940000,-,0.600000,Tone,162.2,88.5,023,NN,FM,5.00,,Test hill,,,',
                     '2,N0BBB,449.500000,+,5.000000,TSQL,88.5,100.0,023,NN,,5.00,,,,,',
                     '3,SITE NAME,145.230000,split,144.630000,DTCS,88.5,88.5,23,RN,NFM,5.00,,,,,',
                     '4,N0CCC,146.520000,,0.000000,,88.5,88.5,023,NN,DV,5.00,,,,,',
                     '5,N0DDD,146.520000,off,0.600000,DTCS,88.5,88.5,754,NR,DMR,5.00,,,,,',
                     '6,AB,446.000000,,0,Cross,88.5,88.5,023,NN,WFM,5.00,,,,,')
        parsed = rep.parse_file(text)
        self.assertEqual(parsed['format'], 'chirp')
        a, b, c, d, e, f = parsed['entries']
        self.assertEqual((a['output_mhz'], a['input_mhz'], a['tone_up'], a['tone_down'], a['callsign'], a['notes'], a['mode']),
                         (146.94, 146.34, '162.2', None, 'N0AAA', 'Test hill', 'FM'))
        self.assertEqual((b['input_mhz'], b['tone_up'], b['tone_down'], b['mode']), (454.5, '100.0', '100.0', 'FM'))
        self.assertEqual((c['callsign'], c['location'], c['input_mhz'], c['tone_up'], c['tone_down'], c['mode']),
                         (None, 'SITE NAME', 144.63, 'D023I', 'D023I', 'NFM'))
        self.assertEqual((d['input_mhz'], d['tone_up'], d['mode']), (None, None, 'DSTAR'))
        self.assertEqual((e['input_mhz'], e['tone_up'], e['mode']), (None, 'D754N', 'DMR'))
        self.assertEqual((f['callsign'], f['location'], f['tone_up'], f['mode']), (None, 'AB', None, 'OTHER'))
        for entry in parsed['entries']:
            self.assertIsNone(entry['lat'])

    def test_chirp_skips_bad_rows_with_line_numbers(self):
        text = chirp('1,N0AAA,146.94,,0,,88.5,88.5,023,NN,FM,5.00,,,,,', '', '2,BAD,abc,,0,,88.5,88.5,023,NN,FM,5.00,,,,,')
        parsed = rep.parse_file('﻿' + text, 'chirp')
        self.assertEqual(len(parsed['entries']), 1)
        self.assertEqual(parsed['skipped'], [{'line': 4, 'reason': 'No valid output frequency.'}])

    def test_chirp_format_needs_chirp_columns(self):
        with self.assertRaises(rep.ApiError) as caught:
            rep.parse_file('Frequency,Call\n146.52,N0AAA\n', 'chirp')
        self.assertEqual(caught.exception.status, 400)

    def test_generic_rows(self):
        text = generic('﻿Output Freq (MHz),Input Freq,Offset,Uplink Tone,TSQ,Call,Nearest City,Latitude,Longitude,'
                       'Mode,Color Code,Use,Notes',
                       '147.120,,+,PL 100.0,,n0aaa,Testville,40.1,-105.1,FM,,OPEN,club',
                       '440100000,445.1,,,,N0DMR,Sampletown,40.2,-105.2,"DMR, FM",1,CLOSED,',
                       '442.000,,600 kHz,023 DCS,D023,N0BBB,,,,Fusion,3,members only,',
                       '52.525,,,,,,Nowhere,95.0,10.0,FM,,,simplex',
                       '53.000,,-,,,,Halfway,40.0,,AM,,,',
                       ',,,,,,,,,,,,',
                       'notafreq,,,,,,X,,,,,,')
        parsed = rep.parse_file(text)
        self.assertEqual(parsed['format'], 'generic')
        self.assertEqual(parsed['mapping']['output_mhz'], 'Output Freq (MHz)')
        a, b, c, d, e = parsed['entries']
        self.assertEqual((a['output_mhz'], a['input_mhz'], a['tone_up'], a['callsign'], a['access'], a['location'], a['lat']),
                         (147.12, 147.72, '100.0', 'N0AAA', 'open', 'Testville', 40.1))
        self.assertEqual((b['output_mhz'], b['input_mhz'], b['mode'], b['color_code'], b['access']),
                         (440.1, 445.1, 'DMR', 1, 'closed'))
        self.assertEqual((c['input_mhz'], c['tone_up'], c['tone_down'], c['mode'], c['color_code'], c['access']),
                         (442.6, 'D023N', 'D023N', 'FUSION', None, 'members'))
        self.assertEqual((d['output_mhz'], d['lat'], d['lon'], d['input_mhz']), (52.525, None, None, None))
        self.assertEqual((e['lat'], e['lon'], e['mode']), (None, None, 'AM'))
        self.assertEqual([s['line'] for s in parsed['skipped']], [5, 6, 8])
        self.assertIn('output frequency', parsed['skipped'][2]['reason'])

    def test_explicit_mapping(self):
        text = generic('Freq,City,Notes', '146.52,Testville,hilltop')
        parsed = rep.parse_file(text, 'generic', {'location': 'Notes', 'notes': None})
        self.assertEqual((parsed['entries'][0]['location'], parsed['entries'][0]['notes']), ('hilltop', None))
        for bad in ({'location': 'Missing'}, {'smell': 'Notes'}, ['Notes']):
            with self.subTest(bad=bad), self.assertRaises(rep.ApiError):
                rep.parse_file(text, 'generic', bad)

    def test_limits(self):
        with self.assertRaises(rep.ApiError) as caught:
            rep.parse_file('Frequency\n' + '146.520\n' * 270000)
        self.assertEqual(caught.exception.status, 413)
        with self.assertRaises(rep.ApiError) as caught:
            rep.parse_file('Frequency\n' + '146.52\n' * 20001)
        self.assertEqual(caught.exception.status, 400)
        self.assertIn('20,000', caught.exception.message)
        self.assertEqual(len(rep.parse_file('Frequency\n' + '146.52\n' * 20000)['entries']), 20000)
        for bad in ('', '   \n', 42):
            with self.subTest(bad=bad), self.assertRaises(rep.ApiError):
                rep.parse_file(bad)
        long = rep.parse_file(generic('Freq,City,Notes', '146.52,%s,%s' % ('C' * 100, 'N' * 300)))['entries'][0]
        self.assertEqual((len(long['location']), len(long['notes'])), (80, 200))


class Api:
    def __init__(self, case):
        self.tmp = tempfile.TemporaryDirectory()
        case.addCleanup(self.tmp.cleanup)
        self.store = rep.RepeaterStore(self.tmp.name)
        case.addCleanup(self.store.close)
        self.server = rep.make_server(self.store, '127.0.0.1', 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)

    def call(self, method, path, body=None, raw=None):
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        req = request.Request('http://127.0.0.1:%d%s' % (self.server.server_address[1], path), data=data, method=method,
                              headers={'Content-Type': 'application/json'})
        try:
            with request.urlopen(req, timeout=30) as response:
                return response.status, json.loads(response.read())
        except error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read())


LIST_A = generic('Frequency,Call,City,Lat,Lon,Mode,Tone,Notes',
                 '146.940,N0AAA,Testville,40.0000,-105.0000,FM,100.0,first',
                 '447.500,N0BBB,Sampletown,40.5000,-105.5000,DMR,,',
                 '224.500,N0CCC,,,,FM,,')
LIST_B = generic('Frequency,Call,City,Lat,Lon,Mode,Tone,Notes,Use',
                 '146.9403,N0AAA,Other name,40.0050,-105.0050,FM,,second,OPEN',
                 '146.940,N0FAR,Faraway,41.0000,-105.0000,FM,,,',
                 '224.5004,N0CCC,Ridge,40.7,-105.7,FM,123.0,,')


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.api = Api(self)

    def call(self, *args, **kwargs):
        return self.api.call(*args, **kwargs)

    def import_list(self, name, text, **extra):
        status, payload = self.call('POST', '/import', dict({'name': name, 'credit': 'Credit ' + name, 'text': text,
                                                              'format': 'auto'}, **extra))
        self.assertEqual(status, 200, payload)
        return payload

    def test_files_are_private(self):
        folder = Path(self.api.tmp.name) / 'repeaters'
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((folder / 'repeaters.db').stat().st_mode), 0o600)

    def test_empty_status_and_unknown_paths(self):
        self.assertEqual(self.call('GET', '/status'), (200, {'repeaters': 0, 'mapped': 0, 'lists': 0}))
        self.assertEqual(self.call('GET', '/lists'), (200, {'lists': []}))
        self.assertEqual(self.call('GET', '/nope')[0], 404)
        self.assertEqual(self.call('POST', '/status', {})[0], 405)
        self.assertEqual(self.call('GET', '/import')[0], 405)
        self.assertEqual(self.call('POST', '/import', raw=b'not json')[0], 400)
        self.assertEqual(self.call('POST', '/import', raw=b'[1]')[0], 400)

    def test_preview_stores_nothing(self):
        status, payload = self.call('POST', '/import/preview', {'text': LIST_A, 'format': 'auto'})
        self.assertEqual(status, 200)
        self.assertEqual((payload['format'], payload['total'], payload['skipped_count'], len(payload['rows'])),
                         ('generic', 3, 0, 3))
        self.assertEqual(payload['headers'][:2], ['Frequency', 'Call'])
        self.assertEqual(payload['mapping']['callsign'], 'Call')
        self.assertEqual(payload['rows'][0]['offset_mhz'], None)
        self.assertEqual(self.call('GET', '/status')[1]['lists'], 0)
        big = generic('Frequency', *['146.%03d' % n for n in range(100)]) + 'bad\n' * 60
        payload = self.call('POST', '/import/preview', {'text': big})[1]
        self.assertEqual((len(payload['rows']), payload['total'], len(payload['skipped']), payload['skipped_count']),
                         (20, 100, 50, 60))
        self.assertEqual(self.call('POST', '/import/preview', {'text': LIST_A, 'format': 'csv'})[0], 400)

    def test_import_merge_and_sources(self):
        first = self.import_list('A', LIST_A)
        self.assertEqual((first['imported'], first['list']['entries'], first['list']['format']), (3, 3, 'generic'))
        self.import_list('B', LIST_B)
        payload = self.call('GET', '/repeaters')[1]
        reps = payload['repeaters']
        self.assertEqual(payload['total'], 4)
        self.assertEqual([r['output_mhz'] for r in reps], sorted(r['output_mhz'] for r in reps))
        aaa = [r for r in reps if r['callsign'] == 'N0AAA'][0]
        self.assertEqual(len(aaa['ids']), 2)
        self.assertEqual((aaa['location'], aaa['notes'], aaa['tone_up'], aaa['access']),
                         ('Testville', 'first', '100.0', 'open'))
        self.assertEqual(aaa['sources'], [{'list_id': first['list']['id'], 'name': 'A', 'credit': 'Credit A'},
                                          {'list_id': first['list']['id'] + 1, 'name': 'B', 'credit': 'Credit B'}])
        self.assertEqual(aaa['id'], aaa['ids'][0])
        far = [r for r in reps if r['callsign'] == 'N0FAR']
        self.assertEqual(len(far), 1, 'over 2 km apart stays separate')
        ccc = [r for r in reps if r['callsign'] == 'N0CCC'][0]
        self.assertEqual((len(ccc['ids']), ccc['location'], ccc['lat'], ccc['tone_up']), (2, 'Ridge', 40.7, '123.0'))
        self.assertEqual(self.call('GET', '/status')[1], {'repeaters': 4, 'mapped': 4, 'lists': 2})
        lists = self.call('GET', '/lists')[1]['lists']
        self.assertEqual([l['name'] for l in lists], ['B', 'A'])

    def test_merge_rules(self):
        base = {'id': 1, 'list_id': 1, 'output_mhz': 146.94, 'callsign': 'N0AAA', 'lat': None, 'lon': None}
        same = rep.same_repeater
        self.assertTrue(same(base, dict(base, output_mhz=146.9405)))
        self.assertFalse(same(base, dict(base, output_mhz=146.9406)))
        self.assertFalse(same(base, dict(base, callsign='N0BBB')))
        self.assertFalse(same(dict(base, callsign=None), dict(base, callsign=None)))
        self.assertTrue(same(base, dict(base, lat=40.0, lon=-105.0)))
        located = dict(base, lat=40.0, lon=-105.0)
        self.assertTrue(same(located, dict(base, callsign='N0ZZZ', lat=40.01, lon=-105.0)))
        self.assertFalse(same(located, dict(base, lat=40.02, lon=-105.0)))
        self.assertAlmostEqual(rep.distance_km(40.0, -105.0, 41.0, -105.0), 111.2, places=1)

    def test_hand_added_merges_last(self):
        self.import_list('A', LIST_A)
        status, payload = self.call('POST', '/repeaters/save', {'callsign': 'n0aaa', 'output_mhz': 146.94, 'location': 'Mine',
                                                                 'mode': 'FM', 'color_code': 3})
        self.assertEqual(status, 200)
        self.assertEqual((payload['repeater']['list_id'], payload['repeater']['callsign'], payload['repeater']['color_code']),
                         (None, 'N0AAA', None))
        aaa = [r for r in self.call('GET', '/repeaters')[1]['repeaters'] if r['callsign'] == 'N0AAA'][0]
        self.assertEqual(aaa['location'], 'Testville')
        self.assertEqual(aaa['sources'][-1], {'list_id': None, 'name': 'Added by you', 'credit': ''})

    def test_filters(self):
        self.import_list('A', LIST_A)
        list_b = self.import_list('B', LIST_B)['list']['id']

        def outputs(query):
            status, payload = self.call('GET', '/repeaters' + query)
            self.assertEqual(status, 200, payload)
            return sorted(round(r['output_mhz'], 4) for r in payload['repeaters'])

        self.assertEqual(outputs('?band=2m'), [146.94, 146.94])
        self.assertEqual(outputs('?band=1.25m'), [224.5])
        self.assertEqual(outputs('?band=other'), [])
        self.assertEqual(outputs('?mode=digital'), [447.5])
        self.assertEqual(outputs('?mode=analog'), [146.94, 146.94, 224.5])
        self.assertEqual(outputs('?mode=dmr'), [447.5])
        self.assertEqual(outputs('?q=SAMPLE'), [447.5])
        self.assertEqual(outputs('?q=faraway'), [146.94])
        self.assertEqual(outputs('?q=second'), [], 'search looks at the merged entry, not hidden duplicates')
        self.assertEqual(outputs('?list=%d' % list_b), [146.94, 146.94, 224.5])
        payload = self.call('GET', '/repeaters?limit=1')[1]
        self.assertEqual((len(payload['repeaters']), payload['total']), (1, 4))
        for bad in ('?band=3m', '?limit=0', '?limit=5001', '?limit=x', '?mode=smoke', '?list=abc', '?list=0',
                    '?q=' + 'x' * 81):
            with self.subTest(bad=bad):
                self.assertEqual(self.call('GET', '/repeaters' + bad)[0], 400)

    def test_map(self):
        self.import_list('A', LIST_A)
        self.import_list('B', LIST_B, credit='')
        status, payload = self.call('GET', '/repeaters/map')
        self.assertEqual(status, 200)
        self.assertEqual(payload['type'], 'FeatureCollection')
        self.assertEqual(payload['credits'], ['Credit A'])
        features = {f['properties']['callsign']: f for f in payload['features']}
        self.assertEqual(set(features), {'N0AAA', 'N0BBB', 'N0CCC', 'N0FAR'})
        aaa = features['N0AAA']
        self.assertEqual(aaa['geometry'], {'type': 'Point', 'coordinates': [-105.0, 40.0]})
        self.assertEqual(aaa['id'], aaa['properties']['id'])
        self.assertEqual((aaa['properties']['digital'], aaa['properties']['credit']), (False, 'Credit A'))
        self.assertEqual(features['N0FAR']['properties']['credit'], '')
        self.assertTrue(features['N0BBB']['properties']['digital'])
        for key in ('output_mhz', 'input_mhz', 'offset_mhz', 'tone_up', 'tone_down', 'mode', 'color_code', 'access',
                    'location', 'notes'):
            self.assertIn(key, aaa['properties'])

    def test_replace_and_delete_list(self):
        list_a = self.import_list('A', LIST_A)['list']['id']
        payload = self.import_list('A2', 'Frequency,Call\n224.100,N0NEW\n', replace_list_id=list_a)
        self.assertEqual((payload['list']['id'], payload['list']['name'], payload['imported']), (list_a, 'A2', 1))
        reps = self.call('GET', '/repeaters')[1]['repeaters']
        self.assertEqual([r['callsign'] for r in reps], ['N0NEW'])
        self.assertEqual(self.call('POST', '/import', {'name': 'X', 'text': LIST_A, 'replace_list_id': 999})[0], 404)
        status, payload = self.call('POST', '/lists/delete', {'id': list_a})
        self.assertEqual((status, payload), (200, {'lists': []}))
        self.assertEqual(self.call('GET', '/status')[1], {'repeaters': 0, 'mapped': 0, 'lists': 0})
        self.assertEqual(self.call('POST', '/lists/delete', {'id': list_a})[0], 404)
        self.assertEqual(self.call('POST', '/lists/delete', {'id': 'x'})[0], 400)

    def test_import_errors(self):
        for body, want in (({'name': '', 'text': LIST_A}, 400), ({'name': 'N' * 61, 'text': LIST_A}, 400),
                           ({'name': 'A', 'credit': 'C' * 121, 'text': LIST_A}, 400),
                           ({'name': 'A', 'text': 'Frequency\nnope\n'}, 400), ({'name': 'A'}, 400),
                           ({'name': 'A', 'text': LIST_A, 'format': 'chirp'}, 400),
                           ({'name': 'A', 'text': 'Frequency\n' + '146.520\n' * 270000}, 413)):
            with self.subTest(body=str(body)[:60]):
                self.assertEqual(self.call('POST', '/import', body)[0], want)
        self.assertEqual(self.call('GET', '/status')[1]['lists'], 0)
        self.assertEqual(self.call('POST', '/import', raw=b'{' + b' ' * (rep.MAX_BODY + 1) + b'}')[0], 413)

    def test_save_validation_and_edit(self):
        status, payload = self.call('POST', '/repeaters/save', {'callsign': 'n0man', 'output_mhz': 146.52, 'input_mhz': '146.0',
                                                                 'tone_up': 'PL 88.5', 'lat': 40, 'lon': -105,
                                                                 'access': 'open', 'mode': 'fm'})
        self.assertEqual(status, 200, payload)
        man = payload['repeater']
        self.assertEqual((man['callsign'], man['input_mhz'], man['offset_mhz'], man['tone_up'], man['mode']),
                         ('N0MAN', 146.0, -0.52, '88.5', 'FM'))
        for bad in ({}, {'output_mhz': 7000}, {'output_mhz': 'x'}, {'output_mhz': True}, {'output_mhz': 146.5, 'lat': 95, 'lon': 0},
                    {'output_mhz': 146.5, 'lat': 33.0}, {'output_mhz': 146.5, 'mode': 'SMOKE'},
                    {'output_mhz': 146.5, 'tone_up': '300.0'}, {'output_mhz': 146.5, 'tone_down': 'D999'},
                    {'output_mhz': 146.5, 'mode': 'DMR', 'color_code': 16}, {'output_mhz': 146.5, 'color_code': 'x'},
                    {'output_mhz': 146.5, 'access': 'secret'}, {'output_mhz': 146.5, 'callsign': 'N' * 17},
                    {'output_mhz': 146.5, 'callsign': 'N0 BAD'}, {'output_mhz': 146.5, 'location': 'L' * 81},
                    {'output_mhz': 146.5, 'notes': 'N' * 201}, {'output_mhz': 146.5, 'notes': 'a\x00b'},
                    {'output_mhz': 146.5, 'input_mhz': 0.5}):
            with self.subTest(bad=bad):
                status, payload = self.call('POST', '/repeaters/save', bad)
                self.assertEqual(status, 400)
                self.assertTrue(payload['error'].endswith('.'))
        status, payload = self.call('POST', '/repeaters/save', {'id': man['id'], 'output_mhz': 146.55})
        self.assertEqual(status, 200)
        self.assertEqual((payload['repeater']['output_mhz'], payload['repeater']['callsign'], payload['repeater']['lat']),
                         (146.55, 'N0MAN', 40.0))
        status, payload = self.call('POST', '/repeaters/save', {'id': man['id'], 'offset_mhz': 0.6})
        self.assertEqual((payload['repeater']['input_mhz'], payload['repeater']['offset_mhz']), (147.15, 0.6))
        status, payload = self.call('POST', '/repeaters/save', {'id': man['id'], 'lat': None, 'lon': None, 'mode': 'DMR',
                                                                 'color_code': 7})
        self.assertEqual((payload['repeater']['lat'], payload['repeater']['color_code']), (None, 7))
        self.assertEqual(self.call('POST', '/repeaters/save', {'id': 999999, 'output_mhz': 146.5})[0], 404)
        self.assertEqual(self.call('POST', '/repeaters/delete', {'id': man['id']}), (200, {'deleted': 1}))
        self.assertEqual(self.call('POST', '/repeaters/delete', {'id': man['id']})[0], 404)
        self.assertEqual(self.call('POST', '/repeaters/delete', {})[0], 400)

    def test_delete_updates_list_count(self):
        list_a = self.import_list('A', LIST_A)['list']['id']
        one = self.call('GET', '/repeaters?q=N0BBB')[1]['repeaters'][0]
        self.assertEqual(self.call('POST', '/repeaters/delete', {'id': one['id']})[0], 200)
        lists = self.call('GET', '/lists')[1]['lists']
        self.assertEqual([(l['id'], l['entries']) for l in lists], [(list_a, 2)])

    def test_freqman(self):
        self.import_list('A', LIST_A)
        self.import_list('B', LIST_B)
        reps = self.call('GET', '/repeaters')[1]['repeaters']
        ids = [r['id'] for r in reps]
        aaa = [r for r in reps if r['callsign'] == 'N0AAA'][0]
        status, payload = self.call('POST', '/freqman', {'ids': ids + [aaa['ids'][1], 999999]})
        self.assertEqual(status, 200)
        lines = payload['text'].splitlines()
        self.assertEqual(payload['count'], 3)
        self.assertIn('f=146940000,d=N0AAA Testville', lines)
        self.assertIn('f=224500000,d=N0CCC Ridge', lines)
        self.assertTrue(payload['text'].endswith('\n'))
        bbb = [r for r in reps if r['callsign'] == 'N0BBB'][0]
        self.assertIn({'id': bbb['id'], 'reason': 'The PortaPack cannot decode DMR.'}, payload['skipped'])
        self.assertIn({'id': 999999, 'reason': 'That repeater does not exist.'}, payload['skipped'])
        for bad in ({}, {'ids': []}, {'ids': list(range(1, 502))}, {'ids': ['x']}, {'ids': [0]}, {'ids': [True]},
                    {'ids': 'all'}):
            with self.subTest(bad=str(bad)[:40]):
                self.assertEqual(self.call('POST', '/freqman', bad)[0], 400)


class MainTests(unittest.TestCase):
    def test_refuses_non_loopback(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(rep.main(['--data-dir', tmp, '--listen', '0.0.0.0']), 2)
            self.assertFalse(os.path.exists(os.path.join(tmp, 'repeaters')))

    def test_loopback_names(self):
        self.assertTrue(rep.is_loopback('localhost'))
        self.assertTrue(rep.is_loopback('::1'))
        self.assertFalse(rep.is_loopback('192.168.4.1'))


if __name__ == '__main__':
    unittest.main()
