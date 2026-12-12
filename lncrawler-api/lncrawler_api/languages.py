"""
Single registry of the languages this project understands.

Content languages are stored on NovelFromSource.language using these ISO 639-1
codes. The same list doubles as the set of selectable interface languages, so
the backend validates incoming preference values against it.

The codes are loaded from shared_constants.json, which the frontend also reads
(through a generated file), so the two sides cannot drift apart.
"""

import json
import os
from collections.abc import Iterable
from typing import Any

with open(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "shared_constants.json"),
    encoding="utf-8",
) as _shared_file:
    _SHARED_CONSTANTS = json.load(_shared_file)

SHARED_CONSTANTS: dict[str, Any] = _SHARED_CONSTANTS

SUPPORTED_LANGUAGES: list[str] = list(_SHARED_CONSTANTS["languages"])

SUPPORTED_LANGUAGES_SET = set(SUPPORTED_LANGUAGES)

# Arabic renders right-to-left; every other supported language is LTR.
RTL_LANGUAGES: set[str] = set(_SHARED_CONSTANTS["rtl_languages"])


def normalize_language(code: str | None) -> str:
    """Lower-case and strip a language code, returning '' for falsy input."""
    return (code or "").strip().lower()


def is_supported_language(code: str | None) -> bool:
    return normalize_language(code) in SUPPORTED_LANGUAGES_SET


def parse_languages(raw_values: Iterable[object] | str | None) -> list[str]:
    """
    Normalize an iterable of raw language values into a de-duplicated list of
    supported codes, preserving first-seen order.
    """
    if raw_values is None:
        return []
    if isinstance(raw_values, str):
        raw_values = [raw_values]
    result: list[str] = []
    for value in raw_values:
        for part in str(value).split(","):
            code = normalize_language(part)
            if code in SUPPORTED_LANGUAGES_SET and code not in result:
                result.append(code)
    return result
