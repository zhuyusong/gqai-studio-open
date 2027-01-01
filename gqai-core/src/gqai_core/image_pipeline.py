"""Strict, renderer-neutral contracts for composable image processing graphs.

Only a locally installed transition catalog supplies executable shader code.
Requests contain finite JSON parameters and references to earlier graph nodes.
"""

from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import re
from typing import Any

from .errors import CapabilityMissingError, ContractError

EFFECT_ID = "IMAGE_PIPELINE@1"
PIPELINE_EFFECT = EFFECT_ID
EASINGS = {"linear", "smooth", "ease_out_cubic", "hold"}
RUNTIME = Path(__file__).parent / "backends" / "hyperframes" / "runtime"
IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
OPTION_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
TRANSITION_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
UNSAFE_KEYS = {"__proto__", "constructor", "prototype"}
UNBOUND_FILTERS = {
    "color-map": "requires a bound color-map texture",
    "simple-lightmap": "requires a bound light-map texture",
    "tilt-shift-axis": "is an axis implementation rather than a complete tilt-shift effect",
}
BLEND_MODES = {
    "normal", "source-over", "add", "multiply", "screen", "overlay", "darken",
    "lighten", "color-dodge", "color-burn", "hard-light", "soft-light",
    "difference", "exclusion", "hue", "saturation", "color", "luminosity",
}
NODE_FIELDS = {
    "source": {"source", "source_mode", "source_start_frame"},
    "solid": {"color"},
    "filter": {"input", "filter", "options", "keyframes"},
    "transition": {"from", "to", "name", "params", "keyframes"},
    "blend": {"base", "overlay", "mode", "opacity", "keyframes"},
    "mask": {"input", "mask", "channel", "invert"},
    "pixel-reveal": {"input", "progress", "cell_size", "glow", "seed", "keyframes"},
}


def _fail(message: str, field: str) -> None:
    raise ContractError(message, phase="validation", details={"field": field})


def _fields(value: Any, allowed: set[str], field: str) -> None:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        _fail("expected a JSON object", field)
    if set(value) - allowed:
        _fail("unsupported image-pipeline field", field)


def _number(value: Any, field: str, low: float | None = None,
            high: float | None = None) -> None:
    try:
        finite = type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        finite = False
    if (not finite
            or (low is not None and value < low) or (high is not None and value > high)):
        _fail("expected a finite number within the permitted range", field)


def _option_name(value: Any, field: str) -> None:
    if not isinstance(value, str) or not OPTION_NAME.fullmatch(value) or value in UNSAFE_KEYS:
        _fail("unsafe or invalid parameter name", field)


def _finite_json(value: Any, field: str, depth: int = 0) -> None:
    """Parameters deliberately exclude strings, nulls and executable payloads."""
    if depth > 12:
        _fail("image-pipeline parameters are nested too deeply", field)
    if type(value) is bool:
        return
    if type(value) in (int, float):
        _number(value, field)
        return
    if isinstance(value, list) and len(value) <= 1024:
        for item in value:
            _finite_json(item, field, depth + 1)
        return
    if isinstance(value, dict) and len(value) <= 128:
        for key, item in value.items():
            _option_name(key, field)
            _finite_json(item, field, depth + 1)
        return
    _fail("parameters require finite numeric/boolean JSON values, arrays or objects", field)


def _shape(value: Any, field: str, depth: int = 0) -> tuple:
    if depth > 12:
        _fail("animated values are nested too deeply", field)
    if type(value) in (int, float):
        _number(value, field)
        return ()
    if isinstance(value, list) and 1 <= len(value) <= 16:
        return tuple(_shape(item, field, depth + 1) for item in value)
    _fail("animated values require finite numbers or numeric vectors", field)


def _tracks(value: Any, duration: int, field: str,
            allowed: set[str] | None = None,
            ranges: dict[str, tuple[float | None, float | None]] | None = None) -> None:
    if not isinstance(value, dict) or len(value) > 128:
        _fail("keyframes require a parameter-to-points object", field)
    for prop, points in value.items():
        _option_name(prop, field)
        if allowed is not None and prop not in allowed:
            _fail("unsupported animated parameter", f"{field}.{prop}")
        if not isinstance(points, list) or not 1 <= len(points) <= 128:
            _fail("keyframe tracks require 1..128 points", field)
        previous, shape = -1, None
        for point in points:
            _fields(point, {"frame", "value", "ease"}, field)
            frame = point.get("frame")
            if (type(frame) is not int or frame <= previous or frame > duration
                    or (previous == -1 and frame != 0)):
                _fail("keyframes start at zero and increase within the effect", field)
            previous = frame
            current = _shape(point.get("value"), field)
            if shape is not None and current != shape:
                _fail("animated parameter values must retain the same shape", field)
            shape = current
            if ranges and prop in ranges:
                _number(point["value"], field, *ranges[prop])
            ease = point.get("ease", "linear")
            if not isinstance(ease, str) or ease not in EASINGS:
                _fail("unsupported easing", field)


def _kebab(class_name: str) -> str:
    name = class_name.removesuffix("Filter")
    name = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1-\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", name).lower()


def filter_catalog(runtime_root: Path | None = None) -> dict[str, str]:
    """Discover installed public pixi-filters classes, excluding unbound textures."""
    index = Path(runtime_root or RUNTIME) / "node_modules/pixi-filters/lib/index.mjs"
    try:
        source = index.read_text(encoding="utf-8")
    except OSError as exc:
        raise CapabilityMissingError("installed pixi-filters catalog is unavailable",
                                     phase="preflight", details={"path": str(index)}) from exc
    names = re.findall(r"export\s*\{\s*([A-Za-z][A-Za-z0-9]*Filter)\s*\}\s*from", source)
    if not names:
        raise CapabilityMissingError("installed pixi-filters catalog has no supported exports",
                                     phase="preflight", details={"path": str(index)})
    return {_kebab(name): name for name in names if _kebab(name) not in UNBOUND_FILTERS}


def _transition_definition(runtime_root: Path, name: str) -> dict[str, Any]:
    path = Path(runtime_root) / "node_modules/gl-transitions/gl-transitions.json"
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CapabilityMissingError("installed gl-transitions catalog is unavailable",
                                     phase="preflight", details={"path": str(path)}) from exc
    if not isinstance(values, list):
        raise CapabilityMissingError("installed gl-transitions catalog is invalid", phase="preflight")
    item = next((v for v in values if isinstance(v, dict)
                 and str(v.get("name", "")).lower() == name.lower()), None)
    if not item or not isinstance(item.get("glsl"), str) or not item["glsl"].strip():
        raise CapabilityMissingError("gl-transitions does not contain the requested transition",
                                     phase="routing", details={"name": name})
    return {"name": item["name"], "glsl": item["glsl"],
            "params_types": deepcopy(item.get("paramsTypes", {})),
            "default_params": deepcopy(item.get("defaultParams", {})),
            "license": item.get("license"), "author": item.get("author")}


def _transition_params(node: dict, definition: dict) -> None:
    kinds = definition["params_types"]
    supplied = set(node["params"]) | (set(node["keyframes"]) - {"progress"})
    if supplied - kinds.keys():
        _fail("unknown transition parameter", f"{node['id']}.params")
    for key in supplied:
        values = ([node["params"][key]] if key in node["params"] else [])
        values += [p["value"] for p in node["keyframes"].get(key, [])]
        for value in values:
            kind = kinds[key]
            valid = False
            if kind == "bool":
                valid = type(value) is bool
            elif kind == "int":
                valid = type(value) is int
            elif kind == "float":
                valid = type(value) in (int, float)
            elif kind in {"vec2", "vec3", "vec4", "ivec2"}:
                valid = (isinstance(value, list) and len(value) == int(kind[-1])
                         and all(type(v) in ((int,) if kind.startswith("i") else (int, float))
                                 for v in value))
            if not valid:
                _fail("transition parameter does not match its GLSL type", f"{node['id']}.{key}")


def validate_pipeline(params: dict[str, Any], duration_frames: int, *,
                      available_sources: set[str] | None = None,
                      runtime_root: Path | None = None) -> dict[str, Any]:
    """Return a normalized copy; caller input never receives compiled shader fields."""
    if type(duration_frames) is not int or duration_frames < 1:
        _fail("image-pipeline duration must be a positive frame count", "duration_frames")
    _fields(params, {"nodes", "output"}, "params")
    result = deepcopy(params)
    nodes = result.get("nodes")
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= 64:
        _fail("image pipelines require 1..64 nodes", "params.nodes")
    ids: set[str] = set()
    catalog = None
    for node in nodes:
        if not isinstance(node, dict):
            _fail("image-pipeline node must be an object", "params.nodes")
        op = node.get("op")
        if not isinstance(op, str) or op not in NODE_FIELDS:
            _fail("unsupported image-pipeline operation", "node.op")
        _fields(node, {"id", "op"} | NODE_FIELDS[op], "node")
        name = node.get("id")
        if not isinstance(name, str) or not IDENTIFIER.fullmatch(name) or name in ids:
            _fail("node ids must be unique identifier-safe strings", "node.id")
        inputs = {"filter": ["input"], "transition": ["from", "to"],
                  "blend": ["base", "overlay"], "mask": ["input", "mask"],
                  "pixel-reveal": ["input"]}.get(op, [])
        for key in inputs:
            if not isinstance(node.get(key), str) or node[key] not in ids:
                _fail("node references must point to an earlier node", f"{name}.{key}")
        if op == "source":
            source = node.get("source")
            if not isinstance(source, str) or not IDENTIFIER.fullmatch(source):
                _fail("source must be an identifier-safe asset id", name)
            if available_sources is not None and source not in available_sources:
                _fail("pipeline source is not a declared execution asset", name)
            mode = node.setdefault("source_mode", "project" if source == "base_video" else "effect")
            if not isinstance(mode, str) or mode not in {"project", "effect"}:
                _fail("source_mode must be project or effect", name)
            offset = node.setdefault("source_start_frame", 0)
            if type(offset) is not int or offset < 0:
                _fail("source_start_frame must be a non-negative integer", name)
        elif op == "solid":
            color = node.get("color")
            if not isinstance(color, list) or len(color) != 4:
                _fail("solid color requires [r,g,b,a]", name)
            for channel in color:
                _number(channel, name, 0, 1)
        elif op == "filter":
            filter_name = node.get("filter")
            if not isinstance(filter_name, str):
                _fail("filter requires an installed kebab-case filter name", name)
            if filter_name in UNBOUND_FILTERS:
                raise CapabilityMissingError(UNBOUND_FILTERS[filter_name], phase="routing",
                                             details={"filter": filter_name})
            if catalog is None:
                catalog = filter_catalog(runtime_root)
            if filter_name not in catalog:
                raise CapabilityMissingError("requested filter is not exported by installed pixi-filters",
                                             phase="routing", details={"filter": filter_name})
            options = node.setdefault("options", {})
            if not isinstance(options, dict):
                _fail("filter options must be an object", name)
            _finite_json(options, f"{name}.options")
            tracks = node.setdefault("keyframes", {})
            _tracks(tracks, duration_frames, f"{name}.keyframes")
        elif op == "transition":
            transition_name = node.get("name")
            if not isinstance(transition_name, str) or not TRANSITION_NAME.fullmatch(transition_name):
                _fail("transition requires a catalog name", name)
            values = node.setdefault("params", {})
            if not isinstance(values, dict):
                _fail("transition params must be an object", name)
            _finite_json(values, f"{name}.params")
            tracks = node.setdefault("keyframes", {})
            _tracks(tracks, duration_frames, f"{name}.keyframes", ranges={"progress": (0, 1)})
            if runtime_root is not None:
                _transition_params(node, _transition_definition(runtime_root, transition_name))
        elif op == "blend":
            mode = node.setdefault("mode", "normal")
            if not isinstance(mode, str) or mode not in BLEND_MODES:
                _fail("unsupported blend mode", name)
            _number(node.setdefault("opacity", 1), name, 0, 1)
            _tracks(node.setdefault("keyframes", {}), duration_frames, f"{name}.keyframes",
                    {"opacity"}, {"opacity": (0, 1)})
        elif op == "mask":
            channel = node.setdefault("channel", "luma")
            if not isinstance(channel, str) or channel not in {"luma", "alpha"}:
                _fail("mask channel must be luma or alpha", name)
            if type(node.setdefault("invert", False)) is not bool:
                _fail("mask invert must be a boolean", name)
        elif op == "pixel-reveal":
            bounds = {"progress": (0, 1), "cell_size": (1, 512), "glow": (0, 16)}
            for prop, default in (("cell_size", 8), ("glow", 1)):
                _number(node.setdefault(prop, default), f"{name}.{prop}", *bounds[prop])
            if "progress" in node:
                _number(node["progress"], f"{name}.progress", 0, 1)
            if type(node.setdefault("seed", 1)) is not int or not 0 <= node["seed"] <= 0xFFFFFFFF:
                _fail("pixel-reveal seed must be an unsigned 32-bit integer", name)
            _tracks(node.setdefault("keyframes", {}), duration_frames, f"{name}.keyframes",
                    set(bounds), bounds)
        ids.add(name)
    if not isinstance(result.get("output"), str) or result["output"] not in ids:
        _fail("pipeline output must reference an existing node", "params.output")
    return result


def compile_pipeline(pipeline: dict[str, Any], runtime_root: Path) -> dict[str, Any]:
    """Compile a validated graph by binding shaders from the installed catalog.

    Duration is checked by the caller's validate_pipeline call. The second
    validation here guards structural injection without changing its frame range.
    Compiled graphs are internal IR and deliberately cannot be submitted as input.
    """
    frames = [1]
    if isinstance(pipeline, dict) and isinstance(pipeline.get("nodes"), list):
        for node in pipeline["nodes"]:
            if isinstance(node, dict) and isinstance(node.get("keyframes"), dict):
                for points in node["keyframes"].values():
                    if isinstance(points, list):
                        frames.extend(p["frame"] for p in points if isinstance(p, dict)
                                      and type(p.get("frame")) is int and p["frame"] >= 0)
    result = validate_pipeline(pipeline, max(frames), runtime_root=runtime_root)
    for node in result["nodes"]:
        if node["op"] == "transition":
            node["transition"] = _transition_definition(runtime_root, node["name"])
    return result


def pipeline_source_requirements(params: dict[str, Any], effect_start: int,
                                 effect_end: int) -> dict[str, int]:
    """Return required exclusive frame counts; never truncate an undersized asset."""
    required: dict[str, int] = {}
    for node in params.get("nodes", []):
        if node.get("op") != "source":
            continue
        source = node["source"]
        mode = node.get("source_mode", "project" if source == "base_video" else "effect")
        count = node.get("source_start_frame", 0) + (effect_end if mode == "project"
                                                    else effect_end - effect_start)
        required[source] = max(required.get(source, 0), count)
    return required
