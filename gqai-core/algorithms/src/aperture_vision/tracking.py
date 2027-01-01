"""Deterministic face association, bounded interpolation, and jitter filtering."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

from .contract import LANDMARK_NAMES


@dataclass(frozen=True)
class Detection:
    confidence: float
    geometry: dict[str, Any]


@dataclass
class _Track:
    serial: int
    measurements: dict[int, Detection] = field(default_factory=dict)
    last_frame: int = -1
    last_bbox: list[float] = field(default_factory=list)


def _center(bbox: list[float]) -> tuple[float, float]:
    return bbox[0] + bbox[2] / 2, bbox[1] + bbox[3] / 2


def _iou(a: list[float], b: list[float]) -> float:
    left = max(a[0], b[0])
    top = max(a[1], b[1])
    right = min(a[0] + a[2], b[0] + b[2])
    bottom = min(a[1] + a[3], b[1] + b[3])
    intersection = max(0.0, right - left) * max(0.0, bottom - top)
    union = a[2] * a[3] + b[2] * b[3] - intersection
    return intersection / union if union > 0 else 0.0


def _association_score(track: _Track, detection: Detection, frame_index: int) -> float:
    bbox = detection.geometry["bbox_norm"]
    overlap = _iou(track.last_bbox, bbox)
    ax, ay = _center(track.last_bbox)
    bx, by = _center(bbox)
    scale = max(0.04, (track.last_bbox[2] + track.last_bbox[3] + bbox[2] + bbox[3]) / 4)
    distance = math.hypot(ax - bx, ay - by) / scale
    age_penalty = 0.08 * max(0, frame_index - track.last_frame - 1)
    return overlap * 1.8 + max(0.0, 1.0 - distance) - age_penalty


class FaceTracker:
    """Associates measurements only; it never chooses an effect or a target face."""

    def __init__(self, *, confidence_threshold: float = 0.55, max_age_frames: int = 8) -> None:
        self.confidence_threshold = confidence_threshold
        self.max_age_frames = max_age_frames
        self._tracks: list[_Track] = []
        self._serial = 0

    def add_frame(self, frame_index: int, detections: list[Detection]) -> None:
        active = [
            track for track in self._tracks
            if frame_index - track.last_frame <= self.max_age_frames
        ]
        candidates: list[tuple[float, int, int]] = []
        for track_index, track in enumerate(active):
            for detection_index, detection in enumerate(detections):
                score = _association_score(track, detection, frame_index)
                if score >= 0.15:
                    candidates.append((score, track_index, detection_index))
        candidates.sort(key=lambda value: (-value[0], active[value[1]].serial, value[2]))
        used_tracks: set[int] = set()
        used_detections: set[int] = set()
        for _, track_index, detection_index in candidates:
            if track_index in used_tracks or detection_index in used_detections:
                continue
            track = active[track_index]
            detection = detections[detection_index]
            track.measurements[frame_index] = detection
            track.last_frame = frame_index
            track.last_bbox = list(detection.geometry["bbox_norm"])
            used_tracks.add(track_index)
            used_detections.add(detection_index)

        for detection_index, detection in enumerate(detections):
            if detection_index in used_detections:
                continue
            # Low-confidence observations are evidence, but cannot originate an identity.
            if detection.confidence < self.confidence_threshold:
                continue
            self._serial += 1
            self._tracks.append(_Track(
                serial=self._serial,
                measurements={frame_index: detection},
                last_frame=frame_index,
                last_bbox=list(detection.geometry["bbox_norm"]),
            ))

    @property
    def tracks(self) -> list[_Track]:
        return list(self._tracks)


def _angle_lerp(start: float, end: float, amount: float) -> float:
    delta = (end - start + 180.0) % 360.0 - 180.0
    return start + delta * amount


def interpolate_geometry(start: dict[str, Any], end: dict[str, Any], amount: float) -> dict[str, Any]:
    def lerp(a: float, b: float) -> float:
        return float(a) + (float(b) - float(a)) * amount

    return {
        "bbox_norm": [lerp(a, b) for a, b in zip(start["bbox_norm"], end["bbox_norm"])],
        "landmarks_norm": {
            name: [lerp(a, b) for a, b in zip(start["landmarks_norm"][name], end["landmarks_norm"][name])]
            for name in LANDMARK_NAMES
        },
        "head_rotation_deg": {
            axis: _angle_lerp(start["head_rotation_deg"][axis], end["head_rotation_deg"][axis], amount)
            for axis in ("yaw", "pitch", "roll")
        },
    }


class _AdaptiveScalar:
    def __init__(self, min_alpha: float, beta: float, dead_zone: float) -> None:
        self.min_alpha = min_alpha
        self.beta = beta
        self.dead_zone = dead_zone
        self.value: float | None = None

    def update(self, value: float) -> float:
        if self.value is None:
            self.value = float(value)
            return self.value
        delta = float(value) - self.value
        if abs(delta) <= self.dead_zone:
            return self.value
        alpha = min(0.92, self.min_alpha + self.beta * abs(delta))
        self.value += alpha * delta
        return self.value


class GeometrySmoother:
    """A dead-zone adaptive EMA: stable at rest, responsive to deliberate motion."""

    def __init__(self, *, min_alpha: float = 0.28, beta: float = 5.0, dead_zone: float = 0.0015) -> None:
        self.values: dict[str, _AdaptiveScalar] = {}
        self.min_alpha = min_alpha
        self.beta = beta
        self.dead_zone = dead_zone

    def _update(self, key: str, value: float, *, angular: bool = False) -> float:
        scalar = self.values.setdefault(
            key,
            _AdaptiveScalar(self.min_alpha, self.beta / (90.0 if angular else 1.0), 0.15 if angular else self.dead_zone),
        )
        if angular and scalar.value is not None:
            value = scalar.value + ((value - scalar.value + 180.0) % 360.0 - 180.0)
        return scalar.update(value)

    def update(self, geometry: dict[str, Any]) -> dict[str, Any]:
        return {
            "bbox_norm": [
                self._update(f"bbox.{index}", float(value))
                for index, value in enumerate(geometry["bbox_norm"])
            ],
            "landmarks_norm": {
                name: [
                    self._update(f"landmark.{name}.{index}", float(value))
                    for index, value in enumerate(geometry["landmarks_norm"][name])
                ]
                for name in LANDMARK_NAMES
            },
            "head_rotation_deg": {
                axis: self._update(
                    f"rotation.{axis}", float(geometry["head_rotation_deg"][axis]), angular=True
                )
                for axis in ("yaw", "pitch", "roll")
            },
        }


def finalize_tracks(
    tracks: list[_Track],
    *,
    frame_count: int,
    fps_numerator: int,
    fps_denominator: int,
    confidence_threshold: float,
    max_interpolation_gap_frames: int,
    max_hold_frames: int,
    smoothing_min_alpha: float,
    smoothing_beta: float,
    smoothing_dead_zone: float,
) -> list[dict[str, Any]]:
    output = []
    for track in sorted(tracks, key=lambda item: item.serial):
        trusted_frames = sorted(
            frame for frame, detection in track.measurements.items()
            if detection.confidence >= confidence_threshold
        )
        if not trusted_frames:
            continue
        start, last_trusted = trusted_frames[0], trusted_frames[-1]
        end = min(frame_count, max(max(track.measurements) + 1, last_trusted + max_hold_frames + 1))
        trusted_set = set(trusted_frames)
        smoother = GeometrySmoother(
            min_alpha=smoothing_min_alpha,
            beta=smoothing_beta,
            dead_zone=smoothing_dead_zone,
        )
        samples = []
        previous_trusted: int | None = None
        next_cursor = 0
        last_trajectory: dict[str, Any] | None = None
        last_confidence: float | None = None
        smoothing_needs_reset = False
        for frame_index in range(start, end):
            while next_cursor < len(trusted_frames) and trusted_frames[next_cursor] < frame_index:
                previous_trusted = trusted_frames[next_cursor]
                next_cursor += 1
            next_trusted = trusted_frames[next_cursor] if next_cursor < len(trusted_frames) else None
            measurement_detection = track.measurements.get(frame_index)
            if measurement_detection is None:
                measurement = {"status": "missing", "confidence": None, "geometry": None}
            else:
                measurement = {
                    "status": (
                        "detected" if measurement_detection.confidence >= confidence_threshold
                        else "low_confidence"
                    ),
                    "confidence": round(float(measurement_detection.confidence), 6),
                    "geometry": measurement_detection.geometry,
                }

            trajectory_status = "missing"
            trajectory_geometry = None
            trajectory_confidence = None
            if frame_index in trusted_set and measurement_detection is not None:
                trajectory_status = "measured"
                trajectory_geometry = measurement_detection.geometry
                trajectory_confidence = measurement_detection.confidence
                previous_trusted = frame_index
                if next_trusted == frame_index:
                    next_cursor += 1
            elif previous_trusted is not None and next_trusted is not None:
                gap = next_trusted - previous_trusted - 1
                if gap <= max_interpolation_gap_frames:
                    left = track.measurements[previous_trusted]
                    right = track.measurements[next_trusted]
                    amount = (frame_index - previous_trusted) / (next_trusted - previous_trusted)
                    trajectory_status = "interpolated"
                    trajectory_geometry = interpolate_geometry(left.geometry, right.geometry, amount)
                    trajectory_confidence = min(left.confidence, right.confidence) * 0.9
            elif previous_trusted is not None and frame_index - previous_trusted <= max_hold_frames:
                left = track.measurements[previous_trusted]
                trajectory_status = "held"
                trajectory_geometry = left.geometry
                trajectory_confidence = left.confidence * (0.82 ** (frame_index - previous_trusted))

            if trajectory_geometry is not None:
                if smoothing_needs_reset:
                    smoother = GeometrySmoother(
                        min_alpha=smoothing_min_alpha,
                        beta=smoothing_beta,
                        dead_zone=smoothing_dead_zone,
                    )
                trajectory_geometry = smoother.update(trajectory_geometry)
                last_trajectory = trajectory_geometry
                last_confidence = trajectory_confidence
                smoothing_needs_reset = False
            elif last_trajectory is not None and previous_trusted is not None and frame_index - previous_trusted <= max_hold_frames:
                trajectory_status = "held"
                trajectory_geometry = last_trajectory
                trajectory_confidence = (last_confidence or 0.0) * 0.82
                last_confidence = trajectory_confidence
            else:
                smoothing_needs_reset = True
                last_trajectory = None
                last_confidence = None

            samples.append({
                "frame_index": frame_index,
                "timestamp_ms": round(frame_index * 1000 * fps_denominator / fps_numerator),
                "measurement": measurement,
                "trajectory": {
                    "status": trajectory_status,
                    "confidence": None if trajectory_confidence is None else round(float(trajectory_confidence), 6),
                    "geometry": trajectory_geometry,
                },
            })
        output.append({
            "track_id": f"face-{track.serial:04d}",
            "frame_range": [start, end],
            "samples": samples,
        })
    return output
