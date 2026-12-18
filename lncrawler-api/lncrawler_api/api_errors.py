"""In-house API exceptions, rendered exactly like DRF's ``APIException`` family.

Step E1 of the DRF removal. The classes here take DRF's names, default texts,
default codes and status codes (``rest_framework.exceptions``), so a raise
site can switch from DRF without any frontend-visible change. The Ninja
handlers in ``api_project.ninja_api`` render them with the body, status and
headers DRF's exceptions produce.

This module must stay free of any DRF import: it is what survives E2.
"""

import math
from http import HTTPStatus
from typing import Any, ClassVar, NotRequired, Self, TypedDict

from django.utils.encoding import force_str
from django.utils.translation import gettext_lazy, ngettext

# Scheme of the ``WWW-Authenticate`` challenge sent with 401 responses.
CHALLENGE_SCHEME = "Token"


class ApiErrorBody(TypedDict):
    detail: str
    code: str
    errors: NotRequired[dict[str, list[str]]]
    context: NotRequired[dict[str, object]]


_NO_CODE: Any = object()


class ErrorDetail(str):
    """A message carrying its code. Its repr is what ``str()`` of a list detail shows."""

    code: str | None

    def __new__(cls, string: str, code: str | None = None) -> Self:
        self = super().__new__(cls, string)
        self.code = code
        return self

    def __eq__(self, other: object) -> bool:
        # Mirrors DRF: two details are equal only if their codes match too; a plain
        # str (no ``code``) compares on its text alone.
        result = super().__eq__(other)
        if result is NotImplemented:
            return NotImplemented
        other_code = getattr(other, "code", _NO_CODE)
        if other_code is _NO_CODE:
            return result
        return result and self.code == other_code

    def __ne__(self, other: object) -> bool:
        result = self.__eq__(other)
        if result is NotImplemented:
            return NotImplemented
        return not result

    def __hash__(self) -> int:
        return hash(str(self))

    def __repr__(self) -> str:
        return f"ErrorDetail(string={str(self)!r}, code={self.code!r})"


def _error_details(data: object, code: str) -> Any:
    """DRF's ``_get_error_details``: every leaf becomes an ``ErrorDetail``."""
    if isinstance(data, (list, tuple)):
        return [_error_details(item, code) for item in data]
    if isinstance(data, dict):
        return {key: _error_details(value, code) for key, value in data.items()}
    return ErrorDetail(force_str(data), getattr(data, "code", code))


def _codes(detail: object) -> Any:
    """DRF's ``get_codes``: the code of each leaf, same shape as the detail."""
    if isinstance(detail, list):
        return [_codes(item) for item in detail]
    if isinstance(detail, dict):
        return {key: _codes(value) for key, value in detail.items()}
    return detail.code if isinstance(detail, ErrorDetail) else None


def _first_code(codes: object) -> str | None:
    # Mirrors DRF's ``_first_code``: dict codes are not searched, so a dict
    # detail falls back to the exception's default code.
    if isinstance(codes, str):
        return codes or None
    if isinstance(codes, (list, tuple)):
        for item in codes:
            found = _first_code(item)
            if found is not None:
                return found
    return None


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


def validation_error_body(detail: object, code: str = "invalid") -> ApiErrorBody:
    """The ``{"detail", "code", "errors"?}`` body of a validation failure."""
    non_field: list[str] = []
    errors: dict[str, list[str]] = {}
    _flatten(detail, "", non_field, errors)
    body: ApiErrorBody = {
        # The first message, so clients that only show `detail` still say what was wrong.
        "detail": next(
            iter(non_field + [m for ms in errors.values() for m in ms]),
            "Invalid input.",
        ),
        "code": code,
    }
    if errors:
        body["errors"] = errors
    return body


class ApiError(Exception):
    """Base of the API exceptions. Subclasses set the class attributes below."""

    status_code: ClassVar[int] = int(HTTPStatus.INTERNAL_SERVER_ERROR)
    default_detail: ClassVar[object] = gettext_lazy("A server error occurred.")
    default_code: ClassVar[str] = "error"

    def __init__(self, detail: object = None, code: str | None = None) -> None:
        if detail is None:
            detail = self.default_detail
        if code is None:
            code = self.default_code
        self.detail: Any = _error_details(detail, code)

    def __str__(self) -> str:
        return str(self.detail)

    def headers(self) -> dict[str, str]:
        """Response headers the exception adds on top of the JSON body."""
        return {}

    def error_body(self) -> ApiErrorBody:
        """The JSON body DRF's generic handler renders for this exception."""
        return {
            "detail": str(self.detail),
            "code": _first_code(_codes(self.detail)) or str(self.default_code),
        }


class ValidationError(ApiError):
    status_code = int(HTTPStatus.BAD_REQUEST)
    default_detail = gettext_lazy("Invalid input.")
    default_code = "invalid"

    def __init__(self, detail: object = None, code: str | None = None) -> None:
        if detail is None:
            detail = self.default_detail
        if code is None:
            code = self.default_code
        # Validation failures collect many messages: the detail is always a list or a dict.
        if isinstance(detail, tuple):
            detail = list(detail)
        elif not isinstance(detail, (dict, list)):
            detail = [detail]
        super().__init__(detail, code)

    def error_body(self) -> ApiErrorBody:
        return validation_error_body(self.detail, self.default_code)


class PermissionDenied(ApiError):
    status_code = int(HTTPStatus.FORBIDDEN)
    default_detail = gettext_lazy("You do not have permission to perform this action.")
    default_code = "permission_denied"


class NotFound(ApiError):
    status_code = int(HTTPStatus.NOT_FOUND)
    default_detail = gettext_lazy("Not found.")
    default_code = "not_found"


class MethodNotAllowed(ApiError):
    status_code = int(HTTPStatus.METHOD_NOT_ALLOWED)
    default_detail = gettext_lazy('Method "{method}" not allowed.')
    default_code = "method_not_allowed"

    def __init__(
        self,
        method: str,
        detail: object = None,
        code: str | None = None,
    ) -> None:
        if detail is None:
            detail = force_str(self.default_detail).format(method=method)
        super().__init__(detail, code)


class NotAcceptable(ApiError):
    status_code = int(HTTPStatus.NOT_ACCEPTABLE)
    default_detail = gettext_lazy("Could not satisfy the request Accept header.")
    default_code = "not_acceptable"


class AuthenticationFailed(ApiError):
    status_code = int(HTTPStatus.UNAUTHORIZED)
    default_detail = gettext_lazy("Incorrect authentication credentials.")
    default_code = "authentication_failed"

    def headers(self) -> dict[str, str]:
        return {"WWW-Authenticate": CHALLENGE_SCHEME}


class Throttled(ApiError):
    status_code = int(HTTPStatus.TOO_MANY_REQUESTS)
    default_detail = gettext_lazy("Request was throttled.")
    extra_detail_singular = gettext_lazy("Expected available in {wait} second.")
    extra_detail_plural = gettext_lazy("Expected available in {wait} seconds.")
    default_code = "throttled"

    def __init__(
        self,
        wait: float | None = None,
        detail: object = None,
        code: str | None = None,
    ) -> None:
        if detail is None:
            detail = force_str(self.default_detail)
        self.wait: int | None = None
        if wait is not None:
            self.wait = math.ceil(wait)
            # Translate the template before formatting it (Django idiom). DRF formats
            # first; the two only differ under a non-en locale.
            text = ngettext(
                str(self.extra_detail_singular),
                str(self.extra_detail_plural),
                self.wait,
            )
            detail = f"{force_str(detail)} {text.format(wait=self.wait)}"
        super().__init__(detail, code)

    def headers(self) -> dict[str, str]:
        # DRF sends Retry-After only for a truthy wait: a zero wait has none.
        return {"Retry-After": str(self.wait)} if self.wait else {}


class UnsupportedMediaType(ApiError):
    status_code = int(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
    default_detail = gettext_lazy('Unsupported media type "{media_type}" in request.')
    default_code = "unsupported_media_type"

    def __init__(
        self,
        media_type: str,
        detail: object = None,
        code: str | None = None,
    ) -> None:
        if detail is None:
            detail = force_str(self.default_detail).format(media_type=media_type)
        super().__init__(detail, code)
