import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gqai_core.backends.base import BackendPreparation, BackendRun
from gqai_core.backends.registry import BackendRegistry
from gqai_core.contracts import atomic_write_json, sha256, validate_execution_table
from gqai_core.errors import (
    CapabilityMissingError,
    ContractError,
    InvalidJobIdError,
    RenderFailedError,
)
from gqai_core.executor import ExecutionService
from gqai_core.jobs import JobStore


class FakeBackend:
    name = "fake"
    aliases = ("fake",)

    def __init__(self, *, returncode=0):
        self.returncode = returncode

    def capability(self):
        return {"status": "ready", "roles": ["test"]}

    def prepare(self, table, video, workspace):
        return BackendPreparation(
            backend=self.name,
            runtime=Path(__file__),
            plan={
                "schema": "fake-render-ir-1.0",
                "assets": {"speaker": {"sha256": sha256(video)}},
                "effects": table["effects"],
            },
            diagnostics={"runtime": "fake", "renderer_ir": "fake-render-ir-1.0"},
        )

    def render(self, preparation, plan_path, staged_output, workspace):
        if self.returncode == 0:
            staged_output.write_bytes(b"rendered-media")
        return BackendRun(
            command=["fake-renderer"],
            returncode=self.returncode,
            stdout="fake stdout",
            stderr="fake stderr",
        )


class RejectBackend(FakeBackend):
    name = "reject"
    aliases = ("reject",)

    def prepare(self, table, video, workspace):
        raise CapabilityMissingError(
            "test backend rejected the plan",
            phase="routing",
            details={"backend": self.name},
        )


class RecordingBackend(FakeBackend):
    def __init__(self, events):
        super().__init__()
        self.events = events

    def prepare(self, table, video, workspace):
        status = table.get("effects", [{}])[0].get("params", {}).get("matte_artifact_uri")
        self.events.append(("backend.prepare", status))
        return super().prepare(table, video, workspace)


class RecordingResourceManager:
    def __init__(self, events):
        self.events = events

    def inspect(self, table, video, workspace):
        self.events.append(("resources.inspect", None))
        return [{"kind": "matte", "pending": 1}]

    def ensure(self, table, video, workspace):
        self.events.append(("resources.ensure", None))
        value = json.loads(json.dumps(table))
        value["effects"][0]["params"]["matte_artifact_uri"] = ".gqai-resources/matte.json"
        return value, [{"kind": "matte", "generated": 1}]


def execution_table(video):
    return {
        "schema": "gqai-execution-table-1.0",
        "project": {
            "width": 1080,
            "height": 1920,
            "fps": 30,
            "duration_frames": 90,
            "frame_contract": "zero-based half-open [start, end)",
        },
        "assets": {
            "base_video": {"uri": "base.mp4", "sha256": sha256(video)},
        },
        "effects": [],
        "subtitles": [],
        "audio": {"sfx_events": []},
    }


class ExecutionServiceTests(unittest.TestCase):
    def make_workspace(self, directory, backend):
        root = Path(directory)
        video = root / "base.mp4"
        video.write_bytes(b"media-placeholder")
        table_path = root / "execution.json"
        atomic_write_json(table_path, execution_table(video))
        output = root / "output" / "final.mp4"
        service = ExecutionService(BackendRegistry([backend]))
        return root, table_path, video, output, service

    def test_preflight_is_read_only_and_routes_explicit_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            root, table_path, video, output, service = self.make_workspace(
                directory, FakeBackend()
            )
            with patch.dict(os.environ, {"GQAI_WORKSPACE_ROOT": str(root)}):
                report = service.preflight(table_path, video, output, backend="fake")
            self.assertEqual(report["status"], "ready")
            self.assertEqual(report["backend"], "fake")
            self.assertFalse(output.parent.exists())

    def test_execute_promotes_staged_output_and_writes_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            root, table_path, video, output, service = self.make_workspace(
                directory, FakeBackend()
            )
            with patch.dict(os.environ, {"GQAI_WORKSPACE_ROOT": str(root)}):
                report = service.execute(table_path, video, output, backend="fake")
                self.assertEqual(output.read_bytes(), b"rendered-media")
                self.assertEqual(report["status"], "completed")
                sidecar = json.loads(
                    output.with_suffix(".execution-report.json").read_text(encoding="utf-8")
                )
                self.assertEqual(sidecar["job_id"], report["job_id"])
                job_dir = Path(report["artifacts_directory"])
                self.assertTrue((job_dir / "request.json").is_file())
                self.assertTrue((job_dir / "renderer-plan.json").is_file())
                self.assertTrue((job_dir / "renderer.log").is_file())
                self.assertEqual(service.job_status(report["job_id"])["status"], "completed")
                listing = service.list_jobs()
                self.assertEqual(listing["count"], 1)
                self.assertEqual(listing["jobs"][0]["job_id"], report["job_id"])

    def test_transparent_matte_requires_alpha_capable_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "base.mp4"
            video.write_bytes(b"media-placeholder")
            table = execution_table(video)
            table["effects"] = [{
                "effect_id": "OBJECT_SELECTION_GLOW@1",
                "range": [0, 90],
                "params": {
                    "target": {"type": "first_frame_bbox", "bbox_norm": [0.2, 0.1, 0.4, 0.7]},
                    "background_mode": "transparent",
                },
            }]
            table_path = root / "execution.json"
            atomic_write_json(table_path, table)
            service = ExecutionService(BackendRegistry([FakeBackend()]))
            with patch.dict(os.environ, {"GQAI_WORKSPACE_ROOT": str(root)}):
                with self.assertRaises(ContractError) as caught:
                    service.preflight(table_path, video, root / "subject.mp4", backend="fake")
            self.assertEqual(caught.exception.details["recommended_extension"], ".mov")

    def test_transparent_matte_preserves_mov_staging_extension(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "base.mp4"
            video.write_bytes(b"media-placeholder")
            table = execution_table(video)
            table["effects"] = [{
                "effect_id": "OBJECT_SELECTION_GLOW@1",
                "range": [0, 90],
                "params": {
                    "target": {"type": "first_frame_bbox", "bbox_norm": [0.2, 0.1, 0.4, 0.7]},
                    "background_mode": "transparent",
                },
            }]
            table_path = root / "execution.json"
            atomic_write_json(table_path, table)
            events = []

            class MovBackend(FakeBackend):
                def render(self, preparation, plan_path, staged_output, workspace):
                    events.append(staged_output.suffix)
                    return super().render(preparation, plan_path, staged_output, workspace)

            output = root / "subject.mov"
            service = ExecutionService(
                BackendRegistry([MovBackend()]), RecordingResourceManager([])
            )
            with patch.dict(os.environ, {"GQAI_WORKSPACE_ROOT": str(root)}):
                report = service.execute(table_path, video, output, backend="fake")
            self.assertEqual(events, [".mov"])
            self.assertTrue(report["alpha_output"])
            self.assertEqual(report["output_format"], "mov")

    def test_render_failure_is_persisted_with_stable_code(self):
        with tempfile.TemporaryDirectory() as directory:
            root, table_path, video, output, service = self.make_workspace(
                directory, FakeBackend(returncode=7)
            )
            with patch.dict(os.environ, {"GQAI_WORKSPACE_ROOT": str(root)}):
                with self.assertRaises(RenderFailedError) as caught:
                    service.execute(table_path, video, output, backend="fake")
            self.assertEqual(caught.exception.code, "RENDER_FAILED")
            job_dir = Path(caught.exception.details["artifacts_directory"])
            failed = json.loads(
                (job_dir / "execution-report.json").read_text(encoding="utf-8")
            )
            self.assertEqual(failed["status"], "failed")
            self.assertEqual(failed["error"]["code"], "RENDER_FAILED")
            self.assertFalse(output.exists())

    def test_pending_backend_fails_explicitly(self):
        registry = BackendRegistry([FakeBackend()])
        with self.assertRaises(CapabilityMissingError) as caught:
            registry.resolve("facefx")
        self.assertEqual(caught.exception.code, "CAPABILITY_MISSING")

    def test_auto_routing_tries_the_next_registered_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "base.mp4"
            video.write_bytes(b"media-placeholder")
            table_path = root / "execution.json"
            atomic_write_json(table_path, execution_table(video))
            output = root / "output.mp4"
            service = ExecutionService(
                BackendRegistry([RejectBackend(), FakeBackend()])
            )
            with patch.dict(os.environ, {"GQAI_WORKSPACE_ROOT": str(root)}):
                report = service.preflight(table_path, video, output)
            self.assertEqual(report["backend"], "fake")

    def test_job_id_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            service = ExecutionService(BackendRegistry([FakeBackend()]))
            with patch.dict(os.environ, {"GQAI_WORKSPACE_ROOT": directory}):
                with self.assertRaises(InvalidJobIdError):
                    service.job_status("../execution-report.json")

    def test_job_listing_is_not_broken_by_a_corrupt_report(self):
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory))
            job_id = "a" * 32
            job_dir = store.create(job_id)
            (job_dir / "execution-report.json").write_text(
                "not-json",
                encoding="utf-8",
            )
            jobs = store.list()
            self.assertEqual(jobs[0]["job_id"], job_id)
            self.assertEqual(jobs[0]["status"], "corrupt")

    def test_contract_rejects_boolean_project_clock(self):
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "base.mp4"
            video.write_bytes(b"media")
            table = execution_table(video)
            table["project"]["fps"] = True
            with self.assertRaises(ContractError):
                validate_execution_table(table)

    def test_execute_resolves_resources_before_final_renderer_compile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "base.mp4"
            video.write_bytes(b"media-placeholder")
            table = execution_table(video)
            table["effects"] = [{
                "effect_id": "OBJECT_SELECTION_GLOW@1",
                "range": [0, 90],
                "params": {
                    "target": {"type": "first_frame_bbox", "bbox_norm": [0.2, 0.1, 0.4, 0.7]}
                },
            }]
            table_path = root / "execution.json"
            atomic_write_json(table_path, table)
            events = []
            backend = RecordingBackend(events)
            service = ExecutionService(
                BackendRegistry([backend]), RecordingResourceManager(events)
            )
            output = root / "output.mp4"
            with patch.dict(os.environ, {"GQAI_WORKSPACE_ROOT": str(root)}):
                report = service.execute(table_path, video, output, backend="fake")
            self.assertEqual(report["status"], "completed")
            self.assertEqual(events, [
                ("resources.inspect", None),
                ("backend.prepare", None),
                ("resources.ensure", None),
                ("backend.prepare", ".gqai-resources/matte.json"),
            ])


if __name__ == "__main__":
    unittest.main()
