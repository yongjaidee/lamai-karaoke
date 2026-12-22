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

    def test_title_language_ignores_video_labels_and_translation(self):
        app.write_meta(self.d, {"title": "บอกกันได้ไหม (Love Language) - Earth Patravee [Official Visualizer]"})
        self.assertEqual(Engine._guess_lang(self.d), "th")

    def test_clean_paste_replaces_running_job_and_ignores_late_result(self):
        app.write_meta(self.d, {"title": "English title"})
        old = self.job
        old.lang, old.state, old.pos = "en", "running", 54
        text = ("ท้องฟ้าสีคราม\nสายลมพัดผ่าน\nYou might also like\nSong A\nArtist A\n"
                "Song B\nArtist B\nSong C\nArtist C\n[Pre-Chorus]\nปลายทางคือบ้าน")
        with patch("server.engine.WHISPER_MODEL", "test"):
            data = app.import_lyrics(self.vid, app.PastedLyrics(text=text))
        self.assertEqual(data["originalPaste"], text)
        self.assertEqual(data["plain"], "ท้องฟ้าสีคราม\nสายลมพัดผ่าน\n[Pre-Chorus]\nปลายทางคือบ้าน")
        new = self.engine.tx[self.vid]
        self.assertEqual((new.lang, new.pos, new.words), ("th", 0, []))
        with patch.object(self.engine, "_tx_audio", return_value=np.zeros(24 * TX_SR)):
            self.engine._tx_step(old)
        self.assertFalse((self.d / "transcript.json").exists())
        self.assertIs(self.engine.tx[self.vid], new)

    def test_cached_language_mismatch_requeues_only_once(self):
        app.write_meta(self.d, {"title": "Test", "complete": True, "n_chunks": 8})
        self.engine.tx.clear()
        self.song.stage = "done"
        transcript = self.d / "transcript.json"
        transcript.write_text('{"lang":"en","words":[]}')
        body = app.PastedLyrics(text="[00:03]ท้องฟ้าสีคราม\n[00:06]สายลมพัดผ่าน")
        with patch("server.engine.WHISPER_MODEL", "test"):
            app.import_lyrics(self.vid, body)
            self.assertFalse(transcript.exists())
            self.assertTrue((self.d / "transcript.previous.json").exists())
            job = self.engine.tx[self.vid]
            self.assertEqual(job.lang, "th")
            self.assertEqual(app.lyrics_sync(self.vid)["state"], "queued")
            app.import_lyrics(self.vid, body)
            self.assertIs(self.engine.tx[self.vid], job)
            job.state = "done"
            transcript.write_text('{"lang":"th","words":[]}')
            app.import_lyrics(self.vid, body)
            self.assertTrue(transcript.exists())
            self.assertIs(self.engine.tx[self.vid], job)

    def test_unclear_recommendation_boundary_preserves_paste(self):
        for text in ("You might also like\nthis line\nand the next",
                     "You might also like\n[00:03]still singing\n[00:05]now",
                     "You might also like\na\nb\nc\nd\ne\nf\ng\n[Verse 2]"):
            self.assertEqual(app.clean_pasted_lyrics(text), text)

    def test_vocals_override_english_title_before_first_decode(self):
        app.write_meta(self.d, {"title": "Love Language - Official Visualizer"})
        self.assertEqual(self.engine._guess_lang(self.d), "en")
        self.assertTrue(self.engine._check_language(self.job, {"th": .94, "en": .03}))
        self.assertEqual(self.job.lang, "th")
        self.assertFalse(self.job.language_confirmed)
        self.assertTrue(self.engine._check_language(self.job, {"th": .91, "en": .05}))
        self.assertTrue(self.job.language_confirmed)

    def test_title_only_breaks_a_close_audio_score(self):
        app.write_meta(self.d, {"title": "เพลงตัวอย่าง"})
        self.engine._check_language(self.job, {"en": .44, "th": .41})
        self.assertEqual(self.job.lang, "th")
        self.assertTrue(self.engine._check_language(self.job, {"th": .91}))
        self.assertTrue(self.engine._check_language(self.job, {"th": .88}))
        self.assertTrue(self.job.language_confirmed)

    def test_misleading_intro_corrected_without_carrying_old_words(self):
        self.engine._check_language(self.job, {"fr": .71, "en": .20})
        self.job.words.append({"w": "intro", "s": 2, "e": 3})
        self.job.pos = 27
        self.assertTrue(self.engine._check_language(self.job, {"en": .89, "fr": .08}))
        self.assertFalse(self.engine._check_language(self.job, {"en": .63, "fr": .03}))
        new = self.engine.tx[self.vid]
        self.assertEqual((new.pos, new.words, new.lang), (0, [], "en"))
        self.assertTrue(new.language_confirmed)

    def test_silent_intro_casts_no_language_vote(self):
        with patch.object(self.engine, "_tx_audio", return_value=np.zeros(30 * TX_SR)), \
             patch.object(self.engine, "_language_scores") as scores:
            self.engine._tx_step(self.job)
        scores.assert_not_called()
        self.assertIsNone(self.job.lang)
        self.assertFalse(self.job.language_votes)
