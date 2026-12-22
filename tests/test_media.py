import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from auto_doc.media import (_caption_segments, _run_to_file, make_narration, retry_request, run,
                            voice_config_for_scene)


class _Response:
    def __init__(self, status_code, headers=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.closed = False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def close(self):
        self.closed = True


class _Session:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = 0

    def request(self, *args, **kwargs):
        self.calls += 1
        return next(self.responses)


class RetryTests(unittest.TestCase):
    def test_retries_rate_limit_and_honors_retry_after(self):
        limited = _Response(429, {"Retry-After": "0"})
        success = _Response(200)
        session = _Session([limited, success])
        with patch("auto_doc.media.time.sleep") as sleep:
            result = retry_request(session, "GET", "https://example.org")
        self.assertIs(result, success)
        self.assertTrue(limited.closed)
        sleep.assert_called_once_with(0.0)

    def test_ffmpeg_error_is_readable_and_does_not_dump_command(self):
        failure = subprocess.CalledProcessError(1, ["ffmpeg", "a very long command"], stderr=b"encoder failed\n")
        with patch("auto_doc.media.subprocess.run", side_effect=failure):
            with self.assertRaisesRegex(RuntimeError, "ffmpeg failed") as error:
                run(["ffmpeg", "a very long command"])
        self.assertIn("encoder failed", str(error.exception))
        self.assertNotIn("a very long command", str(error.exception))

    def test_media_output_replaces_previous_file_only_after_success(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            output = Path(directory) / "final.mp4"
            output.write_text("old", encoding="ascii")

            def fake_ffmpeg(command):
                Path(command[-1]).write_text("new", encoding="ascii")

            with patch("auto_doc.media.run", side_effect=fake_ffmpeg):
                _run_to_file(["ffmpeg", "-y", str(output)], output)
            self.assertEqual(output.read_text(encoding="ascii"), "new")

            output.write_text("preserve", encoding="ascii")
            with patch("auto_doc.media.run", side_effect=RuntimeError("render failed")):
                with self.assertRaisesRegex(RuntimeError, "render failed"):
                    _run_to_file(["ffmpeg", "-y", str(output)], output)
            self.assertEqual(output.read_text(encoding="ascii"), "preserve")


class VoiceLanguageTests(unittest.TestCase):
    def test_edge_failure_uses_russian_gtts_fallback_without_timing_crash(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            generated = {}

            def fake_gtts(text, language, slow, output):
                generated["language"] = language
                Path(output).write_bytes(b"mp3" * 1000)

            with patch("auto_doc.media._synthesize_edge_tts", side_effect=RuntimeError("NoAudioReceived")), \
                    patch("auto_doc.media._synthesize_gtts", side_effect=fake_gtts), \
                    patch("auto_doc.media.probe_duration", return_value=2.0):
                audio = make_narration(
                    {"id": "ru-scene", "narration": "Проверка русской озвучки."},
                    {"engine": "edge_tts", "voice": "ru-RU-SvetlanaNeural", "language": "ru"},
                    Path(directory),
                )

            self.assertTrue(audio.is_file())
            self.assertEqual(generated["language"], "ru")
            self.assertEqual(audio.with_name("ru-scene.timings.json").read_text("utf-8"), "[]")
            self.assertFalse(audio.with_name("ru-scene.json").exists())

    def test_russian_script_cannot_use_english_kokoro_voice(self):
        scene = {"narration": "В центре нашего фильма — история подземного города."}
        selected = {"engine": "kokoro", "voice": "am_adam", "speed": 1.28}
        resolved = voice_config_for_scene(scene, selected)
        self.assertEqual(resolved["engine"], "edge_tts")
        self.assertEqual(resolved["voice"], "ru-RU-SvetlanaNeural")
        self.assertEqual(resolved["language"], "ru")
        self.assertEqual(resolved["speed"], 1.0)
        self.assertEqual(selected["engine"], "kokoro")

    def test_russian_gtts_fallback_uses_russian_language(self):
        resolved = voice_config_for_scene(
            {"narration": "Под землёй скрывается город."},
            {"engine": "gtts", "language": "en"},
        )
        self.assertEqual(resolved["language"], "ru")

    def test_english_script_keeps_kokoro_voice(self):
        selected = {"engine": "kokoro", "voice": "am_adam", "language": "ru"}
        resolved = voice_config_for_scene({"narration": "A city beneath the ground."}, selected)
        self.assertEqual(resolved, selected)

    def test_subtitle_cues_follow_real_word_boundaries(self):
        text = "Под землёй скрывается древний город."
        words = text.split()
        boundaries = [
            {"text": word, "offset": index * 0.7, "duration": 0.45}
            for index, word in enumerate(words)
        ]
        cues = _caption_segments(text, 5.0, max_words=2, word_timings=boundaries)
        self.assertEqual(len(cues), 3)
        self.assertAlmostEqual(cues[0][0], 0.0)
        self.assertAlmostEqual(cues[1][0], 1.365)
        self.assertTrue(cues[-1][2].endswith("город."))


if __name__ == "__main__":
    unittest.main()
