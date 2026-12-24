import json
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from server import app, mac_provider

VID = 'test1234567'
ROW = {'title':'Cloud Test', 'artist':'Luna', 'url':'https://www.shazam.com/song/785/example'}


class BrowserShazam(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.dir = self.root / 'library' / VID
        self.dir.mkdir(parents=True)
        self.enterContext(patch.object(app, 'ROOT', self.root))
        self.enterContext(patch.object(app, 'LIBRARY', self.dir.parent))
        app.write_meta(self.dir, dict(title='Cloud Test - Luna'))
        self.enterContext(patch.dict(os.environ, LAMAI_MAC_HELPER='1', LAMAI_SHAZAM_SEARCH='1'))
        self.run_helper = self.enterContext(patch('subprocess.run'))

    def lookup(self, local=True, site='same-origin', **fields):
        req = app.Request(dict(type='http',scheme='http',method='POST',path='/',
                          client=('127.0.0.1' if local else '192.168.0.10',4321),
                          headers=[(b'host',b'localhost:8765'),(b'origin',b'http://localhost:8765'),
                                   (b'sec-fetch-site',site.encode())]))
        return app.shazam_request(VID, app.ShazamLookup(**fields), req)

    def test_search_is_metadata_only(self):
        self.run_helper.return_value = subprocess.CompletedProcess([],0,json.dumps({'ok':True,'results':[
            dict(ROW,text='not metadata'),dict(ROW,url='https://example.com/song/1/name'),
            dict(ROW,url='https://www.shazam.com/song/785/dup'),{},None]}).encode())
        reply = self.lookup(query='Cloud Test Luna')
        self.assertEqual(reply,{'ok':True,'results':[dict(ROW,id='785',local=False)]})
        self.assertEqual(json.loads(self.run_helper.call_args.kwargs['input']), {'query':'Cloud Test Luna'})
        self.assertFalse((self.dir/'lyrics.json').exists())

    def test_local_recording_file_is_read_only_and_cannot_follow_links(self):
        folder = self.dir.parent / 'lyrics'; folder.mkdir()
        path = folder / 'shazam-785.txt'
        path.symlink_to(self.dir/'meta.json')
        self.assertFalse(self.lookup(id='785')['ok']); path.unlink()
        path.write_text('local fixture')
        self.assertEqual(self.lookup(id='785'), {'ok':True,'id':'785','text':'local fixture'})
        self.assertFalse(self.lookup(id='784')['ok'])
        self.assertFalse((self.dir/'lyrics.json').exists()); self.run_helper.assert_not_called()

    def test_local_only_validation_and_failure(self):
        for args in [dict(local=False),dict(site='cross-site')]:
            with self.assertRaises(app.HTTPException) as ex: self.lookup(query='Cloud', **args)
            self.assertEqual(ex.exception.status_code,403)
        for args in [dict(id='../test'),dict(query='a'*121),dict(id='123',query='Cloud'),{},dict(query='   ')]:
            with self.assertRaises((ValueError,app.HTTPException)): self.lookup(**args)
        with patch.dict(os.environ, LAMAI_MAC_HELPER='local'):
            with self.assertRaises(app.HTTPException): self.lookup(query='Cloud')
        self.run_helper.assert_not_called()
        self.run_helper.side_effect = subprocess.TimeoutExpired('helper',22)
        self.assertFalse(self.lookup(query='Cloud')['ok'])
        self.assertFalse((self.dir/'lyrics.json').exists())
