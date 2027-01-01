from pathlib import Path
import tempfile
import unittest

from gqai_core.contracts import atomic_write_json
from gqai_core.errors import CapabilityMissingError, WorkspacePathError
from gqai_core.studio_model import (
    VideoInfo,
    build_demo_table,
    execution_summary,
    vision_track_options,
    write_face_tracked_table,
)


class StudioModelTests(unittest.TestCase):
    @staticmethod
    def _vision_tracks(video_hash: str) -> dict:
        geometry = {
            "bbox_norm": [0.3, 0.2, 0.2, 0.4],
            "landmarks_norm": {
                name: [0.4, 0.25, 0.0]
                for name in (
                    "forehead", "chin", "nose_tip", "right_eye_outer", "right_eye_inner",
                    "left_eye_inner", "left_eye_outer", "mouth_right", "mouth_left",
                )
            },
            "head_rotation_deg": {"yaw": 0.0, "pitch": 0.0, "roll": 0.0},
        }
        return {
            "schema": "aperture-vision-tracks-1.0",
            "video": {
                "source_sha256": video_hash,
                "width": 320,
                "height": 180,
                "fps": {"numerator": 30, "denominator": 1},
                "frame_count": 1,
                "frame_contract": "zero-based half-open [start, end)",
            },
            "coordinate_system": {"origin": "top-left", "units": "normalized-image"},
            "runtime": {"name": "test"},
            "policy": {
                "measurement_only": True,
                "selects_effects": False,
                "low_confidence_threshold": 0.55,
                "max_interpolation_gap_frames": 4,
            },
            "tracks": [{
                "track_id": "face-0001",
                "frame_range": [0, 1],
                "samples": [{
                    "frame_index": 0,
                    "timestamp_ms": 0,
                    "measurement": {"status": "detected", "confidence": 0.9, "geometry": geometry},
                    "trajectory": {"status": "measured", "confidence": 0.9, "geometry": geometry},
                }],
            }],
        }

    def test_build_demo_table_uses_real_video_hash_and_five_second_effect(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            video.write_bytes(b"studio-video")
            table = build_demo_table(
                video,
                workspace,
                VideoInfo(1080, 1920, 30, 8.0, 240),
                "solid-lip-gloss",
            )
            self.assertEqual(table["assets"]["base_video"]["uri"], "base.mp4")
            self.assertEqual(table["effects"][0]["range"], [0, 150])
            self.assertEqual(len(table["assets"]["base_video"]["sha256"]), 64)

    def test_demo_rejects_short_video_for_reference_scene(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            video.write_bytes(b"short")
            with self.assertRaises(CapabilityMissingError):
                build_demo_table(
                    video,
                    workspace,
                    VideoInfo(320, 180, 30, 3.0, 90),
                    "solid-lip-gloss",
                )

    def test_execution_summary_lists_effect_timing(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            video.write_bytes(b"summary")
            table = build_demo_table(
                video,
                workspace,
                VideoInfo(720, 1280, 24, 5.0, 120),
                "autumn-milk-tea",
            )
            path = workspace / "execution.json"
            atomic_write_json(path, table)
            summary = execution_summary(path)
            self.assertEqual(summary["resolution"], "720 × 1280")
            self.assertEqual(summary["duration_seconds"], 5.0)
            self.assertEqual(summary["effects"][0]["duration_seconds"], 5.0)

    def test_vision_track_options_summarizes_visibility(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tracks.json"
            atomic_write_json(path, self._vision_tracks("0" * 64))
            options = vision_track_options(path)
            self.assertEqual(options[0]["track_id"], "face-0001")
            self.assertEqual(options[0]["visible_frames"], 1)
            self.assertEqual(options[0]["measured_frames"], 1)

    def test_write_face_tracked_table_creates_a_compatible_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            video.write_bytes(b"vision-studio-video")
            table = build_demo_table(
                video,
                workspace,
                VideoInfo(320, 180, 30, 1 / 30, 1),
                "",
            )
            source = workspace / "execution.json"
            tracks = workspace / "tracks.json"
            target = workspace / "execution-vision.json"
            atomic_write_json(source, table)
            atomic_write_json(tracks, self._vision_tracks(table["assets"]["base_video"]["sha256"]))

            result = write_face_tracked_table(
                source,
                target,
                tracks,
                workspace,
                "face-0001",
            )

            self.assertTrue(target.is_file())
            self.assertEqual(result["effects"][0]["effect_id"], "FACE_TRACKED_HEART@1")
            self.assertEqual(result["effects"][0]["params"]["tracks_asset_uri"], "tracks.json")
            self.assertEqual(result["effects"][0]["params"]["track_id"], "face-0001")

    def test_write_face_tracked_table_does_not_overwrite_source(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            video.write_bytes(b"vision-studio-video")
            table = build_demo_table(
                video,
                workspace,
                VideoInfo(320, 180, 30, 1 / 30, 1),
                "",
            )
            source = workspace / "execution.json"
            tracks = workspace / "tracks.json"
            atomic_write_json(source, table)
            atomic_write_json(tracks, self._vision_tracks(table["assets"]["base_video"]["sha256"]))

            with self.assertRaises(WorkspacePathError):
                write_face_tracked_table(
                    source,
                    source,
                    tracks,
                    workspace,
                    "face-0001",
                )


if __name__ == "__main__":
    unittest.main()
