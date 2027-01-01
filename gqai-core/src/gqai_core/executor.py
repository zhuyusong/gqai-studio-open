"""Validated, routed execution used by both CLI and MCP tools."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
import time
import uuid
from typing import Any

from .backends.base import BackendPreparation, ExecutionBackend
from .backends.registry import BackendRegistry, DEFAULT_REGISTRY
from .contracts import atomic_write_json, load_json, validate_execution_table
from .errors import (
    CapabilityMissingError,
    ContractError,
    CoreError,
    OutputExistsError,
    RenderFailedError,
    RuntimeUnavailableError,
    WorkspacePathError,
)
from .jobs import JobStore
from .resources import DEFAULT_RESOURCE_MANAGER, ResourceManager
from .workspace import workspace_root


_ALPHA_OUTPUT_EXTENSIONS = {".mov", ".webm"}


def _alpha_output_requested(table: dict[str, Any]) -> bool:
    return any(
        effect.get("effect_id") == "OBJECT_SELECTION_GLOW@1"
        and effect.get("params", {}).get("background_mode") == "transparent"
        for effect in table.get("effects", [])
    )


@dataclass(frozen=True)
class PreparedExecution:
    workspace: Path
    table_path: Path
    video_path: Path
    output_path: Path
    table: dict[str, Any]
    backend: ExecutionBackend
    backend_preparation: BackendPreparation
    resource_diagnostics: list[dict[str, Any]]

    def alpha_output_requested(self) -> bool:
        return _alpha_output_requested(self.table)

    def _base_video_sha256(self) -> str:
        assets = self.backend_preparation.plan["assets"]
        video = assets.get("base_video") or assets.get("speaker")
        if not isinstance(video, dict) or not video.get("sha256"):
            raise RenderFailedError(
                "backend IR does not identify its base video",
                phase="preflight",
                details={"backend": self.backend_preparation.backend},
            )
        return str(video["sha256"])

    def public_report(self) -> dict[str, Any]:
        return {
            "schema": "gqai-preflight-report-1.0",
            "status": "ready",
            "backend": self.backend_preparation.backend,
            "execution_table": str(self.table_path),
            "base_video": str(self.video_path),
            "base_video_sha256": self._base_video_sha256(),
            "output": str(self.output_path),
            "output_format": self.output_path.suffix.lower().lstrip(".") or "mp4",
            "alpha_output": self.alpha_output_requested(),
            "effects": len(self.table.get("effects", [])),
            "subtitles": len(self.table.get("subtitles", [])),
            "frames": int(self.table["project"]["duration_frames"]),
            "diagnostics": self.backend_preparation.diagnostics,
            "resources": self.resource_diagnostics,
        }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _inside_workspace(path: Path, root: Path, *, label: str) -> Path:
    candidate = path.resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        raise WorkspacePathError(
            f"{label} escapes GQAI workspace",
            phase="preflight",
            details={"path": str(candidate), "workspace": str(root)},
        ) from None
    return candidate


class ExecutionService:
    """Prepare and execute frame tables through registered backends."""

    def __init__(
        self,
        registry: BackendRegistry | None = None,
        resource_manager: ResourceManager | None = None,
    ) -> None:
        self.registry = registry or DEFAULT_REGISTRY
        self.resource_manager = resource_manager or DEFAULT_RESOURCE_MANAGER

    def _select_backend(
        self,
        table: dict[str, Any],
        video_path: Path,
        root: Path,
        requested: str,
    ) -> tuple[ExecutionBackend, BackendPreparation]:
        candidates = self.registry.candidates(requested)
        automatic = (requested or "auto").strip().lower() == "auto"
        rejections: list[CoreError] = []
        for candidate in candidates:
            try:
                return candidate, candidate.prepare(table, video_path, root)
            except (CapabilityMissingError, RuntimeUnavailableError) as exc:
                if not automatic:
                    raise
                rejections.append(exc)
        if len(rejections) == 1:
            raise rejections[0]
        raise CapabilityMissingError(
            "no registered backend accepted the execution table",
            phase="routing",
            details={
                "candidates": [candidate.name for candidate in candidates],
                "rejections": [error.to_dict() for error in rejections],
            },
        )

    def prepare(
        self,
        table_path: Path,
        video_path: Path,
        output_path: Path,
        *,
        backend: str = "auto",
    ) -> PreparedExecution:
        root = workspace_root()
        table_path = _inside_workspace(table_path, root, label="execution table")
        video_path = _inside_workspace(video_path, root, label="base video")
        output_path = _inside_workspace(output_path, root, label="output")

        if not table_path.is_file():
            raise WorkspacePathError(
                "execution table is not a file",
                phase="preflight",
                details={"path": str(table_path)},
            )
        if not video_path.is_file():
            raise WorkspacePathError(
                "base video is not a file",
                phase="preflight",
                details={"path": str(video_path)},
            )
        if output_path.exists():
            raise OutputExistsError(
                "output path already exists",
                phase="preflight",
                details={"path": str(output_path)},
            )
        if output_path in {table_path, video_path}:
            raise WorkspacePathError(
                "output path must differ from all inputs",
                phase="preflight",
                details={"path": str(output_path)},
            )

        table = validate_execution_table(load_json(table_path))
        if (_alpha_output_requested(table)
                and output_path.suffix.lower() not in _ALPHA_OUTPUT_EXTENSIONS):
            raise ContractError(
                "transparent background output requires a .mov or .webm path",
                phase="preflight",
                details={
                    "path": str(output_path),
                    "supported_extensions": sorted(_ALPHA_OUTPUT_EXTENSIONS),
                    "recommended_extension": ".mov",
                },
            )
        resource_diagnostics = self.resource_manager.inspect(
            table, video_path, root
        )
        selected, preparation = self._select_backend(
            table,
            video_path,
            root,
            backend,
        )
        return PreparedExecution(
            workspace=root,
            table_path=table_path,
            video_path=video_path,
            output_path=output_path,
            table=table,
            backend=selected,
            backend_preparation=preparation,
            resource_diagnostics=resource_diagnostics,
        )

    def preflight(
        self,
        table_path: Path,
        video_path: Path,
        output_path: Path,
        *,
        backend: str = "auto",
    ) -> dict[str, Any]:
        return self.prepare(
            table_path,
            video_path,
            output_path,
            backend=backend,
        ).public_report()

    def execute(
        self,
        table_path: Path,
        video_path: Path,
        output_path: Path,
        *,
        backend: str = "auto",
    ) -> dict[str, Any]:
        prepared = self.prepare(
            table_path,
            video_path,
            output_path,
            backend=backend,
        )
        materialized_table, resource_diagnostics = self.resource_manager.ensure(
            prepared.table,
            prepared.video_path,
            prepared.workspace,
        )
        if materialized_table != prepared.table:
            backend_preparation = prepared.backend.prepare(
                materialized_table,
                prepared.video_path,
                prepared.workspace,
            )
            prepared = replace(
                prepared,
                table=materialized_table,
                backend_preparation=backend_preparation,
                resource_diagnostics=resource_diagnostics,
            )
        else:
            prepared = replace(
                prepared,
                resource_diagnostics=resource_diagnostics,
            )
        output_path = prepared.output_path
        output_path.parent.mkdir(parents=True, exist_ok=True)
        job_id = uuid.uuid4().hex
        job_dir = JobStore(prepared.workspace).create(job_id)
        plan_path = job_dir / "renderer-plan.json"
        staged_suffix = (
            output_path.suffix.lower()
            if output_path.suffix.lower() in _ALPHA_OUTPUT_EXTENSIONS
            else ".mp4"
        )
        staged_output = job_dir / f"rendered{staged_suffix}"
        report_path = job_dir / "execution-report.json"
        log_path = job_dir / "renderer.log"
        started = time.monotonic()

        atomic_write_json(plan_path, prepared.backend_preparation.plan)
        request = {
            "schema": "gqai-execution-request-1.0",
            "job_id": job_id,
            "created_at": _utc_now(),
            "backend": prepared.backend_preparation.backend,
            "execution_table": str(prepared.table_path),
            "base_video": str(prepared.video_path),
            "base_video_sha256": prepared._base_video_sha256(),
            "output": str(output_path),
            "output_format": staged_suffix.lstrip("."),
            "alpha_output": prepared.alpha_output_requested(),
            "resources": prepared.resource_diagnostics,
        }
        atomic_write_json(job_dir / "request.json", request)
        running_report = {
            **request,
            "schema": "gqai-execution-report-1.0",
            "status": "rendering",
            "artifacts_directory": str(job_dir),
        }
        atomic_write_json(report_path, running_report)

        try:
            run = prepared.backend.render(
                prepared.backend_preparation,
                plan_path,
                staged_output,
                prepared.workspace,
            )
            log_path.write_text(
                run.stdout + "\n" + run.stderr,
                encoding="utf-8",
            )
            if (run.returncode != 0 or not staged_output.is_file()
                    or staged_output.stat().st_size == 0):
                raise RenderFailedError(
                    "renderer did not produce a valid staged output",
                    phase="rendering",
                    details={
                        "backend": prepared.backend_preparation.backend,
                        "returncode": run.returncode,
                        "renderer_log": str(log_path),
                    },
                )
            if output_path.exists():
                raise OutputExistsError(
                    "output path was created while the job was rendering",
                    phase="finalizing",
                    details={"path": str(output_path)},
                )
            staged_output.replace(output_path)
        except Exception as exc:
            error = exc if isinstance(exc, CoreError) else RenderFailedError(
                "execution backend failed unexpectedly",
                phase="rendering",
                details={"reason": str(exc)},
            )
            error.details.setdefault("artifacts_directory", str(job_dir))
            failed_report = {
                **running_report,
                "status": "failed",
                "finished_at": _utc_now(),
                "elapsed_seconds": round(time.monotonic() - started, 3),
                "error": error.to_dict(),
            }
            atomic_write_json(report_path, failed_report)
            if error is exc:
                raise
            raise error from exc

        report = {
            **running_report,
            "status": "completed",
            "finished_at": _utc_now(),
            "effects": len(prepared.table.get("effects", [])),
            "subtitles": len(prepared.table.get("subtitles", [])),
            "frames": int(prepared.table["project"]["duration_frames"]),
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }
        atomic_write_json(report_path, report)
        atomic_write_json(output_path.with_suffix(".execution-report.json"), report)
        return report

    def job_status(self, job_id: str) -> dict[str, Any]:
        return JobStore(workspace_root()).read(job_id)

    def list_jobs(self, *, limit: int = 20) -> dict[str, Any]:
        jobs = JobStore(workspace_root()).list(limit=limit)
        return {
            "schema": "gqai-job-list-1.0",
            "status": "ok",
            "count": len(jobs),
            "jobs": jobs,
        }


DEFAULT_SERVICE = ExecutionService()


def preflight(
    table_path: Path,
    video_path: Path,
    output_path: Path,
    *,
    backend: str = "auto",
) -> dict[str, Any]:
    return DEFAULT_SERVICE.preflight(
        table_path,
        video_path,
        output_path,
        backend=backend,
    )


def execute(
    table_path: Path,
    video_path: Path,
    output_path: Path,
    *,
    backend: str = "auto",
) -> dict[str, Any]:
    return DEFAULT_SERVICE.execute(
        table_path,
        video_path,
        output_path,
        backend=backend,
    )


def job_status(job_id: str) -> dict[str, Any]:
    return DEFAULT_SERVICE.job_status(job_id)


def list_jobs(*, limit: int = 20) -> dict[str, Any]:
    return DEFAULT_SERVICE.list_jobs(limit=limit)
