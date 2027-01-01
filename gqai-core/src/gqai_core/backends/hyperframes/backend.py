"""Host-side HyperFrames execution backend."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any

from ...errors import CoreError, InvalidCatalogQueryError, RenderFailedError, RuntimeUnavailableError
from ...image_pipeline import BLEND_MODES, NODE_FIELDS, UNBOUND_FILTERS, filter_catalog
from ..base import BackendPreparation, BackendRun
from .adapter import EFFECT_ROUTES, INTEGRATIONS, to_hyperframes_plan
from .project import build_project


_NODE_VERSION = re.compile(r"^v?(\d+)(?:\.\d+){0,2}$")


def query_catalog(
    query: str = "",
    *,
    item_type: str = "",
    tag: str = "",
    limit: int = 20,
) -> dict[str, Any]:
    """Search the official HyperFrames Catalog with constrained arguments."""
    query = query.strip()
    item_type = item_type.strip().lower()
    tag = tag.strip()
    if item_type not in {"", "block", "component"}:
        raise InvalidCatalogQueryError(
            "catalog item_type must be block, component, or empty",
            phase="catalog",
            details={"item_type": item_type},
        )
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise InvalidCatalogQueryError(
            "catalog limit must be an integer from 1 to 100",
            phase="catalog",
            details={"limit": limit},
        )
    if len(query) > 200 or len(tag) > 80:
        raise InvalidCatalogQueryError(
            "catalog query or tag is too long",
            phase="catalog",
            details={"query_length": len(query), "tag_length": len(tag)},
        )

    backend = HyperFramesBackend()
    runtime_root = backend._runtime_root()
    backend._manifest(runtime_root)
    backend._node()
    cli = backend._cli(runtime_root)
    command = [str(cli), "catalog", "--json"]
    if query:
        command.extend(["--query", query])
    if item_type:
        command.extend(["--type", item_type])
    if tag:
        command.extend(["--tag", tag])
    completed = subprocess.run(
        command,
        cwd=runtime_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode:
        raise RenderFailedError(
            "HyperFrames Catalog query failed",
            phase="catalog",
            details={"returncode": completed.returncode, "stderr": completed.stderr[-2000:]},
        )
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RenderFailedError(
            "HyperFrames Catalog returned invalid JSON",
            phase="catalog",
            details={"stdout": completed.stdout[-2000:]},
        ) from exc
    if isinstance(result, list):
        results = result
        metadata: dict[str, Any] = {}
    elif isinstance(result, dict) and isinstance(result.get("results"), list):
        results = result["results"]
        metadata = {key: value for key, value in result.items() if key != "results"}
    else:
        raise RenderFailedError(
            "HyperFrames Catalog returned an unsupported response",
            phase="catalog",
            details={"response_type": type(result).__name__},
        )
    return {
        "schema": "gqai-hyperframes-catalog-1.0",
        "status": "ok",
        "count": min(len(results), limit),
        "results": results[:limit],
        "catalog": metadata,
        "diagnostics": {"warnings": completed.stderr.strip()},
    }


class HyperFramesBackend:
    """Primary first-generation executor for talking-head precision edits."""

    name = "hyperframes"
    aliases = ("hyperframes", "hf")

    @staticmethod
    def _runtime_root() -> Path:
        configured = os.environ.get("GQAI_HYPERFRAMES_RUNTIME", "").strip()
        if configured:
            root = Path(configured).resolve()
        else:
            root = Path(__file__).resolve().parent / "runtime"
        if not root.is_dir():
            raise RuntimeUnavailableError(
                "HyperFrames runtime directory does not exist",
                phase="preflight",
                details={"backend": "hyperframes", "path": str(root)},
            )
        return root

    @staticmethod
    def _node() -> tuple[Path, str]:
        import shutil

        found = shutil.which("node") or shutil.which("node.exe")
        if not found:
            raise RuntimeUnavailableError(
                "Node.js 22 or newer is required by HyperFrames",
                phase="preflight",
                details={"backend": "hyperframes", "minimum_node_major": 22},
            )
        node = Path(found).resolve()
        completed = subprocess.run(
            [str(node), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        version = completed.stdout.strip()
        match = _NODE_VERSION.fullmatch(version)
        if completed.returncode or not match or int(match.group(1)) < 22:
            raise RuntimeUnavailableError(
                "Node.js 22 or newer is required by HyperFrames",
                phase="preflight",
                details={
                    "backend": "hyperframes",
                    "runtime": str(node),
                    "detected_version": version or "unknown",
                    "minimum_node_major": 22,
                },
            )
        return node, version

    @staticmethod
    def _media_tools() -> dict[str, str]:
        import shutil

        tools: dict[str, str] = {}
        missing = []
        for name in ("ffmpeg", "ffprobe"):
            found = shutil.which(name) or shutil.which(f"{name}.exe")
            if found:
                tools[name] = str(Path(found).resolve())
            else:
                missing.append(name)
        if missing:
            raise RuntimeUnavailableError(
                "HyperFrames requires FFmpeg and ffprobe on PATH",
                phase="preflight",
                details={"backend": "hyperframes", "missing": missing},
            )
        return tools

    @staticmethod
    def _cli(runtime_root: Path) -> Path:
        name = "hyperframes.cmd" if os.name == "nt" else "hyperframes"
        cli = runtime_root / "node_modules" / ".bin" / name
        if not cli.is_file():
            raise RuntimeUnavailableError(
                "HyperFrames dependencies are not installed; run npm ci in the runtime directory",
                phase="preflight",
                details={
                    "backend": "hyperframes",
                    "runtime_root": str(runtime_root),
                    "missing": str(cli),
                },
            )
        return cli.resolve()

    @staticmethod
    def _manifest(runtime_root: Path) -> dict[str, Any]:
        path = runtime_root / "package.json"
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeUnavailableError(
                "HyperFrames runtime manifest is unreadable",
                phase="preflight",
                details={"path": str(path), "reason": str(exc)},
            ) from exc
        dependencies = manifest.get("dependencies")
        if not isinstance(dependencies, dict):
            raise RuntimeUnavailableError(
                "HyperFrames runtime manifest has no dependency lock",
                phase="preflight",
                details={"path": str(path)},
            )
        mismatches = {
            value["package"]: {
                "expected": value["version"],
                "declared": dependencies.get(value["package"]),
            }
            for value in INTEGRATIONS.values()
            if "package" in value
            and dependencies.get(value["package"]) != value["version"]
        }
        if mismatches:
            raise RuntimeUnavailableError(
                "HyperFrames runtime dependency versions do not match the adapter",
                phase="preflight",
                details={"path": str(path), "mismatches": mismatches},
            )
        return manifest

    def capability(self) -> dict[str, Any]:
        pipeline: dict[str, Any] = {
            "effect_id": "IMAGE_PIPELINE@1",
            "composition_layer_type": "pipeline",
            "node_ops": sorted(NODE_FIELDS),
            "max_nodes": 64,
            "filter_catalog_status": "unavailable",
            "filters": {},
            "excluded_filters": dict(UNBOUND_FILTERS),
            "parameter_curves": {"scalar": True, "numeric_vectors": True,
                                 "easings": ["linear", "smooth", "ease_out_cubic", "hold"],
                                 "clock": "effect-local frames"},
            "source_modes": ["project", "effect"],
            "source_start_frame": "non-negative integer offset",
            "real_multi_input_transitions": True,
            "mask_channels": ["luma", "alpha"],
            "mask_invert": True,
            "blend_modes": sorted(BLEND_MODES),
            "legacy_pixi_fields": ["source", "source_mode", "source_start_frame", "keyframes",
                                   "mask_source", "mask_source_mode", "mask_source_start_frame",
                                   "mask_channel", "mask_invert"],
            "legacy_transition_fields": ["from_source", "to_source", "from_source_mode", "to_source_mode",
                                         "from_source_start_frame", "to_source_start_frame",
                                         "transition_params", "keyframes"],
            "validation": "installed class discovery; preflight and render validate actual runtime/options",
            "diagnostics": [],
        }
        try:
            pipeline["filters"] = filter_catalog(self._runtime_root())
            pipeline["filter_catalog_status"] = "available"
        except CoreError as exc:
            # Capability queries and service imports must survive missing optional
            # node_modules while explaining why filter discovery is incomplete.
            pipeline["diagnostics"].append(exc.to_dict())
        return {
            "status": "primary_ready",
            "roles": [
                "talking_head",
                "captions",
                "typography",
                "animation",
                "2d_fx",
                "transitions",
                "tracked_2d_fx",
            ],
            "effect_ids": sorted(EFFECT_ROUTES),
            "integrations": dict(INTEGRATIONS),
            "image_pipeline": pipeline,
            "supports_overlapping_effects": True,
            "supports_sfx_events": False,
            "output_formats": ["mp4", "mov", "webm"],
            "alpha_output_formats": ["mov", "webm"],
        }

    def prepare(
        self,
        table: dict[str, Any],
        video: Path,
        workspace: Path,
    ) -> BackendPreparation:
        runtime_root = self._runtime_root()
        self._manifest(runtime_root)
        _, node_version = self._node()
        media_tools = self._media_tools()
        cli = self._cli(runtime_root)
        plan = to_hyperframes_plan(table, video, workspace, runtime_root)
        return BackendPreparation(
            backend=self.name,
            plan=plan,
            runtime=cli,
            diagnostics={
                "runtime": str(cli),
                "runtime_root": str(runtime_root),
                "node": node_version,
                "media_tools": media_tools,
                "renderer_ir": plan["schema"],
                "effects": len(plan.get("effects", [])),
                "integrations": dict(INTEGRATIONS),
            },
        )

    def render(
        self,
        preparation: BackendPreparation,
        plan_path: Path,
        staged_output: Path,
        workspace: Path,
    ) -> BackendRun:
        runtime_root = Path(preparation.diagnostics["runtime_root"])
        project_dir = plan_path.parent / "hyperframes-project"
        project = build_project(
            preparation.plan,
            project_dir,
            workspace,
            runtime_root,
            preparation.runtime,
        )
        lint_command = [
            str(preparation.runtime),
            "lint",
            str(project_dir),
            "--json",
        ]
        lint = subprocess.run(
            lint_command,
            cwd=runtime_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        catalog_log = str(project.get("catalog_log", ""))
        if lint.returncode:
            return BackendRun(
                command=lint_command,
                returncode=lint.returncode,
                stdout=lint.stdout,
                stderr="\n".join(value for value in (catalog_log, lint.stderr) if value),
            )

        render_command = [
            str(preparation.runtime),
            "render",
            str(project_dir),
            "--output",
            str(staged_output),
            "--format",
            {".mov": "mov", ".webm": "webm"}.get(staged_output.suffix.lower(), "mp4"),
            "--fps",
            str(preparation.plan["project"]["fps"]),
            "--workers",
            "1",
            "--quality",
            "looks",
            "--strict",
        ]
        render_temp = plan_path.parent / "render-temp"
        render_temp.mkdir(exist_ok=True)
        render_env = dict(os.environ, TEMP=str(render_temp), TMP=str(render_temp), TMPDIR=str(render_temp))
        rendered = subprocess.run(
            render_command,
            cwd=runtime_root,
            env=render_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return BackendRun(
            command=render_command,
            returncode=rendered.returncode,
            stdout="\n".join(
                value for value in ("[hyperframes lint]", lint.stdout, "[hyperframes render]", rendered.stdout)
                if value
            ),
            stderr="\n".join(value for value in (catalog_log, lint.stderr, rendered.stderr) if value),
        )
