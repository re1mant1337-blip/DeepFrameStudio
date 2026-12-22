"""Small, explainable machine-learning and decision-support tools for scripts."""
from __future__ import annotations

import math
from typing import Any


# Expert-labelled examples use script structure only. They contain no user data.
TRAINING_DATA = [
    ([0.0, 0, 0.1, 0, 0], 0), ([0.2, 0, 0.4, 1, 0], 0),
    ([0.4, 1, 0.6, 1, 0], 0), ([0.5, 1, 0.8, 0, 1], 0),
    ([0.7, 0, 0.8, 1, 1], 0), ([0.8, 1, 0.9, 1, 0], 0),
    ([0.8, 1, 1.0, 1, 1], 1), ([0.9, 1, 0.9, 1, 1], 1),
    ([1.0, 1, 0.8, 1, 1], 1), ([0.9, 1, 1.0, 1, 1], 1),
    ([0.8, 1, 0.9, 1, 1], 1), ([1.0, 1, 1.0, 1, 1], 1),
]


def _sigmoid(value: float) -> float:
    return 1 / (1 + math.exp(-max(-30, min(30, value))))


def _train() -> tuple[list[float], float]:
    weights, bias = [0.0] * 5, 0.0
    for _ in range(1200):
        dw, db = [0.0] * 5, 0.0
        for row, label in TRAINING_DATA:
            error = _sigmoid(sum(w * x for w, x in zip(weights, row)) + bias) - label
            for i, value in enumerate(row):
                dw[i] += error * value
            db += error
        rate = 0.35 / len(TRAINING_DATA)
        weights = [w - rate * g for w, g in zip(weights, dw)]
        bias -= rate * db
    return weights, bias


def scene_features(scenes: list[dict[str, Any]], sources: Any, speed: float) -> list[float]:
    count = len(scenes)
    words = sum(len(str(scene.get("narration", "")).split()) for scene in scenes)
    minutes = words / max(1, 140 * speed)
    duration = max(0.0, 1 - abs(minutes - 17.5) / 17.5)
    chapters = sum(bool(str(scene.get("chapter_title", "")).strip()) for scene in scenes) / count
    narration = min(1.0, words / 1800)
    keywords = sum(bool(scene.get("search_keywords")) for scene in scenes) / count
    has_sources = float(bool(sources))
    return [duration, chapters, narration, keywords, has_sources]


def analyze_script(scenes: list[dict[str, Any]], sources: Any, speed: float = 1.0) -> dict[str, Any]:
    if not scenes:
        raise ValueError("Добавьте сцены перед анализом")
    weights, bias = _train()
    features = scene_features(scenes, sources, speed)
    probability = _sigmoid(sum(w * x for w, x in zip(weights, features)) + bias)
    labels = ["длительность", "названия глав", "объём текста", "поисковые слова", "источники"]
    explanation = sorted(zip(labels, (w * x for w, x in zip(weights, features))), key=lambda item: item[1])
    # Weighted-sum DSS ranks practical improvements from current measured gaps.
    gaps = [1 - x for x in features]
    alternatives = [
        ("Добавить или проверить источники", gaps[4], 0.30),
        ("Усилить текст и длительность", gaps[0] * 0.5 + gaps[2] * 0.5, 0.35),
        ("Заполнить главы и видеоключи", gaps[1] * 0.5 + gaps[3] * 0.5, 0.35),
    ]
    ranked = sorted(((name, round(gap * priority * 100, 1)) for name, gap, priority in alternatives), key=lambda x: -x[1])
    return {"probability": probability, "features": dict(zip(labels, features)),
            "explanation": explanation, "recommendations": ranked}


def demo_checks() -> list[tuple[str, float]]:
    examples = [
        ([{"narration": "short", "search_keywords": []}], []),
        ([{"narration": "word " * 2500, "chapter_title": "Глава", "search_keywords": ["cave"]}], ["source"]),
        ([{"narration": "word " * 1300, "search_keywords": ["city"]}], ["source"]),
    ]
    return [(f"Набор {i + 1}", analyze_script(scenes, sources)["probability"])
            for i, (scenes, sources) in enumerate(examples)]
