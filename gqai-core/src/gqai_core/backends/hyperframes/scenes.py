"""Five-second reference-scene presets exposed to MCP clients."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from ...errors import CapabilityMissingError


SCENE_EFFECT_ID = "GQAI_REFERENCE_SCENE@1"
SCENE_DURATION_SECONDS = 5

SCENE_PRESETS: dict[str, dict[str, Any]] = {
    "solid-lip-gloss": {
        "title": "固体唇蜜｜冰雪飘动",
        "reference": {
            "font": "新青年体",
            "text_animation": "冰雪飘动",
            "visual_fx": "闪耀爱心",
        },
        "params": {
            "text": "一定要涂\n酵色的固体唇蜜",
            "accent": "#ef6f91",
            "outline": "#fff8f4",
            "animation": "snow-drift",
            "particles": "sparkle-hearts",
        },
    },
    "autumn-milk-tea": {
        "title": "秋天第一杯奶茶｜落叶",
        "reference": {
            "font": "新青年体",
            "decorative_text": True,
            "text_animation": "羽化向右擦开",
            "visual_fx": "落叶",
        },
        "params": {
            "text": "秋天的第一杯奶茶",
            "accent": "#dc7085",
            "outline": "#fff8ee",
            "animation": "feather-wipe-right",
            "particles": "autumn-leaves",
        },
    },
    "diet-cutout": {
        "title": "因为要减肥｜人物前景",
        "reference": {
            "font": "新青年体",
            "text_animation": "羽化向右擦开",
            "visual_fx": "人物抠像、背景后拉关键帧、色调拉低",
        },
        "params": {
            "text": "因为要减肥",
            "accent": "#ffffff",
            "outline": "#111111",
            "animation": "feather-wipe-right",
            "scene_motion": "portrait-cutout-pullback",
            "subject_mode": "alpha-video-or-center-portrait-mask",
            "subject_asset_uri": "",
        },
    },
}


def reference_scenes(
    preset: str = "",
    *,
    start_frame: int = 0,
    fps: int = 30,
    subject_asset_uri: str = "",
    font_asset_uri: str = "",
) -> dict[str, Any]:
    """List presets or build one exact five-second execution-table effect."""
    if isinstance(start_frame, bool) or not isinstance(start_frame, int) or start_frame < 0:
        raise CapabilityMissingError(
            "reference-scene start_frame must be a non-negative integer",
            phase="preset",
            details={"start_frame": start_frame},
        )
    if isinstance(fps, bool) or not isinstance(fps, int) or not 1 <= fps <= 240:
        raise CapabilityMissingError(
            "reference-scene fps must be an integer from 1 to 240",
            phase="preset",
            details={"fps": fps},
        )
    name = preset.strip()
    if not name:
        return {
            "schema": "gqai-reference-scenes-1.0",
            "status": "ok",
            "duration_seconds": SCENE_DURATION_SECONDS,
            "audio_policy": "no_added_audio",
            "optional_assets": {
                "font_asset_uri": ".ttf, .otf, .woff or .woff2 licensed font",
                "subject_asset_uri": "diet-cutout transparent foreground video",
            },
            "presets": [
                {
                    "name": key,
                    "title": value["title"],
                    "reference": deepcopy(value["reference"]),
                }
                for key, value in SCENE_PRESETS.items()
            ],
        }
    definition = SCENE_PRESETS.get(name)
    if not definition:
        raise CapabilityMissingError(
            f"unknown reference-scene preset {name}",
            phase="preset",
            details={"preset": name, "available": sorted(SCENE_PRESETS)},
        )
    duration_frames = fps * SCENE_DURATION_SECONDS
    subject_asset_uri = subject_asset_uri.strip()
    if subject_asset_uri and name != "diet-cutout":
        raise CapabilityMissingError(
            "subject_asset_uri is only valid for the diet-cutout preset",
            phase="preset",
            details={"preset": name},
        )
    params = {"preset": name, **deepcopy(definition["params"])}
    if subject_asset_uri:
        params["subject_asset_uri"] = subject_asset_uri
    font_asset_uri = font_asset_uri.strip()
    if font_asset_uri:
        params["font_asset_uri"] = font_asset_uri
    return {
        "schema": "gqai-reference-scene-effect-1.0",
        "status": "ok",
        "preset": name,
        "duration_seconds": SCENE_DURATION_SECONDS,
        "audio_policy": "no_added_audio",
        "effect": {
            "effect_id": SCENE_EFFECT_ID,
            "range": [start_frame, start_frame + duration_frames],
            "params": params,
        },
    }
