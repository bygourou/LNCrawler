"""Shared pydantic schemas used across Ninja domains.

Components that more than one domain's operations reference (e.g. the
compact user shape, the ``me`` payload) live here so every domain shares
one component definition in the merged OpenAPI schema -- just as the DRF
serializers were shared. Domain-specific schemas stay in
``lncrawler_api.schemas.<domain>``.

No shared component has needed a port yet; the first one to move lands
here.
"""

__all__: list[str] = []
