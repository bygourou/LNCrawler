"""Schemas and query parameters for the users endpoints.

The user-search operation returns the shared ``UserCompact`` from
``schemas.core``; the public-profile payloads will join this module
when their operations move to ``routers/users.py``. What lives here
today is the ``q`` query parameter of the search, declared as a
``Query[UserSearchQuery]`` so Ninja validates it and publishes it.
"""

from typing import Annotated

from ninja import Schema
from pydantic import AfterValidator

from lncrawler_api.schemas.query import TrimmedText

__all__ = ["UserSearchQuery"]


def _min_two_chars(value: str) -> str:
    if 0 < len(value) < 2:
        raise ValueError("q must be at least 2 characters.")
    return value


class UserSearchQuery(Schema):
    """The ``q`` query parameter of ``users/search/``.

    Trimmed, NUL-free, and at least two characters when given (blank
    matches nothing, the router returns an empty list).
    """

    q: Annotated[TrimmedText, AfterValidator(_min_two_chars)] = ""
