"""Video orchestration for Aperture Vision Runtime v1."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any, Callable, Protocol

from .contract import FRAME_CONTRACT, SCHEMA, atomic_write_json, sha256, validate_tracks
from .mediapipe_backend import MediaPipeFaceMeasurer
from .tracking import Detection, FaceTracker, finalize_tracks


class Measurer(Protocol):
    models: list[dict[str, str]]
    def measure(self, bgr_frame: Any, timestamp_ms: int) -> list[Detection]: ...
    def close(self) -> None: ...


@dataclass(frozen=True)
class RuntimeConfig:
    low_confidence_threshold: float = 0.55
    detector_min_confidence: float = 0.25
    min_tracking_confidence: float = 0.5
    max_faces: int = 4
    max_track_age_frames: int = 8
    max_interpolation_gap_frames: int = 4
    max_hold_frames: int = 2
    smoothing_min_alpha: float = 0.28
    smoothing_beta: float = 5.0
    smoothing_dead_zone: float = 0.0015

    def validate(self) -> None:
        for name in ("low_confidence_threshold", "detector_min_confidence", "min_tracking_confidence"):
            value = getattr(self, name)
            if not 0 <= value <= 1:
                raise ValueError(f"{name} must be from 0 to 1")
        for name in (
            "max_faces", "max_track_age_frames", "max_interpolation_gap_frames", "max_hold_frames"
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < (1 if name == "max_faces" else 0):
                raise ValueError(f"{name} is invalid")


def _probe_video(path: Path) -> dict[str, int]:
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
    numerator_text, denominator_text = str(stream["avg_frame_rate"]).split("/", 1)
    return {
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "fps_numerator": int(numerator_text),
        "fps_denominator": int(denominator_text),
        "declared_frame_count": int(stream.get("nb_frames") or 0),
    }


def process_video(
    video_path: Path,
    output_path: Path,
    *,
    detector_model: Path | None = None,
    landmarker_model: Path | None = None,
    config: RuntimeConfig | None = None,
    measurer_factory: Callable[[], Measurer] | None = None,
) -> dict[str, Any]:
    config = config or RuntimeConfig()
    config.validate()
    video_path = video_path.resolve()
    if not video_path.is_file():
        raise FileNotFoundError(video_path)
    if output_path.resolve() == video_path:
        raise ValueError("output must not overwrite the input video")
    metadata = _probe_video(video_path)
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("OpenCV is unavailable; install the bundled algorithms") from exc

    if measurer_factory is None:
        if detector_model is None or landmarker_model is None:
            raise ValueError("detector_model and landmarker_model are required")
        for model in (detector_model, landmarker_model):
            if not model.is_file():
                raise FileNotFoundError(model)
        measurer_factory = lambda: MediaPipeFaceMeasurer(
            detector_model=detector_model,
            landmarker_model=landmarker_model,
            max_faces=config.max_faces,
            min_detection_confidence=config.detector_min_confidence,
            min_tracking_confidence=config.min_tracking_confidence,
        )

    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise RuntimeError(f"OpenCV could not open {video_path}")
    tracker = FaceTracker(
        confidence_threshold=config.low_confidence_threshold,
        max_age_frames=config.max_track_age_frames,
    )
    measurer = measurer_factory()
    frame_index = 0
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            timestamp_ms = round(
                frame_index * 1000 * metadata["fps_denominator"] / metadata["fps_numerator"]
            )
            tracker.add_frame(frame_index, measurer.measure(frame, timestamp_ms))
            frame_index += 1
    finally:
        capture.release()
        measurer.close()
    if frame_index == 0:
        raise RuntimeError("input video decoded zero frames")

    tracks = finalize_tracks(
        tracker.tracks,
        frame_count=frame_index,
        fps_numerator=metadata["fps_numerator"],
        fps_denominator=metadata["fps_denominator"],
        confidence_threshold=config.low_confidence_threshold,
        max_interpolation_gap_frames=config.max_interpolation_gap_frames,
        max_hold_frames=config.max_hold_frames,
        smoothing_min_alpha=config.smoothing_min_alpha,
        smoothing_beta=config.smoothing_beta,
        smoothing_dead_zone=config.smoothing_dead_zone,
    )
    result = {
        "schema": SCHEMA,
        "video": {
            "source_sha256": sha256(video_path),
            "width": metadata["width"],
            "height": metadata["height"],
            "fps": {
                "numerator": metadata["fps_numerator"],
                "denominator": metadata["fps_denominator"],
            },
            "frame_count": frame_index,
            "frame_contract": FRAME_CONTRACT,
        },
        "coordinate_system": {
            "origin": "top-left",
            "units": "normalized-image",
            "bbox": "[x, y, width, height]",
            "landmark": "[x, y, z]; z uses MediaPipe normalized depth",
            "rotation": "degrees; camera axes; positive yaw left, pitch down, roll clockwise",
        },
        "runtime": {
            "name": "Aperture Vision Runtime",
            "version": "1.0.0",
            "backend": "mediapipe-tasks",
            "models": measurer.models,
            "settings": asdict(config),
        },
        "policy": {
            "measurement_only": True,
            "selects_effects": False,
            "low_confidence_threshold": config.low_confidence_threshold,
            "low_confidence_behavior": "preserve measurement; exclude it from trusted smoothing anchors",
            "max_interpolation_gap_frames": config.max_interpolation_gap_frames,
            "interpolation": "linear geometry; shortest-path angles; trusted endpoints only",
            "smoothing": "dead-zone adaptive exponential moving average",
        },
        "tracks": tracks,
    }
    validate_tracks(result)
    atomic_write_json(output_path, result)
    return result
