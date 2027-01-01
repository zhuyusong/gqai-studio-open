"""Stable errors shared by the CLI, MCP tools, and execution service."""

from __future__ import annotations

from typing import Any


class CoreError(Exception):
    """An expected execution failure with a machine-readable error code."""

    code = "CORE_ERROR"

    def __init__(
        self,
        message: str,
        *,
        phase: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.phase = phase
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        value: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.phase:
            value["phase"] = self.phase
        if self.details:
            value["details"] = self.details
        return value


class ContractError(CoreError, ValueError):
    code = "INVALID_EXECUTION_TABLE"


class WorkspacePathError(CoreError, ValueError):
    code = "WORKSPACE_PATH_INVALID"


class AssetMismatchError(CoreError, ValueError):
    code = "ASSET_HASH_MISMATCH"


class CapabilityMissingError(CoreError, ValueError):
    code = "CAPABILITY_MISSING"


class RuntimeUnavailableError(CoreError, FileNotFoundError):
    code = "RUNTIME_UNAVAILABLE"


class OutputExistsError(CoreError, FileExistsError):
    code = "OUTPUT_EXISTS"


class RenderFailedError(CoreError, RuntimeError):
    code = "RENDER_FAILED"


class InvalidJobIdError(CoreError, ValueError):
    code = "INVALID_JOB_ID"


class JobNotFoundError(CoreError, FileNotFoundError):
    code = "JOB_NOT_FOUND"


class InvalidJobQueryError(CoreError, ValueError):
    code = "INVALID_JOB_QUERY"


class InvalidCatalogQueryError(CoreError, ValueError):
    code = "INVALID_CATALOG_QUERY"


class InvalidMatteArtifactError(CoreError, ValueError):
    code = "INVALID_MATTE_ARTIFACT"


class ResourceUnavailableError(CoreError, FileNotFoundError):
    code = "RESOURCE_UNAVAILABLE"


class ResourceFailedError(CoreError, RuntimeError):
    code = "RESOURCE_FAILED"
