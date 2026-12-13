"""Reusable serializer fields and input-serializer bases."""

from collections.abc import Mapping
from typing import Any, ClassVar

from django.contrib.auth import get_user_model
from rest_framework import serializers

from lncrawler_api.languages import SUPPORTED_LANGUAGES_SET, normalize_language
from lncrawler_api.utils.authoring import MAX_AUTHOR_NAME_LENGTH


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


class PaginationQuerySerializer(serializers.Serializer[Any]):
    """Base for query-string serializers carrying ``page``/``page_size``.

    Subclasses tune the bounds with class attributes: ``page_size_default``
    and ``page_size_max`` size the ``page_size`` field, ``page_default``
    sizes ``page`` (``None`` removes its default, for endpoints that must
    tell an absent page from page 1) and ``include_page`` drops the
    ``page`` field entirely (for page-size-only endpoints).
    """

    page_default: ClassVar[int | None] = 1
    page_size_default: ClassVar[int] = 20
    page_size_max: ClassVar[int] = 100
    include_page: ClassVar[bool] = True

    page = serializers.IntegerField(required=False, default=1, min_value=1)
    page_size = serializers.IntegerField(
        required=False, default=20, min_value=1, max_value=100
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not self.include_page:
            self.fields.pop("page", None)
        elif self.page_default is None:
            self.fields["page"] = serializers.IntegerField(required=False, min_value=1)
        self.fields["page_size"] = serializers.IntegerField(
            required=False,
            default=self.page_size_default,
            min_value=1,
            max_value=self.page_size_max,
        )


class AuthorResolutionSerializer(serializers.Serializer[Any]):
    """Resolves ``author_name`` against the requesting user from the context.

    The semantics of the former ``utils.authoring.resolve_author``:
    authenticated requests are attributed to the logged-in user (a blank
    name falls back to their username); anonymous requests must supply a
    non-empty name within the length limit and may not use a registered
    username (anti-impersonation). The resolved name lands in
    ``validated_data["author_name"]`` and the attributed user (or
    ``None``) in ``validated_data["user"]``.
    """

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        attrs = super().validate(attrs)
        request = self.context.get("request")
        user = getattr(request, "user", None)
        resolved_user = user if user is not None and user.is_authenticated else None

        author_name = attrs.get("author_name")
        if author_name is not None:
            if not isinstance(author_name, str):
                raise serializers.ValidationError(
                    {"author_name": "Invalid author name"}
                )
            author_name = author_name.strip()

        if not author_name:
            if resolved_user is not None:
                attrs["author_name"] = resolved_user.username
                attrs["user"] = resolved_user
                return attrs
            raise serializers.ValidationError(
                {"author_name": "Author name is required for anonymous messages"}
            )

        if len(author_name) > MAX_AUTHOR_NAME_LENGTH:
            raise serializers.ValidationError(
                {
                    "author_name": (
                        f"Author name must be at most "
                        f"{MAX_AUTHOR_NAME_LENGTH} characters"
                    )
                }
            )

        if resolved_user is None and (
            get_user_model().objects.filter(username__iexact=author_name).exists()
        ):
            raise serializers.ValidationError(
                {
                    "author_name": (
                        "This name belongs to a registered user. "
                        "Please log in or pick another name."
                    )
                }
            )

        attrs["author_name"] = author_name
        attrs["user"] = resolved_user
        return attrs
