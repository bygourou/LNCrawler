"""Schemas and published parameter shapes for the users endpoints.

The user-search operation returns the shared ``UserCompact`` from
``schemas.core``; the public-profile payloads will join this module
when their operations move to ``routers/users.py``. What lives here
today is the OpenAPI declaration of the search query parameter,
exactly as drf-spectacular published the old
``SearchUsersQuerySerializer`` (``q``: string, default ``''``) — the
router parses the value itself so the DRF error texts stay intact
(the ``auth/user-exists/`` pattern).
"""

__all__ = ["SEARCH_USERS_PARAMETERS"]

SEARCH_USERS_PARAMETERS = {
    "parameters": [
        {
            "in": "query",
            "name": "q",
            "schema": {"type": "string", "default": ""},
        },
    ]
}
