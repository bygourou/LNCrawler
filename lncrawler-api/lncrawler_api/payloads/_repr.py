"""Model value to JSON value helpers, one per model field type.

Each helper returns the value the API has always sent for that field type. ``None`` stays
``None`` for every field. ``ReprHelperTests`` pins each helper's output literally (value and
Python type).
"""

import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.conf import settings
from django.utils import timezone


def char(value: Any) -> str | None:
    """Text and URL fields: the value as a str."""
    return None if value is None else str(value)


def integer(value: Any) -> int | None:
    """Integer and big integer fields: the value as an int."""
    return None if value is None else int(value)


def floating(value: Any) -> float | None:
    """Float field: the value as a float."""
    return None if value is None else float(value)


def boolean(value: Any) -> bool | None:
    """Boolean field: the value as a bool."""
    return None if value is None else bool(value)


def uuid_str(value: UUID | None) -> str | None:
    """UUID field: the hyphenated string form."""
    return None if value is None else str(value)


def datetime_iso(value: datetime.datetime | None) -> str | None:
    """Datetime in ISO 8601: converted to the current time zone, ``+00:00`` written as ``Z``."""
    if not value:
        return None
    if settings.USE_TZ:
        field_timezone = timezone.get_current_timezone()
        value = (
            value.astimezone(field_timezone)
            if timezone.is_aware(value)
            else timezone.make_aware(value, field_timezone)
        )
    elif timezone.is_aware(value):
        value = timezone.make_naive(value, datetime.UTC)
    text = value.isoformat()
    return text[:-6] + "Z" if text.endswith("+00:00") else text


def fk_pk(related: Any) -> Any:
    """Foreign key: the related object's primary key."""
    return None if related is None else related.pk


def decimal_value(value: Any) -> Decimal | None:
    """Decimal: kept as a Decimal, not quantized or stringified."""
    if value is None:
        return None
    return value if isinstance(value, Decimal) else Decimal(str(value).strip())


def choice(value: Any) -> Any:
    """Choice: a stored choice value is its own representation."""
    return value


def image_url(file: Any, request: Any | None = None) -> str | None:
    """Image file: its URL, absolute when a request is at hand."""
    if not file:
        return None
    try:
        url: str = file.url
    except AttributeError:
        return None
    if request is not None:
        return str(request.build_absolute_uri(url))
    return url
