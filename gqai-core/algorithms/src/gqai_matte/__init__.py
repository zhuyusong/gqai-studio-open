"""Matte artifact producer in the bundled GQAI algorithm layer."""

from .contract import ARTIFACT_SCHEMA, validate_artifact
from .providers import RobustVideoMattingOnnxProvider, fetch_rvm_model
from .runtime import GenerateRequest, generate_matte

__all__ = [
    "ARTIFACT_SCHEMA",
    "GenerateRequest",
    "RobustVideoMattingOnnxProvider",
    "fetch_rvm_model",
    "generate_matte",
    "validate_artifact",
]
__version__ = "0.1.0"
