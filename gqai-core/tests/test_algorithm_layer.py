"""End-to-end smoke checks for the bundled Vision and Matte algorithm layer."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from gqai_core.resources import MatteResourceProvider
from gqai_core.studio_model import (
    default_vision_models_dir,
    find_vision_executable,
    run_vision_tracking,
)


CORE = Path(__file__).resolve().parents[1]
ALGORITHMS = CORE / "algorithms"
PYTHON = ALGORITHMS / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


@unittest.skipUnless(PYTHON.is_file() and shutil.which("ffmpeg"), "bundled algorithms and FFmpeg required")
class AlgorithmLayerTests(unittest.TestCase):
    def test_core_runs_bundled_vision_and_matte_without_sibling_projects(self) -> None:
        models = default_vision_models_dir()
        if not all((models / name).is_file() for name in (
            "blaze_face_short_range.tflite", "face_landmarker.task",
        )):
            self.skipTest("local MediaPipe models are not installed")

        with tempfile.TemporaryDirectory(prefix="gqai-算法-") as directory:
            workspace = Path(directory)
            local_models = workspace / "模型"
            local_models.mkdir()
            for name in ("blaze_face_short_range.tflite", "face_landmarker.task"):
                shutil.copyfile(models / name, local_models / name)
            video = workspace / "人物样片.mp4"
            completed = subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                "-i", "testsrc2=size=160x120:rate=5", "-t", "1", "-c:v",
                "libx264", "-pix_fmt", "yuv420p", str(video),
            ], capture_output=True, text=True, check=False)
            self.assertEqual(completed.returncode, 0, completed.stderr)

            with patch.dict(os.environ, {"GQAI_VISION_COMMAND": "", "GQAI_MATTE_CLI": ""}):
                self.assertEqual(find_vision_executable(), PYTHON.resolve())
                options, message = run_vision_tracking(
                    video, workspace / "tracks.json", local_models, workspace,
                )
                self.assertIsInstance(options, list)
                self.assertTrue(message)
                tracks = json.loads((workspace / "tracks.json").read_text(encoding="utf-8"))
                self.assertEqual(tracks["schema"], "aperture-vision-tracks-1.0")
                self.assertEqual(tracks["video"]["frame_count"], 5)

                table = {
                    "project": {"width": 160, "height": 120, "fps": 5, "duration_frames": 5},
                    "effects": [{
                        "effect_id": "OBJECT_SELECTION_GLOW@1",
                        "params": {"target": {
                            "type": "first_frame_bbox", "bbox_norm": [0.2, 0.2, 0.6, 0.6],
                        }},
                    }],
                }
                provider = MatteResourceProvider()
                self.assertEqual(provider._cli(required=True), PYTHON.resolve())
                self.assertEqual(provider.inspect(table, video, workspace)["pending"], 1)
                resolved, report = provider.ensure(table, video, workspace)
                self.assertEqual(report["generated"], 1)
                manifest = workspace / resolved["effects"][0]["params"]["matte_artifact_uri"]
                artifact = json.loads(manifest.read_text(encoding="utf-8"))
                self.assertEqual(artifact["schema"], "aperture-matte-artifact-0.1")
                self.assertEqual(len(artifact["frames"]), 5)
                self.assertEqual(artifact["producer"]["provider"], "rvm-mobilenetv3-onnx")
                self.assertEqual(report["provider"], "rvm-mobilenetv3-onnx")


if __name__ == "__main__":
    unittest.main()
