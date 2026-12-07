# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Checks for the fieldcache-repeaters directory service: parsers, duplicate merging, API and limits. Made-up data only.
import contextlib
import importlib.util
import io
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sqlite3
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib import error, request
from urllib.parse import parse_qs, urlsplit

spec = importlib.util.spec_from_file_location('fieldcache_repeaters', Path(__file__).resolve().parents[1] / 'app/fieldcache_repeaters.py')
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


CHIRP_COLUMNS = ['Location', 'Name', 'Frequency', 'Duplex', 'Offset', 'Tone', 'rToneFreq', 'cToneFreq', 'DtcsCode',
                 'DtcsPolarity', 'RxDtcsCode', 'CrossMode', 'Mode', 'TStep', 'Skip', 'Power', 'Comment', 'URCALL',
                 'RPT1CALL', 'RPT2CALL', 'DVCODE']
CHIRP_LIST = chirp('1,W7AAA,146.940000,-,0.600000,Tone,162.2,88.5,023,NN,FM,5.00,,,,,',
                   '2,K7BBB,449.500000,-,5.000000,TSQL,88.5,100.0,023,NN,FM,5.00,,,,,',
                   '3,N7CCC,147.120000,+,0.600000,DTCS,88.5,88.5,023,RR,FM,5.00,,,,,',
                   '4,CALLING,146.520000,,0.000000,,88.5,88.5,023,NN,FM,5.00,,,,,',
                   '5,AIR GUARD,121.500000,,0.000000,,88.5,88.5,023,NN,AM,5.00,,,,,',
                   '6,K7DMR,441.000000,+,5.000000,,88.5,88.5,023,NN,DMR,5.00,,,,,',
                   '7,W7XBX,145.500000,split,435.000000,,88.5,88.5,023,NN,FM,5.00,,,,,',
                   '8,W7TXO,146.000000,split,225.000000,,88.5,88.5,023,NN,FM,5.00,,,,,',
                   '9,K7TEN,29.620000,-,0.100000,,88.5,88.5,023,NN,FM,5.00,,,,,')
ORDER = ['W7AAA', 'K7BBB', 'N7CCC', 'CALLING', 'AIR GUARD', 'K7DMR', 'W7XBX', 'W7TXO', 'K7TEN']


def csv_rows(text):
    import csv
    rows = list(csv.reader(io.StringIO(text)))
    return rows[0], [dict(zip(CHIRP_COLUMNS, row)) for row in rows[1:]], rows


class ChirpValueTests(unittest.TestCase):
    def test_names(self):
        self.assertEqual(rep.chirp_name({'callsign': 'W7AAA', 'location': 'X', 'output_mhz': 146.94}, 7), 'W7AAA')
        self.assertEqual(rep.chirp_name({'callsign': None, 'location': 'Café  Peak, North', 'output_mhz': 1.0}, 8),
                         'CAFE PEA')
        self.assertEqual(rep.chirp_name({'callsign': None, 'location': 'Ab  #c', 'output_mhz': 1.0}, 7), 'AB C')
        self.assertEqual(rep.chirp_name({'callsign': None, 'location': 'Hill Top', 'output_mhz': 1.0}, 5), 'HILL')
        self.assertEqual(rep.chirp_name({'callsign': None, 'location': None, 'output_mhz': 146.52}, 7), '146.520')

    def test_tones(self):
        defaults = ['', '88.5', '88.5', '023', 'NN', '023', 'Tone->Tone']
        self.assertEqual(rep.tone_cells(None, None), defaults)
        self.assertEqual(rep.tone_cells('100.0', None), ['Tone', '100.0', '88.5', '023', 'NN', '023', 'Tone->Tone'])
        self.assertEqual(rep.tone_cells('100.0', '100.0'), ['TSQL', '100.0', '100.0', '023', 'NN', '023', 'Tone->Tone'])
        self.assertEqual(rep.tone_cells('D754I', 'D754I'), ['DTCS', '88.5', '88.5', '754', 'RR', '754', 'Tone->Tone'])
        self.assertEqual(rep.tone_cells('D754I', None), ['Cross', '88.5', '88.5', '754', 'RN', '023', 'DTCS->'])
        self.assertEqual(rep.tone_cells('100.0', 'D023N'), ['Cross', '100.0', '88.5', '023', 'NN', '023', 'Tone->DTCS'])
        self.assertEqual(rep.tone_cells(None, '123.0'), ['Cross', '88.5', '123.0', '023', 'NN', '023', '->Tone'])
        self.assertEqual(rep.tone_cells('100.0', '123.0'), ['Cross', '100.0', '123.0', '023', 'NN', '023', 'Tone->Tone'])
        self.assertEqual(rep.tone_cells('D023N', 'D411I'), ['Cross', '88.5', '88.5', '023', 'NR', '411', 'DTCS->DTCS'])
        self.assertEqual(rep.tone_cells('D411I', '67.0'), ['Cross', '88.5', '67.0', '411', 'RN', '023', 'DTCS->Tone'])

    def test_rows_steps_and_checks(self):
        entry = {'callsign': 'W7AAA', 'location': None, 'output_mhz': 146.52, 'input_mhz': None, 'tone_up': None,
                 'tone_down': None, 'mode': 'FM'}
        steps = {146.52: '5.00', 462.5625: '6.25', 146.5225: '2.50', 446.00625: '6.25', 145.1: '5.00'}
        for mhz, step in steps.items():
            with self.subTest(mhz=mhz):
                row = rep.chirp_row(dict(entry, output_mhz=mhz), 'chirp', 1, True, [])
                self.assertEqual((len(row), row[13]), (21, step))
        row = rep.chirp_row(dict(entry, output_mhz=146.94, input_mhz=146.34), 'uv82', 0, False, [])
        self.assertEqual(row[2:5], ['146.940000', '-', '0.600000'])
        row = rep.chirp_row(dict(entry, output_mhz=146.94, input_mhz=146.94), 'uv82', 0, False, [])
        self.assertEqual(row[3:5], ['', '0.000000'])
        row = rep.chirp_row(dict(entry, output_mhz=175.0, input_mhz=401.0), 'uv82', 0, False, [])
        self.assertEqual(row[3:5], ['split', '401.000000'], 'within 50 MHz but another band of the radio')
        row = rep.chirp_row(dict(entry, output_mhz=175.0, input_mhz=200.0), 'chirp', 0, False, [])
        self.assertEqual(row[3:5], ['+', '25.000000'])
        row = rep.chirp_row(dict(entry, output_mhz=146.0, input_mhz=196.0), 'chirp', 0, False, [])
        self.assertEqual(row[3:5], ['+', '50.000000'])
        row = rep.chirp_row(dict(entry, output_mhz=146.0, input_mhz=196.000001), 'chirp', 0, False, [])
        self.assertEqual(row[3:5], ['split', '196.000001'])
        self.assertEqual(rep.chirp_check(dict(entry, mode='AM'), 'uv82', True), 'The Baofeng UV-82 cannot use AM.')
        self.assertIsNone(rep.chirp_check(dict(entry, mode='AM'), 'chirp', True))
        self.assertEqual(rep.chirp_check(dict(entry, mode='DSTAR'), 'chirp', True), 'The Any CHIRP radio cannot use DSTAR.')
        self.assertEqual(rep.chirp_check(dict(entry, output_mhz=521.0005), 'uv82', True),
                         'The Baofeng UV-82 cannot receive 521.000 MHz.')
        self.assertIsNone(rep.chirp_check(dict(entry, output_mhz=521.0), 'uv82', True))
        self.assertIsNone(rep.chirp_check(dict(entry, input_mhz=225.0), 'uv82', True))
        self.assertIsNone(rep.chirp_check(dict(entry, input_mhz=225.0), 'chirp', False))

    def test_comment(self):
        entry = {'callsign': 'W7AAA', 'location': 'Hill\x01top'}
        self.assertEqual(rep.chirp_comment(entry, ['A', '', 'B', 'A']), 'W7AAA Hilltop | A; B')
        self.assertEqual(rep.chirp_comment({'callsign': None, 'location': 'X' * 250}, ['C']), 'X' * 200)
        self.assertEqual(rep.chirp_comment({'callsign': 'W7AAA', 'location': None}, []), 'W7AAA')


class ChirpApiTests(unittest.TestCase):
    def setUp(self):
        self.api = Api(self)
        status, payload = self.call('POST', '/import', {'name': 'Test list', 'credit': 'My credit', 'text': CHIRP_LIST,
                                                        'format': 'chirp'})
        self.assertEqual(status, 200, payload)
        reps = self.call('GET', '/repeaters')[1]['repeaters']
        self.ids = {r['callsign'] or r['location']: r['id'] for r in reps}
        self.all_ids = [self.ids[key] for key in ORDER]

    def call(self, *args, **kwargs):
        return self.api.call(*args, **kwargs)

    def export(self, body):
        status, payload = self.call('POST', '/chirp', body)
        self.assertEqual(status, 200, payload)
        header, rows, raw = csv_rows(payload['text'])
        self.assertEqual(header, CHIRP_COLUMNS)
        self.assertTrue(all(len(row) == 21 for row in raw))
        self.assertTrue(payload['text'].endswith('\r\n'))
        self.assertNotIn('\n', payload['text'].replace('\r\n', ''))
        return payload, {row['Name']: row for row in rows}, [row['Name'] for row in rows]

    def test_radios(self):
        status, payload = self.call('GET', '/chirp/radios')
        self.assertEqual(status, 200)
        self.assertEqual(payload['radios'], [
            {'id': 'uv82', 'label': 'Baofeng UV-82', 'first': 0, 'last': 127, 'default_start': 0, 'name_length': 7},
            {'id': 'chirp', 'label': 'Any CHIRP radio', 'first': 0, 'last': 999, 'default_start': 1, 'name_length': 8}])
        self.assertEqual(self.call('POST', '/chirp/radios', {})[0], 405)
        self.assertEqual(self.call('GET', '/chirp')[0], 405)

    def test_receive_only_by_default(self):
        payload, rows, names = self.export({'radio': 'uv82', 'ids': self.all_ids + [999999]})
        self.assertEqual(names, ['W7AAA', 'K7BBB', 'N7CCC', 'CALLING', 'W7XBX', 'W7TXO'])
        self.assertEqual([rows[n]['Location'] for n in names], [str(i) for i in range(6)])
        self.assertEqual((payload['count'], payload['first'], payload['last'], payload['radio']), (6, 0, 5, 'uv82'))
        self.assertEqual(payload['skipped'], [
            {'id': self.ids['AIR GUARD'], 'reason': 'The Baofeng UV-82 cannot use AM.'},
            {'id': self.ids['K7DMR'], 'reason': 'The Baofeng UV-82 cannot use DMR.'},
            {'id': self.ids['K7TEN'], 'reason': 'The Baofeng UV-82 cannot receive 29.620 MHz.'},
            {'id': 999999, 'reason': 'That repeater does not exist.'}])
        self.assertTrue(all(row['Duplex'] == 'off' and row['Offset'] == '0.000000' for row in rows.values()))
        self.assertEqual(rows['W7AAA'], dict(zip(CHIRP_COLUMNS, [
            '0', 'W7AAA', '146.940000', 'off', '0.000000', '', '88.5', '88.5', '023', 'NN', '023', 'Tone->Tone', 'FM',
            '5.00', '', '4.0W', 'W7AAA | My credit', '', '', '', ''])))
        self.assertEqual([rows['K7BBB'][k] for k in ('Tone', 'rToneFreq', 'cToneFreq')], ['TSQL', '100.0', '100.0'])
        self.assertEqual([rows['N7CCC'][k] for k in ('Tone', 'DtcsCode', 'RxDtcsCode', 'DtcsPolarity')],
                         ['DTCS', '023', '023', 'RR'])
        self.assertEqual(rows['CALLING']['Comment'], 'CALLING | My credit')
        self.assertEqual(self.export({'radio': 'uv82', 'ids': self.all_ids, 'receive_only': True})[2], names)

    def test_transmit_split_offset_and_tones(self):
        payload, rows, names = self.export({'radio': 'uv82', 'ids': self.all_ids, 'receive_only': False, 'start': 10})
        self.assertEqual(names, ['W7AAA', 'K7BBB', 'N7CCC', 'CALLING', 'W7XBX'])
        self.assertEqual([rows[n]['Location'] for n in names], ['10', '11', '12', '13', '14'])
        self.assertEqual((payload['first'], payload['last']), (10, 14))
        self.assertIn({'id': self.ids['W7TXO'],
                       'reason': 'The Baofeng UV-82 cannot transmit on 225.000 MHz. Export it as receive only.'},
                      payload['skipped'])
        want = {'W7AAA': ('-', '0.600000', 'Tone', '162.2', '88.5'), 'K7BBB': ('-', '5.000000', 'TSQL', '100.0', '100.0'),
                'N7CCC': ('+', '0.600000', 'DTCS', '88.5', '88.5'), 'CALLING': ('', '0.000000', '', '88.5', '88.5'),
                'W7XBX': ('split', '435.000000', '', '88.5', '88.5')}
        for name, cells in want.items():
            with self.subTest(name=name):
                self.assertEqual(tuple(rows[name][k] for k in ('Duplex', 'Offset', 'Tone', 'rToneFreq', 'cToneFreq')),
                                 cells)
        self.assertEqual(rows['N7CCC']['DtcsPolarity'], 'RR')

    def test_any_chirp_radio(self):
        payload, rows, names = self.export({'radio': 'chirp', 'ids': self.all_ids})
        self.assertEqual(names, ['W7AAA', 'K7BBB', 'N7CCC', 'CALLING', 'AIR GUAR', 'W7XBX', 'W7TXO', 'K7TEN'])
        self.assertEqual((rows['W7AAA']['Location'], rows['W7AAA']['Power'], rows['AIR GUAR']['Mode']), ('1', '5.0W', 'AM'))
        self.assertEqual(payload['skipped'], [{'id': self.ids['K7DMR'], 'reason': 'The Any CHIRP radio cannot use DMR.'}])
        payload, rows, names = self.export({'radio': 'chirp', 'ids': self.all_ids, 'receive_only': False})
        self.assertEqual((rows['W7TXO']['Duplex'], rows['W7TXO']['Offset']), ('split', '225.000000'))
        self.assertEqual((rows['K7TEN']['Duplex'], rows['K7TEN']['Offset']), ('-', '0.100000'))

    def test_merged_repeater_once_and_credits(self):
        self.call('POST', '/import', {'name': 'Second', 'credit': '', 'format': 'chirp', 'text': chirp(
            '1,W7AAA,146.940000,-,0.600000,Tone,162.2,88.5,023,NN,FM,5.00,,,,,')})
        reps = self.call('GET', '/repeaters?q=W7AAA')[1]['repeaters']
        self.assertEqual(len(reps[0]['ids']), 2)
        payload, rows, names = self.export({'radio': 'uv82', 'ids': list(reversed(reps[0]['ids'])) + [self.ids['K7BBB']]})
        self.assertEqual(names, ['W7AAA', 'K7BBB'])
        self.assertEqual(rows['W7AAA']['Comment'], 'W7AAA | My credit; Second')
        self.assertEqual(payload['skipped'], [])

    def test_entries_are_validated_and_not_stored(self):
        entries = [
            {'output_mhz': 146.79, 'input_mhz': 146.19, 'tone_up': '100.0', 'tone_down': 'D023N', 'mode': 'FM',
             'callsign': 'w7eee', 'location': 'Hill, North', 'notes': 'x' * 500, 'lat': 'bad', 'access': 'secret'},
            {'output_mhz': 147.3, 'input_mhz': 147.9, 'tone_up': 'D754I', 'mode': 'FM', 'location': 'Café Peak, North'},
            {'output_mhz': 'abc', 'mode': 'FM'},
            {'output_mhz': 462.5625, 'mode': 'FM', 'callsign': 'WRXX123'},
            {'output_mhz': 146.5225, 'mode': 'NFM', 'location': 'Odd step'},
            {'output_mhz': 146.52, 'mode': 'DMR'},
        ]
        before = self.call('GET', '/status')[1]
        payload, rows, names = self.export({'radio': 'uv82', 'entries': entries, 'receive_only': False, 'start': 0,
                                            'credit': 'Data courtesy of RepeaterBook.com'})
        self.assertEqual(names, ['W7EEE', 'CAFE PE', 'WRXX123', 'ODD STE'])
        self.assertEqual(payload['skipped'], [
            {'index': 2, 'reason': 'The output frequency (MHz) must be a number.'},
            {'index': 5, 'reason': 'The Baofeng UV-82 cannot use DMR.'}])
        e = rows['W7EEE']
        self.assertEqual((e['Duplex'], e['Offset'], e['Tone'], e['CrossMode'], e['rToneFreq'], e['RxDtcsCode'],
                          e['DtcsPolarity'], e['Comment']),
                         ('-', '0.600000', 'Cross', 'Tone->DTCS', '100.0', '023', 'NN',
                          'W7EEE Hill, North | Data courtesy of RepeaterBook.com'))
        f = rows['CAFE PE']
        self.assertEqual((f['Duplex'], f['Tone'], f['CrossMode'], f['DtcsCode'], f['DtcsPolarity']),
                         ('+', 'Cross', 'DTCS->', '754', 'RN'))
        self.assertEqual((rows['WRXX123']['TStep'], rows['WRXX123']['Frequency']), ('6.25', '462.562500'))
        self.assertEqual((rows['ODD STE']['TStep'], rows['ODD STE']['Mode']), ('2.50', 'NFM'))
        self.assertEqual(self.call('GET', '/status')[1], before)
        payload, rows, names = self.export({'radio': 'uv82', 'entries': entries[:1]})
        self.assertEqual((rows['W7EEE']['Duplex'], rows['W7EEE']['Tone'], rows['W7EEE']['Comment']),
                         ('off', 'DTCS', 'W7EEE Hill, North'))

    def test_capacity_and_nothing_to_export(self):
        status, payload = self.call('POST', '/chirp', {'radio': 'uv82', 'ids': [self.ids['W7AAA'], self.ids['K7BBB']],
                                                       'start': 127})
        self.assertEqual((status, payload), (400, {'error': 'Only 1 of the 2 repeaters fit in the Baofeng UV-82 from '
                                                            'location 127 to 127. Check fewer repeaters or start lower.'}))
        payload = self.export({'radio': 'uv82', 'ids': [self.ids['W7AAA'], self.ids['K7DMR']], 'start': 127})[0]
        self.assertEqual((payload['count'], payload['first'], payload['last']), (1, 127, 127))
        payload = self.export({'radio': 'uv82', 'ids': [self.ids['K7DMR']]})[0]
        self.assertEqual((payload['text'], payload['count'], payload['first'], payload['last']),
                         (','.join(CHIRP_COLUMNS) + '\r\n', 0, None, None))

    def test_bad_input(self):
        one = [self.ids['W7AAA']]
        entries = [{'output_mhz': 146.52}]
        for bad in ({'radio': 'nope', 'ids': one}, {'ids': one}, {'radio': 7, 'ids': one},
                    {'radio': 'uv82', 'ids': one, 'start': 128}, {'radio': 'uv82', 'ids': one, 'start': -1},
                    {'radio': 'chirp', 'ids': one, 'start': 1000}, {'radio': 'uv82', 'ids': one, 'start': True},
                    {'radio': 'uv82', 'ids': one, 'start': '3'}, {'radio': 'uv82', 'ids': one, 'start': 1.5},
                    {'radio': 'uv82', 'ids': one, 'receive_only': 'yes'}, {'radio': 'uv82', 'ids': one, 'receive_only': 0},
                    {'radio': 'uv82'}, {'radio': 'uv82', 'ids': []}, {'radio': 'uv82', 'ids': list(range(1, 502))},
                    {'radio': 'uv82', 'ids': ['x']}, {'radio': 'uv82', 'ids': 'all'},
                    {'radio': 'uv82', 'ids': one, 'entries': entries},
                    {'radio': 'uv82', 'entries': entries, 'credit': 'x' * 121},
                    {'radio': 'uv82', 'entries': entries, 'credit': 5}, {'radio': 'uv82', 'entries': []},
                    {'radio': 'uv82', 'entries': ['not an object']}, {'radio': 'uv82', 'entries': [{}] * 501},
                    {'radio': 'uv82', 'entries': {'output_mhz': 146.52}}):
            with self.subTest(bad=str(bad)[:80]):
                status, payload = self.call('POST', '/chirp', bad)
                self.assertEqual(status, 400)
                self.assertTrue(payload['error'].endswith('.'))
        self.assertEqual(self.call('POST', '/chirp', {'radio': 'uv82', 'entries': entries, 'credit': 'x' * 120})[0], 200)
        self.assertEqual(self.call('POST', '/chirp', {'radio': 'chirp', 'ids': one, 'start': 999})[0], 200)


AREA ={'lat': 33.45, 'lon': -112.07, 'radius_km': 150, 'state': 'Arizona'}
RECENT = time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(time.time() - 3600))
STALE = time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(time.time() - 200 * 86400))
TAG = 'communication:amateur_radio:repeater'
OVERPASS = {'version': 0.6, 'elements': [
    {'type': 'node', 'id': 1, 'lat': 33.5, 'lon': -112.1, 'tags': {
        TAG: 'yes', TAG + ':frequency_out': '146940000', TAG + ':shift': '-600000', TAG + ':ctcss': '162.2',
        TAG + ':modulation': '11K2F3E', 'communication:amateur_radio:callsign': 'w7tst', 'name': 'Test Peak'}},
    {'type': 'way', 'id': 2, 'center': {'lat': 33.6, 'lon': -111.9}, 'tags': {
        TAG: 'W7WAY', TAG + ':frequency_out': '449.5', TAG + ':shift': '-5000000', TAG + ':dcs': '23',
        TAG + ':modulation': '7K60FXE', 'addr:city': 'Sampleton'}},
    {'type': 'relation', 'id': 3, 'center': {'lat': 33.4, 'lon': -112.0}, 'tags': {
        TAG: 'yes', 'frequency': '1293000000', TAG + ':modulation': 'ATV;6K00F7W', 'callsign': 'K7REL'}},
    {'type': 'node', 'id': 4, 'lat': 33.4, 'lon': -112.0, 'tags': {TAG: 'yes', 'name': 'No frequency'}},
    {'type': 'node', 'id': 5, 'lat': 40.0, 'lon': -105.0, 'tags': {TAG + ':frequency_out': '147000000'}},
    {'type': 'way', 'id': 6, 'tags': {TAG + ':frequency_out': '147000000'}},
]}
DEVICES = [
    {'id': 310001, 'callsign': 'W7RPT Test-Net', 'hardware': 'RD982', 'tx': '446.3500', 'rx': '441.3500', 'colorcode': 1,
     'lat': 33.49, 'lng': -111.64, 'city': 'Testville', 'last_seen': RECENT},
    {'id': 310002, 'callsign': 'K7HOT', 'hardware': 'MMDVM_MMDVM_HS_Hat', 'tx': '438.8', 'rx': '433.8', 'colorcode': 1,
     'lat': 33.45, 'lng': -112.05, 'city': 'Hotspot', 'last_seen': RECENT},
    {'id': 310003, 'callsign': 'K7SPX', 'hardware': 'RD982', 'tx': '433.45', 'rx': '433.45', 'colorcode': 1,
     'lat': 33.45, 'lng': -112.05, 'city': 'Simplex', 'last_seen': RECENT},
    {'id': 310004, 'callsign': 'N7OLD', 'hardware': 'RD982', 'tx': '444.1', 'rx': '449.1', 'colorcode': 1,
     'lat': 33.3, 'lng': -111.8, 'city': 'Stale', 'last_seen': STALE},
    {'id': 310005, 'callsign': 'N7FAR', 'hardware': 'RD625', 'tx': '439.375', 'rx': '431.775', 'colorcode': 1,
     'lat': 39.4, 'lng': 23.05, 'city': 'Far', 'last_seen': RECENT},
    {'id': 310006, 'callsign': 'N7NOP', 'hardware': 'RD982', 'tx': '442.0', 'rx': '447.0', 'colorcode': 1,
     'lat': None, 'lng': None, 'city': 'Nowhere', 'last_seen': RECENT},
    {'id': 310007, 'callsign': '-', 'hardware': 'openSPOT4', 'tx': '442.5', 'rx': '447.5', 'colorcode': 99,
     'lat': 33.4, 'lng': -112.0, 'city': 'Spot', 'last_seen': RECENT},
]
TALKGROUPS = {'1': 'Local', '3100': 'USA <b>Nation</b>', 'abc': 'Bad', '0': 'Zero', '100000000': 'Too big',
              '91': 'W' * 80}
RADIOID = {
    1: {'count': 3, 'page': 1, 'pages': 2, 'results': [
        {'callsign': 'W7RPT', 'city': 'Testville', 'state': 'Arizona', 'color_code': 1, 'frequency': '446.35000',
         'offset': '-5.000', 'locator': 310001, 'ipsc_network': ' ' + 'N' * 50, 'status': 'on-air', 'details': 'Hi',
         'talkgroups': [{'talkgroup': 3100, 'timeslot': 1}, {'talkgroup': 3100, 'timeslot': 1},
                        {'talkgroup': '91', 'timeslot': 2}, {'talkgroup': 'x', 'timeslot': 1}]},
        {'callsign': 'N7SPL', 'city': 'Sample', 'state': 'Arizona', 'color_code': 3, 'frequency': '445.8',
         'offset': '0', 'locator': 'none', 'ipsc_network': 'Club', 'status': 'on-air', 'details': '',
         'talkgroups': []}]},
    2: {'count': 3, 'page': 2, 'pages': 2, 'results': [
        {'callsign': 'K7GONE', 'city': 'Gone', 'state': 'Arizona', 'color_code': 1, 'frequency': '448.0',
         'offset': '-5', 'locator': 310009, 'ipsc_network': 'X', 'status': 'off-air', 'talkgroups': []}]},
}


HANDHELD_LIST = chirp(
    '1,W7AAA,146.940000,-,0.600000,Tone,162.2,88.5,023,NN,FM,5.00,,,,,',
    '2,K7BBB,449.500000,-,5.000000,TSQL,88.5,100.0,023,NN,FM,5.00,,,,,',
    '3,N7CCC,147.120000,+,0.600000,DTCS,88.5,88.5,023,RR,FM,5.00,,,,,',
    '4,CALLING,146.520000,,0.000000,,88.5,88.5,023,NN,FM,5.00,,,,,',
    '5,AIR GUARD,121.500000,,0.000000,,88.5,88.5,023,NN,AM,5.00,,,,,',
    '6,K7DMR,441.000000,+,5.000000,,88.5,88.5,023,NN,DMR,5.00,,,,,',
    '7,W7XBX,145.500000,split,435.000000,,88.5,88.5,023,NN,FM,5.00,,,,,',
    '8,W7TXO,146.000000,split,225.000000,,88.5,88.5,023,NN,FM,5.00,,,,,',
    '9,K7TEN,29.620000,-,0.100000,,88.5,88.5,023,NN,FM,5.00,,,,,',
    '10,K7UHF,479.000000,+,5.000000,,88.5,88.5,023,NN,NFM,5.00,,,,,',
    '11,K7DMR2,442.000000,+,5.000000,,88.5,88.5,023,NN,DMR,5.00,,,,,',
    '12,K7DMR3,443.000000,,0.000000,,88.5,88.5,023,NN,DMR,5.00,,,,,',
    '13,K7ODD,146.943000,,0.000000,,88.5,88.5,023,NN,FM,5.00,,,,,',
    '14,Été Peak Relay,146.580000,,0.000000,,88.5,88.5,023,NN,FM,5.00,,,,,',
    '15,Mountain Top Repeater Site,445.000000,+,5.000000,,88.5,88.5,023,NN,DMR,5.00,,,,,',
    '16,K7DMR6,446.000000,+,5.000000,,88.5,88.5,023,NN,DMR,5.00,,,,,')
HANDHELD_ORDER = ('W7AAA', 'K7BBB', 'N7CCC', 'CALLING', 'AIR GUARD', 'K7DMR', 'W7XBX', 'W7TXO', 'K7TEN', 'K7UHF',
                  'K7DMR2', 'K7DMR3', 'K7ODD', 'Été Peak Relay', 'Mountain Top Repeater Site', 'K7DMR6')
UV82_DEFAULT_TONES = {'tone_mode': '', 'rtone': 88.5, 'ctone': 88.5, 'dtcs': 23, 'rx_dtcs': 23, 'dtcs_polarity': 'NN',
                      'cross_mode': 'Tone->Tone'}


def uv82_channel(name, rx, duplex, offset='0', tx=None, mode='FM', **tones):
    return dict(UV82_DEFAULT_TONES, name=name, rx_mhz=rx, duplex=duplex, offset_mhz=offset, tx_mhz=tx, power='High',
                mode=mode, scan=True, bcl=False, **tones)


def dm32_analog(name, rx, tx=None, receive_only=True, rx_tone='', tx_tone='', bandwidth='25 kHz'):
    return {'name': name, 'rx_mhz': rx, 'tx_mhz': tx, 'receive_only': receive_only, 'scan': False, 'power': 'High',
            'bandwidth': bandwidth, 'rx_tone': rx_tone, 'tx_tone': tx_tone, 'mode': 'Analog'}


def dm32_digital(name, rx, color_code, time_slot, tx=None, talk_group=None):
    return {'name': name, 'mode': 'Digital', 'rx_mhz': rx, 'tx_mhz': tx, 'receive_only': tx is None, 'scan': False,
            'power': 'High', 'bandwidth': '12.5 kHz', 'rx_tone': '', 'tx_tone': '', 'color_code': color_code,
            'time_slot': time_slot, 'talk_group': talk_group, 'radio_id': 1}


class HandheldValueTests(unittest.TestCase):
    def test_radios_and_tables(self):
        self.assertEqual(list(rep.HANDHELD_RADIOS), ['uv82', 'dm32'])
        self.assertEqual(rep.HANDHELD_RADIOS['uv82']['label'], 'Baofeng UV-82')
        self.assertEqual(rep.HANDHELD_RADIOS['dm32']['label'], 'Baofeng DM-32UV')
        self.assertEqual((rep.HANDHELD_RADIOS['uv82']['name_length'], rep.HANDHELD_RADIOS['dm32']['name_length']), (7, 15))
        self.assertEqual(len(rep.HANDHELD_TONES), 50)
        self.assertEqual((rep.HANDHELD_TONES[0], rep.HANDHELD_TONES[-1]), (67.0, 254.1))
        self.assertEqual(len(rep.HANDHELD_DCS), 105)
        self.assertEqual(list(rep.HANDHELD_DCS), sorted(rep.HANDHELD_DCS))
        self.assertEqual((rep.HANDHELD_DCS[0], rep.HANDHELD_DCS[-1]), (23, 754))

    def test_names_and_tones(self):
        entry = {'callsign': None, 'location': '  Ünïon Hill   (North)  Relay ', 'output_mhz': 146.52}
        self.assertEqual(rep.handheld_name(entry, 'uv82'), 'UNION H')
        self.assertEqual(rep.handheld_name(entry, 'dm32'), 'Union Hill (Nor')
        self.assertEqual(rep.handheld_name(entry, 'dm32', ' TS2'), 'Union Hill TS2')
        self.assertEqual(rep.handheld_name({'callsign': None, 'location': None, 'output_mhz': 146.52}, 'uv82'), '146.520')
        self.assertTrue(rep.handheld_tone_ok(None))
        self.assertTrue(rep.handheld_tone_ok('100.0'))
        self.assertTrue(rep.handheld_tone_ok('D754I'))
        self.assertFalse(rep.handheld_tone_ok('69.4'))
        self.assertFalse(rep.handheld_tone_ok('D017N'))


class HandheldApiTests(unittest.TestCase):
    def setUp(self):
        self.api = Api(self)
        status, payload = self.call('POST', '/import', {'name': 'Test list', 'credit': 'My credit',
                                                        'text': HANDHELD_LIST, 'format': 'chirp'})
        self.assertEqual(status, 200, payload)
        # Only imports set talk groups and color codes; put them straight into SQLite like the fetcher would.
        db = sqlite3.connect(str(self.api.store.db_path))
        many = [{'tg': 100 + i, 'slot': 2} for i in range(20)]
        db.execute("UPDATE repeaters SET color_code = 1, talkgroups = ? WHERE callsign = 'K7DMR'",
                   (json.dumps([{'tg': 91, 'slot': 1}, {'tg': 3100, 'slot': 2}, {'tg': 9, 'slot': None}]),))
        db.execute("UPDATE repeaters SET color_code = 3, talkgroups = ? WHERE callsign = 'K7DMR2'", (json.dumps(many),))
        db.execute("UPDATE repeaters SET color_code = 7 WHERE callsign = 'K7DMR3'")
        db.execute("UPDATE repeaters SET color_code = 5 WHERE location = 'Mountain Top Repeater Site'")
        db.execute("UPDATE repeaters SET tone_up = 'D023N', tone_down = '100.0' WHERE callsign = 'W7XBX'")
        db.executemany("INSERT INTO talkgroups (id, name, network) VALUES (?, ?, 'BrandMeister')",
                       [(91, 'Worldwide'), (3100, 'USA Été Nationwide Talkgroup'), (100, '')])
        db.commit()
        db.close()
        reps = self.call('GET', '/repeaters')[1]['repeaters']
        self.ids = {r['callsign'] or r['location']: r['id'] for r in reps}
        self.all_ids = [self.ids[key] for key in HANDHELD_ORDER] + [999999]

    def call(self, *args, **kwargs):
        return self.api.call(*args, **kwargs)

    def channels(self, body):
        status, payload = self.call('POST', '/handheld', body)
        self.assertEqual(status, 200, payload)
        self.assertEqual(list(payload), ['radio', 'label', 'channels', 'count', 'skipped'])
        self.assertEqual(payload['count'], len(payload['channels']))
        return payload

    def skip(self, key, reason):
        return {'id': self.ids[key] if key in self.ids else key, 'reason': reason}

    def test_uv82_receive_only_by_default(self):
        payload = self.channels({'radio': 'uv82', 'ids': self.all_ids})
        self.assertEqual((payload['radio'], payload['label']), ('uv82', 'Baofeng UV-82'))
        self.assertEqual(payload['channels'], [
            uv82_channel('W7AAA', '146.940000', 'off'),
            uv82_channel('K7BBB', '449.500000', 'off', tone_mode='TSQL', rtone=100.0, ctone=100.0),
            uv82_channel('N7CCC', '147.120000', 'off', tone_mode='DTCS', dtcs_polarity='RR'),
            uv82_channel('CALLING', '146.520000', 'off'),
            uv82_channel('W7XBX', '145.500000', 'off', tone_mode='TSQL', rtone=100.0, ctone=100.0),
            uv82_channel('W7TXO', '146.000000', 'off'),
            uv82_channel('K7UHF', '479.000000', 'off', mode='NFM'),
            uv82_channel('ETE PEA', '146.580000', 'off')])
        self.assertEqual(payload['skipped'], [
            self.skip('AIR GUARD', 'The Baofeng UV-82 cannot use AM.'),
            self.skip('K7DMR', 'The Baofeng UV-82 cannot use DMR.'),
            self.skip('K7TEN', 'The Baofeng UV-82 cannot receive 29.620 MHz.'),
            self.skip('K7DMR2', 'The Baofeng UV-82 cannot use DMR.'),
            self.skip('K7DMR3', 'The Baofeng UV-82 cannot use DMR.'),
            self.skip('K7ODD', '146.9430 MHz is not on a 2.5 or 6.25 kHz step.'),
            self.skip('Mountain Top Repeater Site', 'The Baofeng UV-82 cannot use DMR.'),
            self.skip('K7DMR6', 'The Baofeng UV-82 cannot use DMR.'),
            self.skip(999999, 'That repeater does not exist.')])
        self.assertEqual(self.channels({'radio': 'uv82', 'ids': self.all_ids, 'receive_only': True}), payload)

    def test_uv82_transmit(self):
        payload = self.channels({'radio': 'uv82', 'ids': self.all_ids, 'receive_only': False})
        self.assertEqual(payload['channels'], [
            uv82_channel('W7AAA', '146.940000', '-', '0.600000', tone_mode='Tone', rtone=162.2),
            uv82_channel('K7BBB', '449.500000', '-', '5.000000', tone_mode='TSQL', rtone=100.0, ctone=100.0),
            uv82_channel('N7CCC', '147.120000', '+', '0.600000', tone_mode='DTCS', dtcs_polarity='RR'),
            uv82_channel('CALLING', '146.520000', ''),
            uv82_channel('W7XBX', '145.500000', 'split', tx='435.000000', tone_mode='Cross', cross_mode='DTCS->Tone',
                         ctone=100.0),
            uv82_channel('K7UHF', '479.000000', '+', '5.000000', mode='NFM'),
            uv82_channel('ETE PEA', '146.580000', '')])
        self.assertEqual(payload['skipped'][:4], [
            self.skip('AIR GUARD', 'The Baofeng UV-82 cannot use AM.'),
            self.skip('K7DMR', 'The Baofeng UV-82 cannot use DMR.'),
            self.skip('W7TXO', 'The Baofeng UV-82 cannot transmit on 225.000 MHz. Add it as receive only.'),
            self.skip('K7TEN', 'The Baofeng UV-82 cannot receive 29.620 MHz.')])
        self.assertEqual(len(payload['skipped']), 10)

    def test_dm32_receive_only(self):
        payload = self.channels({'radio': 'dm32', 'ids': self.all_ids})
        self.assertEqual((payload['radio'], payload['label']), ('dm32', 'Baofeng DM-32UV'))
        self.assertEqual(payload['channels'], [
            dm32_analog('W7AAA', '146.94000'),
            dm32_analog('K7BBB', '449.50000', rx_tone='100.0'),
            dm32_analog('N7CCC', '147.12000', rx_tone='D023I'),
            dm32_analog('CALLING', '146.52000'),
            dm32_digital('K7DMR TS1', '441.00000', 1, 1),
            dm32_digital('K7DMR TS2', '441.00000', 1, 2),
            dm32_analog('W7XBX', '145.50000', rx_tone='100.0'),
            dm32_analog('W7TXO', '146.00000'),
            dm32_analog('K7UHF', '479.00000', bandwidth='12.5 kHz'),
            dm32_digital('K7DMR2 TS2', '442.00000', 3, 2),
            dm32_digital('K7DMR3 TS1', '443.00000', 7, 1),
            dm32_digital('K7DMR3 TS2', '443.00000', 7, 2),
            dm32_analog('Ete Peak Relay', '146.58000'),
            dm32_digital('Mountain To TS1', '445.00000', 5, 1),
            dm32_digital('Mountain To TS2', '445.00000', 5, 2)])
        self.assertEqual(payload['skipped'], [
            self.skip('AIR GUARD', 'The Baofeng DM-32UV cannot use AM.'),
            self.skip('K7TEN', 'The Baofeng DM-32UV cannot receive 29.620 MHz.'),
            self.skip('K7ODD', '146.9430 MHz is not on a 2.5 or 6.25 kHz step.'),
            self.skip('K7DMR6', 'The color code of this DMR repeater is not known.'),
            self.skip(999999, 'That repeater does not exist.')])

    def test_dm32_transmit(self):
        payload = self.channels({'radio': 'dm32', 'ids': self.all_ids, 'receive_only': False})
        k7dmr = [
            dm32_digital('K7DMR 91', '441.00000', 1, 1, '446.00000',
                         {'number': 91, 'name': 'Worldwide', 'call_type': 'Group Call'}),
            dm32_digital('K7DMR 3100', '441.00000', 1, 2, '446.00000',
                         {'number': 3100, 'name': 'USA Ete Nationwi', 'call_type': 'Group Call'}),
            dm32_digital('K7DMR 9', '441.00000', 1, 1, '446.00000',
                         {'number': 9, 'name': 'TG 9', 'call_type': 'Group Call'})]
        k7dmr2 = [dm32_digital('K7DMR2 %d' % tg, '442.00000', 3, 2, '447.00000',
                               {'number': tg, 'name': 'TG %d' % tg, 'call_type': 'Group Call'})
                  for tg in range(100, 116)]
        self.assertEqual(payload['channels'], [
            dm32_analog('W7AAA', '146.94000', '146.34000', False, tx_tone='162.2'),
            dm32_analog('K7BBB', '449.50000', '444.50000', False, '100.0', '100.0'),
            dm32_analog('N7CCC', '147.12000', '147.72000', False, 'D023I', 'D023I'),
            dm32_analog('CALLING', '146.52000', None, False),
            *k7dmr,
            dm32_analog('W7XBX', '145.50000', '435.00000', False, '100.0', 'D023N'),
            *k7dmr2,
            dm32_analog('Ete Peak Relay', '146.58000', None, False)])
        self.assertEqual(payload['count'], 4 + 3 + 1 + 16 + 1)
        self.assertEqual(payload['skipped'], [
            self.skip('AIR GUARD', 'The Baofeng DM-32UV cannot use AM.'),
            self.skip('W7TXO', 'The Baofeng DM-32UV cannot transmit on 225.000 MHz. Add it as receive only.'),
            self.skip('K7TEN', 'The Baofeng DM-32UV cannot receive 29.620 MHz.'),
            self.skip('K7UHF', 'The Baofeng DM-32UV cannot transmit on 484.000 MHz. Add it as receive only.'),
            self.skip('K7DMR3', 'This DMR repeater has no input frequency. Add it as receive only.'),
            self.skip('K7ODD', '146.9430 MHz is not on a 2.5 or 6.25 kHz step.'),
            self.skip('Mountain Top Repeater Site', 'No talk groups are listed for this DMR repeater, so there is '
                                                    'nothing to call. Add it as receive only.'),
            self.skip('K7DMR6', 'The color code of this DMR repeater is not known.'),
            self.skip(999999, 'That repeater does not exist.')])

    def test_merged_repeater_once(self):
        self.call('POST', '/import', {'name': 'Second', 'credit': '', 'format': 'chirp', 'text': chirp(
            '1,W7AAA,146.940000,-,0.600000,,88.5,88.5,023,NN,FM,5.00,,,,,')})
        reps = self.call('GET', '/repeaters')[1]['repeaters']
        both = next(r['ids'] for r in reps if r['callsign'] == 'W7AAA')
        self.assertEqual(len(both), 2)
        payload = self.channels({'radio': 'uv82', 'ids': both + both})
        self.assertEqual([c['name'] for c in payload['channels']], ['W7AAA'])
        self.assertEqual(payload['skipped'], [])

    def test_entries(self):
        entries = [{'output_mhz': 444.1, 'input_mhz': 449.1, 'mode': 'DMR', 'callsign': 'KE7RB', 'location': 'Mesa',
                    'color_code': 2, 'tone_up': None, 'tone_down': None, 'ignored': 'x', 'notes': 7,
                    'talkgroups': [{'tg': 91, 'slot': 1}]},
                   {'output_mhz': 146.76, 'input_mhz': 146.16, 'mode': 'FM', 'callsign': 'W7RB', 'tone_up': '100.0',
                    'tone_down': '100.0'},
                   {'mode': 'FM', 'callsign': 'BAD'},
                   {'output_mhz': 444.2, 'mode': 'DMR', 'callsign': 'KE7NC'}]
        payload = self.channels({'radio': 'dm32', 'entries': entries, 'credit': 'Data courtesy of RepeaterBook.com'})
        self.assertEqual(payload['channels'], [
            dm32_digital('KE7RB TS1', '444.10000', 2, 1), dm32_digital('KE7RB TS2', '444.10000', 2, 2),
            dm32_analog('W7RB', '146.76000', rx_tone='100.0')])
        self.assertEqual(payload['skipped'], [
            {'index': 2, 'reason': 'Enter the output frequency (MHz).'},
            {'index': 3, 'reason': 'The color code of this DMR repeater is not known.'}])
        payload = self.channels({'radio': 'dm32', 'receive_only': False, 'entries': entries[:2]})
        self.assertEqual(payload['skipped'], [{'index': 0, 'reason': 'No talk groups are listed for this DMR repeater, '
                                                                     'so there is nothing to call. Add it as receive only.'}])
        self.assertEqual(payload['channels'], [dm32_analog('W7RB', '146.76000', '146.16000', False, '100.0', '100.0')])
        payload = self.channels({'radio': 'uv82', 'entries': entries[1:2], 'receive_only': False})
        self.assertEqual(payload['channels'], [
            uv82_channel('W7RB', '146.760000', '-', '0.600000', tone_mode='TSQL', rtone=100.0, ctone=100.0)])
        self.assertEqual(self.call('GET', '/repeaters')[1]['total'], len(HANDHELD_ORDER))

    def test_rule_order_and_tones(self):
        entries = [{'output_mhz': 146.52, 'input_mhz': 146.5205, 'tone_up': '69.4'},
                   {'output_mhz': 146.52, 'tone_up': '69.4'},
                   {'output_mhz': 146.52, 'tone_down': 'D017N'},
                   {'output_mhz': 146.52, 'input_mhz': 225.0, 'tone_up': '69.4'},
                   {'output_mhz': 146.52, 'input_mhz': 225.0, 'tone_up': '69.3'},
                   {'output_mhz': 146.52, 'input_mhz': 146.52, 'tone_up': 'D754N', 'tone_down': '254.1'},
                   {'output_mhz': 446.00625, 'mode': 'NFM'}]
        for radio, label in (('uv82', 'Baofeng UV-82'), ('dm32', 'Baofeng DM-32UV')):
            with self.subTest(radio=radio):
                payload = self.channels({'radio': radio, 'entries': entries, 'receive_only': False})
                self.assertEqual(payload['skipped'], [
                    {'index': 0, 'reason': '146.5205 MHz is not on a 2.5 or 6.25 kHz step.'},
                    {'index': 1, 'reason': 'The tone 69.4 cannot be used on the %s.' % label},
                    {'index': 2, 'reason': 'The tone D017N cannot be used on the %s.' % label},
                    {'index': 3, 'reason': 'The tone 69.4 cannot be used on the %s.' % label},
                    {'index': 4, 'reason': 'The %s cannot transmit on 225.000 MHz. Add it as receive only.' % label}])
                self.assertEqual(payload['count'], 2)
                payload = self.channels({'radio': radio, 'entries': entries})
                self.assertEqual(payload['skipped'],
                                 [{'index': 2, 'reason': 'The tone D017N cannot be used on the %s.' % label}])
        payload = self.channels({'radio': 'uv82', 'entries': entries[5:], 'receive_only': False})
        self.assertEqual(payload['channels'], [
            uv82_channel('146.520', '146.520000', '', tone_mode='Cross', cross_mode='DTCS->Tone', dtcs=754,
                         ctone=254.1),
            uv82_channel('446.006', '446.006250', '', mode='NFM')])
        payload = self.channels({'radio': 'dm32', 'entries': entries[5:], 'receive_only': False})
        self.assertEqual(payload['channels'], [
            dm32_analog('146.520', '146.52000', None, False, '254.1', 'D754N'),
            dm32_analog('446.006', '446.00625', None, False, bandwidth='12.5 kHz')])

    def test_refusals(self):
        bad = [({'radio': 'x', 'ids': [1]}, 'Choose a radio: uv82 or dm32.'),
               ({'radio': 'chirp', 'ids': [1]}, 'Choose a radio: uv82 or dm32.'),
               ({'ids': [1]}, 'Choose a radio: uv82 or dm32.'),
               ({'radio': 'uv82', 'ids': [1], 'receive_only': 'yes'}, 'receive_only must be true or false.'),
               ({'radio': 'uv82', 'ids': [1], 'receive_only': 0}, 'receive_only must be true or false.'),
               ({'radio': 'uv82', 'ids': [1], 'entries': [{}]}, 'Send either ids or entries, not both.'),
               ({'radio': 'uv82'}, 'Choose from 1 to 500 repeaters.'),
               ({'radio': 'uv82', 'ids': []}, 'Choose from 1 to 500 repeaters.'),
               ({'radio': 'uv82', 'ids': list(range(1, 502))}, 'Choose from 1 to 500 repeaters.'),
               ({'radio': 'uv82', 'ids': 'all'}, 'Choose from 1 to 500 repeaters.'),
               ({'radio': 'uv82', 'ids': [0]}, 'Each id must be a positive whole number.'),
               ({'radio': 'uv82', 'ids': [True]}, 'Each id must be a positive whole number.'),
               ({'radio': 'uv82', 'entries': []}, 'Choose from 1 to 500 repeaters.'),
               ({'radio': 'uv82', 'entries': [{'output_mhz': 146.52}] * 501}, 'Choose from 1 to 500 repeaters.'),
               ({'radio': 'uv82', 'entries': ['146.52']}, 'Each entry must be an object.'),
               ({'radio': 'uv82', 'ids': [1], 'credit': 'x' * 121},
                'The credit line can be at most 120 characters with no control characters.'),
               ({'radio': 'uv82', 'ids': [1], 'credit': 5},
                'The credit line can be at most 120 characters with no control characters.')]
        for body, sentence in bad:
            with self.subTest(body=str(body)[:60]):
                self.assertEqual(self.call('POST', '/handheld', body), (400, {'error': sentence}))
        self.assertEqual(self.call('POST', '/handheld', raw=b'[1]')[0], 400)
        self.assertEqual(self.call('GET', '/handheld')[0], 405)
        self.assertIn('/handheld', rep.POST_ROUTES)
        self.assertNotIn('/handheld', rep.GET_ROUTES)


class OnlineParserTests(unittest.TestCase):
    def test_overpass(self):
        entries = rep.parse_overpass(OVERPASS, AREA)
        self.assertEqual([e['notes'] for e in entries], ['OSM node/1', 'OSM way/2', 'OSM relation/3'])
        node, way, relation = entries
        self.assertEqual((node['output_mhz'], node['input_mhz'], node['tone_up'], node['mode'], node['callsign'],
                          node['location'], node['lat'], node['access']),
                         (146.94, 146.34, '162.2', 'FM', 'W7TST', 'Test Peak', 33.5, 'unknown'))
        self.assertEqual((way['output_mhz'], way['input_mhz'], way['tone_up'], way['mode'], way['callsign'],
                          way['location'], way['lat'], way['lon']),
                         (449.5, 444.5, 'D023N', 'DMR', 'W7WAY', 'Sampleton', 33.6, -111.9))
        self.assertEqual((relation['output_mhz'], relation['input_mhz'], relation['mode'], relation['callsign']),
                         (1293.0, None, 'DSTAR', 'K7REL'))
        self.assertRaises(ValueError, rep.parse_overpass, {'remark': 'x'}, AREA)
        self.assertRaises(ValueError, rep.parse_overpass, [], AREA)

    def test_overpass_values(self):
        for text, want in (('11K2F3E', 'FM'), ('16K0F3E', 'FM'), ('7K60FXE', 'DMR'), ('7K60FXD', 'DMR'),
                           ('6K00F7W', 'DSTAR'), ('9K36F7W', 'FUSION'), ('8K10F1E', 'P25'), ('4K00F1E', 'NXDN'),
                           ('8K30F1E', 'NXDN'), ('XYZ;7K60FXE;11K2F3E', 'DMR'), ('YSF', 'FUSION'), ('', 'FM'),
                           ('nonsense', 'FM')):
            with self.subTest(text=text):
                self.assertEqual(rep.warc_mode(text), want)
        self.assertAlmostEqual(rep.osm_shift('-600000'), -0.6)
        self.assertAlmostEqual(rep.osm_shift('+5000000'), 5.0)
        self.assertAlmostEqual(rep.osm_shift('-0.6'), -0.6)
        self.assertIsNone(rep.osm_shift('0'))
        self.assertIsNone(rep.osm_shift('up'))
        query = rep.overpass_query(AREA)
        self.assertTrue(query.startswith('[out:json][timeout:60];(nwr["%s"](' % TAG))
        self.assertTrue(query.endswith(');out center tags;'))
        south, west, north, east = rep.area_box(AREA)
        for lat, lon in ((south, AREA['lon']), (north, AREA['lon'])):
            self.assertAlmostEqual(rep.distance_km(AREA['lat'], AREA['lon'], lat, lon), 150, places=0)
        self.assertGreaterEqual(rep.distance_km(AREA['lat'], AREA['lon'], AREA['lat'], east), 149.5)
        self.assertLess(west, AREA['lon'] - 1.5)
        self.assertEqual(rep.area_box({'lat': 89.5, 'lon': 0, 'radius_km': 300})[1::2], (-180.0, 180.0))

    def test_brandmeister_devices(self):
        entries = rep.parse_brandmeister_devices(DEVICES, AREA)
        self.assertEqual([e['dmr_id'] for e in entries], [310001])
        one = entries[0]
        self.assertEqual((one['output_mhz'], one['input_mhz'], one['mode'], one['color_code'], one['callsign'],
                          one['location'], one['network'], one['lat'], one['lon'], one['access']),
                         (446.35, 441.35, 'DMR', 1, 'W7RPT', 'Testville', 'BrandMeister', 33.49, -111.64, 'unknown'))
        self.assertEqual(one['notes'], 'Last seen %s UTC' % RECENT)
        odd = dict(DEVICES[0], hardware='RD982', callsign='-', colorcode=99, id=310010)
        entry = rep.parse_brandmeister_devices([odd], AREA)[0]
        self.assertEqual((entry['callsign'], entry['color_code']), (None, None))
        self.assertRaises(ValueError, rep.parse_brandmeister_devices, {'devices': []}, AREA)

    def test_brandmeister_talkgroups(self):
        found = rep.parse_brandmeister_talkgroups(TALKGROUPS)
        self.assertEqual(sorted(found), [1, 91, 3100])
        self.assertEqual((found[3100], len(found[91])), ('USA Nation', 60))
        self.assertRaises(ValueError, rep.parse_brandmeister_talkgroups, [])

    def test_radioid(self):
        entries, pages = rep.parse_radioid_page(RADIOID[1])
        self.assertEqual(pages, 2)
        first, second = entries
        self.assertEqual((first['output_mhz'], first['input_mhz'], first['mode'], first['color_code'], first['callsign'],
                          first['location'], first['dmr_id'], first['network'], first['notes'], first['lat']),
                         (446.35, 441.35, 'DMR', 1, 'W7RPT', 'Testville, Arizona', 310001, 'N' * 40, 'Hi', None))
        self.assertEqual(json.loads(first['talkgroups']), [{'tg': 3100, 'slot': 1}, {'tg': 91, 'slot': 2}])
        self.assertEqual((second['input_mhz'], second['dmr_id'], second['talkgroups'], second['notes']),
                         (None, None, None, None))
        self.assertEqual(rep.parse_radioid_page(RADIOID[2]), ([], 2))
        self.assertRaises(ValueError, rep.parse_radioid_page, {'error': 'x'})
        many = [{'talkgroup': n, 'timeslot': 1} for n in range(1, 100)]
        self.assertEqual(len(rep.clean_talkgroups(many)), 64)

    def test_dmr_id_merge_rule(self):
        a = {'output_mhz': 446.35, 'callsign': None, 'lat': None, 'lon': None, 'dmr_id': 310001}
        b = {'output_mhz': 446.3503, 'callsign': 'W7RPT', 'lat': 33.0, 'lon': -112.0, 'dmr_id': 310001}
        self.assertTrue(rep.same_repeater(a, b))
        self.assertFalse(rep.same_repeater(a, dict(b, dmr_id=310002)))
        self.assertFalse(rep.same_repeater(a, dict(b, output_mhz=446.36)))


PHASE1_SCHEMA = '''
CREATE TABLE lists (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, credit TEXT NOT NULL DEFAULT '',
    format TEXT NOT NULL, imported_at INTEGER NOT NULL, entries INTEGER NOT NULL DEFAULT 0);
CREATE TABLE repeaters (id INTEGER PRIMARY KEY AUTOINCREMENT, list_id INTEGER, callsign TEXT, location TEXT,
    output_mhz REAL NOT NULL, input_mhz REAL, tone_up TEXT, tone_down TEXT, mode TEXT NOT NULL, color_code INTEGER,
    access TEXT NOT NULL, lat REAL, lon REAL, notes TEXT, updated_at REAL NOT NULL);
INSERT INTO lists VALUES (1, 'Old', 'Old credit', 'generic', 1700000000, 1);
INSERT INTO repeaters (list_id, callsign, location, output_mhz, input_mhz, mode, access, lat, lon, updated_at)
    VALUES (1, 'N0OLD', 'Oldtown', 146.94, 146.34, 'FM', 'open', 40.0, -105.0, 1700000000);
'''


class SchemaUpgradeTests(unittest.TestCase):
    def test_phase1_database_keeps_working(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'repeaters'
            folder.mkdir(mode=0o700)
            db = sqlite3.connect(str(folder / 'repeaters.db'))
            db.executescript(PHASE1_SCHEMA)
            db.close()
            for _ in range(2):  # opening twice must not add the columns again
                store = rep.RepeaterStore(tmp)
                reps = store.search({})['repeaters']
                self.assertEqual([(r['callsign'], r['dmr_id'], r['network'], r['talkgroups']) for r in reps],
                                 [('N0OLD', None, None, [])])
                self.assertEqual([s['id'] for s in store.sources()['sources']], ['osm', 'brandmeister', 'radioid'])
                store.close()
            db = sqlite3.connect(str(folder / 'repeaters.db'))
            columns = [row[1] for row in db.execute('PRAGMA table_info(repeaters)')]
            db.close()
            self.assertEqual(columns[-3:], ['dmr_id', 'network', 'talkgroups'])


class SourcesApiTests(unittest.TestCase):
    def setUp(self):
        self.api = Api(self)

    def call(self, *args, **kwargs):
        return self.api.call(*args, **kwargs)

    def test_defaults(self):
        status, payload = self.call('GET', '/sources')
        self.assertEqual(status, 200)
        self.assertIsNone(payload['area'])
        self.assertEqual(len(payload['states']), 51)
        self.assertIn('District of Columbia', payload['states'])
        self.assertEqual(payload['talkgroups'], 0)
        got = [(s['id'], s['name'], s['credit'], s['enabled'], s['schedule'], s['state'], s['list_id'])
               for s in payload['sources']]
        self.assertEqual(got, [('osm', 'OpenStreetMap', '© OpenStreetMap contributors (ODbL)', True, 'manual', 'idle', None),
                               ('brandmeister', 'BrandMeister', 'DMR data: BrandMeister network', False, 'manual', 'idle',
                                None),
                               ('radioid', 'RadioID.net', 'DMR data: RadioID.net', False, 'manual', 'idle', None)])
        for key in ('last_attempt', 'last_success', 'last_count', 'message'):
            self.assertIn(key, payload['sources'][0])

    def test_save_validation(self):
        for bad in ({'area': {'lat': 95, 'lon': 0}}, {'area': {'lat': 30, 'lon': 181}},
                    {'area': {'lat': 30, 'lon': 0, 'radius_km': 5}}, {'area': {'lat': 30, 'lon': 0, 'radius_km': 501}},
                    {'area': {'lat': 30, 'lon': 0, 'state': 'Atlantis'}}, {'area': 'here'},
                    {'sources': [{'id': 'nope'}]}, {'sources': [{'id': 'osm', 'schedule': 'hourly'}]},
                    {'sources': [{'id': 'osm', 'enabled': 'yes'}]}, {'sources': 'osm'}):
            with self.subTest(bad=bad):
                status, payload = self.call('POST', '/sources/save', bad)
                self.assertEqual(status, 400)
                self.assertTrue(payload['error'].endswith('.'))
        self.assertIn('latitude', self.call('POST', '/sources/save', {'area': {'lat': 95, 'lon': 0}})[1]['error'])
        self.assertIsNone(self.call('GET', '/sources')[1]['area'])
        status, payload = self.call('POST', '/sources/save', {'area': {'lat': 33.45, 'lon': -112.07, 'state': ''},
                                                               'sources': [{'id': 'radioid', 'enabled': True,
                                                                            'schedule': 'daily'}]})
        self.assertEqual(status, 200)
        self.assertEqual(payload['area'], {'lat': 33.45, 'lon': -112.07, 'radius_km': 150, 'state': ''})
        radioid = payload['sources'][2]
        self.assertEqual((radioid['enabled'], radioid['schedule']), (True, 'daily'))

    def test_update_requests(self):
        folder = Path(self.api.tmp.name) / 'repeaters' / 'fetch-requests'
        self.assertEqual(self.call('POST', '/sources/update', {'id': 'osm'}), (400, {'error': 'Set the area first.'}))
        self.call('POST', '/sources/save', {'area': dict(AREA, state='')})
        self.assertEqual(self.call('POST', '/sources/update', {'id': 'brandmeister'}),
                         (400, {'error': 'Turn this source on first.'}))
        self.call('POST', '/sources/save', {'sources': [{'id': 'radioid', 'enabled': True}]})
        self.assertEqual(self.call('POST', '/sources/update', {'id': 'radioid'}),
                         (400, {'error': 'Choose a state for RadioID.net in the area settings.'}))
        self.assertEqual(self.call('POST', '/sources/update', {'id': '../x'})[0], 400)
        self.assertFalse(folder.exists())
        status, payload = self.call('POST', '/sources/update', {'id': 'osm'})
        self.assertEqual((status, payload['source']['id'], payload['source']['state']), (200, 'osm', 'queued'))
        self.assertEqual(os.listdir(folder), ['osm'])
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((folder / 'osm').stat().st_mode), 0o600)
        self.assertEqual((folder / 'osm').stat().st_size, 0)
        self.assertEqual(self.call('POST', '/sources/update', {'id': 'osm'}), (200, payload))

    def test_talkgroups_and_dmr_fields(self):
        store = self.api.store
        store.replace_source('brandmeister', rep.parse_brandmeister_devices(DEVICES, AREA),
                             rep.parse_brandmeister_talkgroups(TALKGROUPS))
        store.replace_source('radioid', rep.parse_radioid_page(RADIOID[1])[0])
        status, payload = self.call('GET', '/talkgroups')
        self.assertEqual((status, [t['id'] for t in payload['talkgroups']], payload['total']), (200, [1, 91, 3100], 3))
        self.assertEqual([t['id'] for t in self.call('GET', '/talkgroups?q=nation')[1]['talkgroups']], [3100])
        self.assertEqual([t['id'] for t in self.call('GET', '/talkgroups?q=9')[1]['talkgroups']], [91])
        self.assertEqual(len(self.call('GET', '/talkgroups?limit=1')[1]['talkgroups']), 1)
        for bad in ('?limit=0', '?limit=5001', '?limit=x', '?q=' + 'x' * 81):
            self.assertEqual(self.call('GET', '/talkgroups' + bad)[0], 400)
        reps = self.call('GET', '/repeaters?mode=DMR')[1]['repeaters']
        merged = [r for r in reps if r['dmr_id'] == 310001]
        self.assertEqual(len(merged), 1)
        merged = merged[0]
        self.assertEqual((merged['lat'], merged['network'], merged['talkgroups'], len(merged['ids'])),
                         (33.49, 'BrandMeister', [{'tg': 3100, 'slot': 1}, {'tg': 91, 'slot': 2}], 2))
        self.assertEqual([s['name'] for s in merged['sources']], ['BrandMeister', 'RadioID.net'])
        feature = self.call('GET', '/repeaters/map')[1]['features'][0]
        self.assertEqual((feature['properties']['dmr_id'], feature['properties']['network']), (310001, 'BrandMeister'))
        self.assertEqual(feature['properties']['talkgroups'], merged['talkgroups'])
        status, payload = self.call('POST', '/repeaters/save', {'output_mhz': 445.1, 'mode': 'DMR', 'dmr_id': '3109999',
                                                                 'network': 'Local'})
        self.assertEqual((status, payload['repeater']['dmr_id'], payload['repeater']['network'],
                          payload['repeater']['talkgroups']), (200, 3109999, 'Local', []))
        for bad in ({'dmr_id': 0}, {'dmr_id': 100000000}, {'dmr_id': 'x'}, {'dmr_id': True}, {'network': 'N' * 41}):
            with self.subTest(bad=bad):
                self.assertEqual(self.call('POST', '/repeaters/save', dict({'output_mhz': 445.2}, **bad))[0], 400)
        radioid_id = merged['ids'][1]
        status, payload = self.call('POST', '/repeaters/save', {'id': radioid_id, 'notes': 'Edited'})
        self.assertEqual(payload['repeater']['talkgroups'], merged['talkgroups'], 'edits keep imported talkgroups')
        lists = self.call('GET', '/lists')[1]['lists']
        self.assertEqual(sorted(l['format'] for l in lists), ['brandmeister', 'radioid'])

    def test_cache_sees_other_process_commits(self):
        self.assertEqual(self.call('GET', '/status')[1]['repeaters'], 0)
        other = rep.RepeaterStore(self.api.tmp.name)
        self.addCleanup(other.close)
        other.replace_source('radioid', rep.parse_radioid_page(RADIOID[1])[0])
        self.assertEqual(self.call('GET', '/status')[1]['repeaters'], 2)


class FakeUpstream(BaseHTTPRequestHandler):
    mode = {}
    seen = []

    def log_message(self, *args):
        pass

    def send_json(self, code, payload=None, raw=None, length=True):
        body = raw if raw is not None else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        if length:
            self.send_header('Content-Length', str(len(body)))
        else:
            self.close_connection = True
        self.end_headers()
        try:
            self.wfile.write(body)
        except ConnectionError:
            pass  # the client stopped reading at its size limit

    def do_POST(self):
        self.body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        self.do_GET()

    def do_GET(self):
        url = urlsplit(self.path)
        FakeUpstream.seen.append((self.command, url.path, url.query, self.headers.get('User-Agent'),
                                  getattr(self, 'body', b'')))
        failing = FakeUpstream.mode.get('fail', {}).get(url.path)
        if failing:
            code, count = failing
            if count:
                FakeUpstream.mode['fail'][url.path] = (code, count - 1)
                return self.send_json(code, raw=b'busy')
        if url.path == '/overpass':
            return self.send_json(200, OVERPASS)
        if url.path == '/bm/device':
            if FakeUpstream.mode.get('garbage'):
                return self.send_json(200, raw=b'<html>')
            return self.send_json(200, DEVICES)
        if url.path == '/bm/talkgroup':
            return self.send_json(200, TALKGROUPS)
        if url.path == '/radioid/':
            query = parse_qs(url.query)
            if query.get('state') != ['Arizona']:
                return self.send_json(400, {'error': 'state'})
            return self.send_json(200, RADIOID[int(query.get('page', ['1'])[0])])
        if url.path == '/big':
            return self.send_json(200, raw=b'[' + b' ' * (11 * 1024 * 1024) + b']', length=False)
        self.send_json(404, {'error': 'no'})


class FetchTests(unittest.TestCase):
    def setUp(self):
        FakeUpstream.mode = {}
        FakeUpstream.seen = []
        self.upstream = ThreadingHTTPServer(('127.0.0.1', 0), FakeUpstream)
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)
        self.base = 'http://127.0.0.1:%d' % self.upstream.server_address[1]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        store = rep.RepeaterStore(self.tmp.name)
        store.save_sources({'area': AREA, 'sources': [{'id': 'brandmeister', 'enabled': True},
                                                      {'id': 'radioid', 'enabled': True}]})
        store.close()

    def fetch(self, *args, **urls):
        argv = ['fetch', '--data-dir', self.tmp.name, '--retry-delay', '0.01', '--timeout', '5',
                '--overpass-url', urls.get('osm', self.base + '/overpass'),
                '--brandmeister-url', urls.get('bm', self.base + '/bm'),
                '--radioid-url', urls.get('radioid', self.base + '/radioid/')] + list(args)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(rep.main(argv), 0)
        return out.getvalue()

    def store(self):
        store = rep.RepeaterStore(self.tmp.name)
        self.addCleanup(store.close)
        return store

    def source(self, source_id):
        return next(s for s in self.store().sources()['sources'] if s['id'] == source_id)

    def test_all_sources(self):
        out = self.fetch('--source', 'osm', '--source', 'brandmeister', '--source', 'radioid')
        self.assertIn('OpenStreetMap: Updated 3 repeaters.', out)
        self.assertIn('BrandMeister: Updated 1 repeater and 3 talkgroups.', out)
        self.assertIn('RadioID.net: Updated 2 repeaters.', out)
        osm = self.source('osm')
        self.assertEqual((osm['state'], osm['last_count'], osm['message']), ('ok', 3, 'Updated 3 repeaters.'))
        self.assertIsNotNone(osm['last_success'])
        self.assertTrue(all(seen[3] == 'FieldCache repeater importer (personal offline map)'
                            for seen in FakeUpstream.seen))
        overpass = [s for s in FakeUpstream.seen if s[1] == '/overpass'][0]
        self.assertEqual(overpass[0], 'POST')
        self.assertIn('out center tags', parse_qs(overpass[4].decode())['data'][0])
        pages = [s[2] for s in FakeUpstream.seen if s[1] == '/radioid/']
        self.assertEqual(pages, ['state=Arizona', 'state=Arizona&page=2'])
        store = self.store()
        self.assertEqual(store.sources()['talkgroups'], 3)
        merged = [r for r in store.search({})['repeaters'] if r['dmr_id'] == 310001]
        self.assertEqual(len(merged), 1)
        self.fetch('--source', 'osm')
        self.assertEqual(len([l for l in self.store().lists()['lists'] if l['format'] == 'osm']), 1)

    def test_failures_keep_last_good_copy(self):
        self.fetch('--source', 'brandmeister')
        before = self.store().search({})['total']
        cases = (({'fail': {'/bm/device': (503, 3)}}, {}, 'The site is busy. Try again later.'),
                 ({'fail': {'/bm/talkgroup': (404, 1)}}, {}, 'The site sent data Field Cache could not read.'),
                 ({'garbage': True}, {}, 'The site sent data Field Cache could not read.'),
                 ({}, {'bm': 'http://127.0.0.1:1/bm'}, 'No internet connection, or the site could not be reached.'))
        for mode, urls, message in cases:
            with self.subTest(message=message, mode=mode):
                FakeUpstream.mode = mode
                self.fetch('--source', 'brandmeister', **urls)
                bm = self.source('brandmeister')
                self.assertEqual((bm['state'], bm['message'], bm['last_count']), ('error', message, 1))
                self.assertEqual(self.store().search({})['total'], before)
                self.assertEqual(self.store().sources()['talkgroups'], 3)

    def test_retries_then_succeeds(self):
        FakeUpstream.mode = {'fail': {'/overpass': (504, 2)}}
        self.fetch('--source', 'osm')
        self.assertEqual(len([s for s in FakeUpstream.seen if s[1] == '/overpass']), 3)
        self.assertEqual(self.source('osm')['state'], 'ok')
        downloader = rep.Downloader(5, 0)
        with self.assertRaises(rep.FetchError) as caught:
            downloader.get(self.base + '/big')
        self.assertEqual(caught.exception.message, 'The download was larger than expected.')
        with self.assertRaises(rep.FetchError):
            downloader.get('file:///etc/passwd')

    def test_bad_urls_and_arguments(self):
        with patch.dict(os.environ, {'FIELDCACHE_REPEATERS_RADIOID_URL': 'file:///etc'}):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(rep.main(['fetch', '--data-dir', self.tmp.name, '--source', 'radioid']), 0)
        self.assertEqual(self.source('radioid')['state'], 'error')
        with contextlib.redirect_stderr(io.StringIO()):
            for argv in (['--source', 'nope'], ['--overpass-url', 'ftp://x/'], ['--timeout', '0']):
                with self.subTest(argv=argv), self.assertRaises(SystemExit) as caught:
                    rep.main(['fetch', '--data-dir', self.tmp.name] + argv)
                self.assertEqual(caught.exception.code, 2)

    def test_area_rules_in_fetcher(self):
        store = self.store()
        store.save_sources({'area': dict(AREA, state=''), 'sources': [{'id': 'brandmeister', 'enabled': False}]})
        self.fetch('--source', 'radioid', '--source', 'brandmeister')
        self.assertEqual(self.source('radioid')['message'], 'Choose a state for RadioID.net in the area settings.')
        self.assertEqual(self.source('brandmeister')['message'], 'Turn this source on first.')
        self.assertEqual(FakeUpstream.seen, [])

    def test_requested(self):
        store = self.store()
        store.request_update({'id': 'osm'})
        store.request_update({'id': 'radioid'})
        folder = Path(self.tmp.name) / 'repeaters' / 'fetch-requests'
        (folder / 'stray').write_text('')
        self.assertEqual(self.source('osm')['state'], 'queued')
        self.fetch('--requested')
        self.assertEqual(os.listdir(folder), [])
        self.assertEqual({s[1] for s in FakeUpstream.seen}, {'/overpass', '/radioid/'})
        self.assertEqual((self.source('osm')['state'], self.source('radioid')['state']), ('ok', 'ok'))
        self.assertIn('Nothing to update.', self.fetch('--requested'))

    def test_due(self):
        store = self.store()
        store.save_sources({'sources': [{'id': 'osm', 'schedule': 'daily'}, {'id': 'radioid', 'schedule': 'daily'}]})
        self.assertEqual(rep.due_sources(store), {'osm', 'radioid'})
        store.source_state('osm', last_attempt=time.time() - 3600)
        store.source_state('radioid', last_attempt=time.time() - 23 * 3600 - 5)
        store.source_state('brandmeister', last_attempt=None)
        self.assertEqual(rep.due_sources(store), {'radioid'})
        self.fetch('--due')
        self.assertEqual({s[1] for s in FakeUpstream.seen}, {'/radioid/'})
        self.assertEqual(rep.due_sources(self.store()), set())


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
