"""Command-line interface for Aperture Vision Runtime."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import urllib.request

from .contract import sha256
from .runtime import RuntimeConfig, process_video


MODEL_SPECS = {
    "blaze_face_short_range.tflite": ({
        "url": (
        "https://storage.googleapis.com/mediapipe-models/face_detector/"
        "blaze_face_short_range/float16/1/blaze_face_short_range.tflite"
        ),
        "sha256": "b4578f35940bf5a1a655214a1cce5cab13eba73c1297cd78e1a04c2380b0152f",
    }),
    "face_landmarker.task": ({
        "url": (
        "https://storage.googleapis.com/mediapipe-models/face_landmarker/"
        "face_landmarker/float16/1/face_landmarker.task"
        ),
        "sha256": "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff",
    }),
}


def fetch_models(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name, spec in MODEL_SPECS.items():
        target = directory / name
        if not target.is_file():
            temporary = target.with_suffix(target.suffix + ".download")
            try:
                urllib.request.urlretrieve(spec["url"], temporary)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        actual_hash = sha256(target)
        if actual_hash != spec["sha256"]:
            raise RuntimeError(
                f"model digest mismatch for {name}: expected {spec['sha256']}, got {actual_hash}"
            )
        print(f"{name} sha256={actual_hash}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="aperture-vision")
    subparsers = parser.add_subparsers(dest="command", required=True)
    fetch = subparsers.add_parser("fetch-models", help="download pinned MediaPipe v1 model URLs")
    fetch.add_argument("directory", type=Path)
    track = subparsers.add_parser("track", help="measure and track faces in every decoded frame")
    track.add_argument("video", type=Path)
    track.add_argument("output", type=Path)
    track.add_argument("--models", type=Path, required=True)
    track.add_argument("--low-confidence", type=float, default=0.55)
    track.add_argument("--max-interpolation-gap", type=int, default=4)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "fetch-models":
            fetch_models(args.directory)
        else:
            result = process_video(
                args.video,
                args.output,
                detector_model=args.models / "blaze_face_short_range.tflite",
                landmarker_model=args.models / "face_landmarker.task",
                config=RuntimeConfig(
                    low_confidence_threshold=args.low_confidence,
                    max_interpolation_gap_frames=args.max_interpolation_gap,
                ),
            )
            print(
                f"wrote {args.output}: {result['video']['frame_count']} frames, "
                f"{len(result['tracks'])} tracks"
            )
        return 0
    except Exception as exc:
        print(f"aperture-vision: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
