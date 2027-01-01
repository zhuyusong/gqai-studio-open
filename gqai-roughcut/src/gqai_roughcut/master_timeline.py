"""Deterministic source-to-rough-cut timeline mapping.

The contract uses integer, half-open frame ranges and rational frame rates.  A
master timeline is immutable after validation: later compilers can therefore
map evidence from the source into the rough cut without relying on floating
point timestamps or silently snapping events out of deleted material.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from fractions import Fraction
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


SCHEMA = "aperture-master-timeline-1.0"
FRAME_CONTRACT = "zero-based half-open [start, end)"
MAX_FRAMES = 25_920_000
MAX_FPS_PART = 1_000_000


class MasterTimelineError(ValueError):
    """Base class for invalid master timelines and mapping requests."""


class DeletedSourceRangeError(MasterTimelineError):
    """Raised when source media was removed from the master timeline."""


def _integer(value: Any, name: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise MasterTimelineError(
            f"{name} must be an integer in {minimum}..{maximum}"
        )
    return value


def _fps(value: Any, name: str) -> tuple[int, int]:
    if not isinstance(value, Mapping):
        raise MasterTimelineError(f"{name} must be an object")
    numerator = _integer(
        value.get("numerator"), f"{name}.numerator", 1, MAX_FPS_PART
    )
    denominator = _integer(
        value.get("denominator"), f"{name}.denominator", 1, MAX_FPS_PART
    )
    return numerator, denominator


def _range(value: Any, name: str, maximum: int) -> tuple[int, int]:
    if not isinstance(value, list) or len(value) != 2:
        raise MasterTimelineError(f"{name} must be [start, end]")
    start = _integer(value[0], f"{name} start", 0, maximum)
    end = _integer(value[1], f"{name} end", 0, maximum)
    if end <= start:
        raise MasterTimelineError(f"{name} must be a non-empty half-open range")
    return start, end


def _round_fraction(value: Fraction) -> int:
    """Round a non-negative fraction to nearest, with half values rounded up."""
    if value < 0:
        raise MasterTimelineError("frame time cannot be negative")
    return (value.numerator * 2 + value.denominator) // (2 * value.denominator)


def _convert_frame_count(
    frames: int,
    source_fps: tuple[int, int],
    timeline_fps: tuple[int, int],
) -> int:
    source_num, source_den = source_fps
    timeline_num, timeline_den = timeline_fps
    return _round_fraction(Fraction(
        frames * source_den * timeline_num,
        source_num * timeline_den,
    ))


def _as_seconds(numerator: Any, denominator: Any) -> Fraction:
    number = _integer(numerator, "time numerator", 0, 86_400_000_000_000)
    divisor = _integer(denominator, "time denominator", 1, 1_000_000_000)
    return Fraction(number, divisor)


def _exact_keys(value: Mapping[str, Any], expected: set[str], name: str) -> None:
    unknown = set(value) - expected
    if unknown:
        raise MasterTimelineError(
            f"{name} contains unsupported fields: {', '.join(sorted(unknown))}"
        )


@dataclass(frozen=True, slots=True)
class TimelineSegment:
    segment_id: str
    source_start: int
    source_end: int
    timeline_start: int
    timeline_end: int

    @property
    def source_length(self) -> int:
        return self.source_end - self.source_start

    @property
    def timeline_length(self) -> int:
        return self.timeline_end - self.timeline_start


class MasterTimeline:
    """Validated, deterministic bidirectional mapping for a rough cut."""

    def __init__(self, document: Mapping[str, Any]):
        validated = validate_master_timeline(document)
        source = validated["source"]
        timeline = validated["timeline"]
        self.source_duration_frames = source["duration_frames"]
        self.source_fps = (
            source["fps"]["numerator"], source["fps"]["denominator"]
        )
        self.timeline_duration_frames = timeline["duration_frames"]
        self.timeline_fps = (
            timeline["fps"]["numerator"], timeline["fps"]["denominator"]
        )
        self.segments = tuple(
            TimelineSegment(
                segment["id"],
                segment["source_range"][0],
                segment["source_range"][1],
                segment["timeline_range"][0],
                segment["timeline_range"][1],
            )
            for segment in validated["segments"]
        )
        self._source_starts = tuple(item.source_start for item in self.segments)
        self._timeline_starts = tuple(item.timeline_start for item in self.segments)
        # Store a JSON-compatible detached value; callers cannot mutate the
        # indexes used by this instance.
        self._document = json.loads(json.dumps(validated))

    @classmethod
    def from_kept_ranges(
        cls,
        *,
        source_duration_frames: int,
        source_fps_num: int,
        source_fps_den: int,
        kept_ranges: Iterable[Sequence[int]],
        timeline_fps_num: int | None = None,
        timeline_fps_den: int | None = None,
    ) -> "MasterTimeline":
        source_fps = (
            _integer(source_fps_num, "source fps numerator", 1, MAX_FPS_PART),
            _integer(source_fps_den, "source fps denominator", 1, MAX_FPS_PART),
        )
        timeline_fps = (
            source_fps[0] if timeline_fps_num is None else _integer(
                timeline_fps_num, "timeline fps numerator", 1, MAX_FPS_PART
            ),
            source_fps[1] if timeline_fps_den is None else _integer(
                timeline_fps_den, "timeline fps denominator", 1, MAX_FPS_PART
            ),
        )
        duration = _integer(
            source_duration_frames, "source duration_frames", 1, MAX_FRAMES
        )
        ranges = list(kept_ranges)
        segments: list[dict[str, Any]] = []
        timeline_cursor = 0
        cumulative_source_frames = 0
        for index, raw_range in enumerate(ranges):
            if not isinstance(raw_range, Sequence) or isinstance(raw_range, (str, bytes)):
                raise MasterTimelineError(f"kept range {index} must be [start, end]")
            source_range = list(raw_range)
            source_start, source_end = _range(
                source_range, f"kept range {index}", duration
            )
            cumulative_source_frames += source_end - source_start
            timeline_end = _convert_frame_count(
                cumulative_source_frames, source_fps, timeline_fps
            )
            if timeline_end <= timeline_cursor:
                raise MasterTimelineError(
                    f"kept range {index} is shorter than one timeline frame"
                )
            segments.append({
                "id": f"keep_{index:04d}",
                "source_range": [source_start, source_end],
                "timeline_range": [timeline_cursor, timeline_end],
            })
            timeline_cursor = timeline_end
        document = {
            "schema": SCHEMA,
            "source": {
                "duration_frames": duration,
                "fps": {"numerator": source_fps[0], "denominator": source_fps[1]},
            },
            "timeline": {
                "duration_frames": timeline_cursor,
                "fps": {"numerator": timeline_fps[0], "denominator": timeline_fps[1]},
                "frame_contract": FRAME_CONTRACT,
            },
            "segments": segments,
        }
        return cls(document)

    def to_document(self) -> dict[str, Any]:
        return json.loads(json.dumps(self._document))

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(
            self._document, ensure_ascii=False, indent=indent, sort_keys=True
        ) + "\n"

    def write_json(self, path: Path) -> None:
        path.write_text(self.to_json(), encoding="utf-8")

    def _source_segment(self, source_frame: int) -> TimelineSegment:
        frame = _integer(
            source_frame, "source_frame", 0, self.source_duration_frames - 1
        )
        index = bisect_right(self._source_starts, frame) - 1
        if index < 0 or frame >= self.segments[index].source_end:
            raise DeletedSourceRangeError(
                f"source frame {frame} belongs to a deleted range"
            )
        return self.segments[index]

    def _timeline_segment(self, timeline_frame: int) -> TimelineSegment:
        frame = _integer(
            timeline_frame, "timeline_frame", 0, self.timeline_duration_frames - 1
        )
        index = bisect_right(self._timeline_starts, frame) - 1
        if index < 0 or frame >= self.segments[index].timeline_end:
            raise MasterTimelineError(f"timeline frame {frame} is not mapped")
        return self.segments[index]

    def source_to_timeline_frame(self, source_frame: int) -> int:
        segment = self._source_segment(source_frame)
        offset = source_frame - segment.source_start
        mapped = segment.timeline_start + _convert_frame_count(
            offset, self.source_fps, self.timeline_fps
        )
        return min(segment.timeline_end - 1, mapped)

    def timeline_to_source_frame(self, timeline_frame: int) -> int:
        segment = self._timeline_segment(timeline_frame)
        offset = timeline_frame - segment.timeline_start
        mapped = segment.source_start + _convert_frame_count(
            offset, self.timeline_fps, self.source_fps
        )
        return min(segment.source_end - 1, mapped)

    def timeline_to_source_time(self, timeline_frame: int) -> Fraction:
        """Return the exact source timestamp, in seconds, for a timeline frame."""
        segment = self._timeline_segment(timeline_frame)
        source_num, source_den = self.source_fps
        timeline_num, timeline_den = self.timeline_fps
        return (
            Fraction(segment.source_start * source_den, source_num)
            + Fraction(
                (timeline_frame - segment.timeline_start) * timeline_den,
                timeline_num,
            )
        )

    def timeline_to_source_time_us(self, timeline_frame: int) -> int:
        return _round_fraction(self.timeline_to_source_time(timeline_frame) * 1_000_000)

    def source_time_to_timeline_frame(
        self, time_numerator: int, time_denominator: int = 1
    ) -> int:
        """Map an exact rational source timestamp in seconds to a timeline frame."""
        seconds = _as_seconds(time_numerator, time_denominator)
        source_num, source_den = self.source_fps
        source_position = seconds * source_num / source_den
        if source_position >= self.source_duration_frames:
            raise MasterTimelineError("source time is outside the source duration")
        # Membership follows the frame contract. This also gives the desired
        # ownership at adjacent-segment boundaries.
        source_frame = source_position.numerator // source_position.denominator
        segment = self._source_segment(source_frame)
        local_seconds = seconds - Fraction(
            segment.source_start * source_den, source_num
        )
        timeline_num, timeline_den = self.timeline_fps
        mapped = segment.timeline_start + _round_fraction(
            local_seconds * timeline_num / timeline_den
        )
        return min(segment.timeline_end - 1, mapped)

    def source_time_us_to_timeline_frame(self, time_us: int) -> int:
        return self.source_time_to_timeline_frame(time_us, 1_000_000)


def validate_master_timeline(document: Mapping[str, Any]) -> Mapping[str, Any]:
    """Validate an ``aperture-master-timeline-1.0`` JSON-compatible value."""
    if not isinstance(document, Mapping) or document.get("schema") != SCHEMA:
        raise MasterTimelineError(f"schema must be {SCHEMA}")
    _exact_keys(document, {"schema", "source", "timeline", "segments"}, "document")
    source = document.get("source")
    timeline = document.get("timeline")
    if not isinstance(source, Mapping) or not isinstance(timeline, Mapping):
        raise MasterTimelineError("source and timeline must be objects")
    _exact_keys(source, {"duration_frames", "fps"}, "source")
    _exact_keys(
        timeline, {"duration_frames", "fps", "frame_contract"}, "timeline"
    )
    source_duration = _integer(
        source.get("duration_frames"), "source.duration_frames", 1, MAX_FRAMES
    )
    timeline_duration = _integer(
        timeline.get("duration_frames"), "timeline.duration_frames", 1, MAX_FRAMES
    )
    source_fps = _fps(source.get("fps"), "source.fps")
    timeline_fps = _fps(timeline.get("fps"), "timeline.fps")
    if Fraction(*timeline_fps) * 2 < Fraction(*source_fps):
        raise MasterTimelineError(
            "timeline fps must be at least half the source fps to preserve "
            "the one-source-frame round-trip bound"
        )
    if timeline.get("frame_contract") != FRAME_CONTRACT:
        raise MasterTimelineError(f"timeline.frame_contract must be {FRAME_CONTRACT}")
    raw_segments = document.get("segments")
    if not isinstance(raw_segments, list) or not raw_segments:
        raise MasterTimelineError("segments must be a non-empty list")

    ids: set[str] = set()
    previous_source_start = -1
    previous_source_end = 0
    timeline_cursor = 0
    cumulative_source_frames = 0
    for index, segment in enumerate(raw_segments):
        name = f"segments[{index}]"
        if not isinstance(segment, Mapping):
            raise MasterTimelineError(f"{name} must be an object")
        _exact_keys(segment, {"id", "source_range", "timeline_range"}, name)
        segment_id = segment.get("id")
        if not isinstance(segment_id, str) or not segment_id or segment_id in ids:
            raise MasterTimelineError("segment ids must be unique non-empty strings")
        ids.add(segment_id)
        source_start, source_end = _range(
            segment.get("source_range"), f"{name}.source_range", source_duration
        )
        timeline_start, timeline_end = _range(
            segment.get("timeline_range"), f"{name}.timeline_range", timeline_duration
        )
        if source_start < previous_source_start:
            raise MasterTimelineError("source segments are out of order")
        if index and source_start < previous_source_end:
            raise MasterTimelineError("source segments overlap")
        if timeline_start != timeline_cursor:
            raise MasterTimelineError(
                "timeline segments must be contiguous and start at frame zero"
            )
        cumulative_source_frames += source_end - source_start
        expected_end = _convert_frame_count(
            cumulative_source_frames, source_fps, timeline_fps
        )
        if timeline_end != expected_end:
            raise MasterTimelineError(
                f"{name}.timeline_range does not match the rational frame rates"
            )
        previous_source_start = source_start
        previous_source_end = source_end
        timeline_cursor = timeline_end
    if timeline_cursor != timeline_duration:
        raise MasterTimelineError(
            "timeline.duration_frames must equal the end of the final segment"
        )
    return document


def load_master_timeline(path: Path) -> MasterTimeline:
    return MasterTimeline(json.loads(path.read_text(encoding="utf-8-sig")))
