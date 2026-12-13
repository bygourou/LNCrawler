"""DRF exception handler implementing the API error contract.

Every error body is ``{"detail": str, "code": str}``, plus ``errors``
(field-level validation messages, flattened to dotted paths) for
validation errors and ``context`` when a ``DomainError`` carries client
data. Unknown exceptions return ``None`` so DRF re-raises them: Django
logs them through ``django.request``, which is what feeds the GitHub
issue reporter.
"""

from typing import Any, NotRequired, TypedDict

from django.core.exceptions import (
    PermissionDenied as DjangoPermissionDenied,
)
from django.http import Http404
from rest_framework.exceptions import APIException
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler
from rest_framework.views import set_rollback

from lncrawler_api.errors import DomainError


class ApiErrorBody(TypedDict):
    detail: str
    code: str
    errors: NotRequired[dict[str, list[str]]]
    context: NotRequired[dict[str, object]]


def _flatten(
    detail: object,
    prefix: str,
    non_field: list[str],
    errors: dict[str, list[str]],
) -> None:
    if isinstance(detail, dict):
        for key, value in detail.items():
            key_text = str(key)
            if not prefix and key_text == "non_field_errors":
                _flatten(value, "", non_field, errors)
            else:
                child = f"{prefix}.{key_text}" if prefix else key_text
                _flatten(value, child, non_field, errors)
    elif isinstance(detail, (list, tuple)):
        for index, item in enumerate(detail):
            if isinstance(item, (dict, list, tuple)):
                child = f"{prefix}.{index}" if prefix else str(index)
                _flatten(item, child, non_field, errors)
            elif prefix:
                errors.setdefault(prefix, []).append(str(item))
            else:
                non_field.append(str(item))
    elif prefix:
        errors.setdefault(prefix, []).append(str(detail))
    else:
        non_field.append(str(detail))


def _drf_validation_body(exc: DRFValidationError) -> ApiErrorBody:
    non_field: list[str] = []
    errors: dict[str, list[str]] = {}
    _flatten(exc.detail, "", non_field, errors)
    body: ApiErrorBody = {
        # The first message, so clients that only show `detail` still say what was wrong.
        "detail": next(
            iter(non_field + [m for ms in errors.values() for m in ms]),
            "Invalid input.",
        ),
        "code": exc.default_code or "invalid",
    }
    if errors:
        body["errors"] = errors
    return body


def _first_code(codes: object) -> str | None:
    if isinstance(codes, str):
        return codes or None
    if isinstance(codes, (list, tuple)):
        for item in codes:
            found = _first_code(item)
            if found is not None:
                return found
    return None


def _code_for(exc: Exception) -> str:
    if isinstance(exc, Http404):
        return "not_found"
    if isinstance(exc, DjangoPermissionDenied):
        return "permission_denied"
    if isinstance(exc, APIException):
        return _first_code(exc.get_codes()) or str(exc.default_code)
    return "error"


def _generic_detail(exc: Exception, response_data: object) -> str:
    if isinstance(exc, Http404) and str(exc):
        return str(exc)
    if isinstance(exc, APIException):
        return str(exc.detail)
    # Http404 without a message and Django's PermissionDenied: DRF has
    # already resolved the default (or custom) detail text for us.
    if isinstance(response_data, dict):
        detail = response_data.get("detail")
        if detail is not None:
            return str(detail)
    return str(exc) or "Not found."


def api_exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    if isinstance(exc, DomainError):
        set_rollback()
        body: ApiErrorBody = {"detail": exc.detail, "code": exc.code}
        if exc.context is not None:
            body["context"] = dict(exc.context)
        return Response(body, status=exc.status_code)
    response = drf_exception_handler(exc, context)
    if response is None:
        return None
    if isinstance(exc, DRFValidationError):
        response.data = _drf_validation_body(exc)
    else:
        response.data = ApiErrorBody(
            detail=_generic_detail(exc, response.data), code=_code_for(exc)
        )
    return response
