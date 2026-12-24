import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from server import app

ROOT = Path(__file__).resolve().parents[1]
VID = 'test1234567'
META = dict(title='กี่ฤดู (Heart Is Home) - Earth Patravee [Official MV]',
            channel='EarthPatravee', duration=256, artist='', track='')
LINES = ['ท้องฟ้าสีคราม', 'สายลมพัดผ่าน', 'ปลายทางคือบ้าน', 'ใต้แสงตะวัน']


def request(local=True):
    host = 'localhost' if local else '192.168.1.20'
    return app.Request(dict(type='http', scheme='http', method='GET', path=f'/api/songs/{VID}/lyrics',
                            client=('127.0.0.1' if local else '192.168.1.21', 4000),
                            headers=[(b'host', f'{host}:8765'.encode()), (b'sec-fetch-site', b'same-origin')]))


class MacFallback(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.song = self.root / 'library' / VID
        self.song.mkdir(parents=True)
        self.cache = self.song / 'lyrics.json'
        app.write_meta(self.song, META)
        self.enterContext(patch.object(app, 'LIBRARY', self.song.parent))
        self.enterContext(patch.object(app, 'ROOT', self.root))
        self.enterContext(patch.dict(os.environ, LAMAI_MAC_HELPER='local'))
        self.search = self.enterContext(patch.object(app.lookup, 'search', return_value=([], [])))

    def test_catalog_fallback_uses_only_exact_release(self):
        catalog = dict(trackName='กี่ฤดู (Heart is Home)', artistName='Earth Patravee',
                       trackId=6778062919, collectionName='Album A', trackTimeMillis=255500)
        row = dict(id=81, trackName=catalog['trackName'], artistName=catalog['artistName'],
                   albumName='Album A', duration=256, plainLyrics='\n'.join(LINES))
        wrong = dict(catalog, artistName='Another artist')
        def output(*rows):
            return subprocess.CompletedProcess([], 0, json.dumps({'results': rows}).encode())
        with patch.dict(os.environ, LAMAI_MAC_HELPER='1'), patch('subprocess.run') as run, \
                patch.object(app.lookup, 'get', return_value=json.dumps(row)) as get:
            for rows in [[wrong], [dict(catalog, trackTimeMillis=150000)],
                         [catalog, dict(catalog, collectionName='Album B', trackId=111)]]:
                run.return_value = output(*rows)
                self.assertFalse(app.lyrics_request(VID, request())['found'])
                get.assert_not_called()
            run.return_value = output(wrong, catalog)
            result = app.lyrics_request(VID, request())
            self.assertEqual(result.get('source'), 'LRCLIB')
            self.assertEqual(result['plain'], row['plainLyrics'])
            self.assertEqual(result['id'], 81)
            self.assertIn('album_name=Album+A', get.call_args.args[0])
            self.assertIn('กี่ฤดู (Heart Is Home) Earth Patravee', json.loads(run.call_args.kwargs['input'])['term'])

    def test_pinned_recording_with_longer_video_still_checks_identity(self):
        pin = dict(id='6778062919', title='กี่ฤดู (Heart is Home)', artist='Earth Patravee')
        app.write_meta(self.song, dict(META, shazam=pin))
        track = dict(trackId=int(pin['id']), trackName=pin['title'], artistName=pin['artist'],
                     collectionName='Album A', trackTimeMillis=228113)
        row = dict(id=9, trackName=pin['title'], artistName=pin['artist'], albumName='Album A',
                   duration=228, syncedLyrics='[00:04.00]fixture')
        with patch.dict(os.environ, LAMAI_MAC_HELPER='1'), patch('subprocess.run') as run, \
                patch.object(app.lookup, 'get') as get:
            for fields in [dict(trackId=111), dict(artistName='Wrong')]:
                run.return_value = subprocess.CompletedProcess([], 0, json.dumps({'results': [dict(track, **fields)]}).encode())
                self.assertFalse(app.lyrics_request(VID, request())['found'])
                get.assert_not_called()
            self.assertEqual(json.loads(run.call_args.kwargs['input'])['pin'], pin['id'])
            run.return_value = subprocess.CompletedProcess([], 0, json.dumps({'results': [track]}).encode())
            for fields in [dict(albumName='B'), dict(artistName='Wrong'), dict(duration=330), dict(syncedLyrics='')]:
                get.return_value = json.dumps(dict(row, **fields))
                self.assertFalse(app.lyrics_request(VID, request())['found'])
                self.assertFalse(self.cache.exists())
            get.return_value = json.dumps(row)
            self.assertEqual(app.lyrics_request(VID, request()).get('lrc'), row['syncedLyrics'])

    def test_no_extra_lookup_for_primary_or_manual_search(self):
        row = dict(id=3, trackName='Track', artistName='Artist', plainLyrics='fixture')
        with patch('subprocess.run') as run:
            self.assertFalse(app.lyrics_request(VID, request(), q='explicit')['found'])
            self.search.return_value = ([(row, True)], [])
            self.assertEqual(app.lyrics_request(VID, request())['id'], 3)
            run.assert_not_called()

    def test_helper_failure_and_late_reply(self):
        with patch('subprocess.run', side_effect=subprocess.TimeoutExpired('helper', 9)):
            self.assertFalse(app.lyrics_request(VID, request())['found'])
            self.assertFalse(self.cache.exists())
        def reply(*args, **kwargs):
            app.save_lyrics(self.cache, dict(source='Manual', plain='new choice', found=True))
            return subprocess.CompletedProcess([], 0, b'{"local":"late response"}')
        with patch('subprocess.run', side_effect=reply):
            self.assertEqual(app.lyrics_request(VID, request())['source'], 'Manual')
            self.assertEqual(json.loads(self.cache.read_text())['plain'], 'new choice')

    @skipUnless(sys.platform == 'darwin' and shutil.which('swiftc'), 'macOS Swift required')
    def test_native_local_miss_aligns_and_reloads(self):
        native = self.root / 'mac/build/LamaiProvider'
        native.parent.mkdir(parents=True)
        source = ROOT / 'mac/LamaiProvider.swift'
        self.assertTrue(source.is_file(), 'standalone Swift provider missing')
        subprocess.run(['swiftc', '-parse-as-library', str(source), '-o', str(native)], check=True)
        folder = self.song.parent / 'lyrics'
        folder.mkdir()
        text = '\n'.join(LINES)
        (folder / f'{VID}.txt').write_text(text)
        words = [dict(w=line, s=i * 6 + 2, e=i * 6 + 5) for i, line in enumerate(LINES)]
        (self.song / 'transcript.json').write_text(json.dumps(dict(words=words)))
        self.assertFalse(app.lyrics_request(VID, request=request(False))['found'])
        result = app.lyrics_request(VID, request=request())
        self.assertEqual(result.get('source'), 'Local')
        self.assertEqual(result['plain'], text)
        self.assertEqual(app.lyrics_sync(VID)['state'], 'done')
        native.unlink()
        saved = app.lyrics_request(VID, request=request())
        self.assertEqual(saved['source'], 'Local')
        self.assertEqual(len(saved['aligned']['starts']), len(LINES))

    @skipUnless(sys.platform == 'darwin' and shutil.which('swiftc'), 'macOS Swift required')
    def test_native_shazam_command_validates_and_reads_id(self):
        # Compile the REAL sources under -D LAMAI_SEARCH exactly as start.sh
        # does (LamaiKaraoke.swift staged as main.swift beside LamaiProvider.swift)
        # and exercise the id/lyrics branch of it.
        staging = self.root / 'staging'
        staging.mkdir()
        (staging / 'main.swift').write_text((ROOT / 'mac/LamaiKaraoke.swift').read_text())
        (staging / 'LamaiProvider.swift').write_text((ROOT / 'mac/LamaiProvider.swift').read_text())
        helper = self.root / 'mac/build/LamaiSearch'
        helper.parent.mkdir(parents=True)
        subprocess.run(['swiftc', '-O', '-swift-version', '5', '-D', 'LAMAI_SEARCH',
                        '-framework', 'Cocoa', '-framework', 'WebKit', '-framework', 'ServiceManagement',
                        str(staging / 'main.swift'), str(staging / 'LamaiProvider.swift'),
                        '-o', str(helper)], check=True)
        folder = self.root / 'library' / 'lyrics'
        folder.mkdir(parents=True)
        text = '\ufeff' + '\n'.join(LINES)  # BOM must be stripped on the way out
        (folder / 'shazam-785.txt').write_text(text)

        def run(payload):
            proc = subprocess.run([str(helper)], input=json.dumps(payload).encode(),
                                  cwd=self.root / 'library', stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, check=True)
            return json.loads(proc.stdout or b'{}')

        self.assertEqual(run(dict(id='785')), {'local': '\n'.join(LINES)})
        self.assertEqual(run(dict(id='786')), {})    # missing file -> empty
        # fail closed on invalid command payloads (exit 2 = bad command)
        for payload in [{}, dict(id='7x'), dict(id='1' * 17), dict(id='785', query='x'), dict(id='')]:
            proc = subprocess.run([str(helper)], input=json.dumps(payload).encode(),
                                  cwd=self.root / 'library', stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL)
            self.assertEqual(proc.returncode, 2, payload)
            self.assertEqual(proc.stdout, b'', payload)

    @skipUnless(sys.platform == 'darwin' and shutil.which('swiftc'), 'macOS Swift required')
    def test_id_file_prefer_helper_then_python_fallback(self):
        # app.shazam_request with id: the built LamaiSearch helper supplies the
        # text when present; the Python reader is the fallback when absent.
        helper = self.root / 'mac/build/LamaiSearch'
        helper.parent.mkdir(parents=True)
        helper.write_text('#!/bin/sh\n')  # stand-in binary: exists() gate only
        folder = self.root / 'library' / 'lyrics'
        folder.mkdir(parents=True)
        text = '\n'.join(LINES)
        (folder / 'shazam-785.txt').write_text(text)
        with patch('subprocess.run') as run:
            run.return_value = subprocess.CompletedProcess([], 0, json.dumps({'local': text}).encode())
            self.assertEqual(app.mac_provider.shazam_id_file(self.root, '785'), text)
            self.assertEqual(json.loads(run.call_args.kwargs['input']), {'id': '785'})
            self.assertEqual(run.call_args.kwargs['cwd'], self.root / 'library')
            # timeout while the helper still exists: None, and the mock ran
            run.reset_mock()
            run.side_effect = subprocess.TimeoutExpired('helper', 9)
            self.assertEqual(app.mac_provider.shazam_id_file(self.root, '785'), None)
            run.assert_called_once()
        # helper missing -> Python fallback; id validation fail-closed
        helper.unlink()
        self.assertEqual(app.mac_provider.shazam_id_file(self.root, '785'), None)
        self.assertEqual(app.mac_provider.shazam_id_file(self.root, '../x'), None)
        self.assertEqual(app.mac_provider.shazam_id_file(self.root, '1' * 17), None)
