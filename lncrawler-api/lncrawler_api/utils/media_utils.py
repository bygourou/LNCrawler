from collections.abc import Mapping
from typing import Any, cast
from urllib.parse import quote

from django.conf import settings


def absolute_media_url(
    url: str | None, context: Mapping[str, Any] | None = None
) -> str | None:
    """Turn a stored MEDIA path into an absolute URL for API responses."""
    if not url or url.startswith("http"):
        return url
    request = (context or {}).get("request")
    if request:
        return cast(str, request.build_absolute_uri(url))
    formatted_url = url if url.startswith("/") else f"/{url}"
    return f"{settings.SITE_API_URL}{formatted_url}"


def build_media_url(path: str | None) -> str | None:
    """Absolute, URL-encoded public URL for a stored LNCRAWL media path."""
    if not path:
        return None
    return quote(f"{settings.SITE_API_URL}/{settings.LNCRAWL_URL}{path}", safe=":/")
