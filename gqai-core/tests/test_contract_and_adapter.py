from pathlib import Path
from copy import deepcopy
import tempfile
import unittest

from gqai_core.adapter import to_blender_plan
from gqai_core.contracts import sha256, validate_execution_table


class ContractAndAdapterTests(unittest.TestCase):
    def test_frame_only_table_adapts_without_read_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "base.mp4"
            video.write_bytes(b"media-placeholder")
            table = {
                "schema": "gqai-execution-table-1.0",
                "project": {"width": 1080, "height": 1920, "fps": 30,
                            "duration_frames": 90,
                            "frame_contract": "zero-based half-open [start, end)"},
                "assets": {"base_video": {"uri": str(video), "sha256": sha256(video)}},
                "effects": [{
                    "event_id": "title-001", "effect_id": "keyword_pop", "range": [10, 30],
                    "params": {"layers": [], "font_size": 48,
                               "fill": [1, 1, 1, 1], "background": [0, 0, 0, 1],
                               "keyframes": [], "face": {}},
                }],
                "subtitles": [], "audio": {"sfx_events": []},
            }
            validate_execution_table(table)
            plan = to_blender_plan(table, video, root)
            self.assertEqual(plan["effects"][0]["range"], [10, 30])
            self.assertNotIn("spoken_anchor", str(plan))
            self.assertEqual(plan["assets"]["speaker"]["sha256"], sha256(video))

            duplicate = deepcopy(table)
            duplicate["effects"].append({**deepcopy(table["effects"][0]),
                                         "range": [30, 60]})
            with self.assertRaisesRegex(Exception, "event_id must be unique"):
                validate_execution_table(duplicate)


if __name__ == "__main__":
    unittest.main()
