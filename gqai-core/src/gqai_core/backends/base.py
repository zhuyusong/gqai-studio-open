"""Host-side contracts implemented by renderer backends."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class BackendPreparation:
    backend: str
    plan: dict[str, Any]
    runtime: Path
    diagnostics: dict[str, Any]


@dataclass(frozen=True)
class BackendRun:
    command: list[str]
    returncode: int
    stdout: str
    stderr: str


class ExecutionBackend(Protocol):
    name: str
    aliases: tuple[str, ...]

    def capability(self) -> dict[str, Any]: ...

    def prepare(
        self,
        table: dict[str, Any],
        video: Path,
        workspace: Path,
    ) -> BackendPreparation: ...

    def render(
        self,
        preparation: BackendPreparation,
        plan_path: Path,
        staged_output: Path,
        workspace: Path,
    ) -> BackendRun: ...
