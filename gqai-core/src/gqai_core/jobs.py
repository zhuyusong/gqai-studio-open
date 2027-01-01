"""Persistent execution-job storage inside the configured workspace."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from .contracts import load_json
from .errors import (
    InvalidJobIdError,
    InvalidJobQueryError,
    JobNotFoundError,
    WorkspacePathError,
)


_JOB_ID = re.compile(r"^[0-9a-f]{32}$")


class JobStore:
    """Store job artifacts under one discoverable workspace-owned directory."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace.resolve()
        self.root = (self.workspace / ".gqai-core" / "jobs").resolve()
        try:
            self.root.relative_to(self.workspace)
        except ValueError:
            raise WorkspacePathError(
                "job store escapes GQAI workspace",
                phase="job_lookup",
                details={
                    "path": str(self.root),
                    "workspace": str(self.workspace),
                },
            ) from None

    @staticmethod
    def validate_job_id(job_id: str) -> str:
        value = str(job_id).strip().lower()
        if not _JOB_ID.fullmatch(value):
            raise InvalidJobIdError(
                "job_id must be a 32-character hexadecimal value",
                phase="job_lookup",
                details={"job_id": str(job_id)},
            )
        return value

    def _report_path(self, job_id: str) -> Path:
        report_path = (self.root / job_id / "execution-report.json").resolve()
        try:
            report_path.relative_to(self.root)
        except ValueError:
            raise WorkspacePathError(
                "job report escapes the workspace job store",
                phase="job_lookup",
                details={"job_id": job_id, "path": str(report_path)},
            ) from None
        return report_path

    def create(self, job_id: str) -> Path:
        value = self.validate_job_id(job_id)
        job_dir = self.root / value
        job_dir.mkdir(parents=True, exist_ok=False)
        return job_dir

    def read(self, job_id: str) -> dict[str, Any]:
        value = self.validate_job_id(job_id)
        report_path = self._report_path(value)
        if not report_path.is_file():
            raise JobNotFoundError(
                "execution job was not found in this workspace",
                phase="job_lookup",
                details={"job_id": value},
            )
        return load_json(report_path)

    def list(self, *, limit: int = 20) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise InvalidJobQueryError(
                "job list limit must be an integer between 1 and 100",
                phase="job_lookup",
                details={"limit": limit},
            )
        if not self.root.is_dir():
            return []
        reports = []
        for candidate in self.root.glob("*/execution-report.json"):
            job_id = candidate.parent.name
            if not _JOB_ID.fullmatch(job_id):
                continue
            try:
                report_path = self._report_path(job_id)
            except WorkspacePathError:
                continue
            if report_path.is_file():
                reports.append(report_path)
        reports.sort(key=lambda path: path.stat().st_mtime_ns, reverse=True)
        values = []
        for report_path in reports[:limit]:
            try:
                report = load_json(report_path)
            except Exception as exc:
                values.append({
                    "job_id": report_path.parent.name,
                    "status": "corrupt",
                    "error": {"code": "JOB_REPORT_INVALID", "message": str(exc)},
                })
                continue
            values.append({
                key: report[key]
                for key in (
                    "job_id",
                    "status",
                    "backend",
                    "created_at",
                    "finished_at",
                    "output",
                )
                if key in report
            })
        return values
