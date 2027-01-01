"""Validated, declarative 2D compositions; no executable code in input JSON."""

from __future__ import annotations

from copy import deepcopy
import math
import re
from typing import Any

from .errors import ContractError
from .image_pipeline import pipeline_source_requirements, validate_pipeline
from .matte_contract import validate_first_frame_bbox

COMPOSITION_EFFECT = "LAYER_COMPOSITION@1"
EASINGS = {"linear", "smooth", "ease_out_cubic", "hold"}
SOURCE_MODES = {"project", "effect"}
SOURCE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
BLEND_MODES = {
    "source-over", "multiply", "screen", "overlay", "darken", "lighten",
    "color-dodge", "color-burn", "hard-light", "soft-light", "difference",
    "exclusion", "hue", "saturation", "color", "luminosity",
}
PROPERTIES = {
    "x": (-4, 4), "y": (-4, 4), "scale": (0.01, 8),
    "scale_x": (0.01, 8), "scale_y": (0.01, 8),
    "rotation": (-3600, 3600), "opacity": (0, 1),
    "brightness": (0, 3), "saturation": (0, 4), "contrast": (0, 4),
    "blur": (0, 96),
}


def _fail(message: str, field: str) -> None:
    raise ContractError(message, phase="validation", details={"field": field})


def _number(value: Any, field: str, low: float, high: float) -> None:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not low <= value <= high):
        _fail(f"{field} must be a finite number from {low} to {high}", field)


def _color(value: Any, field: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        _fail(f"{field} must use #RRGGBB", field)


def composition_needs_matte(params: dict[str, Any]) -> bool:
    def contains(layers: list) -> bool:
        return any(isinstance(layer, dict) and (
            layer.get("type") == "person" or contains(layer.get("children", []))
        ) for layer in layers)
    return contains(params.get("layers", []))


def validate_composition(
    params: dict[str, Any], duration_frames: int, *,
    available_sources: set[str] | None = None,
) -> dict[str, Any]:
    """Coordinates are normalized to the project; keyframes are effect-local."""
    if not isinstance(params, dict):
        _fail("composition params must be an object", "params")
    allowed = {"background", "layers", "target", "matte_artifact_uri"}
    if set(params) - allowed:
        _fail("unknown composition parameters", "params")
    result = deepcopy(params)
    _color(result.setdefault("background", "#101827"), "params.background")
    ids: set[str] = set()

    def layers(values: Any, depth: int = 0) -> None:
        if not isinstance(values, list) or not 1 <= len(values) <= 32 or depth > 4:
            _fail("layers require 1..32 entries, at most 4 nested groups", "layers")
        for layer in values:
            if not isinstance(layer, dict):
                _fail("layer must be an object", "layers")
            name = layer.get("id")
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", name) or name in ids:
                _fail("layer id must be unique and identifier-safe", "layer.id")
            ids.add(name)
            if len(ids) > 64:
                _fail("composition exceeds 64 layers", "layers")
            kind = layer.get("type")
            specific = {
                "video": {"source", "source_mode", "source_start_frame", "radius", "border_color", "border_width"},
                "person": {"source", "glow"},
                "text": {"text", "font_size", "color", "stroke_color", "stroke_width", "align"},
                "rect": {"color", "width", "height", "radius"},
                "group": {"children"},
                "pipeline": {"pipeline"},
            }
            if kind not in specific:
                _fail("unsupported layer type", f"{name}.type")
            common = {"id", "type", "keyframes", "origin", "clip_rect", "blend_mode", *PROPERTIES}
            if set(layer) - common - specific[kind]:
                _fail("unsupported layer field", name)
            for prop, limits in PROPERTIES.items():
                if prop in layer:
                    _number(layer[prop], f"{name}.{prop}", *limits)
            blend_mode = layer.get("blend_mode", "source-over")
            if not isinstance(blend_mode, str) or blend_mode not in BLEND_MODES:
                _fail("unsupported layer blend_mode", f"{name}.blend_mode")
            origin = layer.get("origin", [0, 0])
            if not isinstance(origin, list) or len(origin) != 2:
                _fail("origin must have two normalized coordinates", name)
            for value in origin:
                _number(value, f"{name}.origin", 0, 1)
            if "clip_rect" in layer:
                clip = layer["clip_rect"]
                if not isinstance(clip, list) or len(clip) != 4:
                    _fail("clip_rect requires normalized x, y, width, height", name)
                for value in clip[:2]:
                    _number(value, f"{name}.clip_rect", -4, 4)
                for value in clip[2:]:
                    _number(value, f"{name}.clip_rect", 0.001, 4)
            tracks = layer.get("keyframes", {})
            if not isinstance(tracks, dict) or set(tracks) - PROPERTIES.keys():
                _fail("unsupported animated property", f"{name}.keyframes")
            for prop, points in tracks.items():
                if not isinstance(points, list) or not 1 <= len(points) <= 128:
                    _fail("keyframe track must contain 1..128 points", name)
                previous = -1
                for point in points:
                    if not isinstance(point, dict) or set(point) - {"frame", "value", "ease"}:
                        _fail("invalid keyframe object", name)
                    frame = point.get("frame")
                    if (type(frame) is not int or frame <= previous
                            or frame > duration_frames or (previous == -1 and frame != 0)):
                        _fail("keyframes start at 0 and strictly increase within the effect", name)
                    previous = frame
                    _number(point.get("value"), f"{name}.{prop}", *PROPERTIES[prop])
                    if point.get("ease", "linear") not in EASINGS:
                        _fail("unsupported easing", name)
            for field in ("color", "border_color", "stroke_color"):
                if field in layer:
                    _color(layer[field], f"{name}.{field}")
            for field in ("radius", "border_width", "stroke_width"):
                if field in layer:
                    _number(layer[field], f"{name}.{field}", 0, 100)
            if kind == "video":
                source = layer.get("source", "base_video")
                if not isinstance(source, str) or not SOURCE_ID.fullmatch(source):
                    _fail("video source must be an identifier-safe asset id", name)
                if available_sources is not None and source not in available_sources:
                    _fail("video source is not declared in execution assets", name)
                mode = layer.get("source_mode", "project" if source == "base_video" else "effect")
                if mode not in SOURCE_MODES:
                    _fail("video source_mode must be project or effect", name)
                start_frame = layer.get("source_start_frame", 0)
                if type(start_frame) is not int or start_frame < 0:
                    _fail("video source_start_frame must be a non-negative integer", name)
            if kind == "person" and layer.get("source", "base_video") != "base_video":
                _fail("person layers currently require base_video matte", name)
            if kind == "text":
                if not isinstance(layer.get("text"), str) or not 1 <= len(layer["text"]) <= 500:
                    _fail("text layer requires 1..500 characters", name)
                _number(layer.get("font_size", 48), f"{name}.font_size", 8, 512)
                if layer.get("align", "left") not in {"left", "center", "right"}:
                    _fail("unsupported text alignment", name)
            if kind == "rect":
                for field in ("width", "height"):
                    _number(layer.get(field, 1), f"{name}.{field}", 0.001, 4)
            if kind == "person" and "glow" in layer:
                glow = layer["glow"]
                if not isinstance(glow, dict) or set(glow) - {"color", "rim_width", "blur", "strength"}:
                    _fail("invalid glow parameters", name)
                _color(glow.get("color", "#FFD447"), name)
                _number(glow.get("rim_width", 5), name, 1, 32)
                _number(glow.get("blur", 20), name, 0, 96)
                _number(glow.get("strength", 1), name, 0, 1)
            if kind == "group":
                layers(layer.get("children"), depth + 1)
            if kind == "pipeline":
                layer["pipeline"] = validate_pipeline(
                    layer.get("pipeline"), duration_frames,
                    available_sources=available_sources,
                )

    layers(result.get("layers"))
    if composition_needs_matte(result):
        target = result.get("target")
        if not isinstance(target, dict) or target.get("type") != "first_frame_bbox":
            _fail("person layers require first_frame_bbox target", "params.target")
        validate_first_frame_bbox(target.get("bbox_norm"), "params.target.bbox_norm")
    return result


def composition_source_requirements(effects: list[dict[str, Any]]) -> dict[str, int]:
    """Return exclusive source-frame counts needed by declarative video layers."""
    required: dict[str, int] = {}

    def visit(layers: list[dict[str, Any]], effect_start: int, effect_end: int) -> None:
        duration = effect_end - effect_start
        for layer in layers:
            if layer.get("type") == "video":
                source = str(layer.get("source", "base_video"))
                mode = layer.get("source_mode", "project" if source == "base_video" else "effect")
                offset = int(layer.get("source_start_frame", 0))
                count = offset + (effect_end if mode == "project" else duration)
                required[source] = max(required.get(source, 0), count)
            if layer.get("type") == "group":
                visit(layer.get("children", []), effect_start, effect_end)
            if layer.get("type") == "pipeline":
                for source, count in pipeline_source_requirements(
                    layer["pipeline"], effect_start, effect_end,
                ).items():
                    required[source] = max(required.get(source, 0), count)

    for effect in effects:
        if effect.get("effect_id") != COMPOSITION_EFFECT:
            continue
        start, end = effect["range"]
        visit(effect.get("params", {}).get("layers", []), start, end)
        if composition_needs_matte(effect.get("params", {})):
            required["base_video"] = max(required.get("base_video", 0), end)
    return required
