"""Text-driven rough-cut analysis, reversible edits and media compilation."""

from __future__ import annotations

from difflib import SequenceMatcher
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import re
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET
from typing import Any, Iterable

from .master_timeline import MasterTimeline
from .media import atomic_json, probe
from .semantic_planner import build_editorial_plan


EDITOR_SCHEMA = "gqai-text-roughcut-1.0"
_PUNCTUATION = re.compile(r"[\s，。！？、,.!?；;：:'\"“”‘’（）()【】\[\]-]+")
_SENTENCE = re.compile(r".+?(?:[。！？!?]+|$)", re.S)
_CORRECTION = re.compile(r"(?:说错了|口误|不对(?:不对)?|重来|重新来|再来一遍|应该是)")
_SILENCE_START = re.compile(r"silence_start:\s*([0-9.]+)")
_SILENCE_END = re.compile(r"silence_end:\s*([0-9.]+)")


class RoughcutError(RuntimeError):
    pass


def _time_seconds(value: Any) -> float | None:
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return max(0.0, float(value))
    if not isinstance(value, str):
        return None
    cleaned = value.strip().replace(",", ".")
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", cleaned):
        return float(cleaned)
    parts = cleaned.split(":")
    if len(parts) not in {2, 3}:
        return None
    try:
        numbers = [float(part) for part in parts]
    except ValueError:
        return None
    if len(numbers) == 2:
        return numbers[0] * 60 + numbers[1]
    return numbers[0] * 3600 + numbers[1] * 60 + numbers[2]


def _segment_times(
    item: dict[str, Any], duration: float, *, timestamp_unit: str | None = None,
) -> tuple[float, float] | None:
    offsets = item.get("offsets")
    if isinstance(offsets, dict):
        raw_start, raw_end = offsets.get("from"), offsets.get("to")
        start = _time_seconds(raw_start)
        end = _time_seconds(raw_end)
        if start is not None and end is not None:
            # whisper.cpp's numeric `offsets` contract is milliseconds;
            # timestamp strings from other engines remain ordinary timecodes.
            numeric_offsets = all(
                isinstance(value, (int, float)) or
                (isinstance(value, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value.strip()))
                for value in (raw_start, raw_end)
            )
            if numeric_offsets:
                start, end = start / 1000, end / 1000
            return start, end
    timestamps = item.get("timestamps")
    if isinstance(timestamps, dict):
        start = _time_seconds(timestamps.get("from"))
        end = _time_seconds(timestamps.get("to"))
        if start is not None and end is not None:
            return start, end
    raw_start = item.get("start", item.get("start_time"))
    raw_end = item.get("end", item.get("end_time"))
    start = _time_seconds(raw_start)
    end = _time_seconds(raw_end)
    if start is not None and end is not None:
        if timestamp_unit == "milliseconds" or max(start, end) > max(duration * 4, 100):
            start, end = start / 1000, end / 1000
        return start, end
    return None


def normalize_transcript(payload: dict[str, Any], duration: float) -> list[dict[str, Any]]:
    """Normalize whisper-style output into sentence-level timestamp segments."""
    raw = payload.get("transcription")
    if not isinstance(raw, list):
        raw = payload.get("segments")
    if not isinstance(raw, list):
        raw = []
    values = [item for item in raw if isinstance(item, dict) and str(item.get("text", "")).strip()]
    if not values:
        return []
    fallback_span = duration / len(values) if duration > 0 else 1.0
    result: list[dict[str, Any]] = []
    for raw_index, item in enumerate(values):
        text = str(item.get("text", "")).strip()
        times = _segment_times(
            item, duration, timestamp_unit=payload.get("timestamp_unit"),
        )
        if times is None:
            start, end = raw_index * fallback_span, (raw_index + 1) * fallback_span
        else:
            start, end = times
        start = min(max(0.0, start), duration)
        end = min(max(start + .001, end), duration)
        sentences = [part.strip() for part in _SENTENCE.findall(text) if part.strip()] or [text]
        total_chars = max(1, sum(len(part) for part in sentences))
        cursor = start
        consumed = 0
        for part in sentences:
            consumed += len(part)
            part_end = end if consumed == total_chars else start + (end - start) * consumed / total_chars
            if part_end - cursor < .001:
                continue
            result.append({
                "id": f"seg_{len(result):04d}",
                "start": round(cursor, 3),
                "end": round(part_end, 3),
                "text": part,
                "included": True,
            })
            cursor = part_end
    return result


def detect_silences(
    video: Path,
    *,
    threshold_db: float = -35.0,
    minimum_duration: float = .45,
    ffmpeg: str | None = None,
) -> list[tuple[float, float]]:
    """Return silence ranges reported by FFmpeg's silencedetect filter."""
    media = probe(video)
    if not media["has_audio"]:
        return []
    executable = ffmpeg or os.environ.get("GQAI_FFMPEG", "ffmpeg")
    completed = subprocess.run([
        executable, "-hide_banner", "-nostdin", "-loglevel", "info",
        "-i", str(video), "-vn", "-af",
        f"silencedetect=noise={threshold_db:g}dB:d={minimum_duration:g}",
        "-f", "null", "-",
    ], capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if completed.returncode:
        raise RoughcutError("静音检测失败")
    ranges: list[tuple[float, float]] = []
    pending: float | None = None
    for line in completed.stderr.splitlines():
        start_match = _SILENCE_START.search(line)
        if start_match:
            pending = float(start_match.group(1))
        end_match = _SILENCE_END.search(line)
        if end_match and pending is not None:
            end = min(float(end_match.group(1)), float(media["duration_seconds"]))
            if end > pending:
                ranges.append((pending, end))
            pending = None
    if pending is not None and float(media["duration_seconds"]) > pending:
        ranges.append((pending, float(media["duration_seconds"])))
    return ranges


def _normalized_text(text: str) -> str:
    return _PUNCTUATION.sub("", text).lower()


def _has_internal_repeat(text: str) -> bool:
    value = _normalized_text(text)
    for size in range(min(12, len(value) // 2), 2, -1):
        for index in range(0, len(value) - size * 2 + 1):
            if value[index:index + size] == value[index + size:index + size * 2]:
                return True
    return False


def automatic_cuts(
    segments: list[dict[str, Any]],
    silences: Iterable[tuple[float, float]],
    *,
    silence_target: float = .18,
) -> list[dict[str, Any]]:
    """Create conservative local-rule suggestions for silence and speech issues."""
    cuts: list[dict[str, Any]] = []
    for start, end in silences:
        duration = end - start
        if duration <= silence_target + .04:
            continue
        trim = duration - silence_target
        cut_start = start + silence_target / 2
        cut_end = end - silence_target / 2
        cuts.append({
            "id": f"cut_{len(cuts):04d}", "kind": "silence",
            "start": round(cut_start, 3), "end": round(cut_end, 3),
            "label": f"压缩 {duration:.1f}s 静音，保留 {silence_target:.2f}s",
            "confidence": 1.0, "enabled": True, "recommended": True,
            "saved_seconds": round(trim, 3),
        })
    previous: dict[str, Any] | None = None
    previous_value = ""
    for segment in segments:
        value = _normalized_text(segment["text"])
        if not value:
            continue
        is_repeat = False
        similarity = 0.0
        if previous and len(value) >= 4 and float(segment["start"]) - float(previous["end"]) <= 3:
            similarity = SequenceMatcher(None, previous_value, value).ratio()
            is_repeat = value == previous_value or similarity >= .9
        if is_repeat:
            cuts.append({
                "id": f"cut_{len(cuts):04d}", "kind": "repeat",
                "start": segment["start"], "end": segment["end"],
                "label": f"检测到重复句：{segment['text'][:28]}",
                "confidence": round(max(.9, similarity), 2),
                "enabled": True, "recommended": True,
                "saved_seconds": round(float(segment["end"]) - float(segment["start"]), 3),
            })
        elif _CORRECTION.search(segment["text"]) or _has_internal_repeat(segment["text"]):
            cuts.append({
                "id": f"cut_{len(cuts):04d}", "kind": "mistake",
                "start": segment["start"], "end": segment["end"],
                "label": f"疑似口误/重说：{segment['text'][:28]}",
                "confidence": .72, "enabled": False, "recommended": False,
                "saved_seconds": round(float(segment["end"]) - float(segment["start"]), 3),
            })
        previous, previous_value = segment, value
    return cuts


def create_timeline(
    media: dict[str, Any],
    segments: list[dict[str, Any]],
    silences: Iterable[tuple[float, float]],
    *,
    threshold_db: float = -35.0,
    minimum_silence: float = .45,
    silence_target: float = .18,
    style_profile: str = "generic",
) -> dict[str, Any]:
    fps_num = int(media.get("fps_num") or round(float(media.get("fps", 30)) * 1000))
    fps_den = int(media.get("fps_den") or (1000 if "fps_num" not in media else 1))
    return {
        "schema": EDITOR_SCHEMA,
        "revision": 1,
        "created_at": time.time(),
        "source": {
            "duration_seconds": float(media["duration_seconds"]),
            "fps": {"numerator": fps_num, "denominator": fps_den},
            "has_audio": bool(media["has_audio"]),
        },
        "segments": segments,
        "cuts": automatic_cuts(segments, silences, silence_target=silence_target),
        "editorial_plan": build_editorial_plan(segments, style_profile=style_profile),
        "analysis": {
            "silence_threshold_db": threshold_db,
            "minimum_silence_seconds": minimum_silence,
            "silence_target_seconds": silence_target,
            "speech_detection": "local-rules-v1",
            "style_profile": style_profile,
        },
        "history": [],
    }


def timeline_path(directory: Path) -> Path:
    return directory / "text-roughcut.json"


def save_timeline(directory: Path, timeline: dict[str, Any]) -> None:
    atomic_json(timeline_path(directory), timeline)


def load_timeline(directory: Path) -> dict[str, Any]:
    path = timeline_path(directory)
    if not path.is_file():
        raise RoughcutError("请先完成自动转写")
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if value.get("schema") != EDITOR_SCHEMA:
        raise RoughcutError("文本粗剪时间轴版本不受支持")
    return value


def _record(timeline: dict[str, Any], action: dict[str, Any]) -> None:
    timeline["revision"] = int(timeline.get("revision", 0)) + 1
    action["revision"] = timeline["revision"]
    action["at"] = time.time()
    history = timeline.setdefault("history", [])
    history.append(action)
    del history[:-100]


def update_segment(
    timeline: dict[str, Any], segment_id: str, *,
    text: str | None = None, included: bool | None = None,
) -> dict[str, Any]:
    segment = next((item for item in timeline["segments"] if item["id"] == segment_id), None)
    if segment is None:
        raise RoughcutError("文稿片段不存在")
    before = {"text": segment["text"], "included": segment["included"]}
    if text is not None:
        cleaned = text.strip()
        if not cleaned:
            raise RoughcutError("文稿内容不能为空；如需删除请使用剪除按钮")
        segment["text"] = cleaned[:5_000]
    if included is not None:
        segment["included"] = bool(included)
    after = {"text": segment["text"], "included": segment["included"]}
    if before != after:
        if text is not None:
            timeline["editorial_plan"] = build_editorial_plan(
                timeline["segments"],
                style_profile=timeline.get("analysis", {}).get("style_profile", "generic"),
            )
        _record(timeline, {
            "type": "segment", "target_id": segment_id,
            "before": before, "after": after,
        })
    return segment


def update_cut(timeline: dict[str, Any], cut_id: str, *, enabled: bool) -> dict[str, Any]:
    cut = next((item for item in timeline["cuts"] if item["id"] == cut_id), None)
    if cut is None:
        raise RoughcutError("自动剪点不存在")
    before = {"enabled": bool(cut["enabled"])}
    cut["enabled"] = bool(enabled)
    after = {"enabled": bool(cut["enabled"])}
    if before != after:
        _record(timeline, {
            "type": "cut", "target_id": cut_id,
            "before": before, "after": after,
        })
    return cut


def undo(timeline: dict[str, Any]) -> dict[str, Any]:
    history = timeline.setdefault("history", [])
    if not history:
        raise RoughcutError("没有可撤销的编辑")
    action = history.pop()
    collection = timeline["segments"] if action["type"] == "segment" else timeline["cuts"]
    target = next((item for item in collection if item["id"] == action["target_id"]), None)
    if target is None:
        raise RoughcutError("撤销目标已不存在")
    target.update(action["before"])
    if action["type"] == "segment":
        timeline["editorial_plan"] = build_editorial_plan(
            timeline["segments"],
            style_profile=timeline.get("analysis", {}).get("style_profile", "generic"),
        )
    timeline["revision"] = int(timeline.get("revision", 0)) + 1
    return action


def _merge_ranges(ranges: Iterable[tuple[float, float]], duration: float) -> list[tuple[float, float]]:
    cleaned = sorted(
        (max(0.0, start), min(duration, end))
        for start, end in ranges if end - start >= .01
    )
    merged: list[list[float]] = []
    for start, end in cleaned:
        if end <= start:
            continue
        if merged and start <= merged[-1][1] + .015:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(round(start, 6), round(end, 6)) for start, end in merged]


def kept_ranges(timeline: dict[str, Any]) -> list[tuple[float, float]]:
    duration = float(timeline["source"]["duration_seconds"])
    deleted: list[tuple[float, float]] = [
        (float(item["start"]), float(item["end"]))
        for item in timeline["segments"] if not item["included"]
    ]
    deleted.extend(
        (float(item["start"]), float(item["end"]))
        for item in timeline["cuts"] if item["enabled"]
    )
    cursor = 0.0
    kept: list[tuple[float, float]] = []
    for start, end in _merge_ranges(deleted, duration):
        if start - cursor >= .04:
            kept.append((cursor, start))
        cursor = max(cursor, end)
    if duration - cursor >= .04:
        kept.append((cursor, duration))
    if not kept:
        raise RoughcutError("当前剪点删除了全部素材，请先撤销部分剪点")
    return [(round(start, 6), round(end, 6)) for start, end in kept]


def timeline_summary(timeline: dict[str, Any]) -> dict[str, Any]:
    kept = kept_ranges(timeline)
    source_duration = float(timeline["source"]["duration_seconds"])
    output_duration = sum(end - start for start, end in kept)
    return {
        "revision": timeline["revision"],
        "history_depth": len(timeline.get("history", [])),
        "source_seconds": round(source_duration, 3),
        "output_seconds": round(output_duration, 3),
        "saved_seconds": round(source_duration - output_duration, 3),
        "active_cuts": sum(bool(item["enabled"]) for item in timeline["cuts"]),
        "detected_cuts": len(timeline["cuts"]),
        "kept_ranges": [list(value) for value in kept],
    }


def public_timeline(timeline: dict[str, Any]) -> dict[str, Any]:
    value = json.loads(json.dumps(timeline, ensure_ascii=False))
    value["summary"] = timeline_summary(timeline)
    return value


def master_timeline(timeline: dict[str, Any]) -> MasterTimeline:
    fps = timeline["source"]["fps"]
    numerator, denominator = int(fps["numerator"]), int(fps["denominator"])
    duration_frames = max(1, round(
        float(timeline["source"]["duration_seconds"]) * numerator / denominator
    ))
    ranges: list[list[int]] = []
    for start, end in kept_ranges(timeline):
        frame_start = max(0, min(duration_frames - 1, round(start * numerator / denominator)))
        frame_end = max(frame_start + 1, min(duration_frames, round(end * numerator / denominator)))
        if ranges and frame_start <= ranges[-1][1]:
            ranges[-1][1] = max(ranges[-1][1], frame_end)
        else:
            ranges.append([frame_start, frame_end])
    return MasterTimeline.from_kept_ranges(
        source_duration_frames=duration_frames,
        source_fps_num=numerator, source_fps_den=denominator,
        kept_ranges=ranges,
    )


def _seconds_filter(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".")


def render_video(
    source: Path,
    destination: Path,
    ranges: list[tuple[float, float]],
    *,
    preview: bool = False,
    ffmpeg: str | None = None,
) -> dict[str, Any]:
    """Render kept source ranges to a low-res proxy or delivery MP4."""
    source_media = probe(source)
    has_audio = bool(source_media["has_audio"])
    filters: list[str] = []
    for index, (start, end) in enumerate(ranges):
        filters.append(
            f"[0:v:0]trim=start={_seconds_filter(start)}:end={_seconds_filter(end)},"
            f"setpts=PTS-STARTPTS[v{index}]"
        )
        if has_audio:
            filters.append(
                f"[0:a:0]atrim=start={_seconds_filter(start)}:end={_seconds_filter(end)},"
                f"asetpts=PTS-STARTPTS[a{index}]"
            )
    if len(ranges) == 1:
        filters.append("[v0]null[cv]")
        if has_audio:
            filters.append("[a0]anull[ca]")
    elif has_audio:
        inputs = "".join(f"[v{index}][a{index}]" for index in range(len(ranges)))
        filters.append(f"{inputs}concat=n={len(ranges)}:v=1:a=1[cv][ca]")
    else:
        inputs = "".join(f"[v{index}]" for index in range(len(ranges)))
        filters.append(f"{inputs}concat=n={len(ranges)}:v=1:a=0[cv]")
    if preview:
        filters.append("[cv]scale='min(960,iw)':-2,format=yuv420p[vout]")
    else:
        filters.append("[cv]format=yuv420p[vout]")
    if has_audio:
        filters.append("[ca]aresample=48000[aout]")

    destination.parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex[:8]
    temporary = destination.with_name(f"{destination.stem}.{token}.partial{destination.suffix}")
    script = destination.with_name(f"{destination.stem}.{token}.filters.txt")
    script.write_text(";\n".join(filters), encoding="utf-8")
    encoder = ffmpeg or os.environ.get("GQAI_FFMPEG", "ffmpeg")
    command = [
        encoder, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
        "-i", str(source), "-/filter_complex", str(script),
        "-map", "[vout]",
    ]
    if has_audio:
        command += ["-map", "[aout]"]
    if preview:
        command += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "30"]
    else:
        command += ["-c:v", "libx264", "-preset", "medium", "-crf", "18"]
    if has_audio:
        command += ["-c:a", "aac", "-b:a", "96k" if preview else "192k"]
    else:
        command += ["-an"]
    command += ["-movflags", "+faststart", str(temporary)]
    try:
        try:
            subprocess.run(command, check=True, capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.CalledProcessError as exc:
            # Older FFmpeg builds predate file-valued option arguments. Retry
            # only an option-parser rejection, before any media can be written.
            detail = exc.stderr.decode("utf-8", errors="replace")
            if "Unrecognized option '/filter_complex'" not in detail:
                raise
            command[command.index("-/filter_complex")] = "-filter_complex_script"
            subprocess.run(command, check=True, capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        temporary.replace(destination)
    except subprocess.CalledProcessError as exc:
        message = exc.stderr.decode("utf-8", errors="replace")[-1200:]
        raise RoughcutError(f"视频编译失败：{message.strip()}") from exc
    finally:
        script.unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)
    return probe(destination)


def _frame_time(frame: int, fps_num: int, fps_den: int) -> str:
    value = Fraction(frame * fps_den, fps_num)
    return f"{value.numerator}/{value.denominator}s" if value.denominator != 1 else f"{value.numerator}s"


def write_fcpxml(
    source: Path,
    destination: Path,
    timeline: dict[str, Any],
    master: MasterTimeline,
) -> None:
    """Write a standards-based FCPXML timeline importable by modern NLEs."""
    source_media = probe(source)
    fps_num, fps_den = master.timeline_fps
    root = ET.Element("fcpxml", version="1.10")
    resources = ET.SubElement(root, "resources")
    ET.SubElement(resources, "format", {
        "id": "r1", "name": "FFVideoFormat",
        "frameDuration": _frame_time(1, fps_num, fps_den),
        "width": str(source_media["width"]), "height": str(source_media["height"]),
        "colorSpace": "1-1-1 (Rec. 709)",
    })
    asset = ET.SubElement(resources, "asset", {
        "id": "r2", "name": source.name, "start": "0s",
        "duration": _frame_time(master.source_duration_frames, *master.source_fps),
        "hasVideo": "1", "hasAudio": "1" if source_media["has_audio"] else "0",
        "format": "r1",
    })
    ET.SubElement(asset, "media-rep", {
        "kind": "original-media", "src": source.resolve().as_uri(),
    })
    library = ET.SubElement(root, "library")
    event = ET.SubElement(library, "event", name="GQAI Roughcut")
    project = ET.SubElement(event, "project", name="Text Roughcut")
    sequence = ET.SubElement(project, "sequence", {
        "format": "r1",
        "duration": _frame_time(master.timeline_duration_frames, fps_num, fps_den),
        "tcStart": "0s", "tcFormat": "NDF", "audioLayout": "stereo",
        "audioRate": "48k",
    })
    spine = ET.SubElement(sequence, "spine")
    for segment in master.segments:
        ET.SubElement(spine, "asset-clip", {
            "name": source.name, "ref": "r2",
            "offset": _frame_time(segment.timeline_start, fps_num, fps_den),
            "start": _frame_time(segment.source_start, *master.source_fps),
            "duration": _frame_time(segment.timeline_length, fps_num, fps_den),
        })
    xml = ET.tostring(root, encoding="unicode")
    destination.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + xml + "\n",
        encoding="utf-8",
    )
