import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from server import app, lyric_search as search

META = {"title": "เพลงตัวอย่าง (Sample)- Body Slam feat. แขก【Official MV】", "duration": 300}
LINES = ["ท้องฟ้าสีคราม", "สายลมพัดผ่าน", "ปลายทางคือบ้าน", "ใต้แสงตะวัน"]
WORDS = [{"s": n*6 + 2, "e": n*6 + 5, "w": text} for n, text in enumerate(LINES)]
ROW = {"trackName": "เพลงตัวอย่าง", "artistName": "บอดี้สแลม", "duration": 250,
       "id": 1, "plainLyrics": "\n".join(LINES)}


class TestLyrics(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.vid = "test1234567"
        self.path = Path(folder.name) / self.vid
        self.path.mkdir()
        self.cache = self.path / "lyrics.json"
        self.enterContext(patch.object(app, "LIBRARY", self.path.parent))
        self.lr = self.enterContext(patch.object(search, "lrclib", return_value=[]))
        self.sz = self.enterContext(patch.object(search, "catalog", return_value=[]))
        app.write_meta(self.path, META)

    def words(self):
        (self.path / "transcript.json").write_text(json.dumps({"words": WORDS}))

    def test_rank_title_artist_over_duration(self):
        self.lr.return_value = [dict(ROW, id=2, trackName="อีกเพลง", duration=300), ROW]
        self.assertEqual(search.parts(META), ["เพลงตัวอย่าง", "Body Slam"])
        self.assertEqual(app.lyrics(self.vid)["id"], 1)
        self.assertEqual(len(app.lyrics_candidates(self.vid)["items"]), 2)

    def test_misses_retry_and_provider_failure(self):
        self.cache.write_text('{"found":false}')
        self.lr.side_effect = TimeoutError()
        self.assertIn("LRCLIB", app.lyrics(self.vid)["errors"])
        self.lr.side_effect = None
        self.lr.return_value = [dict(ROW, trackName="อีกเพลง", duration=300)]
        self.assertFalse(app.lyrics(self.vid)["found"])
        self.lr.return_value = [ROW]
        self.assertTrue(app.lyrics(self.vid)["found"])

    def test_siamzone_manual_and_automatic(self):
        self.sz.return_value = [dict(ROW, id="sz:12", plainLyrics="")]
        page = ('<meta property="og:title" content="เนื้อเพลง เพลงตัวอย่าง - บอดี้สแลม">'
                '<ins id="cf_async_1"></ins><div>first<br />second &amp; more</div>')
        with patch.object(search, "get", return_value=page) as get:
            self.assertEqual(app.lyrics(self.vid)["plain"], "first\nsecond & more")
            self.assertEqual(app.lyrics_candidates(self.vid, search.SIAM + "12")["items"][0]["id"], "sz:12")
            self.assertEqual(app.lyrics(self.vid, id="sz:12")["source"], "Siamzone")
            get.assert_called_with(search.SIAM + "12")
            with self.assertRaises(ValueError):
                search.fetch("sz:../12")

    def test_plain_uses_actual_vocal_anchors(self):
        self.lr.return_value = [ROW]
        self.assertTrue(app.lyrics(self.vid)["plain"])
        self.assertEqual(app.lyrics_sync(self.vid)["state"], "waiting")
        self.words()
        result = app.lyrics_sync(self.vid)["lyrics"]
        self.assertEqual(result["source"], "LRCLIB")
        self.assertEqual(len(app.parse_lrc(result["lrc"])), 4)
        self.assertAlmostEqual(result["aligned"]["starts"][1], 8, delta=.5)
        self.assertEqual(app.lyrics_sync(self.vid)["state"], "done")

    def test_transcript_fallback_is_not_cached_as_match(self):
        self.words()
        result = app.lyrics_sync(self.vid, fallback=True)["lyrics"]
        self.assertEqual(result["source"], "Whisper")
        self.assertEqual(result["aligned"]["wordTiming"][0][0][:2], [2, 5])
        self.assertEqual(app.parse_lrc(result["lrc"])[0], (2, LINES[0]))
        self.assertFalse(self.cache.exists())

    def test_cached_selection_and_offset_survive(self):
        self.cache.write_text(json.dumps({"found": True, "lrc": "[00:01]test", "offset": 2}))
        self.assertEqual(app.lyrics(self.vid)["offset"], 2)
        self.lr.assert_not_called()
        self.sz.assert_not_called()

    def test_transcript_changes_ranking(self):
        self.words()
        self.lr.return_value = [dict(ROW, id=2, duration=300, plainLyrics="other words " * 10), ROW]
        self.assertEqual(app.lyrics(self.vid)["id"], 1)

    def test_retry_after_first_transcription(self):
        self.lr.return_value = [dict(ROW, artistName="Unknown", trackName="Different")]
        self.assertTrue(app.lyrics(self.vid)["retryWithVocals"])
        self.words()
        self.assertEqual(app.lyrics(self.vid)["id"], 1)

    def test_manual_results_include_alternative_source(self):
        self.lr.return_value = [dict(ROW, id=i, duration=300) for i in range(1, 16)]
        self.sz.return_value = [dict(ROW, id="sz:5", duration=0, plainLyrics="")]
        rows = app.lyrics_candidates(self.vid)["items"]
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[-1]["source"], "Siamzone")

    def test_wrong_plain_lyrics_fall_back_to_transcript(self):
        self.words()
        self.lr.return_value = [dict(ROW, plainLyrics="bad match\n" * 12)]
        app.lyrics(self.vid)
        self.assertEqual(app.lyrics_sync(self.vid)["lyrics"]["source"], "Whisper")

    def test_manual_import_aligns_and_retains_source(self):
        self.words()
        body = app.PastedLyrics(text="\n".join(LINES))
        app.import_lyrics(self.vid, body)
        self.assertEqual(app.lyrics_sync(self.vid)["state"], "done")
        saved = app.lyrics(self.vid)
        self.assertEqual(saved["source"], "Manual")
        self.assertEqual(len(app.parse_lrc(saved["lrc"])), len(LINES))
        self.lr.assert_not_called()
        self.sz.assert_not_called()

    def test_invalid_import_preserves_previous_lyrics(self):
        app.import_lyrics(self.vid, app.PastedLyrics(text="[00:01]original"))
        for text in ["https://example.com/lyrics", "  "]:
            with self.assertRaises(app.HTTPException):
                app.import_lyrics(self.vid, app.PastedLyrics(text=text))
        self.assertEqual(app.lyrics(self.vid)["lrc"], "[00:01]original")

    def test_unmatched_pasted_text_stays_visible(self):
        self.words()
        app.import_lyrics(self.vid, app.PastedLyrics(text="my own text"))
        self.assertEqual(app.lyrics_sync(self.vid)["state"], "unaligned")
        self.assertEqual(app.lyrics(self.vid)["plain"], "my own text")

    def test_timed_provider_uses_whisper_despite_different_edit(self):
        self.words()
        lrc = search.timed_text(zip([15, 25, 35, 45], LINES))
        self.lr.return_value = [dict(ROW, syncedLyrics=lrc)]
        self.assertEqual(app.lyrics(self.vid)["source"], "LRCLIB")
        app.lyrics_offset(self.vid, app.Offset(offset=0.5))
        result = app.lyrics_sync(self.vid)
        self.assertEqual(result["starts"], [2, 8, 14, 20])
        self.assertEqual(result["ends"], [5, 11, 17, 23])
        self.assertTrue(all(result["wordTiming"]))
        with patch.object(app, "sync_lines", side_effect=AssertionError):
            self.assertEqual(app.lyrics_sync(self.vid), result)
        saved = app.lyrics(self.vid)
        self.assertEqual(saved["lrc"], lrc)
        self.assertEqual(saved["offset"], 0.5)

    def test_word_timing_preserves_pause_and_upgrades_old_alignment(self):
        words = [{"s": 2, "e": 3, "w": "first"}, {"s": 5, "e": 6, "w": "word"},
                 {"s": 7, "e": 9, "w": "next line"}]
        (self.path / "transcript.json").write_text(json.dumps({"words": words}))
        for source in ["Siamzone", "LRCLIB", "Manual"]:
            with self.subTest(source=source):
                app.save_lyrics(self.cache, {"source": source, "lrc": "[00:00]first word\n[00:02]next line",
                                            "aligned": {"starts": [0, 2]}})
                result = app.lyrics_sync(self.vid)
                self.assertEqual(result["wordTiming"][0], [[2, 3, 0, 5], [5, 6, 5, 9]])
                self.assertEqual(result["starts"], [2, 7])
                self.assertEqual(app.lyrics(self.vid)["source"], source)

    def test_mismatched_timed_lyrics_keep_original_clock(self):
        self.words()
        lrc = "[00:08]these words\n[00:12]are unrelated"
        app.import_lyrics(self.vid, app.PastedLyrics(text=lrc))
        self.assertIsNone(app.lyrics_sync(self.vid)["starts"])
        self.assertEqual(app.lyrics(self.vid)["lrc"], lrc)

    def test_transcript_refresh_updates_previously_aligned_plain_lyrics(self):
        self.words()
        app.import_lyrics(self.vid, app.PastedLyrics(text="\n".join(LINES)))
        first = app.lyrics_sync(self.vid)["lyrics"]
        self.assertTrue(first["aligned"]["wordTiming"])
        path = self.path / "transcript.json"
        path.write_text(json.dumps({"words": [dict(w, s=w["s"]+3, e=w["e"]+3) for w in WORDS]}))
        os.utime(path, (100, 100))
        self.assertEqual(app.lyrics_sync(self.vid)["starts"][0], 5)

    def test_discard_isolated_match_across_long_break(self):
        words = [{"s": 2, "e": 3, "w": "firstword"}, {"s": 40, "e": 41, "w": "x"},
                 {"s": 45, "e": 46, "w": "anotherline"}]
        result = app.sync_lines([(0, "firstword x"), (5, "anotherline")], words)
        self.assertEqual(result["ends"], [3, 46])
        self.assertEqual(len(result["wordTiming"][0]), 1)
