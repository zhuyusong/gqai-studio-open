"""Video-to-PNG matte artifact orchestration."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any, Callable
import uuid

from .contract import (
    ARTIFACT_SCHEMA,
    FRAME_CONTRACT,
    sha256,
    validate_artifact,
    validate_bbox,
)
from .providers import MatteProvider, create_provider


@dataclass(frozen=True)
class GenerateRequest:
    video_path: Path
    artifact_dir: Path
    bbox_norm: list[float]
    provider: str = "default"
    models_dir: Path | None = None
    downsample_ratio: float | None = None
    device: str = "auto"


def _probe(path: Path) -> dict[str, int]:
    ffprobe = shutil.which("ffprobe") or shutil.which("ffprobe.exe")
    if not ffprobe:
        raise RuntimeError("ffprobe is required")
    completed = subprocess.run(
        [
            ffprobe, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height,avg_frame_rate,nb_frames",
            "-of", "json", str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode:
        raise RuntimeError(f"ffprobe failed: {completed.stderr[-2000:]}")
    streams = json.loads(completed.stdout).get("streams", [])
    if not streams:
        raise RuntimeError("input has no video stream")
    stream = streams[0]
    numerator, denominator = (int(value) for value in stream["avg_frame_rate"].split("/", 1))
    return {
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "fps_numerator": numerator,
        "fps_denominator": denominator,
        "declared_frame_count": int(stream.get("nb_frames") or 0),
    }


def generate_matte(
    request: GenerateRequest,
    *,
    provider_factory: Callable[[], MatteProvider] | None = None,
) -> Path:
    import cv2

    video_path = request.video_path.resolve()
    artifact_dir = request.artifact_dir.resolve()
    if not video_path.is_file():
        raise FileNotFoundError(video_path)
    if artifact_dir.exists():
        raise FileExistsError(f"artifact directory already exists: {artifact_dir}")
    bbox = validate_bbox(request.bbox_norm, "bbox_norm")
    metadata = _probe(video_path)
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise RuntimeError(f"OpenCV could not open {video_path}")
    provider = provider_factory() if provider_factory else create_provider(
        request.provider,
        models_dir=request.models_dir,
        downsample_ratio=request.downsample_ratio,
        device=request.device,
    )
    temporary = artifact_dir.with_name(f".{artifact_dir.name}.{uuid.uuid4().hex}.tmp")
    masks_dir = temporary / "masks"
    masks_dir.mkdir(parents=True, exist_ok=False)
    frames: list[dict[str, Any]] = []
    frame_index = 0
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if frame_index == 0:
                pixel_bbox = (
                    round(bbox[0] * metadata["width"]),
                    round(bbox[1] * metadata["height"]),
                    round(bbox[2] * metadata["width"]),
                    round(bbox[3] * metadata["height"]),
                )
                result = provider.initialize(frame, pixel_bbox)
            else:
                result = provider.process(frame)
            if result.mask is None or result.mask.shape != frame.shape[:2]:
                raise RuntimeError(f"provider returned an invalid mask at frame {frame_index}")
            target = masks_dir / f"frame-{frame_index:06d}.png"
            encoded, png = cv2.imencode(".png", result.mask, [cv2.IMWRITE_PNG_COMPRESSION, 6])
            if not encoded:
                raise RuntimeError(f"could not write {target}")
            # OpenCV's native image file I/O uses narrow Windows paths.
            target.write_bytes(png.tobytes())
            frames.append({
                "frame_index": frame_index,
                "timestamp_ms": round(
                    frame_index * 1000 * metadata["fps_denominator"] / metadata["fps_numerator"]
                ),
                "uri": f"masks/{target.name}",
                "sha256": sha256(target),
                "status": result.status,
                "confidence": round(float(result.confidence), 6),
            })
            frame_index += 1
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    finally:
        capture.release()
    if frame_index == 0:
        shutil.rmtree(temporary, ignore_errors=True)
        raise RuntimeError("input decoded zero frames")
    if metadata["declared_frame_count"] and frame_index != metadata["declared_frame_count"]:
        shutil.rmtree(temporary, ignore_errors=True)
        raise RuntimeError(
            f"decoded {frame_index} frames but the source declares {metadata['declared_frame_count']}"
        )
    artifact = {
        "schema": ARTIFACT_SCHEMA,
        "source_video": {
            "sha256": sha256(video_path),
            "width": metadata["width"],
            "height": metadata["height"],
            "fps": {
                "numerator": metadata["fps_numerator"],
                "denominator": metadata["fps_denominator"],
            },
            "frame_count": frame_index,
            "frame_contract": FRAME_CONTRACT,
        },
        "target": {"type": "first_frame_bbox", "frame_index": 0, "bbox_norm": bbox},
        "format": {
            "container": "png_sequence",
            "pixel_format": "gray8",
            "semantics": "0=background,255=target",
            "filename_pattern": "masks/frame-%06d.png",
        },
        "producer": {
            "runtime": "gqai-matte",
            "version": "0.1.0",
            "provider": provider.name,
            "provider_version": provider.version,
        },
        "policy": {"measurement_only": True, "selects_effects": False},
        "frames": frames,
    }
    validate_artifact(artifact, artifact_dir=temporary, verify_files=True)
    (temporary / "matte.json").write_text(
        json.dumps(artifact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    artifact_dir.parent.mkdir(parents=True, exist_ok=True)
    temporary.replace(artifact_dir)
    return artifact_dir / "matte.json"
