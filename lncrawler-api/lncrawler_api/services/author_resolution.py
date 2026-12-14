"""Resolve who a piece of user-authored content is attributed to.

Framework-free core of the former ``utils.authoring.resolve_author``,
shared by the DRF comments serializer
(:class:`lncrawler_api.serializers.fields.AuthorResolutionSerializer`)
and the Ninja chat router. The semantics:

- authenticated requests are attributed to the logged-in user (a blank
  name falls back to their username);
- anonymous requests must supply a non-empty name within the length
  limit and may not use a registered username (anti-impersonation).

Callers translate :class:`AuthorResolutionError` into their framework's
validation-error shape with the same message text.
"""

from dataclasses import dataclass
from typing import Any

from django.contrib.auth import get_user_model

from lncrawler_api.utils.authoring import MAX_AUTHOR_NAME_LENGTH

__all__ = ["AuthorResolutionError", "ResolvedAuthor", "resolve_author"]


class AuthorResolutionError(ValueError):
    """An author name was rejected by a business rule; ``message`` is client-facing."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class ResolvedAuthor:
    """The attributed account (or ``None`` when anonymous) and display name."""

    user: Any
    author_name: str


def resolve_author(user: Any, author_name: Any) -> ResolvedAuthor:
    """Resolve ``author_name`` against the requesting ``user``.

    ``user`` is the authenticated user or ``None``/anonymous; a truthy
    ``is_authenticated`` is what counts, mirroring the old serializer.
    """
    resolved_user = user if user is not None and user.is_authenticated else None

    if author_name is not None:
        if not isinstance(author_name, str):
            raise AuthorResolutionError("Invalid author name")
        author_name = author_name.strip()

    if not author_name:
        if resolved_user is not None:
            return ResolvedAuthor(
                user=resolved_user, author_name=resolved_user.username
            )
        raise AuthorResolutionError("Author name is required for anonymous messages")

    if len(author_name) > MAX_AUTHOR_NAME_LENGTH:
        raise AuthorResolutionError(
            f"Author name must be at most {MAX_AUTHOR_NAME_LENGTH} characters"
        )

    if resolved_user is None and (
        get_user_model().objects.filter(username__iexact=author_name).exists()
    ):
        raise AuthorResolutionError(
            "This name belongs to a registered user. "
            "Please log in or pick another name."
        )

    return ResolvedAuthor(user=resolved_user, author_name=author_name)
