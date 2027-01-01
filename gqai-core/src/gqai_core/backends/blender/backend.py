"""Host-side Blender compatibility backend."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from typing import Any

from ...adapter import KIND_MAP, to_blender_plan
from ...errors import RuntimeUnavailableError
from ..base import BackendPreparation, BackendRun


class BlenderCompatibilityBackend:
    name = "blender-compatibility"
    aliases = ("blender", "blender-compatibility")

    def capability(self) -> dict[str, Any]:
        return {
            "status": "compatibility_ready",
            "roles": ["scene3d", "legacy_fx"],
            "effect_ids": sorted(KIND_MAP),
            "supports_overlapping_effects": False,
        }

    def _runtime(self, workspace: Path) -> Path:
        configured = os.environ.get("GQAI_BLENDER", "").strip()
        if configured:
            candidate = Path(configured).resolve()
            if candidate.is_file():
                return candidate
            raise RuntimeUnavailableError(
                "configured Blender runtime does not exist",
                phase="preflight",
                details={"backend": self.name, "path": str(candidate)},
            )

        bundled = workspace / "runtime/blender"
        if bundled.is_dir():
            found = next(bundled.rglob("blender.exe"), None)
            if found:
                return found.resolve()

        found = shutil.which("blender") or shutil.which("blender.exe")
        if found:
            return Path(found).resolve()
        raise RuntimeUnavailableError(
            "Blender compatibility runtime is not configured",
            phase="preflight",
            details={
                "backend": self.name,
                "environment_variable": "GQAI_BLENDER",
                "workspace_search": str(bundled),
            },
        )

    def prepare(
        self,
        table: dict[str, Any],
        video: Path,
        workspace: Path,
    ) -> BackendPreparation:
        plan = to_blender_plan(table, video, workspace)
        runtime = self._runtime(workspace)
        return BackendPreparation(
            backend=self.name,
            plan=plan,
            runtime=runtime,
            diagnostics={
                "runtime": str(runtime),
                "renderer_ir": plan["schema"],
                "effects": len(plan.get("effects", [])),
            },
        )

    def render(
        self,
        preparation: BackendPreparation,
        plan_path: Path,
        staged_output: Path,
        workspace: Path,
    ) -> BackendRun:
        renderer = Path(__file__).resolve().with_name("render_plan.py")
        command = [
            str(preparation.runtime),
            "-b",
            "--factory-startup",
            "-P",
            str(renderer),
            "--",
            str(plan_path),
            "--output",
            str(staged_output),
            "--project-root",
            str(workspace),
        ]
        completed = subprocess.run(
            command,
            cwd=workspace,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        result = BackendRun(
            command=command,
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )
        return result
