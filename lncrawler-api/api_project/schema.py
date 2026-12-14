"""drf-spectacular customization shared by every view.

``AutoSchema`` names profiled serializers per (class, profile): a
``ProfileFieldsMixin`` instance carries the profile it was built with, so
``NovelSerializer(profile="detail")`` becomes ``NovelDetail`` while the
default card instance becomes ``NovelCard``. Spectacular then builds one
component per (class, profile) from the instance's actual fields.

``extend_schema`` re-exports drf-spectacular's decorator with an identity
type signature. Spectacular bounds its type variable to ``Callable``, and
DRF's ``@api_view`` returns an ``AsView`` object, which ty does not see as
a ``Callable`` even though it is decorated exactly like one at runtime.
"""

from collections.abc import Callable
from typing import Any, TypeVar, cast

from drf_spectacular.openapi import AutoSchema as _SpectacularAutoSchema
from drf_spectacular.utils import extend_schema as _spectacular_extend_schema

F = TypeVar("F")


def extend_schema(*args: Any, **kwargs: Any) -> Callable[[F], F]:
    """Return spectacular's ``extend_schema`` decorator, typed as identity."""
    return cast(Callable[[F], F], _spectacular_extend_schema(*args, **kwargs))


class AutoSchema(_SpectacularAutoSchema):
    """One schema component per profiled serializer instance profile."""

    def get_serializer_name(self, serializer: Any, direction: Any) -> str:
        name: str = super().get_serializer_name(serializer, direction)
        profile = getattr(serializer, "profile", None)
        profiles = getattr(type(serializer), "field_profiles", None)
        if not profile or not profiles or len(profiles) <= 1:
            return name
        base = name.removesuffix("Serializer")
        suffix = "".join(part.capitalize() for part in str(profile).split("_"))
        if not base.endswith(suffix):
            base = f"{base}{suffix}"
        return f"{base}Serializer"

    def _map_response_type_hint(self, method: Any) -> Any:
        # A few SerializerMethodFields serialize their nested value with a
        # profile derived from the parent instance (the novel's suggested /
        # reading source and reading history, a comment's replies), so the
        # single @extend_schema_field on the method cannot name one fixed
        # variant. Resolve it from the bound parent instance instead.
        parent = getattr(method, "__self__", None)
        method_name = getattr(method, "__name__", "")
        profile = getattr(parent, "profile", None)
        # Spectacular's mapping helpers are untyped; bind them through
        # Callable aliases so strict mypy accepts the calls.
        fallback: Callable[[Any], Any] = super()._map_response_type_hint
        mapper: Callable[..., Any] = self._map_serializer_field
        if parent is None or profile is None:
            return fallback(method)
        if method_name in {"get_suggested_source", "get_reading_source"}:
            from lncrawler_api.serializers.sources_serializers import (
                NovelSourceSerializer,
            )

            source_profile = str(getattr(parent, "source_profile", "card"))
            return mapper(NovelSourceSerializer(profile=source_profile), "response")
        if method_name == "get_reading_history" and hasattr(
            parent, "_history_serializer"
        ):
            from lncrawler_api.serializers.reading_history_serializers import (
                ReadingHistorySerializer,
            )

            history_profile = "library" if profile == "library" else "detail"
            return mapper(ReadingHistorySerializer(profile=history_profile), "response")
        if method_name == "get_replies":
            if type(parent).__name__ == "ProfileCommentSerializer":
                return mapper(type(parent)(many=True), "response")
            from lncrawler_api.serializers.comments_serializers import (
                CommentSerializer,
            )

            return mapper(
                CommentSerializer(many=True, profile=str(profile)), "response"
            )
        return fallback(method)
