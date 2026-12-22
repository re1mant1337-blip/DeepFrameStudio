import unittest
import tempfile
from pathlib import Path

from auto_doc.cli import _append_credits_and_fit, get_output_dir, metadata_from_script


class MetadataTests(unittest.TestCase):
    def test_detects_russian_caption_language(self):
        scenes = [{"id": "1", "narration": "Под землёй скрывается древний город.",
                   "search_keywords": ["ancient city", "stone tunnel"], "min_duration_sec": 10}]
        metadata = metadata_from_script(scenes, {})
        self.assertEqual(metadata["language"], "ru")

    def test_script_sources_and_clip_credits_are_in_project_description(self):
        scenes = [{"id": "1", "narration": "An ancient city beneath the ground.",
                   "search_keywords": ["ancient city", "stone tunnel"], "min_duration_sec": 10}]
        script = {"sources": ["https://example.org/source"]}
        meta = metadata_from_script(scenes, script)
        clips = [{"provider": "Pixabay", "photographer": "A. Example", "url": "https://pixabay.com/video/1",
                  "license": "Pixabay license"}]
        description = _append_credits_and_fit(meta, script, clips)
        self.assertIn("Sources", description)
        self.assertIn("https://example.org/source", description)
        self.assertIn("A. Example", description)
        self.assertIn("Pixabay license", description)

    def test_local_video_source_is_named_in_project_credits(self):
        scenes = [{"id": "1", "narration": "A locally edited scene.",
                   "search_keywords": ["local video", "scene footage"], "min_duration_sec": 10}]
        meta = metadata_from_script(scenes, {})
        clips = [{"provider": "Локальный файл", "title": "my_scene.mp4", "url": "",
                  "photographer": "Файл пользователя", "license": "Пользовательский файл"}]
        description = _append_credits_and_fit(meta, {}, clips)
        self.assertIn("my_scene.mp4", description)
        self.assertIn("файл пользователя", description)

    def test_relative_output_path_is_based_on_config_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            config_dir = Path(directory) / "settings"
            result = get_output_dir({"output_dir": "rendered"}, config_dir)
            self.assertEqual(result, config_dir.resolve() / "rendered")


if __name__ == "__main__":
    unittest.main()
