"""Domain errors raised by the service layer.

Raise a ``DomainError`` (or a subclass) when a business rule rejects a
request in a way the client must see: the API exception handler turns it
into ``{"detail": ..., "code": ...}`` (plus ``context`` when given) at the
subclass's ``status_code``. This module stays free of any web-framework
import so services never depend on the web layer.
"""

from collections.abc import Mapping
from http import HTTPStatus
from typing import ClassVar


class DomainError(Exception):
    """A business rule rejected the request; ``detail`` is client-facing."""

    code: ClassVar[str] = "domain_error"
    status_code: ClassVar[int] = int(HTTPStatus.BAD_REQUEST)

    def __init__(
        self, detail: str, *, context: Mapping[str, object] | None = None
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.context = context


class NotFoundError(DomainError):
    """The requested resource does not exist."""

    code = "not_found"
    status_code = int(HTTPStatus.NOT_FOUND)


class ConflictError(DomainError):
    """The request conflicts with the current state of the resource."""

    code = "conflict"
    status_code = int(HTTPStatus.CONFLICT)


class UnavailableForLegalReasons(DomainError):
    """The resource is unavailable for legal reasons (HTTP 451)."""

    code = "unavailable_for_legal_reasons"
    status_code = int(HTTPStatus.UNAVAILABLE_FOR_LEGAL_REASONS)
