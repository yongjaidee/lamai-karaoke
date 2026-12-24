import unittest
from unittest.mock import patch
from server import mac_provider as provider


class RecordingIdentity(unittest.TestCase):
    def test_label_is_not_the_artist(self):
        for upload, title, artist in [('ม่านฟ้า - วงกระดาษ「Official MV」', 'ม่านฟ้า', 'วงกระดาษ'),
                                      ('Vento : Mar Azul [Official Audio]', 'Mar Azul', 'Vento'),
                                      ('East Lantern – 雨の朝 - Official MV', '雨の朝', 'East Lantern')]:
            with self.subTest(upload=upload):
                meta = dict(title=upload, channel='Not Artist Ltd', artist='', track='')
                pair = provider.recording(meta)
                self.assertEqual(set(pair[:2]), {title, artist})
                track = dict(trackId=9, trackName=title, artistName=artist,
                             collectionName='Album', trackTimeMillis=206000)
                with patch.object(provider.lookup, 'get', return_value='{}') as get:
                    provider.exact_lyrics([track], *pair[:2], 206, '', reversible=pair[2])
                    self.assertEqual(get.call_count, 1)
                    get.reset_mock()
                    provider.exact_lyrics([dict(track, artistName='Tribute')], *pair[:2], 206, '', reversible=pair[2])
                    get.assert_not_called()

    def test_versions_must_agree_with_the_structured_track(self):
        for suffix, track in [('(2025 Remix)', 'Niebla'), ('(Live)', 'Niebla (Acoustic)')]:
            meta = dict(title=f'Niebla {suffix} - Arco', track=track, artist='Arco')
            self.assertFalse(provider.recording(meta)[0])

    def test_different_vowel_marks_are_not_the_same_credit(self):
        track = dict(trackId=345, trackName='दिन', artistName='Arco',
                     collectionName='Album', trackTimeMillis=206000)
        with patch.object(provider.lookup, 'get', return_value='{}') as get:
            provider.exact_lyrics([track], 'दीन', 'Arco', 206, '')
            get.assert_not_called()

    def test_no_guessing_for_conflicting_or_ambiguous_metadata(self):
        self.assertFalse(provider.recording(dict(title='X - Y', artist='X'))[2])
        self.assertFalse(provider.recording(dict(title='X - Y', channel='Y - Topic'))[2])
        self.assertFalse(provider.recording(dict(title='X - Y', artist='Z'))[0])
        self.assertFalse(provider.recording(dict(title='X - Y - Live', channel='Label'))[0])
        self.assertEqual(provider.recording(dict(title='X - Y', artist='Z', track='A')), ('A', 'Z', False))
        self.assertFalse(provider.recording(dict(title='Blue Moon - Live', channel='Label'))[0])
        self.assertFalse(provider.recording(dict(title='Blue Moon (Live) - Luna', track='Blue Moon', artist='Luna'))[0])
