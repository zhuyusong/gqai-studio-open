"""Pure helpers used by the local GQAI Core Studio UI."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any

from .contracts import atomic_write_json, load_json, sha256, validate_execution_table
from .errors import CapabilityMissingError, WorkspacePathError
from .vision_contract import VISION_SCHEMA, load_vision_tracks


DEMO_PRESETS = {
    "固体唇蜜｜冰雪飘动": "solid-lip-gloss",
    "秋天奶茶｜羽化擦开": "autumn-milk-tea",
    "因为减肥｜人物前景": "diet-cutout",
    "仅验证基础视频": "",
}

VISION_MODEL_FILES = (
    "blaze_face_short_range.tflite",
    "face_landmarker.task",
)


@dataclass(frozen=True)
class VideoInfo:
    width: int
    height: int
    fps: int
    duration_seconds: float
    duration_frames: int


def _inside(path: Path, workspace: Path, label: str) -> Path:
    candidate = path.resolve()
    root = workspace.resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        raise WorkspacePathError(
            f"{label} must be inside the selected workspace",
            phase="studio",
            details={"path": str(candidate), "workspace": str(root)},
        ) from None
    return candidate


def _frame_rate(value: str) -> int:
    try:
        numerator, denominator = value.split("/", 1)
        rate = float(numerator) / float(denominator)
    except (ValueError, ZeroDivisionError) as exc:
        raise CapabilityMissingError(
            "ffprobe returned an invalid frame rate",
            phase="studio",
            details={"frame_rate": value},
        ) from exc
    rounded = int(round(rate))
    if rounded < 1 or rounded > 240:
        raise CapabilityMissingError(
            "video frame rate is outside the supported range",
            phase="studio",
            details={"frame_rate": rate},
        )
    return rounded


def probe_video(path: Path) -> VideoInfo:
    ffprobe = shutil.which("ffprobe") or shutil.which("ffprobe.exe")
    if not ffprobe:
        raise CapabilityMissingError(
            "ffprobe is required to create a test execution table",
            phase="studio",
        )
    completed = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,avg_frame_rate:format=duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode:
        raise CapabilityMissingError(
            "ffprobe could not inspect the selected video",
            phase="studio",
            details={"path": str(path), "stderr": completed.stderr[-2000:]},
        )
    try:
        result = json.loads(completed.stdout)
        stream = result["streams"][0]
        width = int(stream["width"])
        height = int(stream["height"])
        fps = _frame_rate(str(stream["avg_frame_rate"]))
        duration = float(result["format"]["duration"])
    except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise CapabilityMissingError(
            "ffprobe returned incomplete video metadata",
            phase="studio",
            details={"path": str(path)},
        ) from exc
    frames = max(1, int(math.floor(duration * fps + 1e-6)))
    return VideoInfo(width, height, fps, duration, frames)


def build_demo_table(
    video: Path,
    workspace: Path,
    info: VideoInfo,
    preset: str,
) -> dict[str, Any]:
    source = _inside(video, workspace, "base video")
    if preset not in set(DEMO_PRESETS.values()):
        raise CapabilityMissingError(
            "unknown Studio demo preset",
            phase="studio",
            details={"preset": preset},
        )
    effects: list[dict[str, Any]] = []
    if preset:
        required_frames = info.fps * 5
        if info.duration_frames < required_frames:
            raise CapabilityMissingError(
                "reference-scene demos require a video of at least five seconds",
                phase="studio",
                details={
                    "duration_seconds": round(info.duration_seconds, 3),
                    "required_seconds": 5,
                },
            )
        effects.append({
            "effect_id": "GQAI_REFERENCE_SCENE@1",
            "range": [0, required_frames],
            "params": {"preset": preset},
        })
    table = {
        "schema": "gqai-execution-table-1.0",
        "project": {
            "width": info.width,
            "height": info.height,
            "fps": info.fps,
            "duration_frames": info.duration_frames,
            "frame_contract": "zero-based half-open [start, end)",
        },
        "assets": {
            "base_video": {
                "uri": source.relative_to(workspace.resolve()).as_posix(),
                "sha256": sha256(source),
            },
        },
        "effects": effects,
        "subtitles": [],
        "audio": {"sfx_events": []},
    }
    return validate_execution_table(table)


def write_demo_table(
    target: Path,
    video: Path,
    workspace: Path,
    preset: str,
) -> tuple[dict[str, Any], VideoInfo]:
    destination = _inside(target, workspace, "execution table")
    info = probe_video(video)
    table = build_demo_table(video, workspace, info, preset)
    atomic_write_json(destination, table)
    return table, info


def default_vision_models_dir() -> Path:
    """Return the bundled algorithm layer's local model directory."""
    return Path(__file__).resolve().parents[2] / "algorithms" / "runtime" / "models"


def find_vision_executable() -> Path:
    """Locate the bundled Vision algorithm without importing its native dependencies."""
    candidates: list[Path] = []
    override = os.environ.get("GQAI_VISION_COMMAND", "").strip()
    if override:
        candidates.append(Path(override))
    algorithms = Path(__file__).resolve().parents[2] / "algorithms" / ".venv"
    candidates.extend((
        algorithms / ("Scripts/python.exe" if os.name == "nt" else "bin/python"),
    ))
    discovered = shutil.which("aperture-vision") or shutil.which("aperture-vision.exe")
    if discovered:
        candidates.append(Path(discovered))
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if resolved.is_file():
            return resolved
    raise CapabilityMissingError(
        "Aperture Vision Runtime is not installed",
        phase="studio-vision",
        details={
            "hint": "run gqai-core/algorithms/install-local.ps1 or set GQAI_VISION_COMMAND",
        },
    )


def _run_vision(arguments: list[str]) -> str:
    executable = find_vision_executable()
    algorithm_root = Path(__file__).resolve().parents[2] / "algorithms"
    bundled = algorithm_root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    command = [str(executable), *arguments]
    environment = None
    if executable == bundled.resolve():
        command = [str(executable), "-m", "aperture_vision.cli", *arguments]
        environment = os.environ.copy()
        environment["PYTHONPATH"] = os.pathsep.join(filter(None, (
            str(algorithm_root / "src"), environment.get("PYTHONPATH", ""),
        )))
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env=environment,
    )
    if completed.returncode:
        raise CapabilityMissingError(
            "Aperture Vision Runtime failed",
            phase="studio-vision",
            details={
                "command": arguments[0] if arguments else "",
                "exit_code": completed.returncode,
                "stderr": completed.stderr[-4000:],
            },
        )
    return completed.stdout.strip()


def fetch_vision_models(models: Path) -> str:
    destination = models.expanduser().resolve()
    return _run_vision(["fetch-models", str(destination)])


def run_vision_tracking(
    video: Path,
    output: Path,
    models: Path,
    workspace: Path,
) -> tuple[list[dict[str, Any]], str]:
    source = _inside(video, workspace, "Vision input video")
    destination = _inside(output, workspace, "Vision tracks output")
    if not source.is_file():
        raise WorkspacePathError(
            "Vision input video does not exist",
            phase="studio-vision",
            details={"path": str(source)},
        )
    model_root = models.expanduser().resolve()
    missing = [name for name in VISION_MODEL_FILES if not (model_root / name).is_file()]
    if missing:
        raise CapabilityMissingError(
            "Vision model files are missing",
            phase="studio-vision",
            details={"models": str(model_root), "missing": missing},
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    output_text = _run_vision([
        "track",
        str(source),
        str(destination),
        "--models",
        str(model_root),
    ])
    if not destination.is_file():
        raise CapabilityMissingError(
            "Vision Runtime completed without creating a tracks file",
            phase="studio-vision",
            details={"path": str(destination)},
        )
    return vision_track_options(destination), output_text


def vision_track_options(path: Path) -> list[dict[str, Any]]:
    value = load_json(path)
    if value.get("schema") != VISION_SCHEMA or not isinstance(value.get("tracks"), list):
        raise CapabilityMissingError(
            f"tracks file must use {VISION_SCHEMA}",
            phase="studio-vision",
            details={"path": str(path)},
        )
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, track in enumerate(value["tracks"]):
        if not isinstance(track, dict):
            raise CapabilityMissingError(
                "Vision tracks contain an invalid track",
                phase="studio-vision",
                details={"index": index},
            )
        track_id = str(track.get("track_id", ""))
        frame_range = track.get("frame_range")
        samples = track.get("samples")
        if (
            not track_id.startswith("face-")
            or track_id in seen
            or not isinstance(frame_range, list)
            or len(frame_range) != 2
            or not all(isinstance(item, int) and not isinstance(item, bool) for item in frame_range)
            or not isinstance(samples, list)
        ):
            raise CapabilityMissingError(
                "Vision tracks contain invalid track metadata",
                phase="studio-vision",
                details={"index": index},
            )
        seen.add(track_id)
        visible = 0
        measured = 0
        for sample in samples:
            if not isinstance(sample, dict):
                continue
            trajectory = sample.get("trajectory", {})
            measurement = sample.get("measurement", {})
            if isinstance(trajectory, dict) and trajectory.get("status") != "missing":
                visible += 1
            if isinstance(measurement, dict) and measurement.get("status") == "detected":
                measured += 1
        result.append({
            "track_id": track_id,
            "frame_range": frame_range,
            "samples": len(samples),
            "visible_frames": visible,
            "measured_frames": measured,
        })
    return result


def write_face_tracked_table(
    source_table: Path,
    target_table: Path,
    tracks_path: Path,
    workspace: Path,
    track_id: str,
    *,
    anchor_landmark: str = "forehead",
    color: str = "#ff477e",
    size_bbox_ratio: float = 0.48,
) -> dict[str, Any]:
    root = workspace.resolve()
    source = _inside(source_table, root, "source execution table")
    target = _inside(target_table, root, "Vision execution table")
    tracks_file = _inside(tracks_path, root, "Vision tracks asset")
    if target == source:
        raise WorkspacePathError(
            "Vision execution table must be saved as a new file",
            phase="studio-vision",
            details={"path": str(source)},
        )
    table = validate_execution_table(load_json(source))
    project = table["project"]
    base = table["assets"]["base_video"]
    base_path = _inside(root / Path(str(base["uri"])), root, "base video")
    if not base_path.is_file() or sha256(base_path).lower() != str(base["sha256"]).lower():
        raise CapabilityMissingError(
            "execution table base video is missing or its SHA-256 changed",
            phase="studio-vision",
            details={"path": str(base_path)},
        )
    tracks = load_vision_tracks(
        tracks_file,
        expected_video_sha256=str(base["sha256"]),
        width=int(project["width"]),
        height=int(project["height"]),
        fps=int(project["fps"]),
        duration_frames=int(project["duration_frames"]),
    )
    selected = next(
        (item for item in tracks["tracks"] if item.get("track_id") == track_id),
        None,
    )
    if selected is None:
        raise CapabilityMissingError(
            "selected face track does not exist",
            phase="studio-vision",
            details={"track_id": track_id},
        )
    effect = {
        "effect_id": "FACE_TRACKED_HEART@1",
        "range": list(selected["frame_range"]),
        "params": {
            "tracks_asset_uri": tracks_file.relative_to(root).as_posix(),
            "track_id": track_id,
            "anchor_landmark": anchor_landmark,
            "offset_bbox": [0.0, -0.24],
            "size_bbox_ratio": float(size_bbox_ratio),
            "roll_gain": 1.0,
            "yaw_gain": 0.15,
            "low_confidence_opacity": 0.3,
            "color": color,
        },
    }
    table["effects"] = [
        item for item in table.get("effects", [])
        if not (
            item.get("effect_id") == "FACE_TRACKED_HEART@1"
            and item.get("params", {}).get("track_id") == track_id
        )
    ]
    table["effects"].append(effect)
    table["effects"].sort(key=lambda item: item["range"])
    table = validate_execution_table(table)
    atomic_write_json(target, table)
    return table


def execution_summary(path: Path) -> dict[str, Any]:
    table = validate_execution_table(load_json(path))
    project = table["project"]
    fps = int(project["fps"])
    effects = []
    for item in table.get("effects", []):
        start, end = item["range"]
        effects.append({
            "effect_id": item["effect_id"],
            "start_seconds": round(start / fps, 3),
            "duration_seconds": round((end - start) / fps, 3),
        })
    return {
        "schema": table["schema"],
        "resolution": f'{project["width"]} × {project["height"]}',
        "fps": fps,
        "frames": int(project["duration_frames"]),
        "duration_seconds": round(project["duration_frames"] / fps, 3),
        "base_video_uri": table["assets"]["base_video"]["uri"],
        "effects": effects,
        "subtitles": len(table.get("subtitles", [])),
        "sfx_events": len(table.get("audio", {}).get("sfx_events", [])),
    }


def video_info_dict(info: VideoInfo) -> dict[str, Any]:
    return asdict(info)
