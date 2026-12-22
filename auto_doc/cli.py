"""Command-line entry point."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Callable

from .core import parse_script
from .media import (concat_scenes, fetch_clips, ffmpeg_binary, ffprobe_binary,
                    load_word_timings, make_narration, make_scene_video, probe_duration, write_ass,
                    write_credits, write_srt)


def read_config(config_path: Path) -> dict[str, Any]:
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError("Install project dependencies with: pip install -r requirements.txt") from exc
    if not config_path.exists():
        raise FileNotFoundError(f"Config not found: {config_path}")
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8-sig")) or {}
    if not isinstance(cfg, dict):
        raise ValueError("config.yaml must contain a YAML object")
    for section in ("voice",):
        if section in cfg and cfg[section] is not None and not isinstance(cfg[section], dict):
            raise ValueError(f"config.yaml field {section!r} must be a YAML object")
    return cfg


def get_output_dir(cfg: dict[str, Any], base_dir: Path | None = None) -> Path:
    configured = cfg.get("output_dir") or "output"
    if not isinstance(configured, str):
        raise ValueError("config.yaml field 'output_dir' must be a path string")
    out_dir = Path(configured).expanduser()
    root = (base_dir or Path.cwd()).resolve()
    return out_dir.resolve() if out_dir.is_absolute() else (root / out_dir).resolve()


def _provider_key(cfg: dict[str, Any], overrides: dict[str, str], field: str,
                  environment: str) -> str | None:
    # An explicitly supplied empty value means this GUI user disabled that
    # provider; do not silently fall back to another person's config/env key.
    if field in overrides:
        return overrides[field] or None
    return cfg.get(field) or os.environ.get(environment)


def preflight_pipeline(config_path: Path, script_path: Path,
                      api_key_overrides: dict[str, str] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]], Path]:
    """Fail early on missing tools, invalid inputs, keys, or unwritable output."""
    cfg = read_config(config_path)
    scenes = parse_script(script_path)
    key_overrides = api_key_overrides or {}
    api_keys = [_provider_key(cfg, key_overrides, "pexels_api_key", "PEXELS_API_KEY"),
                _provider_key(cfg, key_overrides, "pixabay_api_key", "PIXABAY_API_KEY"),
                _provider_key(cfg, key_overrides, "coverr_api_key", "COVERR_API_KEY")]
    search_needed = False
    script_root = script_path.resolve().parent
    for scene in scenes:
        selected = scene.get("video_path")
        if not selected:
            search_needed = True
            continue
        clip_path = Path(str(selected)).expanduser()
        if not clip_path.is_absolute():
            clip_path = script_root / clip_path
        if not clip_path.is_file():
            raise FileNotFoundError(f"Local video for scene {scene['id']} was not found: {clip_path}")
    if search_needed and not any(key and str(key).strip() for key in api_keys):
        raise ValueError("Enter your Pixabay API key or select a local video for every scene.")
    binaries = (ffmpeg_binary(), ffprobe_binary())
    missing = [tool for tool, binary in zip(("ffmpeg", "ffprobe"), binaries)
               if not Path(binary).is_file() and not shutil.which(binary)]
    if missing:
        raise RuntimeError("Required programs not found beside the app or on PATH: " + ", ".join(missing) + ".")
    out_dir = get_output_dir(cfg, config_path.resolve().parent)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        probe = out_dir / f".auto_doc_write_check_{os.getpid()}"
        probe.write_text("ok", encoding="ascii")
        probe.unlink()
    except OSError as exc:
        raise OSError(f"Cannot write to output_dir {out_dir}: {exc}") from exc
    return cfg, scenes, out_dir


def metadata_from_script(scenes: list[dict[str, Any]], script_meta: dict[str, Any]) -> dict[str, Any]:
    """Build project metadata only from literal script content and keywords."""
    title = str(script_meta.get("title") or scenes[0].get("chapter_title") or scenes[0]["narration"][:90]).strip()
    description_parts = [str(script_meta.get("description") or scenes[0]["narration"]).strip()]
    sources = script_meta.get("sources", [])
    if "sources" in script_meta:
        if not isinstance(sources, list) or any(not isinstance(x, str) for x in sources):
            raise ValueError("script sources must be a list of strings")
    tags: list[str] = []
    for scene in scenes:
        for term in scene["search_keywords"]:
            if term not in tags:
                tags.append(term)
    prompt_text = str(script_meta.get("thumbnail_prompt") or title)
    spoken_text = "\n".join(scene["narration"] for scene in scenes)
    requested_language = str(script_meta.get("language", "")).casefold()
    language = requested_language if requested_language in {"ru", "en"} else (
        "ru" if re.search(r"[\u0400-\u04ff]", spoken_text) else "en"
    )
    return {"title": title, "description": "\n\n".join(description_parts),
            "tags": tags, "suggested_thumbnail_prompt": prompt_text,
            "language": language}


def _append_credits_and_fit(metadata: dict[str, Any], script_meta: dict[str, Any],
                            clips: list[dict[str, Any]]) -> str:
    """Create a project description while preserving sources and footage credits."""
    sections: list[str] = []
    sources = [item.strip() for item in script_meta.get("sources", []) if item.strip()]
    if sources:
        sections.append("Sources\n" + "\n".join(sources))
    credit_lines = []
    licenses: list[str] = []
    for clip in clips:
        if clip["provider"] == "Локальный файл":
            credit_lines.append(f"Локальное видео — {clip['title']} (файл пользователя)")
        else:
            credit_lines.append(f"{clip['provider']} — {clip['photographer']} — {clip['url']}")
        if clip["license"] not in licenses:
            licenses.append(clip["license"])
    if credit_lines:
        sections.append("Video credits\n" + "\n".join(credit_lines))
    if licenses:
        sections.append("License information\n" + "\n".join(licenses))
    fixed = "\n\n".join(sections)
    narration = str(script_meta.get("description") or metadata["description"]).strip()
    return "\n\n".join(part for part in (narration, fixed) if part)


def run_pipeline(config_path: Path, script_path: Path,
                 voice_override: dict[str, Any] | None = None,
                 progress_callback: Callable[[str, int], None] | None = None,
                 api_key_overrides: dict[str, str] | None = None) -> None:
    cfg, scenes, out_dir = preflight_pipeline(config_path, script_path, api_key_overrides)
    key_overrides = api_key_overrides or {}
    api_keys = {
        "Pexels": _provider_key(cfg, key_overrides, "pexels_api_key", "PEXELS_API_KEY"),
        "Pixabay": _provider_key(cfg, key_overrides, "pixabay_api_key", "PIXABAY_API_KEY"),
        "Coverr": _provider_key(cfg, key_overrides, "coverr_api_key", "COVERR_API_KEY"),
    }
    api_keys = {name: str(key).strip() for name, key in api_keys.items() if key and str(key).strip()}
    work = out_dir / ".work"
    cache = out_dir / ".cache"
    work.mkdir(exist_ok=True)
    (cache / "audio").mkdir(parents=True, exist_ok=True)
    (cache / "clips").mkdir(parents=True, exist_ok=True)
    voice = dict(cfg.get("voice", {}) or {})
    voice.update(voice_override or {})
    for key in ("piper_model", "kokoro_model", "kokoro_voices", "model", "voices"):
        value = voice.get(key)
        if value:
            model_path = Path(str(value)).expanduser()
            if not model_path.is_absolute():
                voice[key] = str((config_path.resolve().parent / model_path).resolve())
    scene_files: list[Path] = []
    durations: list[float] = []
    narration_durations: list[float] = []
    word_timings_by_scene: list[list[dict[str, Any]] | None] = []
    all_clips: list[dict[str, Any]] = []
    used: set[str] = set()
    # Clip IDs are unique within this render, while cached downloads are reusable
    # between renders. Persisting IDs as permanently unavailable made reruns fail.
    scene_count = len(scenes)

    def report(message: str, percent: int) -> None:
        if progress_callback:
            progress_callback(message, percent)
        else:
            print(message)

    for scene_index, scene in enumerate(scenes):
        base = scene_index / scene_count
        report(f"Сцена {scene_index + 1}/{scene_count}: подбираю видеоряд", int(base * 75))
        if scene.get("video_path"):
            clip_path = Path(str(scene["video_path"])).expanduser()
            if not clip_path.is_absolute():
                clip_path = script_path.resolve().parent / clip_path
            clips = [{"id": f"local-{scene['id']}", "provider": "Локальный файл",
                      "title": clip_path.name, "url": "", "download_url": "", "path": clip_path,
                      "photographer": "Файл пользователя", "photographer_url": "",
                      "license": "Пользовательский файл"}]
        else:
            clips = fetch_clips(scene, api_keys, cache / "clips", used, count=3)
            if len(clips) < 2:
                raise RuntimeError(f"Need at least 2 available stock clips for scene {scene['id']}, got {len(clips)}")
        all_clips.extend(clips)
        report(f"Сцена {scene_index + 1}/{scene_count}: создаю озвучку", int((base + .12 / scene_count) * 75))
        audio = make_narration(scene, voice, cache / "audio")
        audio_duration = probe_duration(audio)
        narration_durations.append(audio_duration)
        word_timings = load_word_timings(audio)
        word_timings_by_scene.append(word_timings)
        scene_out = work / f"scene_{scene['id']}.mp4"
        scene_duration = max(audio_duration, float(scene["min_duration_sec"]))
        scene_captions = work / f"{scene['id']}_captions.ass"
        write_ass([scene], [audio_duration], scene_captions, [scene_duration], [word_timings])
        report(f"Сцена {scene_index + 1}/{scene_count}: монтирую видео и субтитры", int((base + .35 / scene_count) * 75))
        durations.append(make_scene_video(scene, audio, clips, scene_out,
                                          float(scene["min_duration_sec"]), work,
                                          subtitle_path=scene_captions))
        scene_files.append(scene_out)
        report(f"Сцена {scene_index + 1}/{scene_count}: готово", int((scene_index + 1) / scene_count * 75))
    write_credits(out_dir / "credits.csv", all_clips)
    write_srt(scenes, narration_durations, out_dir / "subtitles.srt", durations, word_timings_by_scene)
    final_video = out_dir / "final.mp4"
    report("Финальная сборка видеосцен…", 82)
    concat_scenes(scene_files, final_video, work)
    script_meta: dict[str, Any] = {}
    # The prescribed input is a scene list; optional script-wide metadata is accepted via
    # reserved fields on the first scene to preserve that exact list format.
    first = scenes[0]
    script_meta = {k: first[k] for k in ("title", "description", "sources", "thumbnail_prompt", "language") if k in first}
    metadata = metadata_from_script(scenes, script_meta)
    metadata["description"] = _append_credits_and_fit(metadata, script_meta, all_clips)
    metadata_path = out_dir / "metadata.json"
    metadata_tmp = metadata_path.with_name("metadata.part.json")
    metadata_tmp.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    metadata_tmp.replace(metadata_path)
    report("Сохраняю кредиты и метаданные…", 94)
    total_duration = sum(durations)
    print("\nauto_doc summary")
    print(f"Scenes: {len(scenes)}")
    print(f"Duration: {int(total_duration // 60)}m {int(total_duration % 60)}s")
    print(f"Clips used: {len(all_clips)}")
    print(f"Output: {final_video.resolve()}")
    report("Фильм полностью готов.", 100)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="auto_doc", description="Build a narrated documentary from script.json and config.yaml")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    parser.add_argument("--script", type=Path, default=Path("script.json"))
    args = parser.parse_args(argv)
    try:
        run_pipeline(args.config, args.script)
    except Exception as exc:
        print(f"auto_doc: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
