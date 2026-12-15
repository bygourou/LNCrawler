"""Register every Ninja router on ``ninja_api``.

Importing this package (in ``api_project.urls`` and in the ``merge_openapi``
command) is what puts the operations on the API and therefore into the
URLconf and the merged OpenAPI schema. Add one import line per domain.
"""

from api_project.ninja_api import ninja_api
from lncrawler_api.routers import (
    auth,
    chat,
    comments,
    downloader,
    friends,
    imports,
    library_folders,
    reading_lists,
    report_error,
    reviews,
)

ninja_api.add_router("", auth.router)
ninja_api.add_router("", chat.router)
ninja_api.add_router("", comments.router)
ninja_api.add_router("", downloader.router)
ninja_api.add_router("", friends.router)
ninja_api.add_router("", imports.router)
ninja_api.add_router("", library_folders.router)
ninja_api.add_router("", reading_lists.router)
ninja_api.add_router("", report_error.router)
ninja_api.add_router("", reviews.router)

__all__ = [
    "auth",
    "chat",
    "comments",
    "downloader",
    "friends",
    "imports",
    "library_folders",
    "reading_lists",
    "report_error",
    "reviews",
]
