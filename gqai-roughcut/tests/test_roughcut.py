import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from gqai_roughcut.media import probe
from gqai_roughcut.roughcut import (
    automatic_cuts,
    create_timeline,
    kept_ranges,
    master_timeline,
    normalize_transcript,
    public_timeline,
    render_video,
    undo,
    update_cut,
    update_segment,
    write_fcpxml,
)


class RoughcutTests(unittest.TestCase):
    def timeline(self):
        media = {
            "duration_seconds": 10.0, "has_audio": True,
            "fps": 30.0, "fps_num": 30, "fps_den": 1,
        }
        segments = [
            {"id": "seg_0000", "start": 0.0, "end": 2.0,
             "text": "欢迎回来。", "included": True},
            {"id": "seg_0001", "start": 2.2, "end": 4.2,
             "text": "欢迎回来。", "included": True},
            {"id": "seg_0002", "start": 4.4, "end": 7.0,
             "text": "不对，重来。", "included": True},
        ]
        return create_timeline(media, segments, [(7.0, 9.0)])

    def test_normalizes_millisecond_offsets_and_splits_sentences(self):
        payload = {"transcription": [{
            "offsets": {"from": 1000, "to": 5000},
            "text": "第一句。第二句！",
        }]}
        segments = normalize_transcript(payload, 8.0)
        self.assertEqual([item["text"] for item in segments], ["第一句。", "第二句！"])
        self.assertEqual(segments[0]["start"], 1.0)
        self.assertEqual(segments[-1]["end"], 5.0)

    def test_normalizes_short_ffmpeg_jsonl_millisecond_timestamps(self):
        payload = {
            "timestamp_unit": "milliseconds",
            "transcription": [{"start": 20, "end": 80, "text": "短句。"}],
        }
        segments = normalize_transcript(payload, 1.0)
        self.assertEqual(segments[0]["start"], 0.02)
        self.assertEqual(segments[0]["end"], 0.08)

    def test_detects_repeat_mistake_and_compresses_silence(self):
        timeline = self.timeline()
        by_kind = {item["kind"]: item for item in timeline["cuts"]}
        self.assertTrue(by_kind["silence"]["enabled"])
        self.assertTrue(by_kind["repeat"]["enabled"])
        self.assertFalse(by_kind["mistake"]["enabled"])
        self.assertLess(public_timeline(timeline)["summary"]["output_seconds"], 8.0)

    def test_timeline_contains_refreshable_editorial_plan(self):
        timeline = self.timeline()
        self.assertEqual(timeline["editorial_plan"]["schema"], "gqai-editorial-plan-1.0")
        update_segment(timeline, "seg_0000", text="为什么这是核心方法？")
        first = timeline["editorial_plan"]["segments"][0]
        self.assertIn("question", first["signals"])
        self.assertIn("core_claim", first["signals"])

    def test_text_edits_cut_toggle_and_global_undo_are_reversible(self):
        timeline = self.timeline()
        repeat = next(item for item in timeline["cuts"] if item["kind"] == "repeat")
        update_cut(timeline, repeat["id"], enabled=False)
        self.assertFalse(repeat["enabled"])
        undo(timeline)
        self.assertTrue(repeat["enabled"])
        update_segment(timeline, "seg_0000", included=False)
        self.assertGreaterEqual(kept_ranges(timeline)[0][0], 2.0)
        undo(timeline)
        self.assertEqual(kept_ranges(timeline)[0][0], 0.0)

    def test_renders_proxy_and_writes_xml_and_master_timeline(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.mp4"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=blue:s=640x360:d=2",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(source),
            ], check=True)
            source_media = probe(source)
            timeline = create_timeline(source_media, [{
                "id": "seg_0000", "start": 0.0, "end": 2.0,
                "text": "测试。", "included": True,
            }], [])
            timeline["cuts"] = [{
                "id": "cut_0000", "kind": "silence", "start": .6, "end": 1.2,
                "label": "test", "confidence": 1.0, "enabled": True,
                "recommended": True, "saved_seconds": .6,
            }]
            output = root / "preview.mp4"
            render_video(source, output, kept_ranges(timeline), preview=True)
            self.assertTrue(output.is_file())
            self.assertAlmostEqual(probe(output)["duration_seconds"], 1.4, delta=.12)
            master = master_timeline(timeline)
            master_path = root / "master.json"
            master.write_json(master_path)
            expected_end = round(.6 * source_media["fps_num"] / source_media["fps_den"])
            self.assertEqual(
                json.loads(master_path.read_text())["segments"][0]["source_range"],
                [0, expected_end],
            )
            xml_path = root / "roughcut.xml"
            write_fcpxml(source, xml_path, timeline, master)
            xml = xml_path.read_text(encoding="utf-8")
            self.assertIn("<!DOCTYPE fcpxml>", xml)
            self.assertEqual(xml.count("asset-clip"), 2)


class RenderCompatibilityTests(unittest.TestCase):
    def test_old_encoder_option_rejection_falls_back_without_losing_filtergraph(self):
        from unittest.mock import patch
        from gqai_roughcut import roughcut

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source.mp4", root / "output.mp4"
            source.write_bytes(b"source fixture")
            commands, graphs = [], []

            def encoder(command, **kwargs):
                commands.append(list(command))
                option = "-/filter_complex" if "-/filter_complex" in command else "-filter_complex_script"
                graphs.append(Path(command[command.index(option) + 1]).read_text(encoding="utf-8"))
                if len(commands) == 1:
                    raise subprocess.CalledProcessError(1, command, stderr=b"Unrecognized option '/filter_complex'.")
                Path(command[-1]).write_bytes(b"encoded output")

            media = {"has_audio": True, "has_video": True}
            with patch.object(roughcut, "probe", return_value=media), \
                    patch.object(roughcut.subprocess, "run", side_effect=encoder):
                result = roughcut.render_video(source, output, [(0, .5), (1, 2)])
            self.assertEqual(result, media)
            self.assertEqual(len(commands), 2)
            self.assertEqual(graphs[0], graphs[1])
            self.assertIn("concat=n=2:v=1:a=1", graphs[0])
            self.assertEqual(output.read_bytes(), b"encoded output")
            self.assertEqual({path.name for path in root.iterdir()}, {"source.mp4", "output.mp4"})

    def test_encoding_failure_is_not_retried_and_keeps_previous_output(self):
        from unittest.mock import patch
        from gqai_roughcut import roughcut

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source.mp4", root / "output.mp4"
            source.write_bytes(b"source fixture")
            output.write_bytes(b"previous output")
            error = subprocess.CalledProcessError(1, ["ffmpeg"], stderr=b"Error while opening encoder")
            with patch.object(roughcut, "probe", return_value={"has_audio": False}), \
                    patch.object(roughcut.subprocess, "run", side_effect=error) as encoder:
                with self.assertRaisesRegex(roughcut.RoughcutError, "Error while opening encoder"):
                    roughcut.render_video(source, output, [(0, 1)])
            encoder.assert_called_once()
            self.assertEqual(output.read_bytes(), b"previous output")
            self.assertEqual({path.name for path in root.iterdir()}, {"source.mp4", "output.mp4"})


if __name__ == "__main__":
    unittest.main()
