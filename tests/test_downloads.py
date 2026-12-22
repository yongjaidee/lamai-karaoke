from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch

from yt_dlp.utils import DownloadError

from server import app


class AudioDownloads(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.song = app.Song("abcdefghijk", self.root)
        self.sleep = self.enterContext(patch.object(app.time, "sleep"))
        self.ydl = self.enterContext(patch("yt_dlp.YoutubeDL"))
        self.client = self.ydl.return_value.__enter__.return_value
        self.attach = self.enterContext(patch.object(app.engine, "attach_audio"))

    def test_403_reextracts_and_reports_progress(self):
        attempts = []

        def extract(url, download):
            status = app.status_dict(self.song)
            attempts.append((status["stage"], status["download_attempt"], status["download_limit"]))
            if len(attempts) == 1:
                raise DownloadError("unable to download video data: HTTP Error 403: Forbidden")
            return {"title": "Test song"}

        self.client.extract_info.side_effect = extract
        self.client.prepare_filename.return_value = "sample.webm"

        def convert(args, **kwargs):
            Path(args[-1]).write_bytes(b"audio")
            return app.subprocess.CompletedProcess(args, 0)

        with patch.object(app.subprocess, "run", side_effect=convert):
            app.download_and_attach(self.song)
        self.assertEqual(attempts, [("downloading", 1, 3), ("downloading", 2, 3)])
        first, second = [c.args[0] for c in self.ydl.call_args_list]
        self.assertNotEqual(first["outtmpl"], second["outtmpl"])
        self.assertIn("node", second["js_runtimes"])
        self.assertEqual(second["color"], "never")
        self.sleep.assert_called_once_with(1)
        self.attach.assert_called_once_with(self.song, self.root / "source.wav")
        self.assertEqual((self.root / "source.wav").read_bytes(), b"audio")

    def test_403_stops_after_three_attempts(self):
        self.client.extract_info.side_effect = DownloadError("HTTP Error 403: Forbidden")
        app.download_and_attach(self.song)
        self.assertEqual(self.ydl.call_count, 3)
        self.assertEqual(self.sleep.call_args_list, [call(1), call(2)])
        self.assertEqual(self.song.stage, "error")
        self.assertIn("403", self.song.error)
        self.assertEqual(list(self.root.iterdir()), [])
        self.attach.assert_not_called()

    def test_other_errors_are_clean_and_not_retried(self):
        self.client.extract_info.side_effect = DownloadError("\x1b[0;31mERROR:\x1b[0m Video unavailable")
        app.download_and_attach(self.song)
        self.assertEqual(self.song.error, "Video unavailable")
        self.sleep.assert_not_called()
        self.ydl.assert_called_once()

    def test_existing_audio_skips_download(self):
        src = self.root / "source.wav"
        src.touch()
        app.download_and_attach(self.song)
        self.ydl.assert_not_called()
        self.attach.assert_called_once_with(self.song, src)
