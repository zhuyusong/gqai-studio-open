"""Strict consumer-side checks for the independent Aperture Vision contract."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .errors import AssetMismatchError, CapabilityMissingError


VISION_SCHEMA = "aperture-vision-tracks-1.0"
_MEASUREMENT_STATUSES = {"detected", "low_confidence", "missing"}
_TRAJECTORY_STATUSES = {"measured", "interpolated", "held", "missing"}
_LANDMARK_NAMES = {
    "forehead", "chin", "nose_tip", "right_eye_outer", "right_eye_inner",
    "left_eye_inner", "left_eye_outer", "mouth_right", "mouth_left",
}


def _invalid(message: str, field: str) -> None:
    raise CapabilityMissingError(
        f"invalid {VISION_SCHEMA}: {message}",
        phase="routing",
        details={"schema": VISION_SCHEMA, "field": field},
    )


def _finite(value: Any, field: str, low: float | None = None, high: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        _invalid("expected a finite number", field)
    number = float(value)
    if low is not None and number < low or high is not None and number > high:
        _invalid("number is outside its allowed range", field)
    return number


def _geometry(value: Any, field: str) -> None:
    if not isinstance(value, dict):
        _invalid("geometry must be an object", field)
    bbox = value.get("bbox_norm")
    if not isinstance(bbox, list) or len(bbox) != 4:
        _invalid("bbox_norm must contain four numbers", f"{field}.bbox_norm")
    for index, item in enumerate(bbox):
        _finite(item, f"{field}.bbox_norm[{index}]", 0, 1)
    if bbox[2] <= 0 or bbox[3] <= 0 or bbox[0] + bbox[2] > 1.000001 or bbox[1] + bbox[3] > 1.000001:
        _invalid("bbox_norm must be positive and inside the image", f"{field}.bbox_norm")
    landmarks = value.get("landmarks_norm")
    if not isinstance(landmarks, dict) or set(landmarks) != _LANDMARK_NAMES:
        _invalid("landmarks_norm must contain the nine v1 named landmarks", f"{field}.landmarks_norm")
    for name, point in landmarks.items():
        if not isinstance(point, list) or len(point) != 3:
            _invalid("landmark must contain [x, y, z]", f"{field}.landmarks_norm.{name}")
        _finite(point[0], f"{field}.landmarks_norm.{name}[0]", 0, 1)
        _finite(point[1], f"{field}.landmarks_norm.{name}[1]", 0, 1)
        _finite(point[2], f"{field}.landmarks_norm.{name}[2]")
    rotation = value.get("head_rotation_deg")
    if not isinstance(rotation, dict):
        _invalid("head_rotation_deg must be an object", f"{field}.head_rotation_deg")
    for axis in ("yaw", "pitch", "roll"):
        _finite(rotation.get(axis), f"{field}.head_rotation_deg.{axis}", -180, 180)


def load_vision_tracks(
    path: Path,
    *,
    expected_video_sha256: str,
    width: int,
    height: int,
    fps: int,
    duration_frames: int,
) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        _invalid(f"cannot read track asset: {exc}", "$")
    if not isinstance(value, dict) or value.get("schema") != VISION_SCHEMA:
        _invalid("unsupported schema", "$.schema")
    if not isinstance(value.get("runtime"), dict):
        _invalid("runtime must be an object", "$.runtime")
    video = value.get("video")
    if not isinstance(video, dict):
        _invalid("video must be an object", "$.video")
    source_hash = str(video.get("source_sha256", ""))
    if source_hash.lower() != expected_video_sha256.lower():
        raise AssetMismatchError(
            "vision tracks were measured from a different base video",
            phase="routing",
            details={"expected": expected_video_sha256, "actual": source_hash, "path": str(path)},
        )
    if video.get("width") != width or video.get("height") != height or video.get("frame_count") != duration_frames:
        _invalid("video dimensions or frame count do not match the project", "$.video")
    if video.get("frame_contract") != "zero-based half-open [start, end)":
        _invalid("unsupported frame contract", "$.video.frame_contract")
    track_fps = video.get("fps")
    if (
        not isinstance(track_fps, dict)
        or not isinstance(track_fps.get("numerator"), int)
        or not isinstance(track_fps.get("denominator"), int)
        or track_fps["denominator"] <= 0
        or abs(track_fps["numerator"] / track_fps["denominator"] - fps) > 1e-6
    ):
        _invalid("video fps does not match the project", "$.video.fps")
    policy = value.get("policy")
    if not isinstance(policy, dict) or policy.get("measurement_only") is not True or policy.get("selects_effects") is not False:
        _invalid("policy must be measurement-only and must not select effects", "$.policy")
    threshold = _finite(policy.get("low_confidence_threshold"), "$.policy.low_confidence_threshold", 0, 1)
    max_gap = policy.get("max_interpolation_gap_frames")
    if isinstance(max_gap, bool) or not isinstance(max_gap, int) or max_gap < 0:
        _invalid("max_interpolation_gap_frames must be a non-negative integer", "$.policy.max_interpolation_gap_frames")
    coordinates = value.get("coordinate_system")
    if (
        not isinstance(coordinates, dict)
        or coordinates.get("origin") != "top-left"
        or coordinates.get("units") != "normalized-image"
    ):
        _invalid("unsupported coordinate system", "$.coordinate_system")
    tracks = value.get("tracks")
    if not isinstance(tracks, list):
        _invalid("tracks must be an array", "$.tracks")
    seen: set[str] = set()
    for track_index, track in enumerate(tracks):
        field = f"$.tracks[{track_index}]"
        if not isinstance(track, dict):
            _invalid("track must be an object", field)
        track_id = str(track.get("track_id", ""))
        if not track_id.startswith("face-") or track_id in seen:
            _invalid("track_id must be a unique face-* identifier", f"{field}.track_id")
        seen.add(track_id)
        frame_range = track.get("frame_range")
        samples = track.get("samples")
        if (
            not isinstance(frame_range, list) or len(frame_range) != 2
            or not all(isinstance(item, int) and not isinstance(item, bool) for item in frame_range)
            or frame_range[0] < 0 or frame_range[1] <= frame_range[0] or frame_range[1] > duration_frames
            or not isinstance(samples, list) or len(samples) != frame_range[1] - frame_range[0]
        ):
            _invalid("frame_range and samples must form one contiguous range", field)
        for offset, sample in enumerate(samples):
            sample_field = f"{field}.samples[{offset}]"
            if not isinstance(sample, dict) or sample.get("frame_index") != frame_range[0] + offset:
                _invalid("sample frame_index must be contiguous", sample_field)
            timestamp = sample.get("timestamp_ms")
            if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp < 0:
                _invalid("timestamp_ms must be a non-negative integer", f"{sample_field}.timestamp_ms")
            measurement = sample.get("measurement")
            trajectory = sample.get("trajectory")
            if not isinstance(measurement, dict) or measurement.get("status") not in _MEASUREMENT_STATUSES:
                _invalid("invalid measurement status", f"{sample_field}.measurement")
            if measurement["status"] == "missing":
                if measurement.get("confidence") is not None or measurement.get("geometry") is not None:
                    _invalid("missing measurement must contain null values", f"{sample_field}.measurement")
            else:
                confidence = _finite(measurement.get("confidence"), f"{sample_field}.measurement.confidence", 0, 1)
                if (measurement["status"] == "detected") != (confidence >= threshold):
                    _invalid("measurement status disagrees with the confidence policy", f"{sample_field}.measurement")
                _geometry(measurement.get("geometry"), f"{sample_field}.measurement.geometry")
            if not isinstance(trajectory, dict) or trajectory.get("status") not in _TRAJECTORY_STATUSES:
                _invalid("invalid trajectory status", f"{sample_field}.trajectory")
            if trajectory["status"] == "missing":
                if trajectory.get("confidence") is not None or trajectory.get("geometry") is not None:
                    _invalid("missing trajectory must contain null values", f"{sample_field}.trajectory")
            else:
                _finite(trajectory.get("confidence"), f"{sample_field}.trajectory.confidence", 0, 1)
                _geometry(trajectory.get("geometry"), f"{sample_field}.trajectory.geometry")
    return value
