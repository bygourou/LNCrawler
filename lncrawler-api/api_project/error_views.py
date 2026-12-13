"""JSON 404/500 for API paths, Django's HTML pages for the rest.

The admin, the SEO pages and the sitemaps serve HTML/XML to browsers and
crawlers, so their errors keep Django's default pages. Everything else is
an API path and gets the ``{"detail": ..., "code": ...}`` contract.
"""

from http import HTTPStatus

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.defaults import page_not_found, server_error


def _is_html_path(path: str) -> bool:
    stripped = path.lstrip("/")
    if stripped.startswith(("admin/", "seo/")):
        return True
    first_segment = stripped.split("/", 1)[0]
    return first_segment == "sitemap.xml" or (
        first_segment.startswith("sitemap-") and first_segment.endswith(".xml")
    )


def handler404(request: HttpRequest, exception: Exception) -> HttpResponse:
    if _is_html_path(request.path):
        return page_not_found(request, exception)
    return JsonResponse(
        {"detail": "Not found.", "code": "not_found"},
        status=int(HTTPStatus.NOT_FOUND),
    )


def handler500(request: HttpRequest) -> HttpResponse:
    if _is_html_path(request.path):
        return server_error(request)
    return JsonResponse(
        {"detail": "Server error.", "code": "server_error"},
        status=int(HTTPStatus.INTERNAL_SERVER_ERROR),
    )
