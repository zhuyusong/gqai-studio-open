"""Aperture Vision Runtime v1."""

from .contract import SCHEMA, ContractError, validate_tracks
from .runtime import RuntimeConfig, process_video

__all__ = ["SCHEMA", "ContractError", "RuntimeConfig", "process_video", "validate_tracks"]
__version__ = "1.0.0"
