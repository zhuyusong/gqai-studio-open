"""Uniform resource CLI. Callers do not name model libraries."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .providers import default_models_dir, fetch_rvm_model
from .runtime import GenerateRequest, generate_matte


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="gqai-matte")
    subparsers = root.add_subparsers(dest="command", required=True)
    capabilities = subparsers.add_parser("capabilities")
    capabilities.set_defaults(command="capabilities")
    fetch_models = subparsers.add_parser("fetch-models")
    fetch_models.add_argument("models_dir", type=Path, nargs="?", default=default_models_dir())
    generate = subparsers.add_parser("generate")
    generate.add_argument("video", type=Path)
    generate.add_argument("artifact_dir", type=Path)
    generate.add_argument("--bbox", nargs=4, type=float, required=True, metavar=("X", "Y", "W", "H"))
    generate.add_argument("--provider", default="default")
    generate.add_argument("--models-dir", type=Path, default=default_models_dir())
    generate.add_argument("--downsample-ratio", type=float)
    generate.add_argument("--device", choices=("auto", "cuda", "directml", "cpu"), default="auto")
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "capabilities":
            print(json.dumps({
                "schema": "gqai-matte-capabilities-0.1",
                "runtime": "gqai-matte",
                "artifact_schema": "aperture-matte-artifact-0.1",
                "target_types": ["first_frame_bbox"],
                "output": "png_sequence",
                "default_provider": "rvm-mobilenetv3-onnx",
                "providers": ["rvm-mobilenetv3-onnx", "opencv-grabcut-csrt"],
            }))
        elif args.command == "fetch-models":
            model = fetch_rvm_model(args.models_dir)
            print(json.dumps({
                "schema": "gqai-matte-models-0.1",
                "status": "completed",
                "models": [str(model)],
            }))
        else:
            manifest = generate_matte(GenerateRequest(
                video_path=args.video,
                artifact_dir=args.artifact_dir,
                bbox_norm=list(args.bbox),
                provider=args.provider,
                models_dir=args.models_dir,
                downsample_ratio=args.downsample_ratio,
                device=args.device,
            ))
            print(json.dumps({
                "schema": "gqai-matte-result-0.1",
                "status": "completed",
                "artifact_manifest": str(manifest),
            }))
        return 0
    except Exception as exc:
        print(json.dumps({
            "schema": "gqai-matte-result-0.1",
            "status": "failed",
            "error": {"message": str(exc), "type": type(exc).__name__},
        }), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
