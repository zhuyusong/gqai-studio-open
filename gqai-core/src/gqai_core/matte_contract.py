"""Consumer-side validation for aperture-matte-artifact-0.1."""

from __future__ import annotations

import json
import math
from pathlib import Path
import struct
from typing import Any

from .contracts import sha256
from .errors import AssetMismatchError, InvalidMatteArtifactError, WorkspacePathError


MATTE_ARTIFACT_SCHEMA = "aperture-matte-artifact-0.1"


def _fail(message: str, field: str, manifest: Path) -> None:
    raise InvalidMatteArtifactError(
        message,
        phase="resources",
        details={"schema": MATTE_ARTIFACT_SCHEMA, "field": field, "manifest": str(manifest)},
    )


def validate_first_frame_bbox(value: Any, field: str = "target.bbox_norm") -> list[float]:
    if not isinstance(value, list) or len(value) != 4:
        raise InvalidMatteArtifactError(
            "first-frame bbox must contain [x, y, width, height]",
            phase="resources",
            details={"field": field},
        )
    result = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) or not 0 <= item <= 1:
            raise InvalidMatteArtifactError(
                "first-frame bbox values must be finite and normalized",
                phase="resources",
                details={"field": field},
            )
        result.append(float(item))
    if result[2] <= 0 or result[3] <= 0 or result[0] + result[2] > 1.000001 or result[1] + result[3] > 1.000001:
        raise InvalidMatteArtifactError(
            "first-frame bbox must be positive and stay inside the image",
            phase="resources",
            details={"field": field},
        )
    return result


def _png_gray8_dimensions(path: Path, manifest: Path, field: str) -> tuple[int, int]:
    try:
        header = path.read_bytes()[:29]
    except OSError as exc:
        _fail(f"cannot read mask PNG: {exc}", field, manifest)
    if len(header) != 29 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        _fail("mask is not a PNG image", field, manifest)
    width, height, bit_depth, color_type = struct.unpack(">IIBB", header[16:26])
    if bit_depth != 8 or color_type != 0:
        _fail("mask PNG must use gray8 pixels", field, manifest)
    return width, height


def load_matte_artifact(
    manifest_path: Path,
    *,
    workspace: Path,
    expected_video_sha256: str,
    expected_width: int,
    expected_height: int,
    expected_fps: int,
    expected_frame_count: int,
    expected_bbox_norm: list[float],
    verify_hashes: bool = True,
) -> dict[str, Any]:
    manifest_path = manifest_path.resolve()
    try:
        manifest_path.relative_to(workspace.resolve())
    except ValueError:
        raise WorkspacePathError(
            "matte artifact escapes GQAI workspace",
            phase="resources",
            details={"path": str(manifest_path), "workspace": str(workspace.resolve())},
        ) from None
    try:
        value = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        _fail(f"cannot read matte manifest: {exc}", "$", manifest_path)
    if not isinstance(value, dict) or value.get("schema") != MATTE_ARTIFACT_SCHEMA:
        _fail("unsupported matte artifact schema", "schema", manifest_path)
    source = value.get("source_video")
    if not isinstance(source, dict):
        _fail("source_video must be an object", "source_video", manifest_path)
    actual_hash = str(source.get("sha256", ""))
    if actual_hash.lower() != expected_video_sha256.lower():
        raise AssetMismatchError(
            "matte artifact was generated from a different base video",
            phase="resources",
            details={"expected": expected_video_sha256, "actual": actual_hash, "manifest": str(manifest_path)},
        )
    if source.get("width") != expected_width or source.get("height") != expected_height or source.get("frame_count") != expected_frame_count:
        _fail("matte dimensions or frame count do not match the project", "source_video", manifest_path)
    fps = source.get("fps")
    if (
        not isinstance(fps, dict)
        or not isinstance(fps.get("numerator"), int)
        or not isinstance(fps.get("denominator"), int)
        or fps["denominator"] <= 0
        or abs(fps["numerator"] / fps["denominator"] - expected_fps) > 1e-6
    ):
        _fail("matte fps does not match the project", "source_video.fps", manifest_path)
    if source.get("frame_contract") != "zero-based half-open [start, end)":
        _fail("unsupported frame contract", "source_video.frame_contract", manifest_path)
    target = value.get("target")
    if not isinstance(target, dict) or target.get("type") != "first_frame_bbox" or target.get("frame_index") != 0:
        _fail("V0 target must be first_frame_bbox at frame zero", "target", manifest_path)
    bbox = validate_first_frame_bbox(target.get("bbox_norm"), "target.bbox_norm")
    if any(abs(left - right) > 1e-8 for left, right in zip(bbox, expected_bbox_norm)):
        _fail("matte target bbox does not match the effect request", "target.bbox_norm", manifest_path)
    image_format = value.get("format")
    if not isinstance(image_format, dict) or any([
        image_format.get("container") != "png_sequence",
        image_format.get("pixel_format") != "gray8",
        image_format.get("semantics") != "0=background,255=target",
        image_format.get("filename_pattern") != "masks/frame-%06d.png",
    ]):
        _fail("unsupported matte format", "format", manifest_path)
    policy = value.get("policy")
    if not isinstance(policy, dict) or policy.get("measurement_only") is not True or policy.get("selects_effects") is not False:
        _fail("matte runtime must remain measurement-only", "policy", manifest_path)
    frames = value.get("frames")
    if not isinstance(frames, list) or len(frames) != expected_frame_count:
        _fail("matte must contain exactly one PNG per video frame", "frames", manifest_path)
    root = manifest_path.parent
    for index, frame in enumerate(frames):
        field = f"frames[{index}]"
        expected_uri = f"masks/frame-{index:06d}.png"
        if not isinstance(frame, dict) or frame.get("frame_index") != index or frame.get("uri") != expected_uri:
            _fail("matte frame index/URI is not contiguous", field, manifest_path)
        mask = (root / expected_uri).resolve()
        try:
            mask.relative_to(root)
        except ValueError:
            _fail("mask path escapes the matte artifact", f"{field}.uri", manifest_path)
        if not mask.is_file():
            _fail("mask PNG is missing", f"{field}.uri", manifest_path)
        png_width, png_height = _png_gray8_dimensions(mask, manifest_path, f"{field}.uri")
        if (png_width, png_height) != (expected_width, expected_height):
            _fail("mask PNG dimensions do not match the video", f"{field}.uri", manifest_path)
        if verify_hashes and sha256(mask).lower() != str(frame.get("sha256", "")).lower():
            _fail("mask PNG SHA-256 mismatch", f"{field}.sha256", manifest_path)
    return value
