"""Actual MCP server exposing only frame-table execution tools."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mcp.server.fastmcp import FastMCP

from .capabilities import capabilities
from .backends.hyperframes.backend import query_catalog
from .backends.hyperframes.typography import typography_sources
from .backends.hyperframes.scenes import reference_scenes
from .contracts import load_json, validate_execution_table
from .errors import CoreError
from .davinci import DaVinciService
from .executor import execute, job_status, list_jobs, preflight
from .workspace import resolve_in_workspace


mcp = FastMCP("gqai-core")


@mcp.tool()
def gqai_schedule(source: str, video: str, output: str, render: bool = False,
                  backend: str = "hyperframes",
                  allow_captioned_reference: bool = False) -> dict:
    """Schedule reference text or execute an unchanged table; captioned preview renders require opt-in."""
    from .scheduler import schedule
    def operation() -> dict:
        try:
            return schedule(
                resolve_in_workspace(source, must_exist=True, must_be_file=True),
                resolve_in_workspace(video, must_exist=True, must_be_file=True),
                resolve_in_workspace(output), render=render, backend=backend,
                allow_captioned_reference=allow_captioned_reference)
        except ValueError as exc:
            return {'status': 'failed', 'error': {'code': 'SCHEDULE_INVALID', 'message': str(exc)}}
    return _tool_result(operation)


def _tool_result(operation: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return operation()
    except CoreError as exc:
        return {"status": "failed", "error": exc.to_dict()}
    except Exception:
        return {
            "status": "failed",
            "error": {
                "code": "INTERNAL_ERROR",
                "message": "unexpected gqai-core failure",
            },
        }


@mcp.tool()
def gqai_capabilities() -> dict:
    """Return execution-core and backend capabilities."""
    return capabilities()


@mcp.tool()
def gqai_validate_execution_table(execution_table: str) -> dict:
    """Validate an execution table without changing files."""
    def operation() -> dict[str, Any]:
        path = resolve_in_workspace(
            execution_table,
            must_exist=True,
            must_be_file=True,
        )
        value = validate_execution_table(load_json(path))
        return {
            "status": "valid",
            "schema": value["schema"],
            "effects": len(value.get("effects", [])),
            "subtitles": len(value.get("subtitles", [])),
            "frames": value["project"]["duration_frames"],
        }

    return _tool_result(operation)


@mcp.tool()
def gqai_preflight(
    execution_table: str,
    video: str,
    output: str,
    backend: str = "auto",
) -> dict:
    """Validate inputs, asset hashes, runtime, and backend routing without rendering."""
    return _tool_result(lambda: preflight(
        resolve_in_workspace(execution_table, must_exist=True, must_be_file=True),
        resolve_in_workspace(video, must_exist=True, must_be_file=True),
        resolve_in_workspace(output),
        backend=backend,
    ))


@mcp.tool()
def gqai_execute(
    execution_table: str,
    video: str,
    output: str,
    backend: str = "auto",
) -> dict:
    """Execute a final-frame table against the given prepared video."""
    return _tool_result(lambda: execute(
        resolve_in_workspace(execution_table, must_exist=True, must_be_file=True),
        resolve_in_workspace(video, must_exist=True, must_be_file=True),
        resolve_in_workspace(output),
        backend=backend,
    ))


@mcp.tool()
def gqai_job_status(job_id: str) -> dict:
    """Return the persisted execution report for one workspace job."""
    return _tool_result(lambda: job_status(job_id))


@mcp.tool()
def gqai_list_jobs(limit: int = 20) -> dict:
    """List recent execution jobs in the configured workspace."""
    return _tool_result(lambda: list_jobs(limit=limit))


@mcp.tool()
def gqai_hyperframes_catalog(
    query: str = "",
    item_type: str = "",
    tag: str = "",
    limit: int = 20,
) -> dict:
    """Search available HyperFrames blocks and components without installing them."""
    return _tool_result(lambda: query_catalog(
        query,
        item_type=item_type,
        tag=tag,
        limit=limit,
    ))


@mcp.tool()
def gqai_typography_sources(query: str = "", limit: int = 12) -> dict:
    """Discover text effects with Catalog first and MiMoType as the fallback source."""
    return _tool_result(lambda: typography_sources(query, limit=limit))


@mcp.tool()
def gqai_reference_scenes(
    preset: str = "",
    start_frame: int = 0,
    fps: int = 30,
    subject_asset_uri: str = "",
    font_asset_uri: str = "",
) -> dict:
    """List the three five-second reference scenes or build one effect object."""
    return _tool_result(lambda: reference_scenes(
        preset,
        start_frame=start_frame,
        fps=fps,
        subject_asset_uri=subject_asset_uri,
        font_asset_uri=font_asset_uri,
    ))


@mcp.tool()
def gqai_davinci_preflight(video: str, output: str, lut: str = "", grade: str = "",
                          render_preset: str = "", timeout_seconds: int = 3600) -> dict:
    """Check media and the Resolve connection without creating projects or rendering."""
    return _tool_result(lambda: DaVinciService().preflight(
        video, output, lut=lut, grade=grade, render_preset=render_preset,
        timeout_seconds=timeout_seconds))


@mcp.tool()
def gqai_davinci_grade(video: str, output: str, lut: str = "", grade: str = "",
                      render_preset: str = "", timeout_seconds: int = 3600) -> dict:
    """Apply a CUBE LUT or DRX grade in a new Resolve project and export a verified video."""
    return _tool_result(lambda: DaVinciService().execute(
        video, output, lut=lut, grade=grade, render_preset=render_preset,
        timeout_seconds=timeout_seconds))


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
