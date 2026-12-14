"""Browser error reporting (POST /report-error/) as a Django Ninja operation.

Ported from DRF (``views/errors_views.report_error``): the GitHub token
never reaches the browser, the frontend POSTs here and the backend
raises the issue through the shared logging handler. The operation is
fully public (``auth=None``, no CSRF) so the reporter works before
login, exactly as the DRF view's ``authentication_classes([])`` did.

The view function deliberately has no docstring: the DRF original had
none, so spectacular emitted no ``description`` for the operation and
adding one would churn the generated client. ``openapi_extra``
likewise restores spectacular's ``security: [{}]`` for an
unauthenticated operation, which Ninja omits for ``auth=None``. The
payload is optional (``Body(default_factory=...)``) so an empty body
still files the generic report, as it did under DRF, and the
operation keeps a not-required request body.
"""

import logging
import re
from typing import Annotated

from django.http import HttpRequest
from ninja import Body, Router
from rest_framework.exceptions import Throttled

from api_project.github_issues import fingerprint
from api_project.redaction import redact
from lncrawler_api.schemas.report_error import ReportErrorInputRequest
from lncrawler_api.services.rate_limit import hit_fixed_window
from lncrawler_api.utils import get_client_ip
from lncrawler_api.utils.bot_detection import is_bot_request

# ast-grep-ignore: logger-name -- browser-reported errors channel
logger = logging.getLogger("frontend")

router = Router()

_RATE_LIMIT = 30  # requests per IP per fixed window
_RATE_WINDOW = 3600  # seconds; aligned buckets, see services/rate_limit.py

# Not actionable by us: browser-extension injections, cross-origin scripts with
# no usable detail, and transient network/asset failures. Kept in sync with the
# client filter in lncrawler-frontend/src/services/errorReporter.ts; this server
# copy is authoritative so cached clients cannot keep opening issues.
_IGNORABLE = re.compile(
    r"window\.ethereum"
    r"|__firefox__"
    r"|^Script error\.?$"
    r"|dynamically imported module"
    r"|Importing a module script failed"
    r"|Unable to preload CSS"
    r"|^Failed to fetch$"
    r"|NetworkError when attempting to fetch resource"
    r"|^Load failed$"
    r"|Firefox can't establish a connection"
    r"|ResizeObserver loop"
    # DOM-node NotFoundError raised while React unmounts nodes the browser
    # (translation/reader extensions) already removed or moved. Same bug on
    # unmount (removeChild) and on insert (insertBefore), two browsers.
    r"|The node to be removed is not a child of this node"
    r"|The node before which the new node is to be inserted is not a child of this node"
    r"|The object can not be found here",
    re.IGNORECASE,
)

# Browser extensions inject handlers into the page, so their rejected promises
# surface through the client's window listeners. The message is generic, but the
# top stack frame names the extension scheme. Mirror of the client check in
# lncrawler-frontend/src/services/errorReporter.ts.
_EXTENSION_ORIGIN = re.compile(
    r"(?:chrome|moz|safari|ms-browser)(?:-web)?-extension://", re.IGNORECASE
)

# Our code is always served from a hashed `/assets/*.js` bundle; a script with
# frames attributed to the document itself was injected into the page (Firefox
# reader/quality extensions, edge proxies). Those can recurse or throw on our
# pages without a line existing in the repo.
_ASSET_PATH = "/assets/"
_FRAME_URL = re.compile(r"https?://[^\s)]+")


def _is_injected_script(stack: str) -> bool:
    first = next((line.strip() for line in stack.splitlines() if line.strip()), "")
    match = _FRAME_URL.search(first)
    url = match.group(0) if match else ""
    return "://" in url and _ASSET_PATH not in url


def _is_extension_error(stack: str) -> bool:
    top = next(
        (line.strip() for line in stack.splitlines() if line.strip().startswith("at ")),
        "",
    )
    return bool(_EXTENSION_ORIGIN.search(top)) or _is_injected_script(stack)


@router.post(
    "report-error/",
    response={204: None},
    operation_id="report_error_create",
    url_name="report_error",
    tags=["report-error"],
    auth=None,
    openapi_extra={"security": [{}]},
)
def report_error(
    request: HttpRequest,
    payload: Annotated[
        ReportErrorInputRequest,
        Body(default_factory=ReportErrorInputRequest),  # ty: ignore[not-callable] -- Ninja Body() is a FieldInfo factory; ty resolves ninja.Body to a generic alias (mypy accepts)
    ],
) -> tuple[int, None]:
    # A missing message keeps the old generic text; a present-but-blank
    # one stays blank (model_fields_set tells the two apart).
    message = (
        payload.message
        if "message" in payload.model_fields_set
        else "Unknown frontend error"
    )[:2000]
    stack = payload.stack[:5000]
    # Drop non-actionable noise before it consumes the rate-limit budget, so a
    # browser extension in a loop can't get a real report from the same IP 429'd.
    if (
        _IGNORABLE.search(message)
        or _is_extension_error(stack)
        or is_bot_request(request)
    ):
        return 204, None

    ip = get_client_ip(request)
    # Fixed (aligned-bucket) window on the shared cache, so the limit holds
    # across workers; best-effort under racing increments (see the helper).
    if hit_fixed_window(f"report-error:{ip}", _RATE_WINDOW) > _RATE_LIMIT:
        # Still DRF's Throttled for now: the Ninja foundation handler
        # renders it identically (and would copy a wait to
        # Retry-After); it is purged with DRF at the end.
        raise Throttled(detail="rate limited")

    # Drop the query string: it can carry tokens/emails/IDs into the tracker.
    url = payload.url.split("?")[0][:500]
    context = payload.context[:500]

    logger.error(
        "Frontend error: %s",
        redact(message),
        extra={
            # Fold the endpoint into the fingerprint: the message alone
            # ("Request failed with status code 500") is identical for every
            # failing route, so without this all of them dedup into one report.
            "github_fingerprint": fingerprint(
                "frontend", redact(message), context, url
            ),
            "github_details": redact(f"url={url}\ncontext={context}\n\n{stack}"),
        },
    )
    return 204, None
