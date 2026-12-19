"""The API root, ``GET /``, as DRF's ``DefaultRouter`` served it: a plain Django view.

No DRF import. The responses are DRF's, byte for byte, for every case pinned in
``lncrawler_api/tests/test_api_root.py``. DRF's order is kept: content
negotiation (the ``.json`` suffix or ``?format=``, then ``Accept``), then
authentication (the Ninja ``DrfTokenAuth`` and ``DrfSessionAuth`` callbacks: the
same lookups, messages and CSRF check as the Ninja operations), then the method.

Not reproduced: DRF's browsable HTML page. ``Accept: text/html`` and the ``.api``
suffix are negotiated the way DRF negotiates them (accepted, no 406), but the
body is the JSON of ``Accept: application/json``.
"""

import json
from dataclasses import dataclass
from typing import Any

from django.http import HttpRequest, HttpResponse
from django.utils.http import parse_header_parameters
from django.views.decorators.csrf import csrf_exempt

from api_project.ninja_api import DrfSessionAuth, DrfTokenAuth
from lncrawler_api import api_errors

ALLOW = "GET, HEAD, OPTIONS"

# DRF's renderers in DRF's order: (main type, sub type, format name). The
# browsable page is listed for negotiation only (see the module docstring).
_RENDERERS = (("application", "json", "json"), ("text", "html", "api"))

# DRF's OPTIONS metadata (SimpleMetadata): same keys, same order.
_METADATA: dict[str, Any] = {
    "name": "Api Root",
    "description": "The default basic root view for DefaultRouter",
    "renders": ["application/json", "text/html"],
    "parses": [
        "application/json",
        "application/x-www-form-urlencoded",
        "multipart/form-data",
    ],
}

# DRF's limits on the Accept header (DefaultContentNegotiation).
_MAX_ACCEPT_LENGTH = 8192
_MAX_ACCEPT_TOKENS = 64
_MAX_MEDIA_TYPE_LENGTH = 256

_token_auth = DrfTokenAuth()
_session_auth = DrfSessionAuth()


@dataclass(frozen=True)
class _Media:
    main: str
    sub: str
    params: dict[str, str]

    @property
    def precedence(self) -> int:
        # DRF's _MediaType.precedence: wildcards rank lowest, params highest.
        if self.main == "*":
            return 0
        if self.sub == "*":
            return 1
        if not self.params or list(self.params) == ["q"]:
            return 2
        return 3


def _parse_media(token: str) -> _Media:
    try:
        full_type, params = parse_header_parameters(token)
    except ValueError:  # DRF: an over-long token matches nothing
        full_type, params = "", {}
    main, _, sub = full_type.partition("/")
    return _Media(main, sub, params)


def _accept_tokens(header: str) -> list[str]:
    """DRF's ``get_accept_list``: truncated, empty and over-long tokens skipped."""
    if len(header) > _MAX_ACCEPT_LENGTH:
        cut = header.rfind(",", 0, _MAX_ACCEPT_LENGTH)
        header = header[: cut + 1] if cut != -1 else ""
    tokens: list[str] = []
    for raw in header.split(","):
        token = raw.strip()
        if not token or len(token) > _MAX_MEDIA_TYPE_LENGTH:
            continue
        tokens.append(token)
        if len(tokens) >= _MAX_ACCEPT_TOKENS:
            break
    return tokens


def _indent(accepted: _Media) -> int | None:
    """DRF's ``get_indent``: ``indent=N`` pretty-prints, clamped to 0..8; 0 is compact."""
    try:
        value = max(min(int(accepted.params["indent"]), 8), 0)
    except KeyError, ValueError, TypeError:
        return None
    return value or None


def _negotiate(request: HttpRequest, url_format: str | None) -> int | None:
    """DRF's ``select_renderer``: the indent to render with, or NotFound / NotAcceptable."""
    # ast-grep-ignore: no-manual-request-parsing -- DRF's ?format= override (URL_FORMAT_OVERRIDE), negotiation rather than app input
    fmt = url_format or request.GET.get("format")
    renderers = [r for r in _RENDERERS if not fmt or r[2] == fmt]
    if fmt and not renderers:
        raise api_errors.NotFound()
    accepts = [
        _parse_media(t) for t in _accept_tokens(request.headers.get("accept", "*/*"))
    ]
    # DRF tries the most specific media types first, renderer by renderer.
    for precedence in (3, 2, 1, 0):
        for main, sub, name in renderers:
            for accepted in accepts:
                if accepted.precedence != precedence:
                    continue
                if accepted.main in ("*", main) and accepted.sub in ("*", sub):
                    return _indent(accepted) if name == "json" else None
    raise api_errors.NotAcceptable()


def _dumps(data: object, indent: int | None) -> bytes:
    # DRF's JSONRenderer: compact, unless the Accept header asked for indentation.
    separators = (",", ":") if indent is None else (",", ": ")
    return json.dumps(
        data, indent=indent, ensure_ascii=False, separators=separators
    ).encode()


def _respond(
    body: bytes, status: int, headers: dict[str, str] | None = None
) -> HttpResponse:
    response = HttpResponse(body, status=status, content_type="application/json")
    # DRF sends these on every response of the view, errors included.
    response["Allow"] = ALLOW
    response["Vary"] = "Accept"
    for name, value in (headers or {}).items():
        response[name] = value
    return response


def _error(exc: api_errors.ApiError, indent: int | None) -> HttpResponse:
    return _respond(_dumps(exc.error_body(), indent), exc.status_code, exc.headers())


@csrf_exempt
def api_root(request: HttpRequest, format: str | None = None) -> HttpResponse:
    """``GET /`` (and ``/.json``, ``?format=json``), DRF's ``APIRootView`` behaviour."""
    indent: int | None = None
    try:
        indent = _negotiate(request, format)
        # DRF's authenticators in order: a Token header (invalid -> 401), else the session.
        if (
            _token_auth.authenticate(request, request.headers.get("Authorization"))
            is None
        ):
            _session_auth(request)
        if request.method in ("GET", "HEAD"):
            return _respond(_dumps({}, indent), 200)
        if request.method == "OPTIONS":
            return _respond(_dumps(_METADATA, indent), 200)
        raise api_errors.MethodNotAllowed(request.method or "")
    except api_errors.ApiError as exc:
        return _error(exc, indent)
