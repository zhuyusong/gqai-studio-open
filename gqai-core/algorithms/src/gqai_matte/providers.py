"""Provider boundary; concrete segmentation/tracking stays in the algorithm layer."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import shutil
from typing import Any, Protocol
from urllib.request import Request, urlopen
import uuid


RVM_MODEL_FILENAME = "rvm_mobilenetv3_fp32.onnx"
RVM_MODEL_URL = (
    "https://github.com/PeterL1n/RobustVideoMatting/releases/download/"
    "v1.0.0/rvm_mobilenetv3_fp32.onnx"
)
RVM_MODEL_SHA256 = "88d4531297118f595bf2fd60f6f566aec2e559393802d1f436c380f0cbbd2828"


@dataclass(frozen=True)
class MatteFrame:
    mask: Any
    status: str
    confidence: float


class MatteProvider(Protocol):
    name: str
    version: str

    def initialize(self, first_frame: Any, bbox_pixels: tuple[int, int, int, int]) -> MatteFrame: ...
    def process(self, frame: Any) -> MatteFrame: ...


def default_models_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "runtime" / "models"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch_rvm_model(models_dir: Path | None = None) -> Path:
    """Download the pinned official RVM MobileNetV3 ONNX model atomically."""

    destination_dir = (models_dir or default_models_dir()).resolve()
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination = destination_dir / RVM_MODEL_FILENAME
    if destination.is_file() and _sha256(destination) == RVM_MODEL_SHA256:
        return destination

    temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
    try:
        request = Request(RVM_MODEL_URL, headers={"User-Agent": "gqai-matte/1.0"})
        with urlopen(request, timeout=120) as response, temporary.open("wb") as output:
            shutil.copyfileobj(response, output, length=1024 * 1024)
        actual_sha256 = _sha256(temporary)
        if actual_sha256 != RVM_MODEL_SHA256:
            raise RuntimeError(
                "RVM model checksum mismatch: "
                f"expected {RVM_MODEL_SHA256}, received {actual_sha256}"
            )
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


class RobustVideoMattingOnnxProvider:
    """RVM MobileNetV3 with recurrent state and a lightweight target selector."""

    name = "rvm-mobilenetv3-onnx"
    version = "1.0.0-fp32"

    def __init__(
        self,
        *,
        models_dir: Path | None = None,
        downsample_ratio: float | None = None,
        device: str = "auto",
    ) -> None:
        try:
            import numpy as np
            import onnxruntime as ort
        except ImportError as exc:
            raise RuntimeError(
                "RVM requires ONNX Runtime; run algorithms/install-local.ps1"
            ) from exc

        if downsample_ratio is not None and not 0 < downsample_ratio <= 1:
            raise ValueError("RVM downsample ratio must be greater than 0 and at most 1")
        self._np = np
        self._downsample_ratio = downsample_ratio
        self._rec = [np.zeros((1, 1, 1, 1), dtype=np.float32) for _ in range(4)]
        self._previous_target: Any = None
        self._frame_index = 0

        available = ort.get_available_providers()
        requested = device.strip().lower()
        if requested not in {"auto", "cuda", "directml", "cpu"}:
            raise ValueError("RVM device must be auto, cuda, directml, or cpu")
        if requested == "cuda":
            preferred = "CUDAExecutionProvider"
        elif requested == "directml":
            preferred = "DmlExecutionProvider"
        elif requested == "cpu":
            preferred = "CPUExecutionProvider"
        elif "CUDAExecutionProvider" in available:
            preferred = "CUDAExecutionProvider"
        elif "DmlExecutionProvider" in available:
            preferred = "DmlExecutionProvider"
        else:
            preferred = "CPUExecutionProvider"
        if preferred not in available:
            raise RuntimeError(
                f"requested RVM provider {preferred} is unavailable; available={available}"
            )

        options = ort.SessionOptions()
        providers = [preferred]
        if preferred != "CPUExecutionProvider":
            providers.append("CPUExecutionProvider")
        if preferred == "DmlExecutionProvider":
            options.enable_mem_pattern = False
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        model = fetch_rvm_model(models_dir)
        self._session = ort.InferenceSession(
            str(model), sess_options=options, providers=providers
        )
        self.execution_provider = self._session.get_providers()[0]

    def _ratio(self, height: int, width: int) -> float:
        if self._downsample_ratio is not None:
            return self._downsample_ratio
        return min(512.0 / max(height, width), 1.0)

    def _select_target(
        self,
        alpha: Any,
        bbox: tuple[int, int, int, int] | None,
    ) -> Any:
        """Keep the selected person when RVM sees multiple disconnected people."""

        import cv2

        np = self._np
        height, width = alpha.shape
        binary = (alpha >= 16).astype(np.uint8)
        count, labels, stats, _ = cv2.connectedComponentsWithStats(binary, 8)
        minimum_area = max(64, int(height * width * 0.005))
        candidates = [
            label for label in range(1, count)
            if int(stats[label, cv2.CC_STAT_AREA]) >= minimum_area
        ]
        if len(candidates) <= 1:
            self._previous_target = binary
            return alpha

        if self._previous_target is not None:
            previous = self._previous_target.astype(bool)
            scores = [int(np.count_nonzero((labels == label) & previous)) for label in candidates]
        else:
            x, y, box_width, box_height = bbox or (0, 0, width, height)
            x = max(0, min(width - 1, int(round(x))))
            y = max(0, min(height - 1, int(round(y))))
            box_width = max(1, min(width - x, int(round(box_width))))
            box_height = max(1, min(height - y, int(round(box_height))))
            region = labels[y:y + box_height, x:x + box_width]
            scores = [int(np.count_nonzero(region == label)) for label in candidates]
        selected_label = candidates[int(np.argmax(scores))]
        selected = (labels == selected_label).astype(np.uint8)
        selected = cv2.dilate(
            selected, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        )
        self._previous_target = selected
        return np.where(selected != 0, alpha, 0).astype(np.uint8)

    def _infer(
        self,
        frame: Any,
        bbox: tuple[int, int, int, int] | None,
    ) -> MatteFrame:
        import cv2

        np = self._np
        height, width = frame.shape[:2]
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        source = np.ascontiguousarray(
            rgb.transpose(2, 0, 1)[None], dtype=np.float32
        ) / np.float32(255.0)
        outputs = self._session.run(None, {
            "src": source,
            "r1i": self._rec[0],
            "r2i": self._rec[1],
            "r3i": self._rec[2],
            "r4i": self._rec[3],
            "downsample_ratio": np.asarray([self._ratio(height, width)], dtype=np.float32),
        })
        self._rec = outputs[2:]
        alpha = np.clip(outputs[1][0, 0] * 255.0, 0, 255).astype(np.uint8)
        alpha = self._select_target(alpha, bbox)
        foreground_ratio = float(np.count_nonzero(alpha >= 16)) / float(height * width)
        confidence = 0.95 if 0.005 <= foreground_ratio <= 0.95 else 0.4
        self._frame_index += 1
        return MatteFrame(alpha, "measured", confidence)

    def initialize(self, first_frame: Any, bbox_pixels: tuple[int, int, int, int]) -> MatteFrame:
        self._rec = [self._np.zeros((1, 1, 1, 1), dtype=self._np.float32) for _ in range(4)]
        self._previous_target = None
        self._frame_index = 0
        return self._infer(first_frame, bbox_pixels)

    def process(self, frame: Any) -> MatteFrame:
        if self._frame_index == 0:
            raise RuntimeError("provider was not initialized")
        return self._infer(frame, None)


class OpenCVGrabCutTrackerProvider:
    """V0 local provider. The execution renderer never imports this implementation."""

    name = "opencv-grabcut-csrt"
    version = "0.1.0"

    def __init__(self) -> None:
        self._tracker: Any = None
        self._bbox: tuple[int, int, int, int] | None = None
        self._previous_mask: Any = None

    @staticmethod
    def _segment(frame: Any, bbox: tuple[int, int, int, int], previous: Any = None) -> MatteFrame:
        import cv2
        import numpy as np

        height, width = frame.shape[:2]
        x, y, box_width, box_height = bbox
        x = max(0, min(width - 2, int(round(x))))
        y = max(0, min(height - 2, int(round(y))))
        box_width = max(2, min(width - x, int(round(box_width))))
        box_height = max(2, min(height - y, int(round(box_height))))
        gc_mask = np.full((height, width), cv2.GC_BGD, dtype=np.uint8)
        rectangle = (x, y, box_width, box_height)
        try:
            cv2.grabCut(
                frame,
                gc_mask,
                rectangle,
                np.zeros((1, 65), np.float64),
                np.zeros((1, 65), np.float64),
                3,
                cv2.GC_INIT_WITH_RECT,
            )
            binary = np.where(
                (gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD), 255, 0
            ).astype(np.uint8)
            foreground_ratio = float(cv2.countNonZero(binary)) / (box_width * box_height)
            if foreground_ratio < 0.02 or foreground_ratio > 0.98:
                raise ValueError("degenerate GrabCut result")
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
            binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel)
            binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel)
            if previous is not None:
                # Small temporal vote reduces one-frame edge noise without moving effect logic here.
                binary = np.where(
                    cv2.addWeighted(binary, 0.82, previous, 0.18, 0) >= 128, 255, 0
                ).astype(np.uint8)
            confidence = max(0.35, min(0.98, 1.0 - abs(foreground_ratio - 0.55)))
            return MatteFrame(binary, "measured", confidence)
        except (cv2.error, ValueError):
            fallback = np.zeros((height, width), dtype=np.uint8)
            fallback[y:y + box_height, x:x + box_width] = 255
            return MatteFrame(fallback, "fallback", 0.2)

    def initialize(self, first_frame: Any, bbox_pixels: tuple[int, int, int, int]) -> MatteFrame:
        import cv2

        self._bbox = bbox_pixels
        factory = getattr(cv2, "TrackerCSRT_create", None)
        if factory is None and hasattr(cv2, "legacy"):
            factory = getattr(cv2.legacy, "TrackerCSRT_create", None)
        if factory is None:
            raise RuntimeError("OpenCV CSRT tracker is unavailable")
        self._tracker = factory()
        self._tracker.init(first_frame, tuple(int(value) for value in bbox_pixels))
        result = self._segment(first_frame, bbox_pixels)
        self._previous_mask = result.mask
        return result

    def process(self, frame: Any) -> MatteFrame:
        if self._tracker is None or self._bbox is None:
            raise RuntimeError("provider was not initialized")
        ok, tracked = self._tracker.update(frame)
        if ok:
            self._bbox = tuple(int(round(value)) for value in tracked)
            result = self._segment(frame, self._bbox, self._previous_mask)
        else:
            result = self._segment(frame, self._bbox, self._previous_mask)
            result = MatteFrame(result.mask, "propagated", min(0.35, result.confidence))
        self._previous_mask = result.mask
        return result


def create_provider(
    name: str = "default",
    *,
    models_dir: Path | None = None,
    downsample_ratio: float | None = None,
    device: str = "auto",
) -> MatteProvider:
    normalized = name.strip().lower()
    if normalized in {"", "default", "rvm", "rvm-mobilenetv3", "rvm-mobilenetv3-onnx"}:
        return RobustVideoMattingOnnxProvider(
            models_dir=models_dir,
            downsample_ratio=downsample_ratio,
            device=device,
        )
    if normalized == "opencv-grabcut-csrt":
        return OpenCVGrabCutTrackerProvider()
    raise ValueError(f"unknown matte provider: {name}")
