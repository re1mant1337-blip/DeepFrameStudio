"""Audio, stock-footage, and ffmpeg operations."""
from __future__ import annotations

import csv
from email.utils import parsedate_to_datetime
import hashlib
import itertools
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .core import matched_duration

PEXELS_URL = "https://api.pexels.com/v1/videos/search"
PIXABAY_URL = "https://pixabay.com/api/videos/"
COVERR_URL = "https://api.coverr.co/videos"
LICENSES = {
    "Pexels": "Pexels license (https://www.pexels.com/license/)",
    "Pixabay": "Pixabay Content License (https://pixabay.com/service/license-summary/)",
    "Coverr": "Coverr license (https://coverr.co/license); Coverr attribution required for API use",
}


def _bundled_binary(name: str) -> str:
    """Prefer the portable FFmpeg shipped beside the app, then use PATH."""
    executable = f"{name}.exe" if os.name == "nt" else name
    roots = [Path(sys.executable).resolve().parent / "ffmpeg"]
    if getattr(sys, "_MEIPASS", None):
        roots.append(Path(sys._MEIPASS) / "ffmpeg")
    roots.append(Path(__file__).resolve().parents[1] / "ffmpeg")
    for folder in roots:
        candidate = folder / executable
        if candidate.is_file():
            return str(candidate)
    return shutil.which(executable) or executable


def ffmpeg_binary() -> str:
    return _bundled_binary("ffmpeg")


def ffprobe_binary() -> str:
    return _bundled_binary("ffprobe")


def _no_console_window() -> dict[str, int]:
    """Prevent FFmpeg/TTS console processes from flashing on Windows."""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def run(cmd: list[str]) -> None:
    executable = Path(cmd[0]).name
    try:
        result = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                **_no_console_window())
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"Required program '{executable}' was not found. Install FFmpeg and add ffmpeg/ffprobe to PATH, then restart the app."
        ) from exc
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr or b""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        detail = "\n".join(str(stderr).splitlines()[-18:])[-2400:].strip()
        suffix = f"\n{detail}" if detail else ""
        raise RuntimeError(f"{executable} failed (exit code {exc.returncode}).{suffix}") from exc


def _run_to_file(cmd: list[str], output: Path) -> None:
    """Write media to a temporary sibling and replace the final file on success."""
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f"{output.stem}.part{output.suffix}")
    temporary.unlink(missing_ok=True)
    safe_cmd = [*cmd[:-1], str(temporary)]
    try:
        run(safe_cmd)
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise RuntimeError(f"FFmpeg did not produce an output file: {output.name}")
        temporary.replace(output)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.stem}.part{path.suffix}")
    temporary.write_text(content, encoding=encoding)
    temporary.replace(path)


def _synthesize_edge_tts(text: str, voice: str, speed: float,
                         audio: Path, timing_path: Path) -> None:
    """Create Edge Neural audio and its real word-boundary timestamps."""
    import asyncio
    import edge_tts

    rate = max(-50, min(100, round((float(speed) - 1.0) * 100)))
    last_error: Exception | None = None
    for attempt in range(3):
        audio_part = audio.with_name(audio.stem + ".part" + audio.suffix)
        audio_part.unlink(missing_ok=True)
        try:
            communicator = edge_tts.Communicate(
                text=text, voice=voice, rate=f"{rate:+d}%", boundary="WordBoundary"
            )

            async def write_stream() -> list[dict[str, Any]]:
                boundaries: list[dict[str, Any]] = []
                with audio_part.open("wb") as stream_file:
                    async for chunk in communicator.stream():
                        if chunk.get("type") == "audio":
                            stream_file.write(chunk.get("data", b""))
                        elif chunk.get("type") == "WordBoundary":
                            boundaries.append({
                                "offset": float(chunk.get("offset", 0)) / 10_000_000,
                                "duration": float(chunk.get("duration", 0)) / 10_000_000,
                                "text": str(chunk.get("text", "")),
                            })
                return boundaries

            boundaries = asyncio.run(write_stream())
            if not audio_part.is_file() or audio_part.stat().st_size < 1024:
                raise RuntimeError("Edge TTS не вернул аудиофайл.")
            if not boundaries:
                raise RuntimeError("Edge TTS вернул аудио без таймингов слов.")
            audio_part.replace(audio)
            _atomic_write_text(timing_path, json.dumps(boundaries, ensure_ascii=False, indent=2))
            return
        except Exception as exc:
            last_error = exc
            audio_part.unlink(missing_ok=True)
            audio.unlink(missing_ok=True)
            timing_path.unlink(missing_ok=True)
            if attempt < 2:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"Edge TTS не создал звук после трёх попыток: {last_error}") from last_error


def _synthesize_gtts(text: str, language: str, slow: bool, output: Path) -> None:
    """Create an MP3 with gTTS for the selected language."""
    from gtts import gTTS

    gTTS(text=text, lang=language or "en", slow=slow).save(str(output))
    if not output.is_file() or output.stat().st_size <= 1024:
        raise RuntimeError("gTTS не вернул корректный аудиофайл.")


def probe_duration(path: Path) -> float:
    cmd = [ffprobe_binary(), "-v", "error", "-show_entries", "format=duration",
           "-of", "default=noprint_wrappers=1:nokey=1", str(path)]
    try:
        result = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                **_no_console_window())
    except FileNotFoundError as exc:
        raise RuntimeError("ffprobe was not found. Install FFmpeg, add its bin folder to PATH, and restart the app.") from exc
    except subprocess.CalledProcessError as exc:
        detail = "\n".join((exc.stderr or "").splitlines()[-12:])[-1600:].strip()
        raise RuntimeError(f"ffprobe could not read {path.name}: {detail or 'unsupported or damaged media file'}") from exc
    out = result.stdout
    try:
        duration = float(out.strip())
    except ValueError as exc:
        raise RuntimeError(f"ffprobe returned an invalid duration for {path.name}.") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise RuntimeError(f"ffprobe returned a non-positive duration for {path.name}.")
    return duration


def retry_request(session: requests.Session, method: str, url: str, **kwargs: Any) -> requests.Response:
    import requests

    for attempt in range(6):
        try:
            response = session.request(method, url, timeout=60, **kwargs)
        except requests.RequestException:
            if attempt == 5:
                raise
            time.sleep(min(2 ** attempt, 32))
            continue
        if response.status_code == 401:
            response.close()
            raise RuntimeError("Stock video API rejected the key (401). Check the key for the selected provider.")
        if response.status_code != 429 and response.status_code < 500:
            try:
                response.raise_for_status()
                return response
            except Exception:
                response.close()
                raise
        if attempt == 5:
            try:
                response.raise_for_status()
            finally:
                response.close()
        delay = min(2 ** attempt, 32)
        retry_after = response.headers.get("Retry-After", "").strip()
        if retry_after:
            try:
                delay = max(0.0, min(float(retry_after), 60.0))
            except ValueError:
                try:
                    target = parsedate_to_datetime(retry_after).timestamp()
                    delay = max(0.0, min(target - time.time(), 60.0))
                except (TypeError, ValueError, OverflowError):
                    pass
        response.close()
        time.sleep(delay)
    raise RuntimeError("unreachable")


def make_narration(scene: dict[str, Any], voice_cfg: dict[str, Any], cache: Path) -> Path:
    voice_cfg = voice_config_for_scene(scene, voice_cfg)
    cache.mkdir(parents=True, exist_ok=True)
    key = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(scene["id"])).strip("._") or "scene"
    audio = cache / f"{key}.mp3"
    marker = cache / f"{key}.json"
    timing_path = cache / f"{key}.timings.json"
    engine = str(voice_cfg.get("engine", "auto")).casefold()
    piper_exe = voice_cfg.get("piper_executable", "piper")
    piper_model = voice_cfg.get("piper_model") or os.environ.get("PIPER_MODEL")
    kokoro_model = voice_cfg.get("kokoro_model") or voice_cfg.get("model")
    kokoro_voices = voice_cfg.get("kokoro_voices") or voice_cfg.get("voices")
    if engine == "auto":
        if kokoro_model and kokoro_voices and Path(kokoro_model).is_file() and Path(kokoro_voices).is_file():
            engine = "kokoro"
        elif piper_model and shutil.which(str(piper_exe)):
            engine = "piper"
        else:
            engine = "edge_tts"
    signature = {
        "text": scene["narration"], "engine": engine,
        "voice": voice_cfg.get("voice", "am_michael"),
        "speed": float(voice_cfg.get("speed", 1.0)),
        "language": voice_cfg.get("language_code", voice_cfg.get("language", "en-us")),
        "slow": bool(voice_cfg.get("slow", False)),
        "piper_model": str(piper_model or ""),
        "kokoro_model": str(kokoro_model or ""),
        "kokoro_voices": str(kokoro_voices or ""),
        "edge_word_boundary_version": 1 if engine == "edge_tts" else 0,
    }
    try:
        if audio.exists() and marker.exists() and json.loads(marker.read_text("utf-8")) == signature:
            timing_ok = engine != "edge_tts" or timing_path.is_file()
            if audio.is_file() and audio.stat().st_size > 1024 and timing_ok:
                try:
                    probe_duration(audio)
                    if engine != "edge_tts":
                        timing_path.unlink(missing_ok=True)
                    return audio
                except (OSError, RuntimeError, ValueError):
                    audio.unlink(missing_ok=True)
    except (OSError, json.JSONDecodeError):
        pass
    wav = cache / f"{key}.wav"
    made = False
    cacheable = True
    if engine == "edge_tts":
        try:
            _synthesize_edge_tts(
                scene["narration"], str(voice_cfg.get("voice", "ru-RU-SvetlanaNeural")),
                float(voice_cfg.get("speed", 1.0)), audio, timing_path,
            )
        except Exception as edge_error:
            audio.unlink(missing_ok=True)
            timing_path.unlink(missing_ok=True)
            fallback = audio.with_name(audio.stem + ".fallback" + audio.suffix)
            fallback.unlink(missing_ok=True)
            language = str(voice_cfg.get("language", "ru" if re.search(r"[А-Яа-яЁё]", scene["narration"]) else "en"))
            try:
                _synthesize_gtts(scene["narration"], language, bool(voice_cfg.get("slow", False)), fallback)
                fallback.replace(audio)
                _atomic_write_text(timing_path, "[]")
                cacheable = False
                print(
                    f"Предупреждение: Edge Neural временно не вернул звук для сцены {scene['id']}; "
                    f"сцена озвучена резервным gTTS ({language}).", flush=True,
                )
            except Exception as gtts_error:
                fallback.unlink(missing_ok=True)
                raise RuntimeError(
                    "Не удалось получить озвучку ни через Edge Neural, ни через gTTS. "
                    f"Edge: {edge_error}. gTTS: {gtts_error}"
                ) from gtts_error
    elif engine == "kokoro":
        if not kokoro_model or not kokoro_voices or not Path(kokoro_model).is_file() or not Path(kokoro_voices).is_file():
            raise RuntimeError("Kokoro выбран, но модель не найдена. Скачай её в приложении или проверь voice.kokoro_model и voice.kokoro_voices в config.yaml.")
        # Keep phonemizer's temporary DLL copies inside the project cache. Besides
        # avoiding permission issues in locked-down Windows environments, this
        # leaves the user's global TEMP folder untouched.
        import tempfile
        phonemizer_temp = cache / ".tmp"
        phonemizer_temp.mkdir(parents=True, exist_ok=True)
        previous_tempdir = tempfile.tempdir
        tempfile.tempdir = str(phonemizer_temp)
        try:
            import numpy as np
            import soundfile as sf
            from kokoro_onnx import Kokoro
            synthesizer = Kokoro(str(kokoro_model), str(kokoro_voices))
            voice = str(voice_cfg.get("voice", "am_michael"))
            speed = float(voice_cfg.get("speed", 1.0))
            language = str(voice_cfg.get("language_code", "en-us"))
            chunks = _split_tts_text(scene["narration"])
            parts = []
            sample_rate = 0
            for index, chunk in enumerate(chunks):
                samples, current_rate = synthesizer.create(chunk, voice=voice, speed=speed, lang=language)
                if sample_rate and current_rate != sample_rate:
                    raise RuntimeError("Kokoro вернул разные частоты дискретизации для одного текста")
                sample_rate = current_rate
                parts.append(np.asarray(samples, dtype=np.float32))
                if index + 1 < len(chunks):
                    parts.append(np.zeros(int(sample_rate * 0.18), dtype=np.float32))
            sf.write(str(wav), np.concatenate(parts), sample_rate)
        except ImportError as exc:
            raise RuntimeError("Для Kokoro установи зависимости: pip install kokoro-onnx soundfile") from exc
        finally:
            tempfile.tempdir = previous_tempdir
        made = True
    elif engine == "piper" and piper_model and shutil.which(str(piper_exe)):
        try:
            try:
                subprocess.run([str(piper_exe), "-m", str(piper_model), "-f", str(wav), "--", scene["narration"]],
                               check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               **_no_console_window())
            except subprocess.CalledProcessError:
                # Compatibility with older Piper command-line versions.
                subprocess.run([str(piper_exe), "--model", str(piper_model), "--output_file", str(wav)],
                               input=scene["narration"], text=True, check=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               **_no_console_window())
            made = wav.exists()
        except (OSError, subprocess.CalledProcessError):
            made = False
        if not made:
            raise RuntimeError("Piper не смог создать озвучку. Проверь piper_executable и piper_model в config.yaml.")
    elif engine == "piper":
        raise RuntimeError("Piper выбран, но движок или модель не найдены. Проверь настройки в config.yaml.")
    elif engine == "gtts":
        _synthesize_gtts(scene["narration"], str(voice_cfg.get("language", "en")),
                         bool(voice_cfg.get("slow", False)), audio)
    else:
        raise ValueError(f"Неизвестный TTS engine: {engine}")
    if made:
        _run_to_file([ffmpeg_binary(), "-y", "-i", str(wav), "-codec:a", "libmp3lame", "-q:a", "2", "-ar", "48000", str(audio)], audio)
    if not audio.is_file() or audio.stat().st_size <= 1024:
        raise RuntimeError(f"The TTS engine did not create a valid audio file for scene {scene['id']}.")
    if engine != "edge_tts":
        timing_path.unlink(missing_ok=True)
    probe_duration(audio)
    if cacheable:
        marker_tmp = marker.with_suffix(marker.suffix + ".part")
        marker_tmp.write_text(json.dumps(signature, ensure_ascii=False, indent=2), encoding="utf-8")
        marker_tmp.replace(marker)
    else:
        marker.unlink(missing_ok=True)
    return audio


def load_word_timings(audio: Path) -> list[dict[str, Any]] | None:
    """Load Edge TTS word boundaries stored beside the cached narration audio."""
    path = audio.with_name(audio.stem + ".timings.json")
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(values, list):
        return None
    result = []
    for item in values:
        if (isinstance(item, dict) and isinstance(item.get("text"), str)
                and isinstance(item.get("offset"), (int, float))
                and isinstance(item.get("duration"), (int, float))):
            result.append(item)
    return result or None


def voice_config_for_scene(scene: dict[str, Any], voice_cfg: dict[str, Any]) -> dict[str, Any]:
    """Use a Russian-capable voice for Cyrillic narration, never English Kokoro."""
    result = dict(voice_cfg)
    narration = str(scene.get("narration", ""))
    language = str(scene.get("language", "")).lower().replace("_", "-")
    is_russian = language.startswith("ru") or bool(re.search(r"[А-Яа-яЁё]", narration))
    engine = str(result.get("engine", "auto")).casefold()

    if is_russian:
        result["language"] = "ru"
        result["language_code"] = "ru-RU"
        if engine in {"kokoro", "auto"}:
            # This app bundles English Kokoro voices only. Passing Russian text
            # to am_* voices produces unintelligible phonetics, so route to the
            # neural Russian voice and use a natural default speed.
            result["engine"] = "edge_tts"
            result["voice"] = "ru-RU-SvetlanaNeural"
            result["speed"] = 1.0
        elif engine == "edge_tts" and not str(result.get("voice", "")).lower().startswith("ru-"):
            result["voice"] = "ru-RU-SvetlanaNeural"
        elif engine == "gtts":
            result["language"] = "ru"
    return result


def _split_tts_text(text: str, max_chars: int = 260) -> list[str]:
    """Split long narration into sentence-sized TTS requests with natural pauses."""
    sentences = re.split(r"(?<=[.!?])\s+|\n+", text.strip())
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        for word in sentence.split():
            candidate = f"{current} {word}".strip()
            if current and len(candidate) > max_chars:
                chunks.append(current)
                current = word
            else:
                current = candidate
        if current and sentence.endswith((".", "!", "?")):
            chunks.append(current)
            current = ""
    if current:
        chunks.append(current)
    return chunks or [text.strip()]


def fetch_clips(scene: dict[str, Any], api_keys: dict[str, str], cache: Path,
                used: set[str], count: int = 3) -> list[dict[str, Any]]:
    """Search configured stock providers and alternate unique clips between them."""
    import requests
    cache.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    query = " ".join(scene["search_keywords"])
    results: dict[str, list[dict[str, Any]]] = {}
    provider_errors: list[str] = []
    search_cache = cache.parent / "search"
    search_cache.mkdir(parents=True, exist_ok=True)
    query_hash = hashlib.sha256(query.casefold().encode("utf-8")).hexdigest()[:20]

    def cached_search(provider: str, request_url: str, **request_kwargs: Any) -> dict[str, Any]:
        cache_file = search_cache / f"{provider.lower()}_{query_hash}.json"
        if cache_file.exists() and time.time() - cache_file.stat().st_mtime < 24 * 60 * 60:
            try:
                return json.loads(cache_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                cache_file.unlink(missing_ok=True)
        try:
            response = retry_request(session, "GET", request_url, **request_kwargs)
        except (requests.RequestException, RuntimeError) as exc:
            raise RuntimeError(f"{provider} video search failed: {exc}") from exc
        try:
            payload = response.json()
        finally:
            response.close()
        temporary = cache_file.with_suffix(cache_file.suffix + ".part")
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        temporary.replace(cache_file)
        return payload

    if api_keys.get("Pexels"):
        try:
            payload = cached_search("Pexels", PEXELS_URL,
                headers={"Authorization": api_keys["Pexels"]},
                params={"query": query, "orientation": "landscape", "size": "large", "per_page": 30})
            results["Pexels"] = payload.get("videos", [])
        except (requests.RequestException, RuntimeError) as exc:
            provider_errors.append(f"Pexels: {exc}")
    if api_keys.get("Pixabay"):
        try:
            payload = cached_search("Pixabay", PIXABAY_URL,
                params={"key": api_keys["Pixabay"], "q": query, "video_type": "film",
                        "order": "popular", "per_page": 30})
            results["Pixabay"] = payload.get("hits", [])
        except (requests.RequestException, RuntimeError) as exc:
            provider_errors.append(f"Pixabay: {exc}")
    if api_keys.get("Coverr"):
        try:
            payload = cached_search("Coverr", COVERR_URL,
                headers={"Authorization": f"Bearer {api_keys['Coverr']}"},
                params={"query": query, "page": 0, "page_size": 30, "sort": "popular", "urls": "true"})
            results["Coverr"] = payload.get("hits", [])
        except (requests.RequestException, RuntimeError) as exc:
            provider_errors.append(f"Coverr: {exc}")
    if provider_errors and results:
        print("Warning: " + "; ".join(provider_errors) + "; continuing with available provider(s).")
    elif provider_errors and not results:
        raise RuntimeError("; ".join(provider_errors))

    clips: list[dict[str, Any]] = []
    previously_used: list[dict[str, Any]] = []
    providers = list(results)
    # Interleave providers so a single source cannot fill all scene slots first.
    for rows in itertools.zip_longest(*(results[p] for p in providers)):
        for provider, video in zip(providers, rows):
            if not video:
                continue
            vid = str(video["id"])
            clip_key = f"{provider.lower()}:{vid}"
            is_reuse = clip_key in used
            if provider == "Pexels":
                files = sorted(video.get("video_files", []),
                               key=lambda f: (f.get("width", 0) < 1280, f.get("width", 0)), reverse=True)
                if not files:
                    continue
                download_url = files[0]["link"]
                source_url = video.get("url", download_url)
                photographer = video.get("user", {}).get("name", "Unknown")
                photographer_url = video.get("user", {}).get("url", "")
                title = f"Pexels video {vid}"
            elif provider == "Pixabay":
                renditions = video.get("videos", {})
                rendition = renditions.get("large") or renditions.get("medium") or renditions.get("small") or {}
                download_url = rendition.get("url")
                if not download_url:
                    continue
                source_url = video.get("pageURL", download_url)
                photographer = video.get("user", "Unknown")
                photographer_url = f"https://pixabay.com/users/{photographer}-{video.get('user_id', '')}/"
                title = video.get("tags", f"Pixabay video {vid}")
            else:
                download_url = video.get("urls", {}).get("mp4_download")
                if not download_url:
                    continue
                source_url = "https://coverr.co/"
                photographer = "Coverr"
                photographer_url = "https://coverr.co/"
                title = video.get("title", f"Coverr video {vid}")
            safe_vid = re.sub(r"[^A-Za-z0-9_-]", "_", vid)[:80] or "clip"
            target = cache / f"{provider.lower()}_{safe_vid}.mp4"
            if target.is_file() and target.stat().st_size > 0:
                try:
                    probe_duration(target)
                except (OSError, RuntimeError, ValueError):
                    target.unlink(missing_ok=True)
            if not target.is_file() or target.stat().st_size == 0:
                target.unlink(missing_ok=True)
                partial = target.with_suffix(target.suffix + ".part")
                partial.unlink(missing_ok=True)
                last_error: Exception | None = None
                for attempt in range(3):
                    try:
                        result = retry_request(session, "GET", download_url, stream=True)
                        try:
                            with partial.open("wb") as out:
                                for chunk in result.iter_content(1024 * 1024):
                                    if chunk:
                                        out.write(chunk)
                        finally:
                            result.close()
                        if not partial.is_file() or partial.stat().st_size == 0:
                            raise OSError("The video provider returned an empty file")
                        try:
                            probe_duration(partial)
                        except RuntimeError as exc:
                            raise OSError(f"The provider returned an invalid video file: {exc}") from exc
                        partial.replace(target)
                        last_error = None
                        break
                    except (requests.RequestException, OSError) as exc:
                        last_error = exc
                        partial.unlink(missing_ok=True)
                        if attempt < 2:
                            time.sleep(min(2 ** attempt, 8))
                if last_error:
                    raise RuntimeError(f"Could not download {provider} clip {vid}: {last_error}") from last_error
            clip = {"id": vid, "provider": provider, "title": title, "url": source_url,
                    "download_url": download_url, "path": target,
                    "photographer": photographer, "photographer_url": photographer_url,
                    "license": LICENSES[provider]}
            if is_reuse:
                previously_used.append(clip)
            else:
                used.add(clip_key)
                clips.append(clip)
            if len(clips) == count:
                return clips
    if len(clips) < min(2, count) and previously_used:
        shortage = count - len(clips)
        clips.extend(previously_used[:shortage])
        print(f"Warning: reusing {min(shortage, len(previously_used))} Pixabay/stock clip(s) for scene {scene['id']} because no more unused matches were available.")
    if not clips:
        names = " and ".join(providers) or "any configured provider"
        raise RuntimeError(f"No unused stock clips found on {names} for scene {scene['id']}")
    return clips


def write_credits(path: Path, clips: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.stem}.part{path.suffix}")
    with temporary.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["id", "provider", "title", "url", "photographer", "photographer_url", "license"])
        writer.writeheader()
        for c in clips:
            writer.writerow({k: c[k] for k in writer.fieldnames})
    temporary.replace(path)


def _ffmpeg_filter_path(path: Path) -> str:
    return path.resolve().as_posix().replace("\\", "\\\\").replace(":", r"\:").replace("'", r"\'")


def _drawtext_fontfile() -> Path | None:
    """Return an explicit system font path so FFmpeg does not depend on Fontconfig."""
    candidates = [
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "arial.ttf",
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "segoeui.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
    ]
    return next((font for font in candidates if font.is_file()), None)


def make_scene_video(scene: dict[str, Any], audio: Path, clips: list[dict[str, Any]], out: Path,
                     minimum: float, work: Path, subtitle_path: Path | None = None) -> float:
    audio_duration = probe_duration(audio)
    duration = matched_duration(audio_duration, minimum)
    clip_segments: list[Path] = []
    per_clip = duration / len(clips)
    for i, clip in enumerate(clips):
        seg = work / f"{scene['id']}_clip_{i}.mp4"
        # Each stock clip is looped to cover its assigned segment when it is short.
        _run_to_file([ffmpeg_binary(), "-y", "-stream_loop", "-1", "-i", str(clip["path"]), "-t", f"{per_clip:.3f}",
                      "-vf", "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,fps=30,setsar=1",
                      "-an", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(seg)], seg)
        clip_segments.append(seg)
    listing = work / f"{scene['id']}_clips.txt"
    listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in clip_segments), encoding="utf-8")
    visual = work / f"{scene['id']}_visual.mp4"
    _run_to_file([ffmpeg_binary(), "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(visual)], visual)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg_binary(), "-y", "-i", str(visual), "-i", str(audio), "-t", f"{duration:.3f}"]
    filters: list[str] = []
    if subtitle_path and subtitle_path.is_file():
        subtitles_file = _ffmpeg_filter_path(subtitle_path)
        # ASS carries the modern two-tone lower-third style. Keep a compact SRT
        # fallback for callers that pass an SRT directly.
        if subtitle_path.suffix.lower() == ".ass":
            filters.append(f"subtitles=filename='{subtitles_file}'")
        else:
            style = ("FontName=Arial,FontSize=34,Bold=1,PrimaryColour=&H00FFFFFF,"
                     "OutlineColour=&H80181210,BorderStyle=1,Outline=2.6,Shadow=1.4,"
                     "MarginV=64,Alignment=2,WrapStyle=2")
            filters.append(f"subtitles=filename='{subtitles_file}':force_style='{style}'")
    title = scene.get("chapter_title")
    if title:
        title_file = work / f"{scene['id']}_chapter.txt"
        title_file.write_text(title.strip(), encoding="utf-8")
        text_file = _ffmpeg_filter_path(title_file)
        fontfile = _drawtext_fontfile()
        if fontfile is None:
            raise RuntimeError("A system font is required for chapter-title overlays; install Arial or Segoe UI.")
        filters.append(f"drawtext=fontfile='{_ffmpeg_filter_path(fontfile)}':textfile='{text_file}':expansion=none:fontcolor=white:fontsize=42:box=1:boxcolor=black@0.40:boxborderw=15:x=72:y=70:enable='between(t,0,5)'")
    if filters:
        cmd += ["-vf", ",".join(filters)]
    cmd += ["-map", "0:v:0", "-map", "1:a:0", "-af", "apad,loudnorm=I=-16:TP=-1.5:LRA=11", "-t", f"{duration:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-shortest", str(out)]
    _run_to_file(cmd, out)
    return duration


def concat_scenes(scenes: list[Path], output: Path, work: Path) -> None:
    listing = work / "scenes.txt"
    listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in scenes), encoding="utf-8")
    _run_to_file([ffmpeg_binary(), "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(output)], output)


def write_srt(scenes: list[dict[str, Any]], narration_durations: list[float], path: Path,
              scene_durations: list[float] | None = None,
              word_timings: list[list[dict[str, Any]] | None] | None = None) -> None:
    def stamp(seconds: float) -> str:
        ms = round(seconds * 1000)
        h, ms = divmod(ms, 3_600_000); m, ms = divmod(ms, 60_000); s, ms = divmod(ms, 1000)
        return f"{h:02}:{m:02}:{s:02},{ms:03}"
    start = 0.0
    blocks = []
    offsets = scene_durations or narration_durations
    cue_number = 1
    alignments = word_timings or [None] * len(scenes)
    for scene, audio_duration, scene_duration, boundaries in zip(scenes, narration_durations, offsets, alignments):
        for local_start, local_end, caption in _caption_segments(
                scene["narration"], audio_duration, word_timings=boundaries):
            blocks.append(f"{cue_number}\n{stamp(start + local_start)} --> {stamp(start + local_end)}\n{caption}\n")
            cue_number += 1
        start += scene_duration
    _atomic_write_text(path, "\n".join(blocks))


def write_ass(scenes: list[dict[str, Any]], narration_durations: list[float], path: Path,
              scene_durations: list[float] | None = None,
              word_timings: list[list[dict[str, Any]] | None] | None = None) -> None:
    """Write styled burn-in captions; the separate SRT stays plain."""
    def stamp(seconds: float) -> str:
        centiseconds = max(0, round(seconds * 100))
        hours, centiseconds = divmod(centiseconds, 360_000)
        minutes, centiseconds = divmod(centiseconds, 6_000)
        whole_seconds, centiseconds = divmod(centiseconds, 100)
        return f"{hours}:{minutes:02}:{whole_seconds:02}.{centiseconds:02}"

    rows = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "PlayResX: 1920",
        "PlayResY: 1080",
        "",
        "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding",
        "Style: DeepFrame,Arial,34,&H00FFFFFF,&H0047C2FF,&H80181210,&H78060608,-1,0,0,0,100,100,0,0,1,2.6,1.4,2,100,100,64,1",
        "",
        "[Events]",
        "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
    ]
    start = 0.0
    offsets = scene_durations or narration_durations
    alignments = word_timings or [None] * len(scenes)
    for scene, audio_duration, scene_duration, boundaries in zip(scenes, narration_durations, offsets, alignments):
        for local_start, local_end, caption in _caption_segments(
                scene["narration"], audio_duration, max_words=6, max_line_chars=34,
                word_timings=boundaries):
            lines = [line.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")
                     for line in caption.splitlines()]
            if lines:
                # Highlight the final word of each short cue in warm amber, a
                # common creator-caption accent that remains legible in both languages.
                last_line_words = lines[-1].rsplit(" ", 1)
                if len(last_line_words) == 2:
                    lines[-1] = last_line_words[0] + " {\\c&H0047C2FF&}" + last_line_words[1] + "{\\c&H00FFFFFF&}"
                else:
                    lines[-1] = "{\\c&H0047C2FF&}" + lines[-1] + "{\\c&H00FFFFFF&}"
            text = r"\N".join(lines)
            rows.append(f"Dialogue: 0,{stamp(start + local_start)},{stamp(start + local_end)},DeepFrame,,0,0,0,,{text}")
        start += scene_duration
    _atomic_write_text(path, "\n".join(rows) + "\n")


def _caption_segments(text: str, duration: float, max_words: int = 6,
                      max_line_chars: int = 32,
                      word_timings: list[dict[str, Any]] | None = None) -> list[tuple[float, float, str]]:
    """Build compact subtitle cues from word timestamps or use text-based timing as fallback."""
    if word_timings:
        timed_words = []
        for item in word_timings:
            token = str(item.get("text", "")).strip()
            try:
                start = max(0.0, float(item.get("offset", 0)))
                end = min(duration, start + max(0.0, float(item.get("duration", 0))))
            except (TypeError, ValueError):
                continue
            if token and end > start:
                timed_words.append((token, start, end))
        if timed_words:
            groups: list[list[tuple[str, float, float]]] = []
            group: list[tuple[str, float, float]] = []
            chars = 0
            for timed_word in timed_words:
                token = timed_word[0]
                if group and (len(group) >= max_words or chars + len(token) + 1 > max_line_chars * 2):
                    groups.append(group)
                    group, chars = [], 0
                group.append(timed_word)
                chars += len(token) + (1 if len(group) > 1 else 0)
                if token.endswith((".", "!", "?", ";", ":")):
                    groups.append(group)
                    group, chars = [], 0
            if group:
                groups.append(group)

            def wrap_timed(tokens: list[tuple[str, float, float]]) -> str:
                lines: list[str] = []
                line = ""
                for token, _, _ in tokens:
                    candidate = f"{line} {token}".strip()
                    if line and len(candidate) > max_line_chars:
                        lines.append(line)
                        line = token
                    else:
                        line = candidate
                if line:
                    lines.append(line)
                return "\n".join(lines[:2])

            result = []
            previous_end = 0.0
            for group in groups:
                start = max(previous_end, group[0][1] - 0.035)
                end = min(duration, group[-1][2] + 0.09)
                if end <= start:
                    continue
                result.append((start, end, wrap_timed(group)))
                previous_end = end
            if result:
                return result

    words = re.findall(r"\S+", text.strip())
    if not words or duration <= 0:
        return []
    chunks: list[list[str]] = []
    current: list[str] = []
    current_len = 0
    for word in words:
        if current and (len(current) >= max_words or current_len + len(word) + 1 > max_line_chars * 2):
            chunks.append(current)
            current, current_len = [], 0
        current.append(word)
        current_len += len(word) + (1 if len(current) > 1 else 0)
        if word.endswith((".", "!", "?")):
            chunks.append(current)
            current, current_len = [], 0
    if current:
        chunks.append(current)

    def wrap(tokens: list[str]) -> str:
        lines: list[str] = []
        line = ""
        for token in tokens:
            candidate = f"{line} {token}".strip()
            if line and len(candidate) > max_line_chars:
                lines.append(line)
                line = token
            else:
                line = candidate
        if line:
            lines.append(line)
        return "\n".join(lines[:2])

    total = max(len(words), 1)
    result: list[tuple[float, float, str]] = []
    cursor = 0.0
    for index, chunk in enumerate(chunks):
        end = duration if index == len(chunks) - 1 else cursor + duration * len(chunk) / total
        result.append((cursor, end, wrap(chunk)))
        cursor = end
    return result

