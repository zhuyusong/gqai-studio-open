"""Unified resource interface used before renderer-specific compilation."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any, Protocol

from .contracts import sha256
from .errors import ResourceFailedError, ResourceUnavailableError, WorkspacePathError
from .matte_contract import load_matte_artifact, validate_first_frame_bbox
from .composition_contract import COMPOSITION_EFFECT, composition_needs_matte, validate_composition


MATTE_EFFECT_ID = "OBJECT_SELECTION_GLOW@1"
DEFAULT_MATTE_PROVIDER = "rvm-mobilenetv3-onnx"


class ResourceProvider(Protocol):
    kind: str
    def inspect(self, table: dict[str, Any], video: Path, workspace: Path) -> dict[str, Any]: ...
    def ensure(self, table: dict[str, Any], video: Path, workspace: Path) -> tuple[dict[str, Any], dict[str, Any]]: ...


class MatteResourceProvider:
    """Calls the bundled matte algorithm CLI, never a concrete model API."""

    kind = "matte"

    def __init__(self, cli: Path | None = None) -> None:
        self._configured_cli = cli

    @staticmethod
    def _provider_name() -> str:
        return os.environ.get("GQAI_MATTE_PROVIDER", "").strip() or DEFAULT_MATTE_PROVIDER

    @staticmethod
    def _bundled_python() -> Path:
        algorithms = Path(__file__).resolve().parents[2] / "algorithms" / ".venv"
        return algorithms / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    @classmethod
    def _command(cls, cli: Path, *arguments: str) -> list[str]:
        if cli == cls._bundled_python().resolve():
            return [str(cli), "-m", "gqai_matte.cli", *arguments]
        return [str(cli), *arguments]

    @classmethod
    def _environment(cls, cli: Path) -> dict[str, str] | None:
        if cli != cls._bundled_python().resolve():
            return None
        result = os.environ.copy()
        source = str(Path(__file__).resolve().parents[2] / "algorithms" / "src")
        result["PYTHONPATH"] = os.pathsep.join(filter(None, (source, result.get("PYTHONPATH", ""))))
        return result

    def _cli(self, *, required: bool) -> Path | None:
        candidates = []
        if self._configured_cli:
            candidates.append(self._configured_cli)
        configured = os.environ.get("GQAI_MATTE_CLI", "").strip()
        if configured:
            candidates.append(Path(configured))
        candidates.append(self._bundled_python())
        found = shutil.which("gqai-matte") or shutil.which("gqai-matte.exe")
        if found:
            candidates.append(Path(found))
        for candidate in candidates:
            if candidate.is_file():
                return candidate.resolve()
        if required:
            raise ResourceUnavailableError(
                "OBJECT_SELECTION_GLOW@1 requires the bundled matte algorithm runtime",
                phase="resources",
                details={"environment": "GQAI_MATTE_CLI", "searched": [str(item) for item in candidates]},
            )
        return None

    @staticmethod
    def _requests(table: dict[str, Any]) -> list[tuple[int, dict[str, Any], list[float]]]:
        result = []
        for index, effect in enumerate(table.get("effects", [])):
            if effect.get("effect_id") == COMPOSITION_EFFECT:
                validate_composition(effect.get("params"), effect["range"][1] - effect["range"][0])
            if effect.get("effect_id") != MATTE_EFFECT_ID and not (
                effect.get("effect_id") == COMPOSITION_EFFECT
                and composition_needs_matte(effect.get("params", {}))
            ):
                continue
            params = effect.get("params")
            if not isinstance(params, dict):
                params = {}
            target = params.get("target")
            if not isinstance(target, dict) or target.get("type") != "first_frame_bbox":
                raise ResourceFailedError(
                    "OBJECT_SELECTION_GLOW@1 V0 requires target.type=first_frame_bbox",
                    phase="resources",
                    details={"effect_index": index, "field": "params.target"},
                )
            bbox = validate_first_frame_bbox(target.get("bbox_norm"), f"effects[{index}].params.target.bbox_norm")
            result.append((index, effect, bbox))
        return result

    @staticmethod
    def _manifest_path(workspace: Path, uri: str) -> Path:
        path = (workspace / Path(uri)).resolve()
        try:
            path.relative_to(workspace.resolve())
        except ValueError:
            raise WorkspacePathError(
                "matte artifact URI escapes GQAI workspace",
                phase="resources",
                details={"uri": uri, "path": str(path)},
            ) from None
        return path

    @staticmethod
    def _validate(
        manifest: Path,
        table: dict[str, Any],
        video: Path,
        workspace: Path,
        bbox: list[float],
    ) -> dict[str, Any]:
        project = table["project"]
        return load_matte_artifact(
            manifest,
            workspace=workspace,
            expected_video_sha256=sha256(video),
            expected_width=int(project["width"]),
            expected_height=int(project["height"]),
            expected_fps=int(project["fps"]),
            expected_frame_count=int(project["duration_frames"]),
            expected_bbox_norm=bbox,
        )

    def _cache_manifest(self, table: dict[str, Any], video: Path, workspace: Path, bbox: list[float]) -> Path:
        identity = json.dumps({
            "schema": "aperture-matte-artifact-0.1",
            "provider": self._provider_name(),
            "video_sha256": sha256(video),
            "bbox_norm": bbox,
            "width": table["project"]["width"],
            "height": table["project"]["height"],
            "fps": table["project"]["fps"],
            "frames": table["project"]["duration_frames"],
        }, sort_keys=True, separators=(",", ":"))
        cache_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
        return workspace / ".gqai-resources" / "mattes" / cache_id / "matte.json"

    def _resolved_or_cache_manifest(
        self,
        table: dict[str, Any],
        video: Path,
        workspace: Path,
        effect: dict[str, Any],
        bbox: list[float],
    ) -> Path:
        uri = str(effect.get("params", {}).get("matte_artifact_uri", "")).strip()
        if uri:
            requested = self._manifest_path(workspace, uri)
            if requested.is_file():
                return requested
        return self._cache_manifest(table, video, workspace, bbox)

    def inspect(self, table: dict[str, Any], video: Path, workspace: Path) -> dict[str, Any]:
        requests = self._requests(table)
        if not requests:
            return {"kind": self.kind, "requested": 0, "ready": 0, "pending": 0}
        ready = 0
        pending = 0
        for _, effect, bbox in requests:
            manifest = self._resolved_or_cache_manifest(
                table, video, workspace, effect, bbox
            )
            if manifest.is_file():
                self._validate(manifest, table, video, workspace, bbox)
                ready += 1
            else:
                pending += 1
        cli = self._cli(required=pending > 0)
        if cli and pending:
            completed = subprocess.run(
                self._command(cli, "capabilities"),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                env=self._environment(cli),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if completed.returncode:
                raise ResourceUnavailableError(
                    "gqai-matte capabilities check failed",
                    phase="resources",
                    details={"runtime": str(cli), "stderr": completed.stderr[-2000:]},
                )
            try:
                capabilities = json.loads(completed.stdout)
            except json.JSONDecodeError as exc:
                raise ResourceUnavailableError(
                    "gqai-matte returned invalid capabilities JSON",
                    phase="resources",
                    details={"runtime": str(cli)},
                ) from exc
            if (
                capabilities.get("artifact_schema") != "aperture-matte-artifact-0.1"
                or "first_frame_bbox" not in capabilities.get("target_types", [])
                or capabilities.get("output") != "png_sequence"
            ):
                raise ResourceUnavailableError(
                    "gqai-matte does not provide the required V0 resource contract",
                    phase="resources",
                    details={"runtime": str(cli), "capabilities": capabilities},
                )
        return {
            "kind": self.kind,
            "requested": len(requests),
            "ready": ready,
            "pending": pending,
            "runtime": str(cli) if cli else None,
        }

    def ensure(self, table: dict[str, Any], video: Path, workspace: Path) -> tuple[dict[str, Any], dict[str, Any]]:
        table = deepcopy(table)
        requests = self._requests(table)
        if not requests:
            return table, {"kind": self.kind, "requested": 0, "reused": 0, "generated": 0}
        pending = []
        for index, effect, bbox in requests:
            manifest = self._resolved_or_cache_manifest(
                table, video, workspace, effect, bbox
            )
            if not manifest.is_file():
                pending.append((index, manifest))
        cli = self._cli(required=bool(pending))
        reused = 0
        generated = 0
        for index, effect, bbox in requests:
            params = effect["params"]
            manifest = self._resolved_or_cache_manifest(
                table, video, workspace, effect, bbox
            )
            if manifest.is_file():
                self._validate(manifest, table, video, workspace, bbox)
                reused += 1
            else:
                artifact_dir = manifest.parent
                if artifact_dir.exists():
                    raise ResourceFailedError(
                        "matte artifact directory exists without a valid manifest",
                        phase="resources",
                        details={"path": str(artifact_dir), "effect_index": index},
                    )
                command = self._command(
                    cli, "generate", str(video), str(artifact_dir),
                    "--bbox", *[str(value) for value in bbox],
                    "--provider", self._provider_name(),
                )
                completed = subprocess.run(
                    command,
                    cwd=workspace,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                    env=self._environment(cli),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if completed.returncode or not manifest.is_file():
                    raise ResourceFailedError(
                        "gqai-matte did not produce a matte artifact",
                        phase="resources",
                        details={
                            "runtime": str(cli), "returncode": completed.returncode,
                            "stdout": completed.stdout[-2000:], "stderr": completed.stderr[-2000:],
                            "expected_manifest": str(manifest),
                        },
                    )
                self._validate(manifest, table, video, workspace, bbox)
                generated += 1
            params["matte_artifact_uri"] = manifest.relative_to(workspace).as_posix()
        return table, {
            "kind": self.kind, "requested": len(requests), "reused": reused,
            "generated": generated, "runtime": str(cli) if cli else None,
            "provider": self._provider_name(),
        }


class ResourceManager:
    def __init__(self, providers: list[ResourceProvider] | None = None) -> None:
        self.providers = providers or [MatteResourceProvider()]

    def inspect(self, table: dict[str, Any], video: Path, workspace: Path) -> list[dict[str, Any]]:
        return [provider.inspect(table, video, workspace) for provider in self.providers]

    def ensure(self, table: dict[str, Any], video: Path, workspace: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        result = table
        diagnostics = []
        for provider in self.providers:
            result, provider_diagnostics = provider.ensure(result, video, workspace)
            diagnostics.append(provider_diagnostics)
        return result, diagnostics


DEFAULT_RESOURCE_MANAGER = ResourceManager()
