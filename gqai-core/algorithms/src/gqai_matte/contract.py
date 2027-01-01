"""Stable aperture-matte-artifact-0.1 contract and filesystem validation."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any


ARTIFACT_SCHEMA = "aperture-matte-artifact-0.1"
FRAME_CONTRACT = "zero-based half-open [start, end)"


class MatteContractError(ValueError):
    def __init__(self, message: str, path: str = "$") -> None:
        super().__init__(f"{path}: {message}")
        self.path = path
        self.message = message


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _integer(value: Any, path: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise MatteContractError(f"must be an integer >= {minimum}", path)
    return value


def _number(value: Any, path: str, low: float = 0.0, high: float = 1.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise MatteContractError("must be a finite number", path)
    number = float(value)
    if not low <= number <= high:
        raise MatteContractError(f"must be from {low} to {high}", path)
    return number


def validate_bbox(value: Any, path: str = "$.target.bbox_norm") -> list[float]:
    if not isinstance(value, list) or len(value) != 4:
        raise MatteContractError("must contain [x, y, width, height]", path)
    bbox = [_number(item, f"{path}[{index}]") for index, item in enumerate(value)]
    if bbox[2] <= 0 or bbox[3] <= 0:
        raise MatteContractError("width and height must be positive", path)
    if bbox[0] + bbox[2] > 1.000001 or bbox[1] + bbox[3] > 1.000001:
        raise MatteContractError("must stay inside normalized image bounds", path)
    return bbox


def validate_artifact(
    value: dict[str, Any],
    *,
    artifact_dir: Path | None = None,
    verify_files: bool = False,
) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("schema") != ARTIFACT_SCHEMA:
        raise MatteContractError(f"schema must equal {ARTIFACT_SCHEMA!r}", "$.schema")
    source = value.get("source_video")
    if not isinstance(source, dict):
        raise MatteContractError("must be an object", "$.source_video")
    digest = str(source.get("sha256", ""))
    if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest.lower()):
        raise MatteContractError("must be a SHA-256 digest", "$.source_video.sha256")
    width = _integer(source.get("width"), "$.source_video.width", 1)
    height = _integer(source.get("height"), "$.source_video.height", 1)
    frame_count = _integer(source.get("frame_count"), "$.source_video.frame_count", 1)
    fps = source.get("fps")
    if not isinstance(fps, dict):
        raise MatteContractError("must be an object", "$.source_video.fps")
    _integer(fps.get("numerator"), "$.source_video.fps.numerator", 1)
    _integer(fps.get("denominator"), "$.source_video.fps.denominator", 1)
    if source.get("frame_contract") != FRAME_CONTRACT:
        raise MatteContractError("unsupported frame contract", "$.source_video.frame_contract")

    target = value.get("target")
    if not isinstance(target, dict) or target.get("type") != "first_frame_bbox":
        raise MatteContractError("only first_frame_bbox is supported in V0", "$.target.type")
    if target.get("frame_index") != 0:
        raise MatteContractError("must equal 0", "$.target.frame_index")
    validate_bbox(target.get("bbox_norm"))

    image_format = value.get("format")
    if not isinstance(image_format, dict):
        raise MatteContractError("must be an object", "$.format")
    required_format = {
        "container": "png_sequence",
        "pixel_format": "gray8",
        "semantics": "0=background,255=target",
    }
    for key, expected in required_format.items():
        if image_format.get(key) != expected:
            raise MatteContractError(f"must equal {expected!r}", f"$.format.{key}")
    if image_format.get("filename_pattern") != "masks/frame-%06d.png":
        raise MatteContractError("unsupported filename pattern", "$.format.filename_pattern")

    policy = value.get("policy")
    if not isinstance(policy, dict) or policy.get("measurement_only") is not True or policy.get("selects_effects") is not False:
        raise MatteContractError("must remain measurement-only and not select effects", "$.policy")
    producer = value.get("producer")
    if not isinstance(producer, dict) or producer.get("runtime") != "gqai-matte":
        raise MatteContractError("must identify gqai-matte", "$.producer.runtime")

    frames = value.get("frames")
    if not isinstance(frames, list) or len(frames) != frame_count:
        raise MatteContractError("must contain exactly one entry per video frame", "$.frames")
    expected_uris: set[str] = set()
    for index, frame in enumerate(frames):
        path = f"$.frames[{index}]"
        if not isinstance(frame, dict) or frame.get("frame_index") != index:
            raise MatteContractError("frame_index must be contiguous from zero", f"{path}.frame_index")
        _integer(frame.get("timestamp_ms"), f"{path}.timestamp_ms")
        uri = str(frame.get("uri", ""))
        expected_uri = f"masks/frame-{index:06d}.png"
        if uri != expected_uri or uri in expected_uris:
            raise MatteContractError("uri must match the canonical frame filename", f"{path}.uri")
        expected_uris.add(uri)
        if frame.get("status") not in {"measured", "propagated", "fallback"}:
            raise MatteContractError("unsupported status", f"{path}.status")
        _number(frame.get("confidence"), f"{path}.confidence")
        frame_hash = str(frame.get("sha256", ""))
        if len(frame_hash) != 64 or any(character not in "0123456789abcdef" for character in frame_hash.lower()):
            raise MatteContractError("must be a SHA-256 digest", f"{path}.sha256")
        if verify_files:
            if artifact_dir is None:
                raise MatteContractError("artifact_dir is required to verify files")
            mask_path = (artifact_dir / Path(uri)).resolve()
            try:
                mask_path.relative_to(artifact_dir.resolve())
            except ValueError:
                raise MatteContractError("mask path escapes the artifact", f"{path}.uri") from None
            if not mask_path.is_file():
                raise MatteContractError("mask file is missing", f"{path}.uri")
            if sha256(mask_path) != frame_hash.lower():
                raise MatteContractError("mask SHA-256 mismatch", f"{path}.sha256")
            try:
                import cv2
                import numpy as np
            except ImportError as exc:
                raise MatteContractError("OpenCV is required for mask verification") from exc
            try:
                mask = cv2.imdecode(np.frombuffer(mask_path.read_bytes(), dtype=np.uint8), cv2.IMREAD_UNCHANGED)
            except (OSError, cv2.error) as exc:
                raise MatteContractError("cannot read mask PNG", f"{path}.uri") from exc
            if mask is None or len(mask.shape) != 2 or mask.shape != (height, width) or mask.dtype.name != "uint8":
                raise MatteContractError("mask must be a gray8 PNG matching the video dimensions", f"{path}.uri")
    return value


def load_artifact(path: Path, *, verify_files: bool = False) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise MatteContractError(f"cannot read artifact: {exc}") from exc
    return validate_artifact(value, artifact_dir=path.parent, verify_files=verify_files)
