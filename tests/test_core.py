import json
import tempfile
import unittest
from pathlib import Path

from auto_doc.core import matched_duration, parse_script


class ScriptParserTests(unittest.TestCase):
    def test_valid_script(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            path = Path(directory) / "fixture.json"
            path.write_text(json.dumps([{"id": "1", "narration": "Hello.",
                "search_keywords": ["underground city", "stone tunnels"], "min_duration_sec": 30}]))
            self.assertEqual(parse_script(path)[0]["id"], "1")

    def test_accepts_space_separated_search_keywords(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            path = Path(directory) / "fixture.json"
            path.write_text(json.dumps([{"id": "1", "narration": "Hello.",
                "search_keywords": "underground tunnel stone", "min_duration_sec": 30}]))
            self.assertEqual(parse_script(path)[0]["search_keywords"], ["underground", "tunnel", "stone"])

    def test_rejects_missing_fields(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            path = Path(directory) / "fixture.json"
            path.write_text('[{"id":"1"}]')
            with self.assertRaises(ValueError):
                parse_script(path)

    def test_accepts_utf8_bom(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            path = Path(directory) / "fixture.json"
            path.write_text('\ufeff' + json.dumps([{"id": "scene_1", "narration": "Hello.",
                "search_keywords": ["ancient city", "stone tunnel"], "min_duration_sec": 30}]), encoding="utf-8")
            self.assertEqual(parse_script(path)[0]["id"], "scene_1")

    def test_rejects_unsafe_scene_filename(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            path = Path(directory) / "fixture.json"
            path.write_text(json.dumps([{"id": "../outside", "narration": "Hello.",
                "search_keywords": ["ancient city", "stone tunnel"], "min_duration_sec": 30}]))
            with self.assertRaisesRegex(ValueError, "id must use"):
                parse_script(path)

    def test_rejects_duplicate_ids_ignoring_case(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            path = Path(directory) / "fixture.json"
            row = {"narration": "Hello.", "search_keywords": ["ancient city", "stone tunnel"],
                   "min_duration_sec": 30}
            path.write_text(json.dumps([dict(row, id="Scene_A"), dict(row, id="scene_a")]))
            with self.assertRaisesRegex(ValueError, "unique"):
                parse_script(path)

    def test_rejects_non_finite_minimum(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            path = Path(directory) / "fixture.json"
            path.write_text('[{"id":"1","narration":"Hello.","search_keywords":["ancient city","stone tunnel"],"min_duration_sec":NaN}]')
            with self.assertRaisesRegex(ValueError, "positive number"):
                parse_script(path)


class DurationMatchingTests(unittest.TestCase):
    def test_uses_minimum_when_audio_is_short(self):
        self.assertEqual(matched_duration(12.4, 30), 30)

    def test_preserves_longer_narration(self):
        self.assertEqual(matched_duration(42, 30), 42)

    def test_rejects_infinite_audio_duration(self):
        with self.assertRaisesRegex(ValueError, "finite"):
            matched_duration(float("inf"), 30)


if __name__ == "__main__":
    unittest.main()
