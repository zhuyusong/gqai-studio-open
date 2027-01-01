"""Create a stable base video whose duration is owned by the selected track."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import subprocess
import time
import uuid
from typing import Any

from .media import atomic_json, file_sha256, probe


SCHEMA = "gqai-roughcut-manifest-1.0"


def prepare_silent_video(source: Path, output: Path) -> dict:
    """Keep the original intact and create browser-compatible silent footage."""
    original = probe(source)
    if not original["has_video"]:
        raise ValueError("新素材不包含视频画面")
    if output.exists():
        raise FileExistsError(output)
    try:
        subprocess.run([
            os.environ.get("GQAI_FFMPEG", "ffmpeg"), "-hide_banner", "-nostdin",
            "-loglevel", "error", "-i", str(source), "-map", "0:v:0", "-an",
            "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-c:v", "libx264",
            "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(output),
        ], check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        media = probe(output)
        if media["has_audio"]:
            raise ValueError("新素材去原声处理失败")
    except Exception:
        output.unlink(missing_ok=True)
        raise
    return {"media": media, "source_had_audio": original["has_audio"],
            "original_audio_removed": True}


def _load_alignment(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    tokens = value.get("tokens")
    if not isinstance(tokens, list):
        raise ValueError("alignment must contain a tokens array")
    return {
        "source_uri": str(path.resolve()),
        "source_sha256": file_sha256(path),
        "tokens": tokens,
        "sentences": list(value.get("sentences", [])),
    }


def build(video: Path, output_directory: Path, *, voiceover: Path | None = None,
          duration_owner: str = "voice", fps: int = 30,
          alignment: Path | None = None, ffmpeg: str | None = None,
          ffprobe: str | None = None) -> dict[str, Any]:
    if duration_owner not in {"voice", "video", "shortest"}:
        raise ValueError("duration_owner must be voice, video, or shortest")
    if not 1 <= int(fps) <= 120:
        raise ValueError("fps must be between 1 and 120")
    video = video.resolve()
    voiceover = voiceover.resolve() if voiceover else None
    video_meta = probe(video, ffprobe)
    if not video_meta["has_video"]:
        raise ValueError("input does not contain video")
    voice_meta = probe(voiceover, ffprobe) if voiceover else None
    if voice_meta and not voice_meta["has_audio"]:
        raise ValueError("voiceover does not contain audio")
    if duration_owner == "voice" and not voice_meta:
        raise ValueError("voice duration requires --voiceover")
    durations = [float(video_meta["duration_seconds"])]
    if voice_meta:
        durations.append(float(voice_meta["duration_seconds"]))
    if duration_owner == "voice":
        target = float(voice_meta["duration_seconds"])
    elif duration_owner == "video":
        target = float(video_meta["duration_seconds"])
    else:
        target = min(durations)
    output_directory = output_directory.resolve()
    output_directory.mkdir(parents=True, exist_ok=True)
    output = output_directory / "base-video.mp4"
    manifest_path = output_directory / "roughcut-manifest.json"
    if output.exists() or manifest_path.exists():
        raise FileExistsError("rough-cut output already exists; use a new directory")
    encoder = ffmpeg or os.environ.get("GQAI_FFMPEG", "ffmpeg")
    command = [encoder, "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]
    if target > float(video_meta["duration_seconds"]) + .001:
        command += ["-stream_loop", "-1"]
    command += ["-i", str(video)]
    if voiceover:
        command += ["-i", str(voiceover)]
    command += ["-t", f"{target:.6f}", "-map", "0:v:0"]
    if voiceover:
        command += ["-map", "1:a:0"]
    elif video_meta["has_audio"]:
        command += ["-map", "0:a:0?"]
    command += [
        "-vf", f"fps={int(fps)}", "-c:v", "libx264", "-preset", "medium",
        "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
        "-ar", "48000", "-movflags", "+faststart", str(output),
    ]
    subprocess.run(command, check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    result = probe(output, ffprobe)
    manifest: dict[str, Any] = {
        "schema": SCHEMA,
        "job_id": uuid.uuid4().hex,
        "created_at": time.time(),
        "inputs": {
            "video": {"uri": str(video), "sha256": file_sha256(video), **video_meta},
            "voiceover": ({"uri": str(voiceover), "sha256": file_sha256(voiceover),
                           **voice_meta} if voiceover and voice_meta else None),
        },
        "policy": {
            "duration_owner": duration_owner,
            "video_looped": target > float(video_meta["duration_seconds"]) + .001,
            "video_trimmed": target < float(video_meta["duration_seconds"]) - .001,
            "audio_replaced": voiceover is not None,
            "source_audio_discarded": voiceover is not None,
            "video_play_count": max(1, math.ceil((target - .001) / float(video_meta["duration_seconds"]))),
        },
        "output": {
            "uri": str(output),
            "sha256": file_sha256(output),
            "duration_seconds": result["duration_seconds"],
            "width": result["width"],
            "height": result["height"],
            "fps": result["fps"],
            "has_audio": result["has_audio"],
        },
        "segments": [{
            "output_range_seconds": [0.0, result["duration_seconds"]],
            "source_policy": "loop_then_trim" if target > video_meta["duration_seconds"] else "trim",
        }],
        "alignment": _load_alignment(alignment),
    }
    atomic_json(manifest_path, manifest)
    return manifest
