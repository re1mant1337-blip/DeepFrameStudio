"""Parsing and timing helpers for auto_doc."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
from typing import Any


def parse_script(path: Path) -> list[dict[str, Any]]:
    """Load and validate the scene-list JSON input."""
    try:
        # PowerShell and some editors save UTF-8 JSON with a BOM.
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read script JSON at {path}: {exc}") from exc
    if not isinstance(data, list) or not data:
        raise ValueError("script.json must be a non-empty list of scenes")
    seen: set[str] = set()
    for i, scene in enumerate(data):
        if not isinstance(scene, dict):
            raise ValueError(f"Scene {i} must be a JSON object")
        for key in ("id", "narration", "search_keywords", "min_duration_sec"):
            if key not in scene:
                raise ValueError(f"Scene {i} is missing required field {key!r}")
        raw_id = scene["id"]
        if isinstance(raw_id, bool) or not isinstance(raw_id, (str, int)):
            raise ValueError(f"Scene {i}: id must be a short string or integer")
        sid = str(raw_id).strip()
        # IDs are used in temporary filenames. Restrict them to portable filename
        # characters so a script cannot escape the work directory or break on Windows.
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", sid):
            raise ValueError(f"Scene {i}: id must use 1-64 letters, numbers, underscores, or hyphens")
        if sid.casefold() in seen:
            raise ValueError(f"Scene id must be unique (ignoring letter case): {sid!r}")
        if sid.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(1, 10)), *(f"LPT{n}" for n in range(1, 10))}:
            raise ValueError(f"Scene {i}: id {sid!r} is reserved by Windows")
        scene["id"] = sid
        seen.add(sid.casefold())
        if not isinstance(scene["narration"], str) or not scene["narration"].strip():
            raise ValueError(f"Scene {sid}: narration must be a non-empty string")
        keywords = scene["search_keywords"]
        if isinstance(keywords, str):
            keywords = keywords.split()
            scene["search_keywords"] = keywords
        if (not isinstance(keywords, list) or not 2 <= len(keywords) <= 4
                or any(not isinstance(word, str) or not word.strip() for word in keywords)):
            raise ValueError(f"Scene {sid}: search_keywords must contain 2-4 non-empty English words")
        if any(len(term.strip()) > 100 for term in keywords):
            raise ValueError(f"Scene {sid}: each search keyword phrase must be 100 characters or less")
        duration = scene["min_duration_sec"]
        try:
            valid_duration = (not isinstance(duration, bool)
                              and isinstance(duration, (int, float))
                              and math.isfinite(float(duration)) and duration > 0)
        except OverflowError:
            valid_duration = False
        if not valid_duration:
            raise ValueError(f"Scene {sid}: min_duration_sec must be a positive number")
        if "chapter_title" in scene and not isinstance(scene["chapter_title"], str):
            raise ValueError(f"Scene {sid}: chapter_title must be a string")
    first = data[0]
    for key in ("title", "thumbnail_prompt", "description", "language"):
        if key in first and not isinstance(first[key], str):
            raise ValueError(f"Script field {key!r} must be a string")
    if "sources" in first and (not isinstance(first["sources"], list)
                               or any(not isinstance(item, str) for item in first["sources"])):
        raise ValueError("Script field 'sources' must be a list of strings")
    return data


def matched_duration(audio_seconds: float, minimum_seconds: float) -> float:
    """Never truncate narration; otherwise honor the requested scene minimum."""
    if (not math.isfinite(float(audio_seconds)) or not math.isfinite(float(minimum_seconds))
            or audio_seconds <= 0 or minimum_seconds <= 0):
        raise ValueError("Durations must be finite positive numbers")
    return max(float(audio_seconds), float(minimum_seconds))
