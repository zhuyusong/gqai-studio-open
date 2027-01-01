"""Validation and atomic IO for aperture-vision-tracks-1.0."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any
import uuid


SCHEMA = "aperture-vision-tracks-1.0"
FRAME_CONTRACT = "zero-based half-open [start, end)"
MEASUREMENT_STATUSES = {"detected", "low_confidence", "missing"}
TRAJECTORY_STATUSES = {"measured", "interpolated", "held", "missing"}
LANDMARK_NAMES = (
    "forehead",
    "chin",
    "nose_tip",
    "right_eye_outer",
    "right_eye_inner",
    "left_eye_inner",
    "left_eye_outer",
    "mouth_right",
    "mouth_left",
)


class ContractError(ValueError):
    """A stable contract violation with an exact JSON path."""

    def __init__(self, message: str, path: str = "$") -> None:
        super().__init__(f"{path}: {message}")
        self.path = path
        self.message = message


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _object(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractError("must be an object", path)
    return value


def _array(value: Any, path: str) -> list[Any]:
    if not isinstance(value, list):
        raise ContractError("must be an array", path)
    return value


def _integer(value: Any, path: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ContractError(f"must be an integer >= {minimum}", path)
    return value


def _number(value: Any, path: str, *, low: float | None = None, high: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ContractError("must be a finite number", path)
    number = float(value)
    if low is not None and number < low:
        raise ContractError(f"must be >= {low}", path)
    if high is not None and number > high:
        raise ContractError(f"must be <= {high}", path)
    return number


def _geometry(value: Any, path: str) -> dict[str, Any]:
    geometry = _object(value, path)
    bbox = _array(geometry.get("bbox_norm"), f"{path}.bbox_norm")
    if len(bbox) != 4:
        raise ContractError("must contain [x, y, width, height]", f"{path}.bbox_norm")
    for index, item in enumerate(bbox):
        _number(item, f"{path}.bbox_norm[{index}]", low=0.0, high=1.0)
    if float(bbox[2]) <= 0 or float(bbox[3]) <= 0:
        raise ContractError("width and height must be positive", f"{path}.bbox_norm")
    if float(bbox[0]) + float(bbox[2]) > 1.000001 or float(bbox[1]) + float(bbox[3]) > 1.000001:
        raise ContractError("must stay inside normalized image bounds", f"{path}.bbox_norm")

    landmarks = _object(geometry.get("landmarks_norm"), f"{path}.landmarks_norm")
    if set(landmarks) != set(LANDMARK_NAMES):
        raise ContractError(
            f"keys must be exactly: {', '.join(LANDMARK_NAMES)}",
            f"{path}.landmarks_norm",
        )
    for name, point in landmarks.items():
        point_path = f"{path}.landmarks_norm.{name}"
        values = _array(point, point_path)
        if len(values) != 3:
            raise ContractError("must contain normalized [x, y, z]", point_path)
        _number(values[0], f"{point_path}[0]", low=0.0, high=1.0)
        _number(values[1], f"{point_path}[1]", low=0.0, high=1.0)
        _number(values[2], f"{point_path}[2]")

    rotation = _object(geometry.get("head_rotation_deg"), f"{path}.head_rotation_deg")
    if set(rotation) != {"yaw", "pitch", "roll"}:
        raise ContractError("must contain exactly yaw, pitch, roll", f"{path}.head_rotation_deg")
    for axis in ("yaw", "pitch", "roll"):
        _number(rotation[axis], f"{path}.head_rotation_deg.{axis}", low=-180.0, high=180.0)
    return geometry


def validate_tracks(value: dict[str, Any]) -> dict[str, Any]:
    root = _object(value, "$")
    if root.get("schema") != SCHEMA:
        raise ContractError(f"must equal {SCHEMA!r}", "$.schema")

    video = _object(root.get("video"), "$.video")
    _integer(video.get("width"), "$.video.width", minimum=1)
    _integer(video.get("height"), "$.video.height", minimum=1)
    frame_count = _integer(video.get("frame_count"), "$.video.frame_count", minimum=1)
    fps = _object(video.get("fps"), "$.video.fps")
    _integer(fps.get("numerator"), "$.video.fps.numerator", minimum=1)
    _integer(fps.get("denominator"), "$.video.fps.denominator", minimum=1)
    source_hash = str(video.get("source_sha256", ""))
    if len(source_hash) != 64 or any(char not in "0123456789abcdef" for char in source_hash.lower()):
        raise ContractError("must be a SHA-256 hex digest", "$.video.source_sha256")
    if video.get("frame_contract") != FRAME_CONTRACT:
        raise ContractError(f"must equal {FRAME_CONTRACT!r}", "$.video.frame_contract")

    coordinate_system = _object(root.get("coordinate_system"), "$.coordinate_system")
    if coordinate_system.get("origin") != "top-left":
        raise ContractError("must equal 'top-left'", "$.coordinate_system.origin")
    if coordinate_system.get("units") != "normalized-image":
        raise ContractError("must equal 'normalized-image'", "$.coordinate_system.units")

    policy = _object(root.get("policy"), "$.policy")
    if policy.get("measurement_only") is not True or policy.get("selects_effects") is not False:
        raise ContractError("must declare measurement_only=true and selects_effects=false", "$.policy")
    threshold = _number(
        policy.get("low_confidence_threshold"),
        "$.policy.low_confidence_threshold",
        low=0.0,
        high=1.0,
    )
    _integer(policy.get("max_interpolation_gap_frames"), "$.policy.max_interpolation_gap_frames")

    seen_ids: set[str] = set()
    for track_index, track_value in enumerate(_array(root.get("tracks"), "$.tracks")):
        path = f"$.tracks[{track_index}]"
        track = _object(track_value, path)
        track_id = str(track.get("track_id", ""))
        if not track_id.startswith("face-") or track_id in seen_ids:
            raise ContractError("must be a unique face-* identifier", f"{path}.track_id")
        seen_ids.add(track_id)
        frame_range = _array(track.get("frame_range"), f"{path}.frame_range")
        if len(frame_range) != 2:
            raise ContractError("must contain [start, end)", f"{path}.frame_range")
        start = _integer(frame_range[0], f"{path}.frame_range[0]")
        end = _integer(frame_range[1], f"{path}.frame_range[1]", minimum=1)
        if end <= start or end > frame_count:
            raise ContractError("must be a non-empty range within the video", f"{path}.frame_range")
        samples = _array(track.get("samples"), f"{path}.samples")
        if len(samples) != end - start:
            raise ContractError("must contain exactly one sample per frame in frame_range", f"{path}.samples")
        for sample_offset, sample_value in enumerate(samples):
            sample_path = f"{path}.samples[{sample_offset}]"
            sample = _object(sample_value, sample_path)
            frame_index = _integer(sample.get("frame_index"), f"{sample_path}.frame_index")
            if frame_index != start + sample_offset:
                raise ContractError("must be contiguous and match frame_range", f"{sample_path}.frame_index")
            _integer(sample.get("timestamp_ms"), f"{sample_path}.timestamp_ms")
            measurement = _object(sample.get("measurement"), f"{sample_path}.measurement")
            measurement_status = measurement.get("status")
            if measurement_status not in MEASUREMENT_STATUSES:
                raise ContractError("has an unsupported status", f"{sample_path}.measurement.status")
            confidence = measurement.get("confidence")
            geometry = measurement.get("geometry")
            if measurement_status == "missing":
                if confidence is not None or geometry is not None:
                    raise ContractError("missing measurements require null confidence and geometry", f"{sample_path}.measurement")
            else:
                confidence_number = _number(confidence, f"{sample_path}.measurement.confidence", low=0.0, high=1.0)
                if measurement_status == "low_confidence" and confidence_number >= threshold:
                    raise ContractError("must be below the policy threshold", f"{sample_path}.measurement.confidence")
                if measurement_status == "detected" and confidence_number < threshold:
                    raise ContractError("must meet the policy threshold", f"{sample_path}.measurement.confidence")
                _geometry(geometry, f"{sample_path}.measurement.geometry")

            trajectory = _object(sample.get("trajectory"), f"{sample_path}.trajectory")
            trajectory_status = trajectory.get("status")
            if trajectory_status not in TRAJECTORY_STATUSES:
                raise ContractError("has an unsupported status", f"{sample_path}.trajectory.status")
            trajectory_confidence = trajectory.get("confidence")
            trajectory_geometry = trajectory.get("geometry")
            if trajectory_status == "missing":
                if trajectory_confidence is not None or trajectory_geometry is not None:
                    raise ContractError("missing trajectories require null confidence and geometry", f"{sample_path}.trajectory")
            else:
                _number(trajectory_confidence, f"{sample_path}.trajectory.confidence", low=0.0, high=1.0)
                _geometry(trajectory_geometry, f"{sample_path}.trajectory.geometry")
    return value


def load_tracks(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot read JSON: {exc}") from exc
    return validate_tracks(value)
