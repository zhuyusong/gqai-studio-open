from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Any


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def probe(path: Path, ffprobe: str | None = None) -> dict[str, Any]:
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    command = ffprobe or os.environ.get("GQAI_FFPROBE", "ffprobe")
    completed = subprocess.run([
        command, "-v", "error", "-show_entries",
        "format=duration,size:stream=codec_type,width,height,avg_frame_rate",
        "-of", "json", str(path),
    ], check=True, capture_output=True, text=True, encoding="utf-8",
       errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    payload = json.loads(completed.stdout)
    streams = payload.get("streams", [])
    video = next((item for item in streams if item.get("codec_type") == "video"), None)
    duration = float(payload.get("format", {}).get("duration", 0))
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError(f"invalid media duration: {path}")
    value: dict[str, Any] = {
        "duration_seconds": round(duration, 6),
        "size_bytes": int(payload.get("format", {}).get("size") or path.stat().st_size),
        "has_audio": any(item.get("codec_type") == "audio" for item in streams),
        "has_video": video is not None,
    }
    if video:
        numerator, denominator = map(
            int, str(video.get("avg_frame_rate", "0/1")).split("/"))
        value.update(
            width=int(video["width"]), height=int(video["height"]),
            fps=numerator / denominator if denominator else 0,
            fps_num=numerator, fps_den=denominator,
        )
    return value


def atomic_json(path: Path, value: dict[str, Any]) -> None:
    payload = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=path.parent,
            prefix='.'+path.name+'-',suffix='.tmp',delete=False) as stream:
        temporary=Path(stream.name)
        stream.write(payload)
    try:
        for attempt in range(6):
            try:
                temporary.replace(path)
                break
            except PermissionError as exc:
                if getattr(exc,'winerror',None) not in {5,32,33} or attempt==5:
                    raise
                time.sleep(.02*2**attempt)
    finally:
        temporary.unlink(missing_ok=True)


def render_timeout(plan: dict[str, Any]) -> int:
    """Bound real frame work by output pixels, retaining the short-job floor."""
    work = plan['frames'] * plan['width'] * plan['height'] / (1080 * 1920)
    return max(600, min(7200, math.ceil(120 + work * 1.5)))


def prepare_browser_preview(source: Path, destination: Path) -> None:
    """Create a small VP8/Opus preview for embedded browsers without H.264."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".partial.webm")
    command = os.environ.get("GQAI_FFMPEG", "ffmpeg")
    try:
        subprocess.run([
            command, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
            "-i", str(source), "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", "scale=960:960:force_original_aspect_ratio=decrease:force_divisible_by=2",
            "-r", "15", "-c:v", "libvpx", "-deadline", "realtime",
            "-cpu-used", "5", "-b:v", "900k",
            "-c:a", "libopus", "-b:a", "64k", str(temporary),
        ], check=True, capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
