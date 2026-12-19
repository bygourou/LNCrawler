"""Building blocks for the ``Query[...]`` schemas of Ninja operations.

A query parameter is a field of a Schema, so pydantic validates it and Ninja
publishes it. The validators here reproduce the texts of the DRF input
serializers the routes used to replay by hand: a ``ValueError`` carries the
exact message (pydantic prefixes it with ``Value error, ``, which
``api_project.ninja_api`` strips), and ``PydanticUseDefault`` makes a blank
value take the field's default, as DRF's ``required=False`` fields did.
"""

import math
import re
from typing import Annotated, Any

from pydantic import AfterValidator, BeforeValidator, Field
from pydantic_core import PydanticUseDefault

from lncrawler_api.languages import SUPPORTED_LANGUAGES_SET, normalize_language

__all__ = [
    "BLANK_IS_DEFAULT",
    "DRF_FLOAT",
    "DRF_INTEGER",
    "CheckedText",
    "Languages",
    "PositiveQueryInt",
    "StrippedText",
    "TrimmedText",
    "char_error",
]

# DRF IntegerField / FloatField MAX_STRING_LENGTH: longer text is refused before it is parsed.
_MAX_NUMBER_TEXT = 1000
# DRF IntegerField.re_decimal: one trailing ".0" (and spaces) is dropped, so "3.0" is 3.
_DRF_DECIMAL_RE = re.compile(r"\.0*\s*$")


def char_error(value: str) -> str | None:
    """DRF CharField's appended validators, in order (null, then surrogates)."""
    if "\x00" in value:
        return "Null characters are not allowed."
    for char in value:
        if 0xD800 <= ord(char) <= 0xDFFF:
            return f"Surrogate characters are not allowed: U+{ord(char):X}."
    return None


def _check_chars(value: str) -> str:
    message = char_error(value)
    if message is not None:
        raise ValueError(message)
    return value


def _strip(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


def _blank_is_default(value: Any) -> Any:
    if value == "":
        raise PydanticUseDefault()
    return value


def _normalize_languages(values: list[str]) -> list[str]:
    """Comma-split, normalized, de-duplicated, supported codes (DRF ``LanguagesField``)."""
    result: list[str] = []
    for value in values:
        for part in value.split(","):
            code = normalize_language(part)
            if not code:
                continue
            if code not in SUPPORTED_LANGUAGES_SET:
                raise ValueError(f"Unsupported language: {code}.")
            if code not in result:
                result.append(code)
    return result


def _drf_integer(value: Any) -> Any:
    """DRF ``IntegerField`` over query text: blank is absent, one ``.0`` is dropped."""
    if not isinstance(value, str):
        return value
    if value == "":
        raise PydanticUseDefault()
    if len(value) > _MAX_NUMBER_TEXT:
        raise ValueError("String value too large.")
    try:
        return int(_DRF_DECIMAL_RE.sub("", value))
    except ValueError:
        raise ValueError("A valid integer is required.") from None


def _drf_float(value: Any) -> Any:
    """DRF ``FloatField`` over query text: blank is absent, non-finite is refused."""
    if not isinstance(value, str):
        return value
    if value == "":
        raise PydanticUseDefault()
    if len(value) > _MAX_NUMBER_TEXT:
        raise ValueError("String value too large.")
    try:
        number = float(value)
    except ValueError:
        raise ValueError("A valid number is required.") from None
    if not math.isfinite(number):
        raise ValueError("A valid number is required.")
    return number


def _positive_int(value: Any) -> Any:
    """A plain decimal integer of at least 1; blanks, decimals and underscores are refused."""
    if not isinstance(value, str):
        return value
    try:
        number = int(value)
    except ValueError:
        number = 0
    # int() alone would accept "1_0"; underscores are not a plain decimal form.
    if number < 1 or "_" in value:
        raise ValueError("Must be a positive integer.")
    return number


# A blank value reads as the field's default (the field must default to it).
BLANK_IS_DEFAULT = BeforeValidator(_blank_is_default)
# Text as submitted: NUL and surrogates refused, no trimming (search terms).
CheckedText = Annotated[str, AfterValidator(_check_chars)]
# Text trimmed first (DRF CharField), then NUL and surrogates refused.
TrimmedText = Annotated[str, BeforeValidator(_strip), AfterValidator(_check_chars)]
# Text trimmed only, with no character checks (user-exists).
StrippedText = Annotated[str, BeforeValidator(_strip)]
# A repeated parameter (or comma list): per-item errors are keyed "name.N".
Languages = Annotated[list[TrimmedText], AfterValidator(_normalize_languages)]
# DRF IntegerField / FloatField over text. Place inside Optional types: the
# Field constraints must sit inside the ``| None``, see the plan's fact 6.
DRF_INTEGER = BeforeValidator(_drf_integer)
DRF_FLOAT = BeforeValidator(_drf_float)
# A strictly positive integer; ``ge=1`` only publishes ``minimum: 1``.
PositiveQueryInt = Annotated[int, Field(ge=1), BeforeValidator(_positive_int)]
