"""Compile a renderer-neutral execution table to HyperFrames IR."""

from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import re
from typing import Any

from ...contracts import sha256, validate_execution_table
from ...errors import (
    AssetMismatchError,
    CapabilityMissingError,
    WorkspacePathError,
)
from .scenes import SCENE_DURATION_SECONDS, SCENE_EFFECT_ID, SCENE_PRESETS
from ...vision_contract import load_vision_tracks
from ...matte_contract import load_matte_artifact, validate_first_frame_bbox
from ...composition_contract import COMPOSITION_EFFECT, composition_needs_matte, validate_composition
from ...image_pipeline import validate_pipeline, compile_pipeline
from ..remotion.animations import EFFECT_ID as REMOTION_EFFECT, VERSION as REMOTION_VERSION, validate_animation, runtime_command


INTEGRATIONS = {
    "remotion": {"version": REMOTION_VERSION, "resource_format": "rgba-png"},
    "catalog": {"package": "hyperframes", "version": "0.8.51"},
    "transitions": {"package": "gl-transitions", "version": "1.71.0"},
    "pixi": {"package": "pixi.js", "version": "8.21.0"},
    "pixi_filters": {"package": "pixi-filters", "version": "6.1.5"},
    "particles": {"package": "tsparticles", "version": "4.4.0"},
    "animation": {"package": "animejs", "version": "4.5.0"},
    "lottie": {"package": "lottie-web", "version": "5.13.0"},
    "mimotype": {
        "source": "https://github.com/gyoomei/mimotype",
        "revision": "8ee4346933cc701bb6f7920f1c69e1e2fe7852c2",
        "license": "MIT",
        "effects": 12,
    },
    "reference_scenes": {
        "version": "1.0.0",
        "presets": list(SCENE_PRESETS),
        "duration_seconds": SCENE_DURATION_SECONDS,
    },
    "vision_tracks": {"schema": "aperture-vision-tracks-1.0", "version": "1.0.0"},
    "matte_artifacts": {"schema": "aperture-matte-artifact-0.1", "version": "0.1.0"},
}

EFFECT_ROUTES = {
    REMOTION_EFFECT: "remotion",
    COMPOSITION_EFFECT: "composition",
    "IMAGE_PIPELINE@1": "image_pipeline",
    "HYPERFRAMES_CATALOG@1": "catalog",
    "GL_TRANSITION@1": "transitions",
    "PIXI_FILTER@1": "pixi",
    "TSPARTICLES_OVERLAY@1": "particles",
    "ANIME_TEXT@1": "animation",
    "LOTTIE_STICKER@1": "lottie",
    "MIMOTYPE_TEXT@1": "mimotype",
    "REFERENCE_TEXT@1": "reference_text",
    "REFERENCE_DECORATION@1": "reference_decoration",
    SCENE_EFFECT_ID: "reference_scene",
    "FACE_TRACKED_HEART@1": "vision_track",
    "OBJECT_SELECTION_GLOW@1": "matte_glow",
    # First-generation compatibility names emitted by gqai-read.
    "keyword_pop": "animation",
    "question_card": "animation",
    "illustration_overlay": "catalog",
    "crt": "pixi",
    "ability_list": "animation",
    "keyword_stack": "animation",
    "rounded_frame": "pixi",
    "local_hair_fx": "pixi",
}

SUPPORTED_PARTICLE_PRESETS = {"snow", "hearts", "sparkle", "confetti"}
MIMOTYPE_ANIMATIONS = {
    "static": "static",
    "wave": "wave",
    "bounce": "bounce",
    "scramble": "scramble",
    "glitch": "glitch",
    "typewriter": "typewriter",
    "slideup": "slide-up",
    "slideleft": "slide-left",
    "rotatein": "rotate-in",
    "flipin": "flip-in",
    "fadein": "fade-in",
    "fadescale": "fade-scale",
    "shake": "shake",
    "cascade": "cascade",
}
MIMOTYPE_PRESETS = {
    "wave": ("Wave", "Smooth vertical wave"),
    "bounce": ("Bounce", "Bouncy drop with squash"),
    "scramble": ("Scramble", "Spin and scale chaos"),
    "glitch": ("Glitch", "Digital distortion"),
    "typewriter": ("Typewriter", "Sequential fade-in"),
    "slide-up": ("Slide Up", "Rise from below"),
    "slide-left": ("Slide Left", "Enter from the right"),
    "rotate-in": ("Rotate In", "Spin entrance"),
    "flip-in": ("Flip In", "3D flip reveal"),
    "fade-in": ("Fade In", "Opacity entrance"),
    "fade-scale": ("Fade Scale", "Pop from the center"),
    "shake": ("Shake", "Vibration effect"),
    "cascade": ("Cascade", "Waterfall entrance"),
}
_CATALOG_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_TRANSITION_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _relative_asset(path: Path, workspace: Path, label: str) -> str:
    try:
        return path.resolve().relative_to(workspace.resolve()).as_posix()
    except ValueError:
        raise WorkspacePathError(
            f"{label} must stay inside GQAI workspace",
            phase="preflight",
            details={"path": str(path), "workspace": str(workspace.resolve())},
        ) from None


def _require_name(params: dict[str, Any], key: str, pattern: re.Pattern[str], effect_id: str) -> str:
    value = str(params.get(key, "")).strip()
    if not pattern.fullmatch(value):
        raise CapabilityMissingError(
            f"{effect_id} requires a valid {key}",
            phase="routing",
            details={"effect_id": effect_id, "parameter": key, "value": value},
        )
    return value


def _transition_definition(runtime_root: Path, name: str) -> dict[str, Any]:
    catalog_path = runtime_root / "node_modules/gl-transitions/gl-transitions.json"
    try:
        values = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CapabilityMissingError(
            "gl-transitions catalog is unavailable",
            phase="preflight",
            details={"path": str(catalog_path), "reason": str(exc)},
        ) from exc
    match = next(
        (item for item in values if str(item.get("name", "")).lower() == name.lower()),
        None,
    )
    if not match:
        raise CapabilityMissingError(
            f"gl-transitions does not contain transition {name}",
            phase="routing",
            details={"effect_id": "GL_TRANSITION@1", "transition": name},
        )
    return {
        "name": match["name"],
        "glsl": match["glsl"],
        "params_types": match.get("paramsTypes", {}),
        "default_params": match.get("defaultParams", {}),
        "license": match.get("license"),
        "author": match.get("author"),
    }


def _bounded_int(
    params: dict[str, Any],
    key: str,
    default: int,
    low: int,
    high: int,
    effect_id: str,
) -> int:
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise CapabilityMissingError(
            f"{effect_id} requires {key} from {low} to {high}",
            phase="routing",
            details={"effect_id": effect_id, "parameter": key, "value": value},
        )
    return value


def _compile_effect(
    effect: dict[str, Any],
    index: int,
    runtime_root: Path,
    workspace: Path,
    fps: int,
    project: dict[str, Any],
    base_video_sha256: str,
    available_sources: set[str],
) -> dict[str, Any]:
    effect_id = str(effect["effect_id"])
    adapter = EFFECT_ROUTES.get(effect_id)
    if not adapter:
        raise CapabilityMissingError(
            f"HyperFrames does not support effect {effect_id}",
            phase="routing",
            details={"backend": "hyperframes", "effect_id": effect_id},
        )
    params = deepcopy(effect.get("params", {}))
    if adapter == "remotion":
        params = validate_animation(params)
        runtime_command()
    if adapter == "composition":
        params = validate_composition(
            params, effect["range"][1] - effect["range"][0],
            available_sources=available_sources,
        )
        def compile_layers(layers):
            for layer in layers:
                if layer['type'] == 'pipeline':
                    checked = validate_pipeline(layer['pipeline'], effect['range'][1] - effect['range'][0],
                                                available_sources=available_sources, runtime_root=runtime_root)
                    layer['pipeline'] = compile_pipeline(checked, runtime_root)
                if layer['type'] == 'group':
                    compile_layers(layer['children'])
        compile_layers(params['layers'])
    if adapter == 'image_pipeline':
        params = compile_pipeline(validate_pipeline(params, effect['range'][1] - effect['range'][0],
            available_sources=available_sources, runtime_root=runtime_root), runtime_root)
    if adapter == "catalog":
        # Legacy illustration overlays remain executable without a named catalog
        # item; native catalog effects must name the item to install.
        if effect_id == "HYPERFRAMES_CATALOG@1":
            params["name"] = _require_name(
                params, "name", _CATALOG_NAME, effect_id
            )
    elif adapter == "transitions":
        name = _require_name(params, "name", _TRANSITION_NAME, effect_id)
        params["transition"] = _transition_definition(runtime_root, name)
        nodes = []
        for side, default in [('from', [0, 0, 0, 1]), ('to', [0, 0, 0, 0])]:
            if f'{side}_source' in params:
                nodes.append({'id': side, 'op': 'source', 'source': params[f'{side}_source'],
                    'source_mode': params.get(f'{side}_source_mode', 'project' if params[f'{side}_source'] == 'base_video' else 'effect'),
                    'source_start_frame': params.get(f'{side}_source_start_frame', 0)})
            else:
                nodes.append({'id': side, 'op': 'solid', 'color': params.get(f'{side}_color', default)})
        nodes.append({'id': 'result', 'op': 'transition', 'from': 'from', 'to': 'to', 'name': name,
            'params': params.get('transition_params', {}), 'keyframes': params.get('keyframes', {})})
        params['pipeline'] = compile_pipeline(validate_pipeline({'nodes': nodes, 'output': 'result'},
            effect['range'][1] - effect['range'][0], available_sources=available_sources,
            runtime_root=runtime_root), runtime_root)
    elif adapter == "pixi":
        name = str(params.get("filter", "crt" if effect_id == "crt" else "glow"))
        params["filter"] = name
        nodes = [{'id': 'source', 'op': 'source', 'source': params.get('source', 'base_video'),
            'source_mode': params.get('source_mode', 'project' if params.get('source', 'base_video') == 'base_video' else 'effect'),
            'source_start_frame': params.get('source_start_frame', 0)},
            {'id': 'filtered', 'op': 'filter', 'input': 'source', 'filter': name,
             'options': params.get('filter_options', {}), 'keyframes': params.get('keyframes', {})}]
        output = 'filtered'
        if 'mask_source' in params:
            nodes.extend([
                {'id': 'mask_source', 'op': 'source', 'source': params['mask_source'],
                 'source_mode': params.get('mask_source_mode', 'effect'),
                 'source_start_frame': params.get('mask_source_start_frame', 0)},
                {'id': 'masked', 'op': 'mask', 'input': 'filtered', 'mask': 'mask_source',
                 'channel': params.get('mask_channel', 'luma'), 'invert': params.get('mask_invert', False)},
                {'id': 'result', 'op': 'blend', 'base': 'source', 'overlay': 'masked',
                 'mode': 'source-over', 'opacity': 1},
            ])
            output = 'result'
        params['pipeline'] = compile_pipeline(validate_pipeline({'nodes': nodes, 'output': output},
            effect['range'][1] - effect['range'][0], available_sources=available_sources,
            runtime_root=runtime_root), runtime_root)
    elif adapter == "particles":
        preset = str(params.get("preset", "sparkle"))
        if preset not in SUPPORTED_PARTICLE_PRESETS:
            raise CapabilityMissingError(
                f"tsParticles adapter does not expose preset {preset}",
                phase="routing",
                details={"effect_id": effect_id, "preset": preset},
            )
        params["preset"] = preset
        params["seed"] = int(params.get("seed", 20260920))
    elif adapter == "lottie":
        animation_data = params.get("animation_data")
        asset_uri = str(params.get("asset_uri", "")).strip()
        if asset_uri and not isinstance(animation_data, dict):
            path = (workspace / Path(asset_uri)).resolve()
            try:
                path.relative_to(workspace.resolve())
            except ValueError:
                raise WorkspacePathError(
                    "Lottie asset must stay inside GQAI workspace",
                    phase="routing",
                    details={"effect_id": effect_id, "asset_uri": asset_uri},
                ) from None
            try:
                animation_data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise CapabilityMissingError(
                    "Lottie asset is missing or invalid JSON",
                    phase="routing",
                    details={"effect_id": effect_id, "asset_uri": asset_uri, "reason": str(exc)},
                ) from exc
            params["animation_data"] = animation_data
        if not isinstance(animation_data, dict) or not animation_data:
            params.pop("animation_data", None)
            params["builtin"] = "star"
    elif adapter == "reference_decoration":
        from ...decoration_contract import validate_decorations
        try:
            decorations = validate_decorations(params.get('decorations', []))
            if not decorations or set(params) - {'decorations', 'elapsed_offset_ms'}:
                raise ValueError('独立装饰需要非空 decorations，不能包含文字或未支持字段')
        except ValueError as exc:
            raise CapabilityMissingError(str(exc), phase='routing') from exc
        params.update(decorations=decorations, bbox_norm=[0,0,1,1], runs=[], font_size=16,
                      animation='static', duration_ms=0)
    elif adapter == "reference_text":
        from ...decoration_contract import validate_decorations
        try:
            validate_decorations(params.get('decorations', []))
        except ValueError as exc:
            raise CapabilityMissingError(str(exc), phase='routing') from exc
        text = params.get("text")
        runs = params.get("runs")
        box = params.get("bbox_norm")
        if not isinstance(text, str) or not text.strip() or len(text) > 500:
            raise CapabilityMissingError("REFERENCE_TEXT@1 requires text", phase="routing")
        if (not isinstance(box, list) or len(box) != 4
                or any(isinstance(x, bool) or not isinstance(x, (int, float))
                       or not math.isfinite(x) or not 0 <= x <= 1 for x in box)
                or box[0] >= box[2] or box[1] >= box[3]):
            raise CapabilityMissingError("REFERENCE_TEXT@1 requires bbox_norm", phase="routing")
        if not isinstance(runs, list) or not runs or ''.join(
                str(run.get('text', '')) for run in runs if isinstance(run, dict)) != text:
            raise CapabilityMissingError("REFERENCE_TEXT@1 runs must exactly form text", phase="routing")
        for run in runs:
            if (not isinstance(run, dict) or not isinstance(run.get('text'), str)
                    or not run['text'] or not _HEX_COLOR.fullmatch(str(run.get('fill', '')))
                    or not _HEX_COLOR.fullmatch(str(run.get('stroke_color', '')))
                    or isinstance(run.get('stroke_width_px'), bool)
                    or not isinstance(run.get('stroke_width_px'), (int, float))
                    or not math.isfinite(run['stroke_width_px'])
                    or not 0 <= run['stroke_width_px'] <= 30):
                raise CapabilityMissingError("REFERENCE_TEXT@1 run style is invalid", phase="routing")
        size = params.get('font_size')
        if isinstance(size, bool) or not isinstance(size, int) or not 16 <= size <= 256:
            raise CapabilityMissingError("REFERENCE_TEXT@1 font_size is invalid", phase="routing")
        if params.get('animation', 'static') not in ('static', 'slide-left', 'slide-up', 'fade-in', 'fade-scale', 'pop', 'wipe-right'):
            raise CapabilityMissingError("REFERENCE_TEXT@1 animation is unsupported", phase="routing")
        duration = params.get('duration_ms', 250)
        if isinstance(duration, bool) or not isinstance(duration, int) or not 0 <= duration <= 3000:
            raise CapabilityMissingError("REFERENCE_TEXT@1 duration_ms is invalid", phase="routing")
        params['animation'] = params.get('animation', 'static')
        params['duration_ms'] = duration
        preset = params.get('text_animation_preset', 'none')
        if preset not in ('none', 'typewriter', 'bounce-in', 'flip-in', 'blur-reveal', 'wave-in'):
            raise CapabilityMissingError('REFERENCE_TEXT@1 text_animation_preset is unsupported', phase='routing')
        if preset != 'none' and (params['animation'] != 'static' or duration < 200):
            raise CapabilityMissingError('Glyph presets require static line motion and at least 200ms', phase='routing')
        params['text_animation_preset'] = preset
        offset = params.get('elapsed_offset_ms', 0)
        if type(offset) not in (int, float) or not math.isfinite(offset) or offset < 0:
            raise CapabilityMissingError('REFERENCE_TEXT@1 elapsed_offset_ms is invalid', phase='routing')
        params['elapsed_offset_ms'] = offset
        for name in ('rotation_deg', 'skew_deg'):
            value = params.get(name, 0)
            if type(value) not in (int, float) or not math.isfinite(value) or not -45 <= value <= 45:
                raise CapabilityMissingError(f'REFERENCE_TEXT@1 {name} is invalid', phase='routing')
        gradient = params.get('gradient')
        if gradient is not None:
            if (not isinstance(gradient, dict) or not isinstance(gradient.get('colors'), list)
                    or not 2 <= len(gradient['colors']) <= 4
                    or any(not _HEX_COLOR.fullmatch(str(c)) for c in gradient['colors'])
                    or type(gradient.get('angle_deg')) not in (int, float)
                    or not 0 <= gradient['angle_deg'] <= 360):
                raise CapabilityMissingError('REFERENCE_TEXT@1 gradient is invalid', phase='routing')
        glow = params.get('glow')
        if glow is not None:
            if (not isinstance(glow, dict) or not _HEX_COLOR.fullmatch(str(glow.get('color')))
                    or type(glow.get('blur_px')) not in (int, float) or not 0 <= glow['blur_px'] <= 512):
                raise CapabilityMissingError('REFERENCE_TEXT@1 glow is invalid', phase='routing')
    elif adapter == "mimotype":
        text = str(params.get("text", "")).strip()
        if not text or len(text) > 500:
            raise CapabilityMissingError(
                "MIMOTYPE_TEXT@1 requires 1 to 500 text characters",
                phase="routing",
                details={"effect_id": effect_id, "length": len(text)},
            )
        requested = re.sub(r"[-_\s]+", "", str(params.get("animation", "wave"))).lower()
        animation = MIMOTYPE_ANIMATIONS.get(requested)
        if not animation:
            raise CapabilityMissingError(
                "MIMOTYPE_TEXT@1 requested an unsupported animation",
                phase="routing",
                details={
                    "effect_id": effect_id,
                    "animation": params.get("animation"),
                    "available": sorted(set(MIMOTYPE_ANIMATIONS.values())),
                },
            )
        color = str(params.get("color", "#c8ff00"))
        if not _HEX_COLOR.fullmatch(color):
            raise CapabilityMissingError(
                "MIMOTYPE_TEXT@1 color must use #RRGGBB",
                phase="routing",
                details={"effect_id": effect_id, "color": color},
            )
        position = params.get("position_norm", [0.5, 0.45])
        if (
            not isinstance(position, list)
            or len(position) != 2
            or any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not 0 <= value <= 1
                for value in position
            )
        ):
            raise CapabilityMissingError(
                "MIMOTYPE_TEXT@1 position_norm must contain two values from 0 to 1",
                phase="routing",
                details={"effect_id": effect_id, "position_norm": position},
            )
        loop = params.get("loop", False)
        if not isinstance(loop, bool):
            raise CapabilityMissingError(
                "MIMOTYPE_TEXT@1 loop must be a boolean",
                phase="routing",
                details={"effect_id": effect_id, "loop": loop},
            )
        params.update({
            "text": text,
            "animation": animation,
            "duration_ms": _bounded_int(
                params, "duration_ms", 800, 200, 3000, effect_id
            ),
            "stagger_ms": _bounded_int(
                params, "stagger_ms", 50, 0, 200, effect_id
            ),
            "font_size": _bounded_int(
                params, "font_size", 64, 16, 256, effect_id
            ),
            "color": color,
            "position_norm": position,
            "loop": loop,
        })
        if "max_width_px" in params:
            params["max_width_px"] = _bounded_int(
                params, "max_width_px", 720, 64, 4096, effect_id
            )
        if "stroke_color" in params or "stroke_width_px" in params:
            stroke_color = params.get("stroke_color", "#000000")
            stroke_width = params.get("stroke_width_px", 0)
            if not isinstance(stroke_color, str) or not _HEX_COLOR.fullmatch(stroke_color):
                raise CapabilityMissingError(
                    "MIMOTYPE_TEXT@1 stroke_color must use #RRGGBB",
                    phase="routing", details={"effect_id": effect_id},
                )
            if (isinstance(stroke_width, bool) or not isinstance(stroke_width, (int, float))
                    or not math.isfinite(stroke_width) or not 0 <= stroke_width <= 30):
                raise CapabilityMissingError(
                    "MIMOTYPE_TEXT@1 stroke_width_px must be between 0 and 30",
                    phase="routing", details={"effect_id": effect_id},
                )
            params["stroke_color"] = stroke_color
            params["stroke_width_px"] = stroke_width
    elif adapter == "reference_scene":
        preset_name = str(params.get("preset", "")).strip()
        preset = SCENE_PRESETS.get(preset_name)
        if not preset:
            raise CapabilityMissingError(
                f"{SCENE_EFFECT_ID} requested an unknown preset",
                phase="routing",
                details={"preset": preset_name, "available": sorted(SCENE_PRESETS)},
            )
        start, end = effect["range"]
        required_frames = fps * SCENE_DURATION_SECONDS
        if end - start != required_frames:
            raise CapabilityMissingError(
                f"{SCENE_EFFECT_ID} presets must last exactly five seconds",
                phase="routing",
                details={
                    "preset": preset_name,
                    "fps": fps,
                    "required_frames": required_frames,
                    "actual_frames": end - start,
                },
            )
        compiled = deepcopy(preset["params"])
        compiled.update(params)
        compiled["preset"] = preset_name
        compiled["duration_seconds"] = SCENE_DURATION_SECONDS
        subject_uri = str(compiled.get("subject_asset_uri", "")).strip()
        if preset_name == "diet-cutout" and subject_uri:
            subject_path = (workspace / Path(subject_uri)).resolve()
            relative_subject = _relative_asset(
                subject_path, workspace, "reference-scene subject asset"
            )
            if not subject_path.is_file():
                raise WorkspacePathError(
                    "reference-scene subject asset does not exist",
                    phase="routing",
                    details={"asset_uri": subject_uri, "path": str(subject_path)},
                )
            compiled["subject_asset_uri"] = relative_subject
            compiled["subject_asset_sha256"] = sha256(subject_path)
        font_uri = str(compiled.get("font_asset_uri", "")).strip()
        if font_uri:
            font_path = (workspace / Path(font_uri)).resolve()
            relative_font = _relative_asset(
                font_path, workspace, "reference-scene font asset"
            )
            if font_path.suffix.lower() not in {".ttf", ".otf", ".woff", ".woff2"}:
                raise CapabilityMissingError(
                    "reference-scene font must be .ttf, .otf, .woff or .woff2",
                    phase="routing",
                    details={"asset_uri": font_uri},
                )
            if not font_path.is_file():
                raise WorkspacePathError(
                    "reference-scene font asset does not exist",
                    phase="routing",
                    details={"asset_uri": font_uri, "path": str(font_path)},
                )
            compiled["font_asset_uri"] = relative_font
            compiled["font_asset_sha256"] = sha256(font_path)
        params = compiled
    elif adapter == "vision_track":
        asset_uri = str(params.get("tracks_asset_uri", "")).strip()
        track_id = str(params.get("track_id", "")).strip()
        if not asset_uri or not track_id:
            raise CapabilityMissingError(
                "FACE_TRACKED_HEART@1 requires tracks_asset_uri and track_id",
                phase="routing",
                details={"effect_id": effect_id},
            )
        track_path = (workspace / Path(asset_uri)).resolve()
        relative_track = _relative_asset(track_path, workspace, "vision tracks asset")
        if not track_path.is_file():
            raise WorkspacePathError(
                "vision tracks asset does not exist",
                phase="routing",
                details={"asset_uri": asset_uri, "path": str(track_path)},
            )
        tracks = load_vision_tracks(
            track_path,
            expected_video_sha256=base_video_sha256,
            width=int(project["width"]),
            height=int(project["height"]),
            fps=fps,
            duration_frames=int(project["duration_frames"]),
        )
        if not any(track.get("track_id") == track_id for track in tracks["tracks"]):
            raise CapabilityMissingError(
                "FACE_TRACKED_HEART@1 track_id does not exist in the track asset",
                phase="routing",
                details={"effect_id": effect_id, "track_id": track_id},
            )
        anchor = str(params.get("anchor_landmark", "forehead"))
        if anchor not in {"forehead", "nose_tip", "chin", "bbox_center"}:
            raise CapabilityMissingError(
                "FACE_TRACKED_HEART@1 anchor_landmark is unsupported",
                phase="routing",
                details={"anchor_landmark": anchor},
            )
        offset = params.get("offset_bbox", [0.0, -0.18])
        if (
            not isinstance(offset, list) or len(offset) != 2
            or any(isinstance(value, bool) or not isinstance(value, (int, float)) or not -3 <= value <= 3 for value in offset)
        ):
            raise CapabilityMissingError(
                "FACE_TRACKED_HEART@1 offset_bbox must contain two values from -3 to 3",
                phase="routing",
            )
        def bounded_number(name: str, default: float, low: float, high: float) -> float:
            value = params.get(name, default)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise CapabilityMissingError(
                    f"FACE_TRACKED_HEART@1 {name} must be from {low} to {high}",
                    phase="routing",
                    details={"parameter": name, "value": value},
                )
            return float(value)
        color = str(params.get("color", "#ff477e"))
        if not _HEX_COLOR.fullmatch(color):
            raise CapabilityMissingError(
                "FACE_TRACKED_HEART@1 color must use #RRGGBB",
                phase="routing",
            )
        params.update({
            "tracks_asset_uri": relative_track,
            "tracks_asset_sha256": sha256(track_path),
            "track_id": track_id,
            "anchor_landmark": anchor,
            "offset_bbox": [float(offset[0]), float(offset[1])],
            "size_bbox_ratio": bounded_number("size_bbox_ratio", 0.42, 0.05, 2.0),
            "roll_gain": bounded_number("roll_gain", 1.0, -3.0, 3.0),
            "yaw_gain": bounded_number("yaw_gain", 0.15, -3.0, 3.0),
            "low_confidence_opacity": bounded_number("low_confidence_opacity", 0.3, 0.0, 1.0),
            "color": color,
        })
    elif adapter == "matte_glow" or (adapter == "composition" and composition_needs_matte(params)):
        target = params.get("target")
        if not isinstance(target, dict) or target.get("type") != "first_frame_bbox":
            raise CapabilityMissingError(
                "OBJECT_SELECTION_GLOW@1 V0 requires target.type=first_frame_bbox",
                phase="routing",
                details={"effect_id": effect_id, "field": "params.target"},
            )
        bbox = validate_first_frame_bbox(
            target.get("bbox_norm"), "params.target.bbox_norm"
        )
        def bounded_glow_number(
            name: str, default: float, low: float, high: float
        ) -> float:
            value = params.get(name, default)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not low <= value <= high
            ):
                raise CapabilityMissingError(
                    f"OBJECT_SELECTION_GLOW@1 {name} must be from {low} to {high}",
                    phase="routing",
                    details={"parameter": name, "value": value},
                )
            return float(value)
        color = str(params.get("color", "#66e7ff"))
        if not _HEX_COLOR.fullmatch(color):
            raise CapabilityMissingError(
                "OBJECT_SELECTION_GLOW@1 color must use #RRGGBB",
                phase="routing",
                details={"color": color},
            )
        background_mode = str(params.get("background_mode", "original"))
        if background_mode not in {"original", "transparent"}:
            raise CapabilityMissingError(
                "OBJECT_SELECTION_GLOW@1 background_mode must be original or transparent",
                phase="routing",
                details={"background_mode": background_mode},
            )
        params.update({
            "target": {"type": "first_frame_bbox", "bbox_norm": bbox},
            "background_mode": background_mode,
            "color": color,
            "rim_width_px": bounded_glow_number("rim_width_px", 5, 1, 32),
            "rim_strength": bounded_glow_number("rim_strength", 1.0, 0, 5),
            "glow_radius_px": bounded_glow_number("glow_radius_px", 24, 1, 96),
            "glow_strength": bounded_glow_number("glow_strength", 1.4, 0, 5),
            "opacity": bounded_glow_number("opacity", 1.0, 0, 1),
        })
        artifact_uri = str(params.get("matte_artifact_uri", "")).strip()
        if artifact_uri:
            artifact_path = (workspace / Path(artifact_uri)).resolve()
            relative_artifact = _relative_asset(
                artifact_path, workspace, "matte artifact"
            )
            if not artifact_path.is_file():
                raise WorkspacePathError(
                    "matte artifact manifest does not exist",
                    phase="routing",
                    details={"asset_uri": artifact_uri, "path": str(artifact_path)},
                )
            load_matte_artifact(
                artifact_path,
                workspace=workspace,
                expected_video_sha256=base_video_sha256,
                expected_width=int(project["width"]),
                expected_height=int(project["height"]),
                expected_fps=fps,
                expected_frame_count=int(project["duration_frames"]),
                expected_bbox_norm=bbox,
            )
            params["matte_artifact_uri"] = relative_artifact
            params["matte_artifact_sha256"] = sha256(artifact_path)
            params["matte_resource_status"] = "ready"
        else:
            # Read-only preflight may leave this pending. ExecutionService resolves it
            # through the unified resource interface before render compilation.
            params["matte_resource_status"] = "pending"
    return {
        "id": f"effect-{index:04d}",
        "effect_id": effect_id,
        "adapter": adapter,
        "range": list(effect["range"]),
        "params": params,
    }


def to_hyperframes_plan(
    table: dict[str, Any],
    video: Path,
    workspace: Path,
    runtime_root: Path,
) -> dict[str, Any]:
    validate_execution_table(table)
    previous_composition_end = 0
    for effect in table["effects"]:
        if effect["effect_id"] == COMPOSITION_EFFECT:
            if effect["range"][0] < previous_composition_end:
                raise CapabilityMissingError("opaque layer compositions must not overlap", phase="routing")
            previous_composition_end = effect["range"][1]
    sfx_events = table.get("audio", {}).get("sfx_events", [])
    if sfx_events:
        raise CapabilityMissingError(
            "HyperFrames generation 1 does not mix execution-table SFX events",
            phase="routing",
            details={"backend": "hyperframes", "sfx_events": len(sfx_events)},
        )
    video = video.resolve()
    actual = sha256(video)
    expected = str(table["assets"]["base_video"]["sha256"])
    if expected.lower() != actual.lower():
        raise AssetMismatchError(
            "base video SHA-256 does not match the execution table",
            phase="preflight",
            details={"expected": expected, "actual": actual, "path": str(video)},
        )
    assets: dict[str, dict[str, str]] = {
        "base_video": {
            "uri": _relative_asset(video, workspace, "base video"),
            "sha256": actual,
        }
    }
    for asset_id, asset in table["assets"].items():
        if asset_id == "base_video":
            continue
        candidate = (workspace / Path(str(asset["uri"]))).resolve()
        relative = _relative_asset(candidate, workspace, f"asset {asset_id}")
        if not candidate.is_file():
            raise WorkspacePathError(
                "execution asset does not exist",
                phase="preflight",
                details={"asset_id": asset_id, "path": str(candidate)},
            )
        asset_hash = sha256(candidate)
        if str(asset["sha256"]).lower() != asset_hash.lower():
            raise AssetMismatchError(
                "execution asset SHA-256 does not match the execution table",
                phase="preflight",
                details={"asset_id": asset_id, "expected": asset["sha256"],
                         "actual": asset_hash, "path": str(candidate)},
            )
        assets[asset_id] = {"uri": relative, "sha256": asset_hash}
    effects = [
        _compile_effect(
            effect,
            index,
            runtime_root,
            workspace,
            int(table["project"]["fps"]),
            table["project"],
            actual,
            set(assets),
        )
        for index, effect in enumerate(table.get("effects", []))
    ]
    return {
        "schema": "gqai-hyperframes-ir-1.0",
        "project": deepcopy(table["project"]),
        "assets": assets,
        "integrations": deepcopy(INTEGRATIONS),
        "effects": effects,
        "subtitles": deepcopy(table.get("subtitles", [])),
        "audio": deepcopy(table.get("audio", {})),
        "provenance": {"source": "gqai-execution-table-1.0"},
    }
