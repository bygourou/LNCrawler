"""Shared helpers for the Ninja schemas (and their services).

The ``le`` bound below is the PostgreSQL int4 cap the API has always
enforced on integer inputs; the published schema lists only ``minimum``
for these plain input bodies, so it stays validation-only and is stripped
from the published JSON schema by :func:`_without_maximum`.
"""

from typing import Any

__all__ = ["DRF_INT_MAX", "_without_maximum"]

DRF_INT_MAX = 2147483647


def _without_maximum(schema: dict[str, Any], fields: list[str]) -> dict[str, Any]:
    """Drop a runtime-only ``maximum`` from the published properties.

    The published schema lists only ``minimum`` for these plain input
    bodies (the int4 cap comes from the model field / database), so the
    ``le`` bound stays validation-only and the component shape stays as
    published.
    """
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for name in fields:
            prop = properties.get(name)
            if not isinstance(prop, dict):
                continue
            prop.pop("maximum", None)
            for key in ("anyOf", "allOf"):
                branches = prop.get(key)
                if isinstance(branches, list):
                    for branch in branches:
                        if isinstance(branch, dict):
                            branch.pop("maximum", None)
    return schema
