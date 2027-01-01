from __future__ import annotations

from .backends.registry import DEFAULT_REGISTRY
from .davinci import davinci_capabilities


def capabilities() -> dict:
    return {
        "core": {
            "mcp": "ready",
            "execution_table": "gqai-execution-table-1.0",
            "execution_report": "gqai-execution-report-1.0",
            "frame_contract": "zero-based half-open [start, end)",
            "routing": "explicit-or-auto",
            "tools": [
                "gqai_capabilities",
                "gqai_validate_execution_table",
                "gqai_preflight",
                "gqai_execute",
                "gqai_schedule",
                "gqai_job_status",
                "gqai_list_jobs",
                "gqai_hyperframes_catalog",
                "gqai_typography_sources",
                "gqai_reference_scenes",
                "gqai_davinci_preflight",
                "gqai_davinci_grade",
            ],
        },
        "backends": DEFAULT_REGISTRY.capabilities(),
        "color_finishing": davinci_capabilities(),
    }


CAPABILITIES = capabilities()
