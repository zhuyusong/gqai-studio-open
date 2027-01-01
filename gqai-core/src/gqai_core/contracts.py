"""Local copy of the public execution-table contract.

The core intentionally does not import gqai-read.  The JSON schema name is the
versioned boundary between the separately installable projects.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any
import uuid

from .errors import ContractError


EXECUTION_TABLE_SCHEMA = "gqai-execution-table-1.0"
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_ASSET_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_SEMANTIC_KEYS = {"spoken_anchor", "anchor", "anchors", "token_ids",
                  "sentence_ids", "alignment", "semantic_event", "semantic_events"}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ContractError(
            f"cannot read JSON object from {path.name}",
            phase="validation",
            details={"path": str(path), "reason": str(exc)},
        ) from exc
    if not isinstance(value, dict):
        raise ContractError(
            f"{path.name} must contain a JSON object",
            phase="validation",
            details={"path": str(path)},
        )
    return value


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _fail(message: str, path: str) -> None:
    raise ContractError(
        message,
        phase="validation",
        details={"field": path},
    )


def _positive_int(value: Any, path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        _fail(f"{path} must be a positive integer", path)
    return value


def _frame_range(value: Any, duration: int, path: str) -> tuple[int, int]:
    if not isinstance(value, list) or len(value) != 2:
        _fail(f"{path} must be a two-item frame range", path)
    if any(isinstance(item, bool) or not isinstance(item, int) for item in value):
        _fail(f"{path} must contain integer frames", path)
    start, end = value
    if start < 0 or end <= start or end > duration:
        _fail(f"{path} is outside the project clock", path)
    return start, end


def validate_execution_table(value: dict[str, Any]) -> dict[str, Any]:
    if value.get("schema") != EXECUTION_TABLE_SCHEMA:
        _fail("unsupported execution-table schema", "schema")
    required = {"project", "assets", "effects", "subtitles", "audio"}
    missing = sorted(required - value.keys())
    if missing:
        _fail(f"execution table is missing required fields: {', '.join(missing)}", "$.")

    clock = value.get("project")
    if not isinstance(clock, dict):
        _fail("project must be an object", "project")
    for name in ("width", "height", "fps", "duration_frames"):
        _positive_int(clock.get(name), f"project.{name}")
    if clock.get("frame_contract") != "zero-based half-open [start, end)":
        _fail("unsupported frame contract", "project.frame_contract")

    duration = clock["duration_frames"]
    effects = value.get("effects")
    if not isinstance(effects, list):
        _fail("effects must be an array", "effects")
    previous_start = -1
    event_ids: set[str] = set()
    for index, effect in enumerate(effects):
        path = f"effects[{index}]"
        if not isinstance(effect, dict):
            _fail(f"{path} must be an object", path)
        if not str(effect.get("effect_id", "")).strip():
            _fail(f"{path}.effect_id must not be empty", f"{path}.effect_id")
        event_id = effect.get("event_id")
        if event_id is not None:
            if not isinstance(event_id, str) or not event_id.strip():
                _fail(f"{path}.event_id must not be empty", f"{path}.event_id")
            if event_id in event_ids:
                _fail(f"{path}.event_id must be unique", f"{path}.event_id")
            event_ids.add(event_id)
        if not isinstance(effect.get("params"), dict):
            _fail(f"{path}.params must be an object", f"{path}.params")
        start, _ = _frame_range(effect.get("range"), duration, f"{path}.range")
        if start < previous_start:
            _fail("effects must be sorted by start frame", "effects")
        previous_start = start

    subtitles = value.get("subtitles")
    if not isinstance(subtitles, list):
        _fail("subtitles must be an array", "subtitles")
    previous_subtitle_end = 0
    for index, subtitle in enumerate(subtitles):
        path = f"subtitles[{index}]"
        if not isinstance(subtitle, dict):
            _fail(f"{path} must be an object", path)
        start, end = _frame_range(subtitle.get("range"), duration, f"{path}.range")
        if start < previous_subtitle_end:
            _fail(f"{path} overlaps the previous subtitle", f"{path}.range")
        if not str(subtitle.get("text", "")).strip():
            _fail(f"{path}.text must not be empty", f"{path}.text")
        previous_subtitle_end = end

    assets = value.get("assets")
    if not isinstance(assets, dict) or not isinstance(assets.get("base_video"), dict):
        _fail("assets.base_video must be an object", "assets.base_video")
    for asset_id, asset in assets.items():
        path = f"assets.{asset_id}"
        if not isinstance(asset_id, str) or not _ASSET_ID.fullmatch(asset_id):
            _fail("asset id must be identifier-safe", path)
        if not isinstance(asset, dict) or set(asset) - {"uri", "sha256"}:
            _fail(f"{path} must contain only uri and sha256", path)
        if not str(asset.get("uri", "")).strip():
            _fail(f"{path}.uri must not be empty", f"{path}.uri")
        if not _SHA256.fullmatch(str(asset.get("sha256", ""))):
            _fail("execution table has an invalid asset SHA-256", f"{path}.sha256")

    audio = value.get("audio")
    if not isinstance(audio, dict):
        _fail("audio must be an object", "audio")
    sfx_events = audio.get("sfx_events", [])
    if not isinstance(sfx_events, list):
        _fail("audio.sfx_events must be an array", "audio.sfx_events")
    for index, event in enumerate(sfx_events):
        path = f"audio.sfx_events[{index}]"
        if not isinstance(event, dict):
            _fail(f"{path} must be an object", path)
        trigger = event.get("trigger_frame")
        if (isinstance(trigger, bool) or not isinstance(trigger, int)
                or trigger < 0 or trigger >= duration):
            _fail(f"{path}.trigger_frame is outside the project clock",
                  f"{path}.trigger_frame")
        event_duration = event.get("duration_frames")
        _positive_int(event_duration, f"{path}.duration_frames")
        if trigger + event_duration > duration:
            _fail(f"{path} extends beyond the project clock", path)
        volume = event.get("volume")
        if (isinstance(volume, bool) or not isinstance(volume, (int, float))
                or volume < 0):
            _fail(f"{path}.volume must be a non-negative number", f"{path}.volume")
        for name in ("fade_in_frames", "fade_out_frames"):
            fade = event.get(name, 0)
            if isinstance(fade, bool) or not isinstance(fade, int) or fade < 0:
                _fail(f"{path}.{name} must be a non-negative integer",
                      f"{path}.{name}")

    def reject_semantics(item: Any, path: str = "execution_table") -> None:
        if isinstance(item, dict):
            for key, child in item.items():
                if key in _SEMANTIC_KEYS:
                    _fail(f"semantic field leaked into execution table: {path}.{key}",
                          f"{path}.{key}")
                reject_semantics(child, f"{path}.{key}")
        elif isinstance(item, list):
            for index, child in enumerate(item):
                reject_semantics(child, f"{path}[{index}]")

    reject_semantics(value)
    return value
