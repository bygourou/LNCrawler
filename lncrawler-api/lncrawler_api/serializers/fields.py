"""Reusable serializer fields and input-serializer bases."""

from collections.abc import Mapping
from typing import Any

from rest_framework import serializers

from lncrawler_api.languages import SUPPORTED_LANGUAGES_SET, normalize_language


class RepeatedCharField(serializers.ListField):
    """A list of strings reading every repeated occurrence of a param.

    Accepts repeated params (``?tag=a&tag=b``) or a JSON list.
    """

    child = serializers.CharField(allow_blank=True, trim_whitespace=False)

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("required", False)
        kwargs.setdefault("default", list)
        super().__init__(**kwargs)

    def get_value(self, dictionary: Mapping[Any, Any]) -> Any:
        getlist = getattr(dictionary, "getlist", None)
        if getlist is not None and self.field_name in dictionary:
            return getlist(self.field_name)
        return super().get_value(dictionary)


class LanguagesField(RepeatedCharField):
    """
    A list of supported language codes.

    Accepts repeated params (``?languages=en&languages=fr``), comma-separated
    values (``?languages=en,fr``) or a JSON list. Codes are normalized and
    de-duplicated in first-seen order; an unsupported code is a validation error.
    """

    child = serializers.CharField(allow_blank=True)

    def to_internal_value(self, data: Any) -> list[str]:
        if isinstance(data, str):
            data = [data]
        raw: list[str] = super().to_internal_value(data)
        result: list[str] = []
        for value in raw:
            for part in value.split(","):
                code = normalize_language(part)
                if not code:
                    continue
                if code not in SUPPORTED_LANGUAGES_SET:
                    raise serializers.ValidationError(
                        f"Unsupported language: {code}.", code="unsupported"
                    )
                if code not in result:
                    result.append(code)
        return result
