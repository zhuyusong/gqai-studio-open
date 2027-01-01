"""MediaPipe Tasks adapter. Imports heavy native dependencies lazily."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from .contract import LANDMARK_NAMES, sha256
from .tracking import Detection


_LANDMARK_INDEX = {
    "forehead": 10,
    "chin": 152,
    "nose_tip": 1,
    "right_eye_outer": 33,
    "right_eye_inner": 133,
    "left_eye_inner": 362,
    "left_eye_outer": 263,
    "mouth_right": 61,
    "mouth_left": 291,
}


def _euler_degrees(matrix: Any) -> dict[str, float]:
    values = matrix.tolist() if hasattr(matrix, "tolist") else matrix
    rotation = [[float(values[row][column]) for column in range(3)] for row in range(3)]
    sy = math.hypot(rotation[0][0], rotation[1][0])
    if sy > 1e-6:
        pitch = math.atan2(rotation[2][1], rotation[2][2])
        yaw = math.atan2(-rotation[2][0], sy)
        roll = math.atan2(rotation[1][0], rotation[0][0])
    else:
        pitch = math.atan2(-rotation[1][2], rotation[1][1])
        yaw = math.atan2(-rotation[2][0], sy)
        roll = 0.0
    return {
        "yaw": math.degrees(yaw),
        "pitch": math.degrees(pitch),
        "roll": math.degrees(roll),
    }


class MediaPipeFaceMeasurer:
    def __init__(
        self,
        *,
        detector_model: Path,
        landmarker_model: Path,
        max_faces: int,
        min_detection_confidence: float,
        min_tracking_confidence: float,
    ) -> None:
        try:
            import mediapipe as mp
        except ImportError as exc:
            raise RuntimeError(
                "MediaPipe is unavailable; install the bundled algorithms with Python 3.12"
            ) from exc
        self._mp = mp
        vision = mp.tasks.vision
        base = mp.tasks.BaseOptions
        self._detector = vision.FaceDetector.create_from_options(vision.FaceDetectorOptions(
            # MediaPipe's native path loader cannot open Windows Unicode paths.
            # Read with Python so installations such as C:\\项目 work as well.
            base_options=base(model_asset_buffer=detector_model.read_bytes()),
            running_mode=vision.RunningMode.VIDEO,
            min_detection_confidence=min_detection_confidence,
        ))
        self._landmarker = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
            base_options=base(model_asset_buffer=landmarker_model.read_bytes()),
            running_mode=vision.RunningMode.VIDEO,
            num_faces=max_faces,
            min_face_detection_confidence=min_detection_confidence,
            min_face_presence_confidence=min_detection_confidence,
            min_tracking_confidence=min_tracking_confidence,
            output_facial_transformation_matrixes=True,
        ))
        self.models = [
            {"role": "face_detector", "file": detector_model.name, "sha256": sha256(detector_model)},
            {"role": "face_landmarker", "file": landmarker_model.name, "sha256": sha256(landmarker_model)},
        ]

    def close(self) -> None:
        self._detector.close()
        self._landmarker.close()

    def __enter__(self) -> "MediaPipeFaceMeasurer":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def measure(self, bgr_frame: Any, timestamp_ms: int) -> list[Detection]:
        import cv2

        rgb = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        detector_result = self._detector.detect_for_video(image, timestamp_ms)
        landmark_result = self._landmarker.detect_for_video(image, timestamp_ms)
        if not detector_result.detections or not landmark_result.face_landmarks:
            return []

        height, width = bgr_frame.shape[:2]
        detector_entries = []
        for detection in detector_result.detections:
            box = detection.bounding_box
            bbox = [
                max(0.0, box.origin_x / width),
                max(0.0, box.origin_y / height),
                min(1.0, box.width / width),
                min(1.0, box.height / height),
            ]
            bbox[2] = min(bbox[2], 1.0 - bbox[0])
            bbox[3] = min(bbox[3], 1.0 - bbox[1])
            confidence = float(detection.categories[0].score) if detection.categories else 0.0
            detector_entries.append((bbox, confidence))

        landmark_entries = []
        matrices = landmark_result.facial_transformation_matrixes
        for index, landmarks in enumerate(landmark_result.face_landmarks):
            named = {
                name: [
                    min(1.0, max(0.0, float(landmarks[landmark_index].x))),
                    min(1.0, max(0.0, float(landmarks[landmark_index].y))),
                    float(landmarks[landmark_index].z),
                ]
                for name, landmark_index in _LANDMARK_INDEX.items()
            }
            xs = [float(point.x) for point in landmarks]
            ys = [float(point.y) for point in landmarks]
            bbox = [max(0.0, min(xs)), max(0.0, min(ys)), 0.0, 0.0]
            bbox[2] = min(1.0, max(xs)) - bbox[0]
            bbox[3] = min(1.0, max(ys)) - bbox[1]
            rotation = _euler_degrees(matrices[index]) if index < len(matrices) else {
                "yaw": 0.0,
                "pitch": 0.0,
                "roll": math.degrees(math.atan2(
                    named["left_eye_outer"][1] - named["right_eye_outer"][1],
                    named["left_eye_outer"][0] - named["right_eye_outer"][0],
                )),
            }
            landmark_entries.append((bbox, named, rotation))

        matches = []
        available = set(range(len(landmark_entries)))
        for detector_bbox, confidence in sorted(detector_entries, key=lambda item: -item[1]):
            dx = detector_bbox[0] + detector_bbox[2] / 2
            dy = detector_bbox[1] + detector_bbox[3] / 2
            if not available:
                break
            match = min(
                available,
                key=lambda index: math.hypot(
                    dx - (landmark_entries[index][0][0] + landmark_entries[index][0][2] / 2),
                    dy - (landmark_entries[index][0][1] + landmark_entries[index][0][3] / 2),
                ),
            )
            available.remove(match)
            _, named, rotation = landmark_entries[match]
            # Detector bbox is the confidence-bearing observation; landmarks remain face-relative detail.
            geometry = {
                "bbox_norm": [round(value, 8) for value in detector_bbox],
                "landmarks_norm": {
                    name: [round(value, 8) for value in named[name]] for name in LANDMARK_NAMES
                },
                "head_rotation_deg": {
                    axis: round(max(-180.0, min(180.0, float(rotation[axis]))), 6)
                    for axis in ("yaw", "pitch", "roll")
                },
            }
            matches.append(Detection(confidence=confidence, geometry=geometry))
        return matches
