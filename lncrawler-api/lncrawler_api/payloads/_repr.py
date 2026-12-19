"""DRF ``to_representation`` equivalents, one helper per model field type.

Each helper returns what the DRF field it replaces returns for the same value. ``None`` stays
``None``, as ``Serializer.to_representation`` does for every field. ``ReprHelperTests`` pins each
helper's output literally (value and Python type).
"""

import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.conf import settings
from django.utils import timezone


def char(value: Any) -> str | None:
    """CharField, URLField."""
    return None if value is None else str(value)


def integer(value: Any) -> int | None:
    """IntegerField, BigIntegerField."""
    return None if value is None else int(value)


def floating(value: Any) -> float | None:
    """FloatField."""
    return None if value is None else float(value)


def boolean(value: Any) -> bool | None:
    """BooleanField."""
    return None if value is None else bool(value)


def uuid_str(value: UUID | None) -> str | None:
    """UUIDField with its default ``hex_verbose`` format."""
    return None if value is None else str(value)


def datetime_iso(value: datetime.datetime | None) -> str | None:
    """DateTimeField in ISO 8601: converted to the current time zone, ``+00:00`` written as ``Z``."""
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
    """PrimaryKeyRelatedField: the related object's primary key."""
    return None if related is None else related.pk


def decimal_value(value: Any) -> Decimal | None:
    """DecimalField with ``coerce_to_string`` off and no ``decimal_places``: stays a Decimal."""
    if value is None:
        return None
    return value if isinstance(value, Decimal) else Decimal(str(value).strip())


def choice(value: Any) -> Any:
    """ChoiceField: a stored choice value is its own representation."""
    return value


def image_url(file: Any, request: Any | None = None) -> str | None:
    """ImageField with ``use_url``: the file's URL, absolute when a request is at hand."""
    if not file:
        return None
    try:
        url: str = file.url
    except AttributeError:
        return None
    if request is not None:
        return str(request.build_absolute_uri(url))
    return url
