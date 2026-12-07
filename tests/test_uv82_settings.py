"""Tests for the UV-82 settings module (app/fieldcache_uv82_settings.py)."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))

import fieldcache_uv82_settings as uv  # noqa: E402

TEXT_SENTENCE = ' can have up to 7 letters, digits, spaces or these symbols: !@#$%^&*()+-=[]:";\'<>?,./'


def made_up_image(size=uv.IMAGE_SIZE):
    """A made-up image: 0xAA everywhere, with known settings bytes."""
    image = bytearray(b'\xaa' * size)
    image[0x0E28] = 4          # squelch 4
    image[0x0E2B] = 2          # battery saver 1:2
    image[0x0E30] = 1          # beep on
    image[0x0E31] = 3          # 60 s
    image[0x0E36] = 1          # English
    image[0x0E4F] = 0          # roger off
    image[0x0E40] = 1          # auto lock on
    image[0x0E2C] = 0          # VOX off
    image[0x0E2F] = 0          # dual watch off
    image[0x0E3A] = 0xF5       # scan resume Carrier (bits 1-0 = 1)
    image[0x0E4B] = 1          # STE on
    image[0x0E3D] = 2          # Frequency
    image[0x0E3E] = 1          # Name
    image[0x0E45] = 1          # Blue
    image[0x0E46] = 2          # Orange
    image[0x0E47] = 3          # Purple
    image[0x0E4E] = 1          # Message
    image[0x1828:0x182F] = b'TEST\xff\xff\xff'
    image[0x182F:0x1836] = b'1234567'
    return bytes(image)


def by_key(entries):
    return {e['key']: e for e in entries}


class DecodeTests(unittest.TestCase):
    def test_decode_made_up_image(self):
        values = {e['key']: e['value'] for e in uv.decode(made_up_image())}
        self.assertEqual(values, {
            'squelch': '4', 'battery_saver': '1:2', 'beep': True, 'tot': '60 s', 'voice': 'English',
            'roger': False, 'auto_lock': True, 'vox': 'Off', 'dual_watch': False,
            'scan_resume': 'Carrier (CO)', 'ste': True, 'display_a': 'Frequency', 'display_b': 'Name',
            'led_standby': 'Blue', 'led_rx': 'Orange', 'led_tx': 'Purple', 'power_on_display': 'Message',
            'power_on_line1': 'TEST', 'power_on_line2': '1234567'})

    def test_entry_shape_for_each_kind(self):
        entries = by_key(uv.decode(made_up_image()))
        self.assertEqual([e['key'] for e in uv.decode(made_up_image())], [s['key'] for s in uv.SETTINGS])
        self.assertEqual(entries['voice'], {
            'key': 'voice', 'group': 'Basic', 'label': 'Voice prompts',
            'help': 'Speaks menu items and channel changes aloud.', 'kind': 'choice',
            'value': 'English', 'raw': None, 'choices': ['Off', 'English', 'Chinese']})
        self.assertEqual(entries['beep'], {
            'key': 'beep', 'group': 'Basic', 'label': 'Key beep', 'help': 'Beeps when you press a key.',
            'kind': 'bool', 'value': True, 'raw': None})
        line = entries['power_on_line1']
        self.assertEqual((line['kind'], line['max_length'], line['raw']), ('text', 7, None))
        self.assertNotIn('choices', line)
        self.assertEqual(len(entries['tot']['choices']), 41)
        self.assertEqual(entries['tot']['choices'][39], '600 s')
        self.assertEqual(entries['tot']['choices'][40], 'Off')

    def test_unknown_bytes_and_odd_text(self):
        image = bytearray(made_up_image())
        image[0x0E28] = 12
        image[0x0E30] = 7
        image[0x0E3A] = 0xF7    # bits 1-0 = 3: not a choice
        image[0x1828:0x182F] = b'HI\x00\xffA\x01 '
        entries = by_key(uv.decode(bytes(image)))
        self.assertEqual((entries['squelch']['value'], entries['squelch']['raw']), (None, '0x0C'))
        self.assertEqual((entries['beep']['value'], entries['beep']['raw']), (None, '0x07'))
        self.assertEqual((entries['scan_resume']['value'], entries['scan_resume']['raw']), (None, '0x03'))
        self.assertEqual(entries['power_on_line1']['value'], 'HI  A?')
        blank = bytearray(image)
        blank[0x182F:0x1836] = b'\xff' * 7
        self.assertEqual(by_key(uv.decode(bytes(blank)))['power_on_line2']['value'], '')

    def test_image_sizes(self):
        self.assertEqual(len(uv.decode(made_up_image(uv.LEGACY_IMAGE_SIZE))), 19)
        for size in (0, 100, uv.IMAGE_SIZE + 1):
            with self.assertRaises(ValueError):
                uv.decode(bytes(size))
        with self.assertRaises(ValueError):
            uv.apply(bytes(100), {'beep': True})

    def test_block_offset_and_blocks_cover_settings(self):
        self.assertEqual(uv.block_offset(0x0E20), 0x0E28)
        self.assertEqual(uv.block_offset(0x1EE0), 0x1828)
        self.assertEqual(uv.block_offset(0x1EC0), 0x1808)
        covered = set()
        for address in uv.SETTINGS_ADDRESSES:
            covered |= set(range(uv.block_offset(address), uv.block_offset(address) + 16))
        for setting in uv.SETTINGS:
            size = 7 if setting['kind'] == 'text' else 1
            self.assertLessEqual(set(range(setting['offset'], setting['offset'] + size)), covered)


class ApplyTests(unittest.TestCase):
    def diff(self, a, b):
        return [i for i in range(len(a)) if a[i] != b[i]]

    def test_apply_changes_only_the_right_bytes(self):
        image = made_up_image()
        new = uv.apply(image, {'squelch': '9', 'beep': False, 'tot': 'Off'})
        self.assertEqual(self.diff(image, new), [0x0E28, 0x0E30, 0x0E31])
        self.assertEqual((new[0x0E28], new[0x0E30], new[0x0E31]), (9, 0, 40))
        self.assertEqual(image, made_up_image())

    def test_apply_bits_keep_other_bits(self):
        new = uv.apply(made_up_image(), {'scan_resume': 'Search (SE)'})
        self.assertEqual(new[0x0E3A], 0xF6)
        self.assertEqual(self.diff(made_up_image(), new), [0x0E3A])

    def test_apply_text(self):
        new = uv.apply(made_up_image(), {'power_on_line1': '  pip 7!  ', 'power_on_line2': ''})
        self.assertEqual(new[0x1828:0x182F], b'PIP 7!\xff')
        self.assertEqual(new[0x182F:0x1836], b'\xff' * 7)
        self.assertEqual(set(self.diff(made_up_image(), new)) - set(range(0x1828, 0x1836)), set())

    def test_apply_legacy_image(self):
        image = made_up_image(uv.LEGACY_IMAGE_SIZE)
        new = uv.apply(image, {'led_tx': 'Off'})
        self.assertEqual(len(new), uv.LEGACY_IMAGE_SIZE)
        self.assertEqual(self.diff(image, new), [0x0E47])

    def test_changed_keys(self):
        image = made_up_image()
        new = uv.apply(image, {'voice': 'Chinese', 'roger': True, 'power_on_line2': '1234567', 'vox': 'Off'})
        self.assertEqual(uv.changed_keys(image, new), ['voice', 'roger'])
        self.assertEqual(uv.changed_keys(image, image), [])

    def refuse(self, changes, sentence):
        with self.assertRaises(uv.SettingsError) as caught:
            uv.apply(made_up_image(), changes)
        self.assertEqual(str(caught.exception), sentence)

    def test_refusals(self):
        self.assertTrue(issubclass(uv.SettingsError, ValueError))
        self.refuse({}, 'Choose at least one setting to change.')
        self.refuse(['beep'], 'Choose at least one setting to change.')
        self.refuse({'beep': True, 'nope': 1}, 'Unknown setting: nope.')
        self.refuse({'tot': '601 s'}, 'Choose a value for Transmit timeout from the list.')
        self.refuse({'squelch': 3}, 'Choose a value for Squelch level from the list.')
        self.refuse({'beep': 1}, 'Key beep must be on or off.')
        self.refuse({'power_on_line1': 'TOOLONG1'}, 'Power-on message line 1' + TEXT_SENTENCE)
        self.refuse({'power_on_line2': 'a~b'}, 'Power-on message line 2' + TEXT_SENTENCE)
        self.refuse({'power_on_line1': None}, 'Power-on message line 1' + TEXT_SENTENCE)

    def test_refusal_order(self):
        # Unknown keys come before value checks; values are checked in SETTINGS order.
        self.refuse({'squelch': 'x', 'nope': 1}, 'Unknown setting: nope.')
        self.refuse({'voice': 'French', 'squelch': '11'}, 'Choose a value for Squelch level from the list.')


if __name__ == '__main__':
    unittest.main()
