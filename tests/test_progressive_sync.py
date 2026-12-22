import json
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from server import app
from server.engine import Engine, Song, Transcribe, TX_SR


class ProgressiveSync(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.vid = "abcdefghijk"
        self.d = self.root / self.vid
        self.d.mkdir()
        self.cache = self.d / "lyrics.json"
        # Exercise scheduling without loading either GPU model.
        engine = self.engine = Engine.__new__(Engine)
        engine.cv = threading.Condition()
        engine.songs = {}
        self.song = Song(self.vid, self.d, stage="separating", n_chunks=8)
        engine.register(self.song)
        self.job = Transcribe(self.vid, self.d, 8)
        engine.tx = {self.vid: self.job}
        self.enterContext(patch.multiple(app, LIBRARY=self.root, engine=engine))

    def test_buffer_and_seek_gaps_block_incomplete_windows(self):
        self.song.done = {0, 2, 3}
        self.assertIsNone(self.engine._pick_tx())
        self.song.done.add(1)
        self.assertIs(self.engine._pick_tx(), self.job)
        self.job.pos = 27
        self.assertEqual(list(self.engine._tx_chunks(self.job)), [2, 3, 4, 5])
        self.song.done.update([4, 5])
        self.song.want = 5
        self.assertIsNone(self.engine._pick_tx())
        self.song.done.add(6)
        self.assertIs(self.engine._pick_tx(), self.job)

    def test_prefetch_does_not_take_priority(self):
        self.song.done = {0, 1, 2}
        other = Song("12345678901", self.d, stage="done")
        self.engine.register(other, activate=False)
        self.engine.tx[other.vid] = Transcribe(other.vid, self.d, 8)
        self.assertIs(self.engine._pick_tx(), self.job)

    def test_final_file_only_after_last_window(self):
        self.song.done = set(range(8))
        with patch.object(self.engine, "_tx_audio", side_effect=[
                np.zeros(sec * TX_SR, np.float32) for sec in (30, 30, 24)]), \
             patch.object(self.engine, "_unload_whisper"):
            for pos in (27, 54, 78):
                self.engine._tx_step(self.job)
                self.assertEqual(self.job.pos, pos)
                self.assertEqual((self.d / "transcript.json").exists(), pos == 78)
            self.assertEqual(self.job.state, "done")

    def test_early_timing_does_not_overwrite_lrc(self):
        lyr = {"source": "LRCLIB", "lrc": "[00:10]first word\n[00:15]next line\n[00:25]future words"}
        app.save_lyrics(self.cache, lyr)
        self.job.state = "running"
        self.job.pos = 27
        self.job.words = [{"w": "first word", "s": 2, "e": 4}, {"w": "next line", "s": 7, "e": 9}]
        result = app.lyrics_sync(self.vid)
        self.assertEqual(result["preview"]["aligned"]["starts"], [2, 7, 17])
        self.assertNotIn("preview", app.lyrics_sync(self.vid, since=result["revision"]))
        self.assertEqual(json.loads(self.cache.read_text()), lyr)
        (self.d / "transcript.json").write_text(json.dumps({"words": self.job.words + [
            {"w": "future words", "s": 21, "e": 24}]}))
        self.assertEqual(app.lyrics_sync(self.vid, since=2)["starts"], [2, 7, 21])

    def test_preview_for_plain_and_transcribed_words(self):
        words = [{"w": "ท้องฟ้าสีคราม", "s": 1, "e": 3}, {"w": "สายลมพัดผ่าน", "s": 6, "e": 9}]
        preview = app.preview_sync({"source": "Manual", "plain": "ท้องฟ้าสีคราม\nสายลมพัดผ่าน\nยังไม่ได้ร้อง"}, words)
        self.assertEqual(preview["tail"], ["ยังไม่ได้ร้อง"])
        self.assertEqual(preview["aligned"]["starts"], [1, 6])
        self.assertEqual(app.preview_sync({}, words)["source"], "Whisper")
        self.assertIsNone(app.preview_sync({"plain": "these are unrelated words"}, words))
