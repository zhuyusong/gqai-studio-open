"""Import a local source and execute a JSON composition through ExecutionService."""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

from .composition_contract import (
    COMPOSITION_EFFECT, SOURCE_ID, composition_source_requirements,
    validate_composition,
)
from .contracts import atomic_write_json, load_json, sha256, validate_execution_table
from .errors import ContractError, CoreError, RenderFailedError
from .executor import execute
from .workspace import resolve_in_workspace

REQUEST_SCHEMA = "gqai-composition-request-1.0"


def _run(command: list[str]) -> subprocess.CompletedProcess:
    completed = subprocess.run(command, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if completed.returncode:
        raise RenderFailedError("media command failed", phase="composition",
                                details={"command": command, "stderr": completed.stderr[-3000:]})
    return completed


def probe(path: Path) -> dict[str, Any]:
    result = _run([shutil.which("ffprobe") or "ffprobe", "-v", "error",
                   "-show_streams", "-show_format", "-of", "json", str(path)])
    return json.loads(result.stdout)


def validate_request(request: dict[str, Any]) -> dict[str, Any]:
    if request.get("schema") != REQUEST_SCHEMA or set(request) - {"schema", "source", "assets", "project", "effects"}:
        raise ContractError("unsupported composition request", phase="validation")
    source = request.get("source")
    if (not isinstance(source, dict) or not isinstance(source.get("uri"), str)
            or not source["uri"].strip() or set(source) - {"uri", "start_seconds"}):
        raise ContractError("source.uri must identify a local video", phase="validation")
    start = source.get("start_seconds", 0)
    if type(start) not in (int, float) or not math.isfinite(start) or start < 0:
        raise ContractError("source.start_seconds must be finite and non-negative", phase="validation")
    extra_assets = request.get("assets", {})
    if not isinstance(extra_assets, dict):
        raise ContractError("assets must be an object", phase="validation")
    table_assets = {"base_video": {"uri": "source.mp4", "sha256": "0" * 64}}
    for asset_id, asset in extra_assets.items():
        if (not isinstance(asset_id, str) or not SOURCE_ID.fullmatch(asset_id)
                or asset_id == "base_video" or not isinstance(asset, dict)
                or set(asset) - {"uri", "start_seconds"}
                or not isinstance(asset.get("uri"), str) or not asset["uri"].strip()):
            raise ContractError("invalid composition asset", phase="validation",
                                details={"asset_id": str(asset_id)})
        asset_start = asset.get("start_seconds", 0)
        if type(asset_start) not in (int, float) or not math.isfinite(asset_start) or asset_start < 0:
            raise ContractError("asset start_seconds must be finite and non-negative",
                                phase="validation", details={"asset_id": asset_id})
        table_assets[asset_id] = {"uri": f"asset-{asset_id}.mp4", "sha256": "0" * 64}
    table = {
        "schema": "gqai-execution-table-1.0", "project": deepcopy(request.get("project")),
        "assets": table_assets,
        "effects": deepcopy(request.get("effects")), "subtitles": [], "audio": {"sfx_events": []},
    }
    validate_execution_table(table)
    project = table["project"]
    if project["width"] % 2 or project["height"] % 2:
        raise ContractError("H.264 output dimensions must be even", phase="validation")
    previous_end = 0
    for effect in table["effects"]:
        if effect["effect_id"] != COMPOSITION_EFFECT:
            raise ContractError("composition requests require LAYER_COMPOSITION@1 effects", phase="validation")
        start_frame, end = effect["range"]
        if start_frame < previous_end:
            raise ContractError("opaque compositions must not overlap", phase="validation")
        previous_end = end
        effect["params"] = validate_composition(
            effect["params"], end - start_frame,
            available_sources=set(table_assets),
        )
    return table


def run(request_path: Path, output_dir: Path) -> dict[str, Any]:
    request = load_json(request_path)
    table = validate_request(request)
    source = Path(request["source"]["uri"])
    if not source.is_absolute():
        source = request_path.parent / source
    source = source.resolve()
    if not source.is_file():
        raise ContractError("source video does not exist", phase="validation", details={"path": str(source)})
    output_dir = resolve_in_workspace(output_dir)
    if output_dir.exists():
        raise ContractError("output directory must be new", phase="validation", details={"path": str(output_dir)})
    metadata = probe(source)
    video_stream = next((s for s in metadata["streams"] if s["codec_type"] == "video"), None)
    if video_stream is None:
        raise ContractError("source has no video stream", phase="validation")
    p = table["project"]
    duration = p["duration_frames"] / p["fps"]
    source_start = float(request["source"].get("start_seconds", 0))
    available = float(video_stream.get("duration") or metadata["format"]["duration"])
    if available + 0.001 < source_start + duration:
        raise ContractError("source is shorter than the requested interval", phase="validation")
    source_hash = sha256(source)
    output_dir.mkdir(parents=True, exist_ok=False)
    atomic_write_json(output_dir / "request.json", request)
    provenance = {
        "source": str(source), "source_sha256": source_hash,
        "request_sha256": sha256(output_dir / "request.json"),
        "source_interval_seconds": [source_start, source_start + duration],
        "assets": {},
    }
    normalized = output_dir / "source.mp4"
    print("Preparing source frames and audio...", file=sys.stderr, flush=True)
    command = [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-nostdin", "-n",
               "-ss", str(source_start), "-i", str(source), "-t", str(duration),
               "-map", "0:v:0", "-map", "0:a:0?", "-vf",
               f"fps={p['fps']},scale={p['width']}:{p['height']}:force_original_aspect_ratio=increase,crop={p['width']}:{p['height']},setsar=1",
               "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(normalized)]
    _run(command)
    if sha256(source) != source_hash:
        raise ContractError("source changed during import", phase="composition")
    normalized_probe = probe(normalized)
    stream = next(s for s in normalized_probe["streams"] if s["codec_type"] == "video")
    if int(stream.get("nb_frames", 0)) != p["duration_frames"]:
        raise RenderFailedError("source normalization produced the wrong frame count", phase="composition")
    table["assets"]["base_video"]["sha256"] = sha256(normalized)
    # Store a workspace-relative URI so the normal CLI can reproduce the job.
    from .workspace import workspace_root
    table["assets"]["base_video"]["uri"] = normalized.relative_to(workspace_root()).as_posix()
    requirements = composition_source_requirements(table["effects"])
    for asset_id, specification in request.get("assets", {}).items():
        original = Path(specification["uri"])
        if not original.is_absolute():
            original = request_path.parent / original
        original = original.resolve()
        if not original.is_file():
            raise ContractError("composition asset does not exist", phase="validation",
                                details={"asset_id": asset_id, "path": str(original)})
        original_hash = sha256(original)
        asset_meta = probe(original)
        asset_video = next((s for s in asset_meta["streams"] if s["codec_type"] == "video"), None)
        if asset_video is None:
            raise ContractError("composition asset has no video stream", phase="validation",
                                details={"asset_id": asset_id})
        count = requirements.get(asset_id, p["duration_frames"])
        asset_duration = count / p["fps"]
        asset_start = float(specification.get("start_seconds", 0))
        available = float(asset_video.get("duration") or asset_meta["format"]["duration"])
        if available + 0.001 < asset_start + asset_duration:
            raise ContractError("composition asset is shorter than its requested interval",
                                phase="validation", details={"asset_id": asset_id})
        prepared = output_dir / f"asset-{asset_id}.mp4"
        _run([shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-nostdin", "-n",
              "-ss", str(asset_start), "-i", str(original), "-t", str(asset_duration),
              "-map", "0:v:0", "-an", "-vf",
              f"fps={p['fps']},scale={p['width']}:{p['height']}:force_original_aspect_ratio=increase,crop={p['width']}:{p['height']},setsar=1",
              "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
              "-movflags", "+faststart", str(prepared)])
        prepared_meta = probe(prepared)
        prepared_video = next(s for s in prepared_meta["streams"] if s["codec_type"] == "video")
        if int(prepared_video.get("nb_frames", 0)) != count:
            raise RenderFailedError("composition asset normalization produced the wrong frame count",
                                    phase="composition", details={"asset_id": asset_id})
        if sha256(original) != original_hash:
            raise ContractError("composition asset changed during import", phase="composition",
                                details={"asset_id": asset_id})
        table["assets"][asset_id] = {
            "uri": prepared.relative_to(workspace_root()).as_posix(),
            "sha256": sha256(prepared),
        }
        provenance["assets"][asset_id] = {
            "source": str(original), "source_sha256": original_hash,
            "source_interval_seconds": [asset_start, asset_start + asset_duration],
        }
    atomic_write_json(output_dir / "source-provenance.json", provenance)
    table_path = output_dir / "execution.json"
    atomic_write_json(table_path, table)
    print("Generating/reusing matte resources, then rendering JSON layers...", file=sys.stderr, flush=True)
    final = output_dir / "test-video.mp4"
    report = execute(table_path, normalized, final, backend="hyperframes")
    actual = probe(final)
    stream = next(s for s in actual["streams"] if s["codec_type"] == "video")
    checks = {
        "frame_count": int(stream.get("nb_frames", 0)) == p["duration_frames"],
        "dimensions": (stream["width"], stream["height"]) == (p["width"], p["height"]),
        "frame_rate": stream["avg_frame_rate"] == f"{p['fps']}/1",
        "duration": abs(float(stream["duration"]) - duration) <= 1 / p["fps"],
        "audio_present": (not any(s["codec_type"] == "audio" for s in metadata["streams"])
                          or any(s["codec_type"] == "audio" for s in actual["streams"])),
    }
    verification = {"checks": checks, "passed": all(checks.values()), "output_sha256": sha256(final),
                    "execution_table_sha256": sha256(table_path), "media": actual,
                    "visual_review": "not_automatically_verified"}
    atomic_write_json(output_dir / "verification.json", verification)
    if not verification["passed"]:
        raise RenderFailedError("composition output verification failed", phase="verification", details=checks)
    return {"status": "completed", "output": str(final), "execution_table": str(table_path),
            "verification": str(output_dir / "verification.json"), "job_id": report["job_id"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("output_directory", type=Path)
    args = parser.parse_args()
    try:
        result = run(args.request.resolve(), args.output_directory)
    except CoreError as exc:
        print(json.dumps({"status": "failed", "error": exc.to_dict()}, ensure_ascii=False, indent=2), file=sys.stderr)
        raise SystemExit(2) from exc
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
