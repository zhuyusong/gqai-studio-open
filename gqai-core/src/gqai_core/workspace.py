from __future__ import annotations

import os
from pathlib import Path

from .errors import WorkspacePathError


def workspace_root() -> Path:
    return Path(os.environ.get("GQAI_WORKSPACE_ROOT", Path.cwd())).resolve()


def resolve_in_workspace(
    value: str | Path,
    *,
    must_exist: bool = False,
    must_be_file: bool = False,
) -> Path:
    root = workspace_root()
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = root / candidate
    candidate = candidate.resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        raise WorkspacePathError(
            "path escapes GQAI workspace",
            phase="preflight",
            details={"path": str(candidate), "workspace": str(root)},
        ) from None
    if must_exist and not candidate.exists():
        raise WorkspacePathError(
            "workspace path does not exist",
            phase="preflight",
            details={"path": str(candidate)},
        )
    if must_be_file and not candidate.is_file():
        raise WorkspacePathError(
            "workspace path is not a file",
            phase="preflight",
            details={"path": str(candidate)},
        )
    return candidate
