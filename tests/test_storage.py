import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi import HTTPException

from server import app


class TestStorage(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.root = root
        self.engine = Mock(active=None, songs={}, tx={})
        self.engine.get.side_effect = self.engine.songs.get
        self.enterContext(patch.multiple(app, LIBRARY=root, USER_F=root / "user.json",
                                         SETTINGS_F=root / "settings.json", engine=self.engine,
                                         video_jobs={}, in_use={}, DEFAULT_MAX_GB=.001))
        self.enterContext(patch.object(app, "model_info", return_value={}))

    def song(self, index, size=800_000):
        d = self.root / f"{index:011d}"
        (d / "chunks").mkdir(parents=True)
        app.write_meta(d, {"id": d.name, "title": "Sample", "complete": True})
        (d / "lyrics.json").write_text('{"lrc":"[00:02]sample","offset":1.5,"shift":2}')
        (d / "transcript.json").write_text('{"words":[]}')
        (d / "chunks" / "000_vocals.flac").write_bytes(bytes(size))
        (d / ".played").touch()
        os.utime(d / ".played", (index, index))
        return d

    def test_legacy_favorites_do_not_spend_cache_budget(self):
        favorite = self.song(1, 2_000_000)
        regular = self.song(2)
        app.write_user({"fav": {favorite.name: 1}})
        self.assertEqual(app.enforce_limit(), [])
        self.assertTrue((favorite / ".favorite").exists())
        data = app.library()
        self.assertEqual(data["cache_mb"], .8)
        self.assertEqual(data["favorite_mb"], 2)
        self.assertEqual(len(data["songs"]), 2)
        self.assertTrue(app.read_meta(regular)["complete"])

    def test_protection_survives_corrupt_index_and_blocks_delete(self):
        d = self.song(1, 2_000_000)
        app.set_fav(d.name, app.Fav(on=True))
        app.USER_F.write_text("{broken")
        self.assertTrue(app.library()["songs"][0]["fav"])
        self.assertEqual(app.enforce_limit(), [])
        with self.assertRaises(HTTPException) as exc:
            app.delete_song(d.name)
        self.assertEqual(exc.exception.status_code, 409)
        self.assertEqual(app.media_size(d), 2_000_000)
        app.set_fav(d.name, app.Fav(on=False))
        self.assertFalse((d / ".favorite").exists())
        self.assertEqual(app.media_size(d), 0)
        self.assertTrue((d / "lyrics.json").exists())
        app.delete_song(d.name)
        self.assertFalse(d.exists())

    def test_only_oldest_media_is_removed_and_saved_lyrics_are_reused(self):
        old = self.song(1)
        new = self.song(2)
        (old / "video.mp4").write_bytes(b"video")
        (old / "notes.txt").write_text("keep")
        self.assertEqual(app.enforce_limit(), [old.name])
        self.assertFalse(app.read_meta(old)["complete"])
        self.assertEqual(app.media_size(old), 0)
        self.assertTrue((old / "transcript.json").exists())
        self.assertEqual((old / "notes.txt").read_text(), "keep")
        self.assertEqual(app.lyrics(old.name)["offset"], 1.5)
        self.assertEqual([s["id"] for s in app.library()["songs"]], [new.name])
        self.assertEqual(app.enforce_limit(), [])
        self.engine.register.side_effect = lambda song, *, activate=True: None
        with patch.object(app.threading, "Thread") as thread:
            app.song_state(old.name)
            thread.return_value.start.assert_called_once()

    def test_active_and_processing_songs_are_exempt(self):
        a, b, c, d, e = [self.song(n) for n in range(5)]
        self.engine.active = a.name
        self.engine.songs[b.name] = SimpleNamespace(stage="separating")
        self.engine.tx[c.name] = SimpleNamespace(state="running")
        app.video_jobs[d.name] = {"state": "downloading"}
        app.in_use[e.name] = app.time.time()
        self.assertEqual(app.enforce_limit(), [])

    def test_unlimited_cache_and_manual_delete(self):
        app.SETTINGS_F.write_text(json.dumps({"max_gb": 0}))
        d = self.song(1, 2_000_000)
        app.set_fav(d.name, app.Fav(on=True))
        app.set_fav(d.name, app.Fav(on=False))
        self.assertEqual(app.media_size(d), 2_000_000)
        app.delete_song(d.name)
        self.assertFalse(d.exists())
