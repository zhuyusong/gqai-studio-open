"""Adapt the renderer-neutral execution table to the compatibility renderer."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from .contracts import sha256, validate_execution_table
from .errors import AssetMismatchError, CapabilityMissingError, WorkspacePathError


KIND_MAP = {
    "keyword_pop": "gemini_handwritten_keywords_pop",
    "question_card": "gemini_question_sticker_pop",
    "illustration_overlay": "anti_scam_illustration_bg",
    "crt": "crt_scanline_vignette",
    "ability_list": "floating_ability_list",
    "keyword_stack": "large_bold_keyword_stack",
    "rounded_frame": "rounded_corner_black_frame",
    "local_hair_fx": "gray_hair_effect_letterbox",
}


def to_blender_plan(table: dict[str, Any], video: Path,
                    workspace: Path) -> dict[str, Any]:
    validate_execution_table(table)
    video = video.resolve()
    expected = table.get("assets", {}).get("base_video", {}).get("sha256")
    actual = sha256(video)
    if str(expected).lower() != actual.lower():
        raise AssetMismatchError(
            "base video SHA-256 does not match the execution table",
            phase="preflight",
            details={"expected": expected, "actual": actual, "path": str(video)},
        )
    try:
        uri = video.relative_to(workspace.resolve()).as_posix()
    except ValueError:
        raise WorkspacePathError(
            "base video must stay inside GQAI workspace",
            phase="preflight",
            details={"path": str(video), "workspace": str(workspace.resolve())},
        ) from None
    effects = []
    previous_end = 0
    for effect in table.get("effects", []):
        kind = str(effect["effect_id"])
        if kind not in KIND_MAP:
            raise CapabilityMissingError(
                f"blender-compatibility does not support effect {kind}",
                phase="routing",
                details={"backend": "blender-compatibility", "effect_id": kind},
            )
        start, end = map(int, effect["range"])
        if start < previous_end:
            raise CapabilityMissingError(
                "blender-compatibility does not accept overlapping effects",
                phase="routing",
                details={
                    "backend": "blender-compatibility",
                    "effect_id": kind,
                    "range": [start, end],
                    "suggested_backend_role": "2d_fx",
                },
            )
        previous_end = end
        params = effect.get("params", {})
        face = params.get("face") or {}
        effects.append({
            "effect_id": "MODEL_REFERENCE_EVENT@1",
            "range": [start, end],
            "params": {
                "kind": KIND_MAP[kind],
                "layers": deepcopy(params.get("layers", [])),
                "font_size": int(params.get("font_size", 48)),
                "fill": list(params.get("fill", [1, 1, 1, 1])),
                "background": list(params.get("background", [0, 0, 0, 1])),
                "keyframes": deepcopy(params.get("keyframes", [])),
                "face_region": list(face.get("region_bbox_norm") or [.25, .2, .5, .25]),
                "face_feather": float(face.get("feather_ratio", .1)),
            },
        })
    return {
        "schema": "aperture-render-ir-1.0",
        "project": {
            **deepcopy(table["project"]),
            "source_start_frame": 0,
            "background": [.018, .018, .024, 1.0],
        },
        "assets": {"speaker": {"uri": uri, "sha256": actual}},
        "audio": {
            "source_volume": 1.0,
            "sfx_events": deepcopy(table.get("audio", {}).get("sfx_events", [])),
            "sfx_policy": "execution_table",
        },
        "typography": {"styles": {}},
        "effects": effects,
        "subtitles": deepcopy(table.get("subtitles", [])),
        "provenance": {"source": "gqai-execution-table-1.0"},
    }
