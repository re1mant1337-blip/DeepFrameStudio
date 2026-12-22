import json
import random
import tempfile
import unittest
from pathlib import Path

from auto_doc.core import parse_script
from auto_doc.scenario_generator import generate_scenario, random_topic


class ScenarioGeneratorTests(unittest.TestCase):
    def test_creates_a_script_the_video_pipeline_accepts(self):
        scenes = generate_scenario(
            "Тайны океана", minutes=3, language="ru",
            keywords=["ocean", "deep sea"], rng=random.Random(7),
        )
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            path = Path(directory) / "generated.json"
            path.write_text(json.dumps(scenes, ensure_ascii=False), encoding="utf-8")
            parsed = parse_script(path)
        self.assertEqual(len(parsed), 4)
        self.assertEqual(parsed[0]["title"], "Тайны океана")
        self.assertEqual(parsed[0]["language"], "ru")
        self.assertEqual(parsed[0]["sources"], [])
        self.assertTrue(all(scene["search_keywords"] == ["ocean", "deep sea"] for scene in parsed))

    def test_word_volume_tracks_selected_length(self):
        scenes = generate_scenario("Space", minutes=3, language="en", words_per_minute=120,
                                   rng=random.Random(11))
        words = sum(len(scene["narration"].split()) for scene in scenes)
        self.assertGreaterEqual(words, 3 * 120)
        self.assertLessEqual(words, 3 * 120 * 1.3)
        self.assertEqual(sum(scene["min_duration_sec"] for scene in scenes), 180)

    def test_random_topic_matches_selected_language(self):
        russian = random_topic("ru", random.Random(1))
        english = random_topic("en", random.Random(1))
        self.assertNotEqual(russian["title"], english["title"])
        self.assertGreaterEqual(len(russian["keywords"]), 2)

    def test_rejects_blank_topic_and_invalid_duration(self):
        with self.assertRaisesRegex(ValueError, "Введите тему"):
            generate_scenario("  ")
        with self.assertRaisesRegex(ValueError, "от 1 до 20"):
            generate_scenario("Ocean", minutes=21)


if __name__ == "__main__":
    unittest.main()
