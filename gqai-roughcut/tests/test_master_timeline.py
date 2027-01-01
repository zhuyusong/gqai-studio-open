import json
from fractions import Fraction
from pathlib import Path
import random
import tempfile
import unittest

from gqai_roughcut.master_timeline import (
    DeletedSourceRangeError,
    MasterTimeline,
    MasterTimelineError,
    load_master_timeline,
    validate_master_timeline,
)


class MasterTimelineTests(unittest.TestCase):
    def timeline(self, *, source_fps=(30000, 1001), timeline_fps=(30, 1)):
        return MasterTimeline.from_kept_ranges(
            source_duration_frames=1000,
            source_fps_num=source_fps[0],
            source_fps_den=source_fps[1],
            timeline_fps_num=timeline_fps[0],
            timeline_fps_den=timeline_fps[1],
            kept_ranges=[[10, 110], [150, 410], [600, 900]],
        )

    def test_builds_versioned_json_with_rational_fps(self):
        timeline = self.timeline()
        document = timeline.to_document()
        self.assertEqual(document["schema"], "aperture-master-timeline-1.0")
        self.assertEqual(document["source"]["fps"], {
            "numerator": 30000, "denominator": 1001,
        })
        self.assertEqual(document["timeline"]["fps"], {
            "numerator": 30, "denominator": 1,
        })
        self.assertEqual(document["segments"][0]["timeline_range"], [0, 100])
        self.assertEqual(document["timeline"]["duration_frames"], 661)
        self.assertIs(validate_master_timeline(document), document)

    def test_json_round_trip(self):
        timeline = self.timeline()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "master-timeline.json"
            timeline.write_json(path)
            loaded = load_master_timeline(path)
        self.assertEqual(loaded.to_document(), timeline.to_document())
        self.assertEqual(json.loads(timeline.to_json()), timeline.to_document())

    def test_random_source_timeline_source_round_trip_is_within_one_frame(self):
        rng = random.Random(20260920)
        for fps_pair in [((24, 1), (24, 1)),
                         ((25, 1), (30, 1)),
                         ((30000, 1001), (30, 1)),
                         ((30, 1), (30000, 1001)),
                         ((60, 1), (30, 1))]:
            with self.subTest(fps_pair=fps_pair):
                timeline = self.timeline(
                    source_fps=fps_pair[0], timeline_fps=fps_pair[1]
                )
                for segment in timeline.segments:
                    for _ in range(100):
                        source = rng.randrange(segment.source_start, segment.source_end)
                        mapped = timeline.source_to_timeline_frame(source)
                        restored = timeline.timeline_to_source_frame(mapped)
                        self.assertLessEqual(abs(restored - source), 1)

    def test_adjacent_segments_have_unambiguous_half_open_boundary(self):
        timeline = MasterTimeline.from_kept_ranges(
            source_duration_frames=100,
            source_fps_num=30,
            source_fps_den=1,
            kept_ranges=[[0, 10], [10, 20], [30, 40]],
        )
        self.assertEqual(timeline.source_to_timeline_frame(9), 9)
        self.assertEqual(timeline.source_to_timeline_frame(10), 10)
        self.assertEqual(timeline.timeline_to_source_frame(9), 9)
        self.assertEqual(timeline.timeline_to_source_frame(10), 10)
        self.assertEqual(timeline.source_time_to_timeline_frame(1, 3), 10)
        self.assertEqual(timeline.timeline_to_source_time(10), Fraction(1, 3))
        self.assertEqual(timeline.timeline_to_source_time_us(10), 333_333)

    def test_exact_source_time_and_timeline_frame_mapping_is_bidirectional(self):
        timeline = self.timeline()
        for timeline_frame in range(timeline.timeline_duration_frames):
            source_time = timeline.timeline_to_source_time(timeline_frame)
            restored = timeline.source_time_to_timeline_frame(
                source_time.numerator, source_time.denominator
            )
            self.assertLessEqual(abs(restored - timeline_frame), 1)

    def test_deleted_source_range_is_not_silently_snapped(self):
        timeline = self.timeline()
        for source_frame in [0, 110, 149, 410, 599, 900, 999]:
            with self.subTest(source_frame=source_frame), self.assertRaises(
                DeletedSourceRangeError
            ):
                timeline.source_to_timeline_frame(source_frame)
        with self.assertRaises(DeletedSourceRangeError):
            timeline.source_time_us_to_timeline_frame(4_500_000)

    def test_rejects_empty_out_of_bounds_overlap_and_out_of_order_ranges(self):
        invalid_ranges = [
            ([[10, 10]], "non-empty"),
            ([[10, 1001]], "integer"),
            ([[10, 100], [90, 120]], "overlap"),
            ([[100, 120], [10, 20]], "out of order"),
        ]
        for ranges, message in invalid_ranges:
            with self.subTest(ranges=ranges), self.assertRaisesRegex(
                MasterTimelineError, message
            ):
                MasterTimeline.from_kept_ranges(
                    source_duration_frames=1000,
                    source_fps_num=30,
                    source_fps_den=1,
                    kept_ranges=ranges,
                )

    def test_rejects_tampered_timeline_ranges_and_duration(self):
        document = self.timeline().to_document()
        document["segments"][1]["timeline_range"][0] += 1
        with self.assertRaisesRegex(MasterTimelineError, "contiguous"):
            validate_master_timeline(document)

        document = self.timeline().to_document()
        document["segments"][1]["timeline_range"][1] += 1
        with self.assertRaisesRegex(MasterTimelineError, "rational frame rates"):
            validate_master_timeline(document)

        document = self.timeline().to_document()
        document["timeline"]["duration_frames"] -= 1
        with self.assertRaises(MasterTimelineError):
            validate_master_timeline(document)

    def test_boolean_is_not_an_integer_frame(self):
        document = self.timeline().to_document()
        document["segments"][0]["source_range"][0] = False
        with self.assertRaises(MasterTimelineError):
            validate_master_timeline(document)

    def test_runtime_validator_matches_schema_strictness(self):
        document = self.timeline().to_document()
        document["segments"][0]["label"] = "not in v1"
        with self.assertRaisesRegex(MasterTimelineError, "unsupported fields"):
            validate_master_timeline(document)

    def test_rejects_fps_ratio_that_cannot_preserve_round_trip_bound(self):
        with self.assertRaisesRegex(MasterTimelineError, "at least half"):
            self.timeline(source_fps=(120, 1), timeline_fps=(30, 1))


if __name__ == "__main__":
    unittest.main()
