"""Backend registry and deterministic execution routing."""

from __future__ import annotations

from typing import Any, Iterable

from ..errors import CapabilityMissingError
from .base import ExecutionBackend
from .blender.backend import BlenderCompatibilityBackend
from .hyperframes.backend import HyperFramesBackend
from .remotion.backend import RemotionBackend


PENDING_BACKENDS: dict[str, dict[str, Any]] = {
    "canvas2d": {"status": "adapter_pending", "roles": ["2d_fx"]},
    "webgl": {"status": "adapter_pending", "roles": ["shader", "warp"]},
    "facefx": {"status": "adapter_pending", "roles": ["tracked_local_fx"]},
}


class BackendRegistry:
    def __init__(self, backends: Iterable[ExecutionBackend] | None = None) -> None:
        self._backends = tuple(
            (HyperFramesBackend(), BlenderCompatibilityBackend(), RemotionBackend())
            if backends is None else backends
        )
        self._aliases = {
            alias.lower(): backend
            for backend in self._backends
            for alias in backend.aliases
        }

    @property
    def active(self) -> tuple[ExecutionBackend, ...]:
        return self._backends

    def candidates(self, requested: str = "auto") -> tuple[ExecutionBackend, ...]:
        name = (requested or "auto").strip().lower()
        if name == "auto":
            if self._backends:
                return self._backends
            raise CapabilityMissingError(
                "no executable backend is registered",
                phase="routing",
            )
        return (self.resolve(name),)

    def resolve(self, requested: str = "auto") -> ExecutionBackend:
        name = (requested or "auto").strip().lower()
        if name == "auto":
            return self.candidates(name)[0]
        backend = self._aliases.get(name)
        if backend:
            return backend
        if name in PENDING_BACKENDS:
            raise CapabilityMissingError(
                f"backend adapter {name} is not implemented",
                phase="routing",
                details={"backend": name, **PENDING_BACKENDS[name]},
            )
        raise CapabilityMissingError(
            f"unknown execution backend {requested}",
            phase="routing",
            details={
                "backend": requested,
                "available": [backend.name for backend in self._backends],
                "pending": sorted(PENDING_BACKENDS),
            },
        )

    def capabilities(self) -> dict[str, dict[str, Any]]:
        values: dict[str, dict[str, Any]] = {}
        for backend in self._backends:
            key = "blender" if backend.name == "blender-compatibility" else backend.name
            values[key] = backend.capability()
        values.update(
            (name, dict(value)) for name, value in PENDING_BACKENDS.items()
        )
        values["ffmpeg"] = {
            "status": "owned_by_gqai_roughcut",
            "roles": ["media", "audio", "encode"],
        }
        return values


DEFAULT_REGISTRY = BackendRegistry()
