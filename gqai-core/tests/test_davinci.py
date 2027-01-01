import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from gqai_core import davinci
from gqai_core.contracts import sha256
from gqai_core.errors import (AssetMismatchError, CapabilityMissingError, OutputExistsError,
                             RenderFailedError, RuntimeUnavailableError, WorkspacePathError)
from gqai_core.jobs import JobStore


MEDIA = {"width": 320, "height": 240, "fps": 30000 / 1001,
         "duration_seconds": 2.002, "has_audio": True}


class ResolveFixture:
    """Model the API owners and codec IDs, not a working Resolve renderer."""
    def __init__(self):
        self.original = Mock(spec=["GetName", "IsRenderingInProgress", "GetRenderPresetList"])
        self.original.GetName.return_value = "User Project"
        self.original.IsRenderingInProgress.return_value = False
        self.original.GetRenderPresetList.return_value = [{"Name": "Custom MOV"}, "Web MP4"]
        self.item = Mock(spec=["SetLUT"])
        self.item.SetLUT.return_value = True
        self.timeline = Mock(spec=["GetItemListInTrack", "ApplyGradeFromDRX"])
        self.timeline.GetItemListInTrack.return_value = [self.item]
        self.timeline.ApplyGradeFromDRX.return_value = True
        self.pool = Mock(spec=["ImportMedia", "CreateTimelineFromClips"])
        self.pool.ImportMedia.return_value = [object()]
        self.pool.CreateTimelineFromClips.return_value = self.timeline
        self.project = Mock(spec=["GetMediaPool", "SetCurrentTimeline", "SetSetting", "RefreshLUTList",
             "GetRenderCodecs", "SetCurrentRenderFormatAndCodec", "SetCurrentRenderMode", "SetRenderSettings",
             "LoadRenderPreset", "GetCurrentRenderFormatAndCodec", "AddRenderJob", "StartRendering",
             "GetRenderJobStatus", "IsRenderingInProgress", "StopRendering"])
        self.project.GetMediaPool.return_value = self.pool
        for method in ("SetCurrentTimeline", "SetSetting", "RefreshLUTList", "SetCurrentRenderFormatAndCodec",
                       "SetCurrentRenderMode", "SetRenderSettings", "LoadRenderPreset"):
            getattr(self.project, method).return_value = True
        self.project.GetRenderCodecs.return_value = {"H.264": "H264", "H.265": "H265"}
        self.project.GetCurrentRenderFormatAndCodec.return_value = {"format": "mov", "codec": "ProRes422HQ"}
        self.project.AddRenderJob.return_value = "own-render-job"
        self.project.GetRenderJobStatus.return_value = {"JobStatus": "Complete"}
        self.project.IsRenderingInProgress.return_value = True
        self.project.StartRendering.side_effect = self.render
        self.manager = Mock(spec=["GetCurrentProject", "SaveProject", "CreateProject", "CloseProject", "LoadProject"])
        self.manager.GetCurrentProject.return_value = self.original
        self.manager.SaveProject.return_value = True
        self.manager.CreateProject.return_value = self.project
        self.manager.CloseProject.return_value = True
        self.manager.LoadProject.return_value = self.original
        self.resolve = Mock(spec=["GetProjectManager", "GetVersionString", "GetCurrentPage", "OpenPage"])
        self.resolve.GetProjectManager.return_value = self.manager
        self.resolve.GetVersionString.return_value = "20.3 test fixture"
        self.resolve.GetCurrentPage.return_value = "edit"
        self.resolve.OpenPage.return_value = True
        self.after_render = None

    def render(self, job_ids):
        settings = self.project.SetRenderSettings.call_args.args[0]
        fmt = self.project.GetCurrentRenderFormatAndCodec.return_value["format"]
        if self.project.SetCurrentRenderFormatAndCodec.called:
            fmt = self.project.SetCurrentRenderFormatAndCodec.call_args.args[0]
        Path(settings["TargetDir"], f"graded.{fmt}").write_bytes(b"fake graded video")
        if self.after_render:
            self.after_render()
        return True


class DaVinciTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.video = self.root / "原视频.mp4"
        self.video.write_bytes(b"input video")
        self.lut = self.root / "look.cube"
        self.lut.write_text('LUT_3D_SIZE 2\n0 0 0\n', encoding="utf-8")
        self.grade = self.root / "look.drx"
        self.grade.write_text("<grade/>", encoding="utf-8")
        self.output = self.root / "成片.mp4"
        self.service = davinci.DaVinciService(self.root)
        self.fixture = ResolveFixture()
        self.connect = patch.object(davinci, "connect_resolve", return_value=self.fixture.resolve).start()
        self.probe = patch.object(davinci, "probe_media", return_value=MEDIA.copy()).start()
        self.paths = patch.object(davinci, "resolve_paths", return_value=(self.root / "api", self.root / "resolve-luts")).start()
        self.addCleanup(patch.stopall)

    def run_grade(self, **kwargs):
        return self.service.execute(self.video, self.output, lut=str(self.lut), **kwargs)

    def test_preflight_is_read_only_and_lists_project_render_presets(self):
        result = self.service.preflight(self.video, self.output, lut=str(self.lut))
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["diagnostics"]["render_presets"], ["Custom MOV", "Web MP4"])
        self.fixture.manager.CreateProject.assert_not_called()
        self.fixture.manager.SaveProject.assert_not_called()
        self.assertFalse((self.root / ".gqai-core").exists())
        self.assertFalse((self.root / "resolve-luts").exists())
        self.assertFalse(self.output.exists())

    def test_lut_render_uses_discovered_lut_codec_id_and_own_job(self):
        result = self.run_grade()
        self.assertEqual(result["status"], "completed")
        installed = Path(result["installed_lut"])
        self.assertEqual(sha256(installed), sha256(self.lut))
        self.fixture.item.SetLUT.assert_called_once_with(1, str(installed))
        self.fixture.project.SetCurrentRenderFormatAndCodec.assert_called_once_with("mp4", "H264")
        self.fixture.project.SetCurrentRenderMode.assert_called_once_with(1)
        self.fixture.project.StartRendering.assert_called_once_with(["own-render-job"])
        self.fixture.manager.LoadProject.assert_called_once_with("User Project")
        self.fixture.resolve.OpenPage.assert_called_once_with("edit")
        self.assertEqual(self.fixture.project.SetRenderSettings.call_args.args[0]["FrameRate"], 30000 / 1001)
        self.assertTrue(self.fixture.project.SetRenderSettings.call_args.args[0]["ExportAudio"])
        self.assertEqual(JobStore(self.root).read(result["job_id"])["status"], "completed")
        self.assertEqual(json.loads(self.output.with_suffix(".color-report.json").read_text(encoding="utf-8"))["output_sha256"], sha256(self.output))

    def test_drx_and_custom_mov_preset(self):
        self.output = self.root / "graded.mov"
        result = self.service.execute(self.video, self.output, grade=str(self.grade), render_preset="Custom MOV")
        self.assertEqual(result["status"], "completed")
        self.fixture.timeline.ApplyGradeFromDRX.assert_called_once()
        drx, mode, items = self.fixture.timeline.ApplyGradeFromDRX.call_args.args
        self.assertEqual(Path(drx).read_bytes(), self.grade.read_bytes())
        self.assertEqual(mode, 0)
        self.assertEqual(items, [self.fixture.item])
        self.fixture.item.SetLUT.assert_not_called()
        self.fixture.project.LoadRenderPreset.assert_called_once_with("Custom MOV")

    def test_preset_container_mismatch_fails_before_render(self):
        with self.assertRaises(CapabilityMissingError):
            self.run_grade(render_preset="Custom MOV")
        self.fixture.project.StartRendering.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_missing_preset_is_rejected_without_creating_project(self):
        with self.assertRaises(CapabilityMissingError):
            self.run_grade(render_preset="missing")
        self.fixture.manager.CreateProject.assert_not_called()

    def test_failed_render_never_publishes_and_stops_own_job(self):
        self.fixture.project.GetRenderJobStatus.return_value = {"JobStatus": "Failed"}
        with self.assertRaises(RenderFailedError):
            self.run_grade()
        self.fixture.project.StopRendering.assert_called_once()
        self.assertFalse(self.output.exists())
        self.assertEqual(JobStore(self.root).list()[0]["status"], "failed")
        self.fixture.manager.LoadProject.assert_called_once_with("User Project")

    def test_timeout_stops_render_and_releases_session_lock(self):
        self.fixture.project.GetRenderJobStatus.return_value = {"JobStatus": "Rendering"}
        with patch.object(davinci.time, "monotonic", side_effect=[0, 2]):
            with self.assertRaises(RenderFailedError):
                self.run_grade(timeout_seconds=1)
        self.fixture.project.StopRendering.assert_called_once()
        self.assertFalse(davinci._SESSION_LOCK.locked())

    def test_complete_status_without_media_is_failure(self):
        self.fixture.project.StartRendering.side_effect = None
        self.fixture.project.StartRendering.return_value = True
        with self.assertRaises(RenderFailedError):
            self.run_grade()
        self.assertFalse(self.output.exists())

    def test_export_media_mismatch_is_not_published(self):
        for change in ({"width": 640}, {"fps": 25}, {"has_audio": False}, {"duration_seconds": 1}):
            with self.subTest(change=change):
                self.probe.side_effect = [MEDIA.copy(), {**MEDIA, **change}]
                with self.assertRaises(RenderFailedError):
                    self.run_grade()
                self.assertFalse(self.output.exists())

    def test_changed_input_after_render_is_rejected(self):
        self.fixture.after_render = lambda: self.video.write_bytes(b"changed source")
        with self.assertRaises(AssetMismatchError):
            self.run_grade()
        self.assertFalse(self.output.exists())

    def test_output_created_during_render_is_preserved(self):
        self.fixture.after_render = lambda: self.output.write_bytes(b"other process output")
        with self.assertRaises(OutputExistsError):
            self.run_grade()
        self.assertEqual(self.output.read_bytes(), b"other process output")

    def test_existing_report_is_preserved(self):
        path = self.output.with_suffix(".color-report.json")
        path.write_text("existing report")
        with self.assertRaises(OutputExistsError):
            self.run_grade()
        self.assertEqual(path.read_text(), "existing report")
        self.fixture.manager.CreateProject.assert_not_called()

    def test_grades_paths_and_timeout_are_validated(self):
        cases = [{}, {"lut": str(self.lut), "grade": str(self.grade)}, {"grade": str(self.video)},
                 {"lut": str(self.lut), "timeout_seconds": 0}, {"lut": str(self.lut), "timeout_seconds": True}]
        for options in cases:
            with self.subTest(options=options), self.assertRaises(davinci.ColorRequestError):
                self.service.preflight(self.video, self.output, **options)
        self.connect.assert_not_called()

    def test_outside_workspace_is_rejected(self):
        with self.assertRaises(WorkspacePathError):
            self.service.preflight(self.video, self.root.parent / "out.mp4", lut=str(self.lut))

    def test_runtime_unavailable_is_explicit(self):
        self.connect.side_effect = RuntimeUnavailableError("Resolve not installed")
        with self.assertRaises(RuntimeUnavailableError):
            self.run_grade()
        self.assertFalse((self.root / ".gqai-core").exists())

    def test_existing_render_and_session_lock_are_respected(self):
        self.fixture.original.IsRenderingInProgress.return_value = True
        with self.assertRaises(CapabilityMissingError):
            self.run_grade()
        self.fixture.manager.CreateProject.assert_not_called()
        davinci._SESSION_LOCK.acquire()
        try:
            with self.assertRaises(CapabilityMissingError):
                self.run_grade()
        finally:
            davinci._SESSION_LOCK.release()

    def test_project_restore_failure_is_reported_as_warning(self):
        self.fixture.manager.LoadProject.return_value = None
        report = self.run_grade()
        self.assertEqual(report["status"], "completed")
        self.assertTrue(report["warnings"])
        self.assertTrue(JobStore(self.root).read(report["job_id"])["warnings"])

    def test_mcp_reports_known_errors_and_advertises_new_tools(self):
        from gqai_core.server import gqai_davinci_preflight
        from gqai_core.capabilities import capabilities
        with patch.dict(os.environ, {"GQAI_WORKSPACE_ROOT": str(self.root)}):
            result = gqai_davinci_preflight(str(self.video), str(self.output))
        self.assertEqual(result["error"]["code"], "INVALID_COLOR_REQUEST")
        self.assertIn("gqai_davinci_grade", capabilities()["core"]["tools"])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class MediaProbeTests(unittest.TestCase):
    def test_real_fractional_rate_and_audio_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "fractional.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-n", "-f", "lavfi", "-i",
                "color=c=0x203040:s=320x240:r=30000/1001:d=1.001", "-f", "lavfi", "-i",
                "sine=frequency=440:duration=1.001", "-c:v", "libx264", "-c:a", "aac", "-frames:v", "30", str(path)],
                check=True, capture_output=True)
            media = davinci.probe_media(path)
            self.assertAlmostEqual(media["fps"], 30000 / 1001, places=5)
            self.assertTrue(media["has_audio"])
            self.assertEqual((media["width"], media["height"]), (320, 240))
            self.assertAlmostEqual(media["duration_seconds"], 1.001, places=3)


if __name__ == "__main__":
    unittest.main()
