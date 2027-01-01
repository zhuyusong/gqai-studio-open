"""Unified discovery for prioritized typography effect sources."""

from __future__ import annotations

from typing import Any

from ...errors import CoreError, InvalidCatalogQueryError
from .adapter import INTEGRATIONS, MIMOTYPE_PRESETS
from .backend import query_catalog


def typography_sources(query: str = "", *, limit: int = 12) -> dict[str, Any]:
    """Return Catalog blocks first and local MiMoType presets second."""
    requested = query.strip()
    if len(requested) > 200:
        raise InvalidCatalogQueryError(
            "typography source query is too long",
            phase="catalog",
            details={"query_length": len(requested)},
        )
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
        raise InvalidCatalogQueryError(
            "typography source limit must be an integer from 1 to 50",
            phase="catalog",
            details={"limit": limit},
        )

    catalog_error = None
    try:
        catalog = query_catalog(
            requested or "typography",
            item_type="block",
            limit=limit,
        )
    except CoreError as exc:
        catalog = {"results": [], "diagnostics": {}}
        catalog_error = exc.to_dict()
    catalog_results = [
        {
            **item,
            "source": "hyperframes_catalog",
            "effect_id": "HYPERFRAMES_CATALOG@1",
            "params_template": {"name": item["name"]},
        }
        for item in catalog["results"]
    ]

    needle = requested.casefold()
    mimotype_results = []
    for animation, (title, description) in MIMOTYPE_PRESETS.items():
        searchable = f"{animation} {title} {description}".casefold()
        if needle and needle not in searchable:
            continue
        mimotype_results.append({
            "name": animation,
            "type": "preset",
            "title": title,
            "description": description,
            "source": "mimotype",
            "effect_id": "MIMOTYPE_TEXT@1",
            "params_template": {
                "text": "Your text",
                "animation": animation,
                "duration_ms": 800,
                "stagger_ms": 50,
                "font_size": 64,
                "color": "#c8ff00",
                "position_norm": [0.5, 0.45],
                "loop": False,
            },
        })
        if len(mimotype_results) >= limit:
            break

    return {
        "schema": "gqai-typography-sources-1.0",
        "status": "partial" if catalog_error else "ok",
        "query": requested,
        "sources": [
            {
                "priority": 1,
                "source": "hyperframes_catalog",
                "selection": "preferred",
                "count": len(catalog_results),
                "results": catalog_results,
                "diagnostics": catalog.get("diagnostics", {}),
                **({"error": catalog_error} if catalog_error else {}),
            },
            {
                "priority": 2,
                "source": "mimotype",
                "selection": "fallback_basic_animation",
                "count": len(mimotype_results),
                "results": mimotype_results,
                "provenance": dict(INTEGRATIONS["mimotype"]),
            },
        ],
    }
