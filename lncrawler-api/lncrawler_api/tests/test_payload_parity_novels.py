"""Snapshots of the novel and reading-list payloads, over the fixtures and viewers the routers use.

``SHAPES`` pins, per payload class and profile, the key order, leaf types and nulls seen across the
scenarios (``helpers.matches_shape`` reads them). ``ITEMS`` pins the length of every list scenario and
``QUERIES`` the query count of every scenario. The fixtures cover nulls (a novel with no sources, a source with no cover, a novel with
no rating, an empty and a private list), non-ASCII titles, an adult novel, and the viewers the routers
pass: none, anonymous, session and token (swapped) users, including a collaborator. Each scenario runs
against a cold cache, on freshly fetched objects.
"""

from functools import partial
from typing import Any, cast

from django.contrib.auth.models import AnonymousUser
from django.db.models import QuerySet
from django.test import RequestFactory, TestCase
from django.utils import timezone

from auth_app.models import CustomUser
from lncrawler_api.models import (
    Chapter,
    ExternalSource,
    Novel,
    NovelBookmark,
    NovelFromSource,
    NovelRating,
    NovelSimilarity,
    ReadingHistory,
    WeeklySourceView,
)
from lncrawler_api.models.users_models import (
    LibraryFolder,
    ReadingList,
    ReadingListCollaborator,
    ReadingListItem,
)
from lncrawler_api.payloads._base import ProfiledPayload
from lncrawler_api.payloads.novels import (
    NovelPayload,
    ReadingHistoryListItemPayload,
    SimilarNovelPayload,
)
from lncrawler_api.payloads.reading_lists import (
    ReadingListCollaboratorPayload,
    ReadingListItemPayload,
    ReadingListPayload,
    ReadingListPreviewItemPayload,
)
from lncrawler_api.routers.novels import _ViewerRequest
from lncrawler_api.services.reading_history import history_queryset
from lncrawler_api.tests.helpers import (
    Scenario,
    assert_snapshot,
    bare_novel,
    make_novel,
    make_source,
    measure,
    nullable,
    set_adult,
)
from lncrawler_api.utils.query_helpers import novel_queryset, reading_lists_queryset

# @@SNAPSHOTS@@
SHAPES: dict[str, Any] = {
    "NovelPayload.card": (
        ("id", "str"),
        ("slug", "str"),
        ("avg_rating", "float?"),
        ("rating_count", "int"),
        ("total_views", "int"),
        ("weekly_views", "int"),
        (
            "suggested_source",
            nullable(
                (
                    ("id", "int"),
                    ("title", "str"),
                    ("source_slug", "str"),
                    ("novel_slug", "str"),
                    ("novel_id", "str"),
                    ("cover_min_url", "str?"),
                    ("authors", ()),
                    ("tags", ()),
                    ("chapters_count", "int"),
                    ("available_chapters_count", "int"),
                    ("last_chapter_update", "NoneType"),
                    ("latest_available_chapter", "NoneType"),
                    ("is_adult", "bool"),
                    ("edition", "NoneType"),
                )
            ),
        ),
        ("languages", ("str",)),
        ("is_adult", "bool"),
        ("is_bookmarked", "bool?"),
        ("comment_count", "int"),
        ("reading_history", "NoneType"),
        (
            "reading_source",
            nullable(
                (
                    ("id", "int"),
                    ("title", "str"),
                    ("source_slug", "str"),
                    ("novel_slug", "str"),
                    ("novel_id", "str"),
                    ("cover_min_url", "NoneType"),
                    ("authors", ()),
                    ("tags", ()),
                    ("chapters_count", "int"),
                    ("available_chapters_count", "int"),
                    ("last_chapter_update", "NoneType"),
                    ("latest_available_chapter", "NoneType"),
                    ("is_adult", "bool"),
                    ("edition", "NoneType"),
                )
            ),
        ),
        ("is_dmca", "bool"),
        ("created_at", "str"),
    ),
    "NovelPayload.detail": (
        ("id", "str"),
        ("slug", "str"),
        (
            "sources",
            (
                (
                    ("id", "int"),
                    ("title", "str"),
                    ("source_slug", "str"),
                    ("novel_slug", "str"),
                    ("source_name", "str"),
                    ("edition", "NoneType"),
                    ("cover_min_url", "str?"),
                    ("language", "str"),
                    ("chapters_count", "int"),
                    ("available_chapters_count", "int"),
                    ("latest_available_chapter", "NoneType"),
                    ("last_chapter_update", "NoneType"),
                    ("vote_score", "int"),
                    ("user_vote", "NoneType"),
                    ("is_disabled", "bool"),
                ),
            ),
        ),
        ("avg_rating", "float?"),
        ("rating_count", "int"),
        ("user_rating", "int?"),
        ("total_views", "int"),
        ("weekly_views", "int"),
        (
            "suggested_source",
            nullable(
                (
                    ("id", "int"),
                    ("title", "str"),
                    ("source_slug", "str"),
                    ("novel_slug", "str"),
                    ("source_name", "str"),
                    ("edition", "NoneType"),
                    ("cover_min_url", "str?"),
                    ("language", "str"),
                    ("chapters_count", "int"),
                    ("available_chapters_count", "int"),
                    ("latest_available_chapter", "NoneType"),
                    ("last_chapter_update", "NoneType"),
                    ("vote_score", "int"),
                    ("user_vote", "NoneType"),
                    ("is_disabled", "bool"),
                )
            ),
        ),
        ("is_adult", "bool"),
        ("is_bookmarked", "bool?"),
        ("comment_count", "int"),
        ("reading_history", "NoneType"),
        (
            "reading_source",
            nullable(
                (
                    ("id", "int"),
                    ("title", "str"),
                    ("source_slug", "str"),
                    ("novel_slug", "str"),
                    ("source_name", "str"),
                    ("edition", "NoneType"),
                    ("cover_min_url", "NoneType"),
                    ("language", "str"),
                    ("chapters_count", "int"),
                    ("available_chapters_count", "int"),
                    ("latest_available_chapter", "NoneType"),
                    ("last_chapter_update", "NoneType"),
                    ("vote_score", "int"),
                    ("user_vote", "NoneType"),
                    ("is_disabled", "bool"),
                )
            ),
        ),
        (
            "similar_novels",
            (
                (
                    ("id", "str"),
                    ("slug", "str"),
                    ("avg_rating", "float?"),
                    ("rating_count", "int"),
                    ("total_views", "int"),
                    ("weekly_views", "int"),
                    (
                        "suggested_source",
                        nullable(
                            (
                                ("id", "int"),
                                ("title", "str"),
                                ("source_slug", "str"),
                                ("novel_slug", "str"),
                                ("novel_id", "str"),
                                ("cover_min_url", "str?"),
                                ("authors", ()),
                                ("tags", ()),
                                ("chapters_count", "int"),
                                ("available_chapters_count", "int"),
                                ("last_chapter_update", "NoneType"),
                                ("latest_available_chapter", "NoneType"),
                                ("is_adult", "bool"),
                                ("edition", "NoneType"),
                            )
                        ),
                    ),
                    ("languages", ("str",)),
                    ("is_adult", "bool"),
                    ("is_bookmarked", "bool?"),
                    ("comment_count", "int"),
                    ("reading_history", "NoneType"),
                    (
                        "reading_source",
                        nullable(
                            (
                                ("id", "int"),
                                ("title", "str"),
                                ("source_slug", "str"),
                                ("novel_slug", "str"),
                                ("novel_id", "str"),
                                ("cover_min_url", "NoneType"),
                                ("authors", ()),
                                ("tags", ()),
                                ("chapters_count", "int"),
                                ("available_chapters_count", "int"),
                                ("last_chapter_update", "NoneType"),
                                ("latest_available_chapter", "NoneType"),
                                ("is_adult", "bool"),
                                ("edition", "NoneType"),
                            )
                        ),
                    ),
                    ("is_dmca", "bool"),
                    ("created_at", "str"),
                    ("similarity", "float"),
                ),
            ),
        ),
        (
            "reading_lists",
            (
                (
                    ("id", "str"),
                    ("title", "str"),
                    ("description", "str?"),
                    ("is_public", "bool"),
                    (
                        "user",
                        (
                            ("id", "int"),
                            ("username", "str"),
                            ("profile_pic", "str"),
                        ),
                    ),
                    ("user_role", "str?"),
                    (
                        "collaborators",
                        (
                            (
                                ("id", "str"),
                                (
                                    "user",
                                    (
                                        ("id", "int"),
                                        ("username", "str"),
                                        ("profile_pic", "NoneType"),
                                    ),
                                ),
                                ("role", "str"),
                                ("created_at", "str"),
                            ),
                        ),
                    ),
                    ("items_count", "int"),
                    ("created_at", "str"),
                    ("updated_at", "str"),
                    (
                        "first_item",
                        (
                            ("id", "str"),
                            (
                                "novel",
                                (
                                    ("id", "str"),
                                    (
                                        "suggested_source",
                                        (
                                            ("id", "int"),
                                            ("title", "str"),
                                            ("cover_min_url", "str"),
                                        ),
                                    ),
                                    ("is_adult", "bool"),
                                ),
                            ),
                            ("note", "str?"),
                            ("position", "int"),
                            ("added_at", "str"),
                        ),
                    ),
                    ("items_ids", ("str",)),
                ),
            ),
        ),
        ("is_dmca", "bool"),
    ),
    "NovelPayload.library": (
        ("id", "str"),
        ("slug", "str"),
        ("is_adult", "bool"),
        ("is_dmca", "bool"),
        ("is_bookmarked", "bool?"),
        ("bookmark_id", "str?"),
        ("note", "str?"),
        ("folder", "str?"),
        ("folder_name", "str?"),
        ("user_rating", "int?"),
        (
            "suggested_source",
            nullable(
                (
                    ("title", "str"),
                    ("source_slug", "str"),
                    ("novel_slug", "str"),
                    ("novel_id", "str"),
                    ("cover_min_url", "str?"),
                    ("available_chapters_count", "int"),
                    ("latest_available_chapter", "NoneType"),
                    ("is_adult", "bool"),
                )
            ),
        ),
        (
            "reading_source",
            nullable(
                (
                    ("title", "str"),
                    ("source_slug", "str"),
                    ("novel_slug", "str"),
                    ("novel_id", "str"),
                    ("cover_min_url", "NoneType"),
                    ("available_chapters_count", "int"),
                    ("latest_available_chapter", "NoneType"),
                    ("is_adult", "bool"),
                )
            ),
        ),
        ("reading_history", "NoneType"),
    ),
    "NovelPayload.preview": (
        ("id", "str"),
        (
            "suggested_source",
            nullable(
                (
                    ("id", "int"),
                    ("title", "str"),
                    ("cover_min_url", "str?"),
                )
            ),
        ),
        ("is_adult", "bool"),
    ),
    "ReadingHistoryListItemPayload.card": (
        ("id", "str"),
        ("slug", "str"),
        ("avg_rating", "float?"),
        ("rating_count", "int"),
        ("total_views", "int"),
        ("weekly_views", "int"),
        (
            "suggested_source",
            (
                ("id", "int"),
                ("title", "str"),
                ("source_slug", "str"),
                ("novel_slug", "str"),
                ("novel_id", "str"),
                ("cover_min_url", "str?"),
                ("authors", ()),
                ("tags", ()),
                ("chapters_count", "int"),
                ("available_chapters_count", "int"),
                ("last_chapter_update", "NoneType"),
                ("latest_available_chapter", "NoneType"),
                ("is_adult", "bool"),
                ("edition", "NoneType"),
            ),
        ),
        ("languages", ("str",)),
        ("is_adult", "bool"),
        ("is_bookmarked", "bool"),
        ("comment_count", "int"),
        (
            "reading_history",
            nullable(
                (
                    ("id", "str"),
                    ("novel_slug", "str"),
                    ("source_slug", "str"),
                    ("source_name", "str"),
                    (
                        "current_chapter",
                        (
                            ("id", "int"),
                            ("chapter_id", "int"),
                            ("number", "int"),
                            ("title", "str"),
                            ("display_title", "str"),
                            ("url", "str"),
                            ("volume", "int"),
                            ("volume_title", "NoneType"),
                            ("has_content", "bool"),
                        ),
                    ),
                    ("position", "float"),
                    ("last_read_at", "str"),
                    (
                        "resume",
                        (
                            (
                                "chapter",
                                (
                                    ("id", "int"),
                                    ("chapter_id", "int"),
                                    ("number", "int"),
                                    ("title", "str"),
                                    ("display_title", "str"),
                                    ("url", "str"),
                                    ("volume", "int"),
                                    ("volume_title", "NoneType"),
                                    ("has_content", "bool"),
                                ),
                            ),
                            ("progress", "float"),
                        ),
                    ),
                    ("unread_chapters", "int"),
                    ("source_latest_chapter", "NoneType"),
                )
            ),
        ),
        (
            "reading_source",
            (
                ("id", "int"),
                ("title", "str"),
                ("source_slug", "str"),
                ("novel_slug", "str"),
                ("novel_id", "str"),
                ("cover_min_url", "str?"),
                ("authors", ()),
                ("tags", ()),
                ("chapters_count", "int"),
                ("available_chapters_count", "int"),
                ("last_chapter_update", "NoneType"),
                ("latest_available_chapter", "NoneType"),
                ("is_adult", "bool"),
                ("edition", "NoneType"),
            ),
        ),
        ("is_dmca", "bool"),
        ("created_at", "str"),
        ("kind", "str"),
        ("at", "str"),
    ),
    "ReadingListCollaboratorPayload.default": (
        ("id", "str"),
        (
            "user",
            (
                ("id", "int"),
                ("username", "str"),
                ("profile_pic", "NoneType"),
            ),
        ),
        ("role", "str"),
        ("created_at", "str"),
    ),
    "ReadingListItemPayload.default": (
        ("id", "str"),
        (
            "novel",
            (
                ("id", "str"),
                ("slug", "str"),
                ("avg_rating", "float?"),
                ("rating_count", "int"),
                ("total_views", "int"),
                ("weekly_views", "int"),
                (
                    "suggested_source",
                    (
                        ("id", "int"),
                        ("title", "str"),
                        ("source_slug", "str"),
                        ("novel_slug", "str"),
                        ("novel_id", "str"),
                        ("cover_min_url", "str?"),
                        ("authors", ()),
                        ("tags", ()),
                        ("chapters_count", "int"),
                        ("available_chapters_count", "int"),
                        ("last_chapter_update", "NoneType"),
                        ("latest_available_chapter", "NoneType"),
                        ("is_adult", "bool"),
                        ("edition", "NoneType"),
                    ),
                ),
                ("languages", ("str",)),
                ("is_adult", "bool"),
                ("is_bookmarked", "bool?"),
                ("comment_count", "int"),
                ("reading_history", "NoneType"),
                (
                    "reading_source",
                    nullable(
                        (
                            ("id", "int"),
                            ("title", "str"),
                            ("source_slug", "str"),
                            ("novel_slug", "str"),
                            ("novel_id", "str"),
                            ("cover_min_url", "NoneType"),
                            ("authors", ()),
                            ("tags", ()),
                            ("chapters_count", "int"),
                            ("available_chapters_count", "int"),
                            ("last_chapter_update", "NoneType"),
                            ("latest_available_chapter", "NoneType"),
                            ("is_adult", "bool"),
                            ("edition", "NoneType"),
                        )
                    ),
                ),
                ("is_dmca", "bool"),
                ("created_at", "str"),
            ),
        ),
        ("note", "str?"),
        ("position", "int"),
        ("added_at", "str"),
    ),
    "ReadingListPayload.card": (
        ("id", "str"),
        ("title", "str"),
        ("description", "str?"),
        ("is_public", "bool"),
        (
            "user",
            (
                ("id", "int"),
                ("username", "str"),
                ("profile_pic", "str?"),
            ),
        ),
        ("user_role", "str?"),
        (
            "collaborators",
            (
                (
                    ("id", "str"),
                    (
                        "user",
                        (
                            ("id", "int"),
                            ("username", "str"),
                            ("profile_pic", "NoneType"),
                        ),
                    ),
                    ("role", "str"),
                    ("created_at", "str"),
                ),
            ),
        ),
        ("items_count", "int"),
        ("created_at", "str"),
        ("updated_at", "str"),
        (
            "first_item",
            nullable(
                (
                    ("id", "str"),
                    (
                        "novel",
                        (
                            ("id", "str"),
                            (
                                "suggested_source",
                                (
                                    ("id", "int"),
                                    ("title", "str"),
                                    ("cover_min_url", "str?"),
                                ),
                            ),
                            ("is_adult", "bool"),
                        ),
                    ),
                    ("note", "str?"),
                    ("position", "int"),
                    ("added_at", "str"),
                )
            ),
        ),
        ("items_ids", ("str",)),
    ),
    "ReadingListPayload.detail": (
        ("id", "str"),
        ("title", "str"),
        ("description", "str?"),
        ("is_public", "bool"),
        (
            "user",
            (
                ("id", "int"),
                ("username", "str"),
                ("profile_pic", "str?"),
            ),
        ),
        ("user_role", "str?"),
        (
            "collaborators",
            (
                (
                    ("id", "str"),
                    (
                        "user",
                        (
                            ("id", "int"),
                            ("username", "str"),
                            ("profile_pic", "NoneType"),
                        ),
                    ),
                    ("role", "str"),
                    ("created_at", "str"),
                ),
            ),
        ),
        (
            "items",
            (
                (
                    ("id", "str"),
                    (
                        "novel",
                        (
                            ("id", "str"),
                            ("slug", "str"),
                            ("avg_rating", "float?"),
                            ("rating_count", "int"),
                            ("total_views", "int"),
                            ("weekly_views", "int"),
                            (
                                "suggested_source",
                                (
                                    ("id", "int"),
                                    ("title", "str"),
                                    ("source_slug", "str"),
                                    ("novel_slug", "str"),
                                    ("novel_id", "str"),
                                    ("cover_min_url", "str?"),
                                    ("authors", ()),
                                    ("tags", ()),
                                    ("chapters_count", "int"),
                                    ("available_chapters_count", "int"),
                                    ("last_chapter_update", "NoneType"),
                                    ("latest_available_chapter", "NoneType"),
                                    ("is_adult", "bool"),
                                    ("edition", "NoneType"),
                                ),
                            ),
                            ("languages", ("str",)),
                            ("is_adult", "bool"),
                            ("is_bookmarked", "bool?"),
                            ("comment_count", "int"),
                            ("reading_history", "NoneType"),
                            (
                                "reading_source",
                                nullable(
                                    (
                                        ("id", "int"),
                                        ("title", "str"),
                                        ("source_slug", "str"),
                                        ("novel_slug", "str"),
                                        ("novel_id", "str"),
                                        ("cover_min_url", "NoneType"),
                                        ("authors", ()),
                                        ("tags", ()),
                                        ("chapters_count", "int"),
                                        ("available_chapters_count", "int"),
                                        ("last_chapter_update", "NoneType"),
                                        ("latest_available_chapter", "NoneType"),
                                        ("is_adult", "bool"),
                                        ("edition", "NoneType"),
                                    )
                                ),
                            ),
                            ("is_dmca", "bool"),
                            ("created_at", "str"),
                        ),
                    ),
                    ("note", "str?"),
                    ("position", "int"),
                    ("added_at", "str"),
                ),
            ),
        ),
        ("created_at", "str"),
        ("updated_at", "str"),
    ),
    "ReadingListPreviewItemPayload.default": (
        ("id", "str"),
        (
            "novel",
            (
                ("id", "str"),
                (
                    "suggested_source",
                    (
                        ("id", "int"),
                        ("title", "str"),
                        ("cover_min_url", "str"),
                    ),
                ),
                ("is_adult", "bool"),
            ),
        ),
        ("note", "str"),
        ("position", "int"),
        ("added_at", "str"),
    ),
    "SimilarNovelPayload.card": (
        ("id", "str"),
        ("slug", "str"),
        ("avg_rating", "NoneType"),
        ("rating_count", "int"),
        ("total_views", "int"),
        ("weekly_views", "int"),
        (
            "suggested_source",
            (
                ("id", "int"),
                ("title", "str"),
                ("source_slug", "str"),
                ("novel_slug", "str"),
                ("novel_id", "str"),
                ("cover_min_url", "NoneType"),
                ("authors", ()),
                ("tags", ()),
                ("chapters_count", "int"),
                ("available_chapters_count", "int"),
                ("last_chapter_update", "NoneType"),
                ("latest_available_chapter", "NoneType"),
                ("is_adult", "bool"),
                ("edition", "NoneType"),
            ),
        ),
        ("languages", ("str",)),
        ("is_adult", "bool"),
        ("is_bookmarked", "bool"),
        ("comment_count", "int"),
        ("reading_history", "NoneType"),
        (
            "reading_source",
            (
                ("id", "int"),
                ("title", "str"),
                ("source_slug", "str"),
                ("novel_slug", "str"),
                ("novel_id", "str"),
                ("cover_min_url", "NoneType"),
                ("authors", ()),
                ("tags", ()),
                ("chapters_count", "int"),
                ("available_chapters_count", "int"),
                ("last_chapter_update", "NoneType"),
                ("latest_available_chapter", "NoneType"),
                ("is_adult", "bool"),
                ("edition", "NoneType"),
            ),
        ),
        ("is_dmca", "bool"),
        ("created_at", "str"),
        ("similarity", "float"),
    ),
    "SimilarNovelPayload.detail": (
        ("id", "str"),
        ("slug", "str"),
        (
            "sources",
            (
                (
                    ("id", "int"),
                    ("title", "str"),
                    ("source_slug", "str"),
                    ("novel_slug", "str"),
                    ("source_name", "str"),
                    ("edition", "NoneType"),
                    ("cover_min_url", "NoneType"),
                    ("language", "str"),
                    ("chapters_count", "int"),
                    ("available_chapters_count", "int"),
                    ("latest_available_chapter", "NoneType"),
                    ("last_chapter_update", "NoneType"),
                    ("vote_score", "int"),
                    ("user_vote", "NoneType"),
                    ("is_disabled", "bool"),
                ),
            ),
        ),
        ("avg_rating", "NoneType"),
        ("rating_count", "int"),
        ("user_rating", "NoneType"),
        ("total_views", "int"),
        ("weekly_views", "int"),
        (
            "suggested_source",
            (
                ("id", "int"),
                ("title", "str"),
                ("source_slug", "str"),
                ("novel_slug", "str"),
                ("source_name", "str"),
                ("edition", "NoneType"),
                ("cover_min_url", "NoneType"),
                ("language", "str"),
                ("chapters_count", "int"),
                ("available_chapters_count", "int"),
                ("latest_available_chapter", "NoneType"),
                ("last_chapter_update", "NoneType"),
                ("vote_score", "int"),
                ("user_vote", "NoneType"),
                ("is_disabled", "bool"),
            ),
        ),
        ("is_adult", "bool"),
        ("is_bookmarked", "bool"),
        ("comment_count", "int"),
        ("reading_history", "NoneType"),
        (
            "reading_source",
            (
                ("id", "int"),
                ("title", "str"),
                ("source_slug", "str"),
                ("novel_slug", "str"),
                ("source_name", "str"),
                ("edition", "NoneType"),
                ("cover_min_url", "NoneType"),
                ("language", "str"),
                ("chapters_count", "int"),
                ("available_chapters_count", "int"),
                ("latest_available_chapter", "NoneType"),
                ("last_chapter_update", "NoneType"),
                ("vote_score", "int"),
                ("user_vote", "NoneType"),
                ("is_disabled", "bool"),
            ),
        ),
        (
            "similar_novels",
            (
                (
                    ("id", "str"),
                    ("slug", "str"),
                    ("avg_rating", "float?"),
                    ("rating_count", "int"),
                    ("total_views", "int"),
                    ("weekly_views", "int"),
                    (
                        "suggested_source",
                        nullable(
                            (
                                ("id", "int"),
                                ("title", "str"),
                                ("source_slug", "str"),
                                ("novel_slug", "str"),
                                ("novel_id", "str"),
                                ("cover_min_url", "str?"),
                                ("authors", ()),
                                ("tags", ()),
                                ("chapters_count", "int"),
                                ("available_chapters_count", "int"),
                                ("last_chapter_update", "NoneType"),
                                ("latest_available_chapter", "NoneType"),
                                ("is_adult", "bool"),
                                ("edition", "NoneType"),
                            )
                        ),
                    ),
                    ("languages", ("str",)),
                    ("is_adult", "bool"),
                    ("is_bookmarked", "bool"),
                    ("comment_count", "int"),
                    ("reading_history", "NoneType"),
                    ("reading_source", "NoneType"),
                    ("is_dmca", "bool"),
                    ("created_at", "str"),
                    ("similarity", "float"),
                ),
            ),
        ),
        (
            "reading_lists",
            (
                (
                    ("id", "str"),
                    ("title", "str"),
                    ("description", "str"),
                    ("is_public", "bool"),
                    (
                        "user",
                        (
                            ("id", "int"),
                            ("username", "str"),
                            ("profile_pic", "str"),
                        ),
                    ),
                    ("user_role", "str"),
                    ("collaborators", ()),
                    ("items_count", "int"),
                    ("created_at", "str"),
                    ("updated_at", "str"),
                    (
                        "first_item",
                        (
                            ("id", "str"),
                            (
                                "novel",
                                (
                                    ("id", "str"),
                                    (
                                        "suggested_source",
                                        (
                                            ("id", "int"),
                                            ("title", "str"),
                                            ("cover_min_url", "str"),
                                        ),
                                    ),
                                    ("is_adult", "bool"),
                                ),
                            ),
                            ("note", "str"),
                            ("position", "int"),
                            ("added_at", "str"),
                        ),
                    ),
                    ("items_ids", ("str",)),
                ),
            ),
        ),
        ("is_dmca", "bool"),
    ),
    "SimilarNovelPayload.library": (
        ("id", "str"),
        ("slug", "str"),
        ("is_adult", "bool"),
        ("is_dmca", "bool"),
        ("is_bookmarked", "bool?"),
        ("bookmark_id", "NoneType"),
        ("note", "NoneType"),
        ("folder", "NoneType"),
        ("folder_name", "NoneType"),
        ("user_rating", "NoneType"),
        (
            "suggested_source",
            (
                ("title", "str"),
                ("source_slug", "str"),
                ("novel_slug", "str"),
                ("novel_id", "str"),
                ("cover_min_url", "NoneType"),
                ("available_chapters_count", "int"),
                ("latest_available_chapter", "NoneType"),
                ("is_adult", "bool"),
            ),
        ),
        (
            "reading_source",
            (
                ("title", "str"),
                ("source_slug", "str"),
                ("novel_slug", "str"),
                ("novel_id", "str"),
                ("cover_min_url", "NoneType"),
                ("available_chapters_count", "int"),
                ("latest_available_chapter", "NoneType"),
                ("is_adult", "bool"),
            ),
        ),
        ("reading_history", "NoneType"),
    ),
    "SimilarNovelPayload.preview": (
        ("id", "str"),
        (
            "suggested_source",
            (
                ("id", "int"),
                ("title", "str"),
                ("cover_min_url", "NoneType"),
            ),
        ),
        ("is_adult", "bool"),
    ),
}
ITEMS: dict[str, int] = {
    "collaborators/alice/anonymous": 1,
    "collaborators/alice/none": 1,
    "collaborators/alice/session": 1,
    "collaborators/alice/swapped_user": 1,
    "collaborators/bob/anonymous": 1,
    "collaborators/bob/none": 1,
    "collaborators/bob/session": 1,
    "collaborators/bob/swapped_user": 1,
    "collaborators/visitor/anonymous": 1,
    "collaborators/visitor/none": 1,
    "collaborators/visitor/session": 1,
    "collaborators/visitor/swapped_user": 1,
    "history/anonymous/many": 2,
    "history/none/many": 2,
    "history/session/many": 2,
    "history/swapped_user/many": 2,
    "items/alice/anonymous": 3,
    "items/alice/none": 3,
    "items/alice/session": 3,
    "items/alice/swapped_user": 3,
    "items/bob/anonymous": 3,
    "items/bob/none": 3,
    "items/bob/session": 3,
    "items/bob/swapped_user": 3,
    "items/visitor/anonymous": 2,
    "items/visitor/none": 2,
    "items/visitor/session": 2,
    "items/visitor/swapped_user": 2,
    "many/alice": 4,
    "many/bob": 4,
    "many/card/alice/anonymous/None": 4,
    "many/card/alice/anonymous/['fr']": 4,
    "many/card/alice/session/None": 4,
    "many/card/alice/session/['fr']": 4,
    "many/card/alice/swapped_user/None": 4,
    "many/card/alice/swapped_user/['fr']": 4,
    "many/card/bob/anonymous/None": 4,
    "many/card/bob/anonymous/['fr']": 4,
    "many/card/bob/session/None": 4,
    "many/card/bob/session/['fr']": 4,
    "many/card/bob/swapped_user/None": 4,
    "many/card/bob/swapped_user/['fr']": 4,
    "many/card/visitor/anonymous/None": 4,
    "many/card/visitor/anonymous/['fr']": 4,
    "many/card/visitor/session/None": 4,
    "many/card/visitor/session/['fr']": 4,
    "many/card/visitor/swapped_user/None": 4,
    "many/card/visitor/swapped_user/['fr']": 4,
    "many/library/alice/anonymous/None": 4,
    "many/library/alice/anonymous/['fr']": 4,
    "many/library/alice/session/None": 4,
    "many/library/alice/session/['fr']": 4,
    "many/library/alice/swapped_user/None": 4,
    "many/library/alice/swapped_user/['fr']": 4,
    "many/library/bob/anonymous/None": 4,
    "many/library/bob/anonymous/['fr']": 4,
    "many/library/bob/session/None": 4,
    "many/library/bob/session/['fr']": 4,
    "many/library/bob/swapped_user/None": 4,
    "many/library/bob/swapped_user/['fr']": 4,
    "many/library/visitor/anonymous/None": 4,
    "many/library/visitor/anonymous/['fr']": 4,
    "many/library/visitor/session/None": 4,
    "many/library/visitor/session/['fr']": 4,
    "many/library/visitor/swapped_user/None": 4,
    "many/library/visitor/swapped_user/['fr']": 4,
    "many/preview/alice/anonymous/None": 4,
    "many/preview/alice/anonymous/['fr']": 4,
    "many/preview/alice/session/None": 4,
    "many/preview/alice/session/['fr']": 4,
    "many/preview/alice/swapped_user/None": 4,
    "many/preview/alice/swapped_user/['fr']": 4,
    "many/preview/bob/anonymous/None": 4,
    "many/preview/bob/anonymous/['fr']": 4,
    "many/preview/bob/session/None": 4,
    "many/preview/bob/session/['fr']": 4,
    "many/preview/bob/swapped_user/None": 4,
    "many/preview/bob/swapped_user/['fr']": 4,
    "many/preview/visitor/anonymous/None": 4,
    "many/preview/visitor/anonymous/['fr']": 4,
    "many/preview/visitor/session/None": 4,
    "many/preview/visitor/session/['fr']": 4,
    "many/preview/visitor/swapped_user/None": 4,
    "many/preview/visitor/swapped_user/['fr']": 4,
    "many/visitor": 4,
}

QUERIES: dict[str, int] = {
    "alpha/card/alice/anonymous/None": 0,
    "alpha/card/alice/anonymous/['fr']": 0,
    "alpha/card/alice/none/None": 0,
    "alpha/card/alice/none/['fr']": 0,
    "alpha/card/alice/session/None": 0,
    "alpha/card/alice/session/['fr']": 0,
    "alpha/card/alice/swapped_user/None": 0,
    "alpha/card/alice/swapped_user/['fr']": 0,
    "alpha/card/bob/anonymous/None": 0,
    "alpha/card/bob/anonymous/['fr']": 0,
    "alpha/card/bob/none/None": 0,
    "alpha/card/bob/none/['fr']": 0,
    "alpha/card/bob/session/None": 0,
    "alpha/card/bob/session/['fr']": 0,
    "alpha/card/bob/swapped_user/None": 0,
    "alpha/card/bob/swapped_user/['fr']": 0,
    "alpha/card/visitor/anonymous/None": 0,
    "alpha/card/visitor/anonymous/['fr']": 0,
    "alpha/card/visitor/none/None": 0,
    "alpha/card/visitor/none/['fr']": 0,
    "alpha/card/visitor/session/None": 0,
    "alpha/card/visitor/session/['fr']": 0,
    "alpha/card/visitor/swapped_user/None": 0,
    "alpha/card/visitor/swapped_user/['fr']": 0,
    "alpha/library/alice/anonymous/None": 0,
    "alpha/library/alice/anonymous/['fr']": 0,
    "alpha/library/alice/none/None": 0,
    "alpha/library/alice/none/['fr']": 0,
    "alpha/library/alice/session/None": 1,
    "alpha/library/alice/session/['fr']": 1,
    "alpha/library/alice/swapped_user/None": 1,
    "alpha/library/alice/swapped_user/['fr']": 1,
    "alpha/library/bob/anonymous/None": 0,
    "alpha/library/bob/anonymous/['fr']": 0,
    "alpha/library/bob/none/None": 0,
    "alpha/library/bob/none/['fr']": 0,
    "alpha/library/bob/session/None": 1,
    "alpha/library/bob/session/['fr']": 1,
    "alpha/library/bob/swapped_user/None": 1,
    "alpha/library/bob/swapped_user/['fr']": 1,
    "alpha/library/visitor/anonymous/None": 0,
    "alpha/library/visitor/anonymous/['fr']": 0,
    "alpha/library/visitor/none/None": 0,
    "alpha/library/visitor/none/['fr']": 0,
    "alpha/library/visitor/session/None": 0,
    "alpha/library/visitor/session/['fr']": 0,
    "alpha/library/visitor/swapped_user/None": 0,
    "alpha/library/visitor/swapped_user/['fr']": 0,
    "alpha/preview/alice/anonymous/None": 0,
    "alpha/preview/alice/anonymous/['fr']": 0,
    "alpha/preview/alice/none/None": 0,
    "alpha/preview/alice/none/['fr']": 0,
    "alpha/preview/alice/session/None": 0,
    "alpha/preview/alice/session/['fr']": 0,
    "alpha/preview/alice/swapped_user/None": 0,
    "alpha/preview/alice/swapped_user/['fr']": 0,
    "alpha/preview/bob/anonymous/None": 0,
    "alpha/preview/bob/anonymous/['fr']": 0,
    "alpha/preview/bob/none/None": 0,
    "alpha/preview/bob/none/['fr']": 0,
    "alpha/preview/bob/session/None": 0,
    "alpha/preview/bob/session/['fr']": 0,
    "alpha/preview/bob/swapped_user/None": 0,
    "alpha/preview/bob/swapped_user/['fr']": 0,
    "alpha/preview/visitor/anonymous/None": 0,
    "alpha/preview/visitor/anonymous/['fr']": 0,
    "alpha/preview/visitor/none/None": 0,
    "alpha/preview/visitor/none/['fr']": 0,
    "alpha/preview/visitor/session/None": 0,
    "alpha/preview/visitor/session/['fr']": 0,
    "alpha/preview/visitor/swapped_user/None": 0,
    "alpha/preview/visitor/swapped_user/['fr']": 0,
    "bare/alpha/library": 1,
    "bare/alpha/preview": 1,
    "bare/gamma/library": 1,
    "bare/gamma/preview": 1,
    "beta/card/alice/anonymous/None": 0,
    "beta/card/alice/anonymous/['fr']": 0,
    "beta/card/alice/none/None": 0,
    "beta/card/alice/none/['fr']": 0,
    "beta/card/alice/session/None": 0,
    "beta/card/alice/session/['fr']": 0,
    "beta/card/alice/swapped_user/None": 0,
    "beta/card/alice/swapped_user/['fr']": 0,
    "beta/card/bob/anonymous/None": 0,
    "beta/card/bob/anonymous/['fr']": 0,
    "beta/card/bob/none/None": 0,
    "beta/card/bob/none/['fr']": 0,
    "beta/card/bob/session/None": 0,
    "beta/card/bob/session/['fr']": 0,
    "beta/card/bob/swapped_user/None": 0,
    "beta/card/bob/swapped_user/['fr']": 0,
    "beta/card/visitor/anonymous/None": 0,
    "beta/card/visitor/anonymous/['fr']": 0,
    "beta/card/visitor/none/None": 0,
    "beta/card/visitor/none/['fr']": 0,
    "beta/card/visitor/session/None": 0,
    "beta/card/visitor/session/['fr']": 0,
    "beta/card/visitor/swapped_user/None": 0,
    "beta/card/visitor/swapped_user/['fr']": 0,
    "beta/library/alice/anonymous/None": 0,
    "beta/library/alice/anonymous/['fr']": 0,
    "beta/library/alice/none/None": 0,
    "beta/library/alice/none/['fr']": 0,
    "beta/library/alice/session/None": 1,
    "beta/library/alice/session/['fr']": 1,
    "beta/library/alice/swapped_user/None": 1,
    "beta/library/alice/swapped_user/['fr']": 1,
    "beta/library/bob/anonymous/None": 0,
    "beta/library/bob/anonymous/['fr']": 0,
    "beta/library/bob/none/None": 0,
    "beta/library/bob/none/['fr']": 0,
    "beta/library/bob/session/None": 1,
    "beta/library/bob/session/['fr']": 1,
    "beta/library/bob/swapped_user/None": 1,
    "beta/library/bob/swapped_user/['fr']": 1,
    "beta/library/visitor/anonymous/None": 0,
    "beta/library/visitor/anonymous/['fr']": 0,
    "beta/library/visitor/none/None": 0,
    "beta/library/visitor/none/['fr']": 0,
    "beta/library/visitor/session/None": 0,
    "beta/library/visitor/session/['fr']": 0,
    "beta/library/visitor/swapped_user/None": 0,
    "beta/library/visitor/swapped_user/['fr']": 0,
    "beta/preview/alice/anonymous/None": 0,
    "beta/preview/alice/anonymous/['fr']": 0,
    "beta/preview/alice/none/None": 0,
    "beta/preview/alice/none/['fr']": 0,
    "beta/preview/alice/session/None": 0,
    "beta/preview/alice/session/['fr']": 0,
    "beta/preview/alice/swapped_user/None": 0,
    "beta/preview/alice/swapped_user/['fr']": 0,
    "beta/preview/bob/anonymous/None": 0,
    "beta/preview/bob/anonymous/['fr']": 0,
    "beta/preview/bob/none/None": 0,
    "beta/preview/bob/none/['fr']": 0,
    "beta/preview/bob/session/None": 0,
    "beta/preview/bob/session/['fr']": 0,
    "beta/preview/bob/swapped_user/None": 0,
    "beta/preview/bob/swapped_user/['fr']": 0,
    "beta/preview/visitor/anonymous/None": 0,
    "beta/preview/visitor/anonymous/['fr']": 0,
    "beta/preview/visitor/none/None": 0,
    "beta/preview/visitor/none/['fr']": 0,
    "beta/preview/visitor/session/None": 0,
    "beta/preview/visitor/session/['fr']": 0,
    "beta/preview/visitor/swapped_user/None": 0,
    "beta/preview/visitor/swapped_user/['fr']": 0,
    "collaborators/alice/anonymous": 1,
    "collaborators/alice/none": 1,
    "collaborators/alice/session": 1,
    "collaborators/alice/swapped_user": 1,
    "collaborators/bob/anonymous": 1,
    "collaborators/bob/none": 1,
    "collaborators/bob/session": 1,
    "collaborators/bob/swapped_user": 1,
    "collaborators/visitor/anonymous": 1,
    "collaborators/visitor/none": 1,
    "collaborators/visitor/session": 1,
    "collaborators/visitor/swapped_user": 1,
    "delta/card/alice/anonymous/None": 0,
    "delta/card/alice/anonymous/['fr']": 0,
    "delta/card/alice/none/None": 0,
    "delta/card/alice/none/['fr']": 0,
    "delta/card/alice/session/None": 0,
    "delta/card/alice/session/['fr']": 0,
    "delta/card/alice/swapped_user/None": 0,
    "delta/card/alice/swapped_user/['fr']": 0,
    "delta/card/bob/anonymous/None": 0,
    "delta/card/bob/anonymous/['fr']": 0,
    "delta/card/bob/none/None": 0,
    "delta/card/bob/none/['fr']": 0,
    "delta/card/bob/session/None": 0,
    "delta/card/bob/session/['fr']": 0,
    "delta/card/bob/swapped_user/None": 0,
    "delta/card/bob/swapped_user/['fr']": 0,
    "delta/card/visitor/anonymous/None": 0,
    "delta/card/visitor/anonymous/['fr']": 0,
    "delta/card/visitor/none/None": 0,
    "delta/card/visitor/none/['fr']": 0,
    "delta/card/visitor/session/None": 0,
    "delta/card/visitor/session/['fr']": 0,
    "delta/card/visitor/swapped_user/None": 0,
    "delta/card/visitor/swapped_user/['fr']": 0,
    "delta/library/alice/anonymous/None": 0,
    "delta/library/alice/anonymous/['fr']": 0,
    "delta/library/alice/none/None": 0,
    "delta/library/alice/none/['fr']": 0,
    "delta/library/alice/session/None": 1,
    "delta/library/alice/session/['fr']": 1,
    "delta/library/alice/swapped_user/None": 1,
    "delta/library/alice/swapped_user/['fr']": 1,
    "delta/library/bob/anonymous/None": 0,
    "delta/library/bob/anonymous/['fr']": 0,
    "delta/library/bob/none/None": 0,
    "delta/library/bob/none/['fr']": 0,
    "delta/library/bob/session/None": 1,
    "delta/library/bob/session/['fr']": 1,
    "delta/library/bob/swapped_user/None": 1,
    "delta/library/bob/swapped_user/['fr']": 1,
    "delta/library/visitor/anonymous/None": 0,
    "delta/library/visitor/anonymous/['fr']": 0,
    "delta/library/visitor/none/None": 0,
    "delta/library/visitor/none/['fr']": 0,
    "delta/library/visitor/session/None": 0,
    "delta/library/visitor/session/['fr']": 0,
    "delta/library/visitor/swapped_user/None": 0,
    "delta/library/visitor/swapped_user/['fr']": 0,
    "delta/preview/alice/anonymous/None": 0,
    "delta/preview/alice/anonymous/['fr']": 0,
    "delta/preview/alice/none/None": 0,
    "delta/preview/alice/none/['fr']": 0,
    "delta/preview/alice/session/None": 0,
    "delta/preview/alice/session/['fr']": 0,
    "delta/preview/alice/swapped_user/None": 0,
    "delta/preview/alice/swapped_user/['fr']": 0,
    "delta/preview/bob/anonymous/None": 0,
    "delta/preview/bob/anonymous/['fr']": 0,
    "delta/preview/bob/none/None": 0,
    "delta/preview/bob/none/['fr']": 0,
    "delta/preview/bob/session/None": 0,
    "delta/preview/bob/session/['fr']": 0,
    "delta/preview/bob/swapped_user/None": 0,
    "delta/preview/bob/swapped_user/['fr']": 0,
    "delta/preview/visitor/anonymous/None": 0,
    "delta/preview/visitor/anonymous/['fr']": 0,
    "delta/preview/visitor/none/None": 0,
    "delta/preview/visitor/none/['fr']": 0,
    "delta/preview/visitor/session/None": 0,
    "delta/preview/visitor/session/['fr']": 0,
    "delta/preview/visitor/swapped_user/None": 0,
    "delta/preview/visitor/swapped_user/['fr']": 0,
    "detail/alpha/alice/anonymous/None": 14,
    "detail/alpha/alice/none/None": 13,
    "detail/alpha/alice/session/None": 19,
    "detail/alpha/alice/session/['fr']": 9,
    "detail/alpha/alice/swapped_user/None": 19,
    "detail/alpha/bob/session/None": 19,
    "detail/alpha/bob/swapped_user/None": 19,
    "detail/alpha/visitor/anonymous/None": 14,
    "detail/beta/unprefetched-history": 16,
    "detail/gamma/alice/session/None": 10,
    "empty/card/alice/anonymous": 0,
    "empty/card/alice/none": 0,
    "empty/card/alice/session": 0,
    "empty/card/alice/swapped_user": 0,
    "empty/card/bob/anonymous": 0,
    "empty/card/bob/none": 0,
    "empty/card/bob/session": 0,
    "empty/card/bob/swapped_user": 0,
    "empty/card/visitor/anonymous": 0,
    "empty/card/visitor/none": 0,
    "empty/card/visitor/session": 0,
    "empty/card/visitor/swapped_user": 0,
    "empty/detail/alice/anonymous": 0,
    "empty/detail/alice/none": 0,
    "empty/detail/alice/session": 0,
    "empty/detail/alice/swapped_user": 0,
    "empty/detail/bob/anonymous": 0,
    "empty/detail/bob/none": 0,
    "empty/detail/bob/session": 0,
    "empty/detail/bob/swapped_user": 0,
    "empty/detail/visitor/anonymous": 0,
    "empty/detail/visitor/none": 0,
    "empty/detail/visitor/session": 0,
    "empty/detail/visitor/swapped_user": 0,
    "gamma/card/alice/anonymous/None": 0,
    "gamma/card/alice/anonymous/['fr']": 0,
    "gamma/card/alice/none/None": 0,
    "gamma/card/alice/none/['fr']": 0,
    "gamma/card/alice/session/None": 0,
    "gamma/card/alice/session/['fr']": 0,
    "gamma/card/alice/swapped_user/None": 0,
    "gamma/card/alice/swapped_user/['fr']": 0,
    "gamma/card/bob/anonymous/None": 0,
    "gamma/card/bob/anonymous/['fr']": 0,
    "gamma/card/bob/none/None": 0,
    "gamma/card/bob/none/['fr']": 0,
    "gamma/card/bob/session/None": 0,
    "gamma/card/bob/session/['fr']": 0,
    "gamma/card/bob/swapped_user/None": 0,
    "gamma/card/bob/swapped_user/['fr']": 0,
    "gamma/card/visitor/anonymous/None": 0,
    "gamma/card/visitor/anonymous/['fr']": 0,
    "gamma/card/visitor/none/None": 0,
    "gamma/card/visitor/none/['fr']": 0,
    "gamma/card/visitor/session/None": 0,
    "gamma/card/visitor/session/['fr']": 0,
    "gamma/card/visitor/swapped_user/None": 0,
    "gamma/card/visitor/swapped_user/['fr']": 0,
    "gamma/library/alice/anonymous/None": 0,
    "gamma/library/alice/anonymous/['fr']": 0,
    "gamma/library/alice/none/None": 0,
    "gamma/library/alice/none/['fr']": 0,
    "gamma/library/alice/session/None": 1,
    "gamma/library/alice/session/['fr']": 1,
    "gamma/library/alice/swapped_user/None": 1,
    "gamma/library/alice/swapped_user/['fr']": 1,
    "gamma/library/bob/anonymous/None": 0,
    "gamma/library/bob/anonymous/['fr']": 0,
    "gamma/library/bob/none/None": 0,
    "gamma/library/bob/none/['fr']": 0,
    "gamma/library/bob/session/None": 1,
    "gamma/library/bob/session/['fr']": 1,
    "gamma/library/bob/swapped_user/None": 1,
    "gamma/library/bob/swapped_user/['fr']": 1,
    "gamma/library/visitor/anonymous/None": 0,
    "gamma/library/visitor/anonymous/['fr']": 0,
    "gamma/library/visitor/none/None": 0,
    "gamma/library/visitor/none/['fr']": 0,
    "gamma/library/visitor/session/None": 0,
    "gamma/library/visitor/session/['fr']": 0,
    "gamma/library/visitor/swapped_user/None": 0,
    "gamma/library/visitor/swapped_user/['fr']": 0,
    "gamma/preview/alice/anonymous/None": 0,
    "gamma/preview/alice/anonymous/['fr']": 0,
    "gamma/preview/alice/none/None": 0,
    "gamma/preview/alice/none/['fr']": 0,
    "gamma/preview/alice/session/None": 0,
    "gamma/preview/alice/session/['fr']": 0,
    "gamma/preview/alice/swapped_user/None": 0,
    "gamma/preview/alice/swapped_user/['fr']": 0,
    "gamma/preview/bob/anonymous/None": 0,
    "gamma/preview/bob/anonymous/['fr']": 0,
    "gamma/preview/bob/none/None": 0,
    "gamma/preview/bob/none/['fr']": 0,
    "gamma/preview/bob/session/None": 0,
    "gamma/preview/bob/session/['fr']": 0,
    "gamma/preview/bob/swapped_user/None": 0,
    "gamma/preview/bob/swapped_user/['fr']": 0,
    "gamma/preview/visitor/anonymous/None": 0,
    "gamma/preview/visitor/anonymous/['fr']": 0,
    "gamma/preview/visitor/none/None": 0,
    "gamma/preview/visitor/none/['fr']": 0,
    "gamma/preview/visitor/session/None": 0,
    "gamma/preview/visitor/session/['fr']": 0,
    "gamma/preview/visitor/swapped_user/None": 0,
    "gamma/preview/visitor/swapped_user/['fr']": 0,
    "history/anonymous/many": 0,
    "history/anonymous/row0": 0,
    "history/anonymous/row1": 0,
    "history/none/many": 0,
    "history/none/row0": 0,
    "history/none/row1": 0,
    "history/session/many": 0,
    "history/session/row0": 0,
    "history/session/row1": 0,
    "history/swapped_user/many": 0,
    "history/swapped_user/row0": 0,
    "history/swapped_user/row1": 0,
    "items/alice/anonymous": 0,
    "items/alice/none": 0,
    "items/alice/session": 0,
    "items/alice/swapped_user": 0,
    "items/bob/anonymous": 0,
    "items/bob/none": 0,
    "items/bob/session": 0,
    "items/bob/swapped_user": 0,
    "items/visitor/anonymous": 0,
    "items/visitor/none": 0,
    "items/visitor/session": 0,
    "items/visitor/swapped_user": 0,
    "many/alice": 0,
    "many/bob": 0,
    "many/card/alice/anonymous/None": 0,
    "many/card/alice/anonymous/['fr']": 0,
    "many/card/alice/session/None": 0,
    "many/card/alice/session/['fr']": 0,
    "many/card/alice/swapped_user/None": 0,
    "many/card/alice/swapped_user/['fr']": 0,
    "many/card/bob/anonymous/None": 0,
    "many/card/bob/anonymous/['fr']": 0,
    "many/card/bob/session/None": 0,
    "many/card/bob/session/['fr']": 0,
    "many/card/bob/swapped_user/None": 0,
    "many/card/bob/swapped_user/['fr']": 0,
    "many/card/visitor/anonymous/None": 0,
    "many/card/visitor/anonymous/['fr']": 0,
    "many/card/visitor/session/None": 0,
    "many/card/visitor/session/['fr']": 0,
    "many/card/visitor/swapped_user/None": 0,
    "many/card/visitor/swapped_user/['fr']": 0,
    "many/library/alice/anonymous/None": 0,
    "many/library/alice/anonymous/['fr']": 0,
    "many/library/alice/session/None": 0,
    "many/library/alice/session/['fr']": 0,
    "many/library/alice/swapped_user/None": 0,
    "many/library/alice/swapped_user/['fr']": 0,
    "many/library/bob/anonymous/None": 0,
    "many/library/bob/anonymous/['fr']": 0,
    "many/library/bob/session/None": 0,
    "many/library/bob/session/['fr']": 0,
    "many/library/bob/swapped_user/None": 0,
    "many/library/bob/swapped_user/['fr']": 0,
    "many/library/visitor/anonymous/None": 0,
    "many/library/visitor/anonymous/['fr']": 0,
    "many/library/visitor/session/None": 0,
    "many/library/visitor/session/['fr']": 0,
    "many/library/visitor/swapped_user/None": 0,
    "many/library/visitor/swapped_user/['fr']": 0,
    "many/preview/alice/anonymous/None": 0,
    "many/preview/alice/anonymous/['fr']": 0,
    "many/preview/alice/session/None": 0,
    "many/preview/alice/session/['fr']": 0,
    "many/preview/alice/swapped_user/None": 0,
    "many/preview/alice/swapped_user/['fr']": 0,
    "many/preview/bob/anonymous/None": 0,
    "many/preview/bob/anonymous/['fr']": 0,
    "many/preview/bob/session/None": 0,
    "many/preview/bob/session/['fr']": 0,
    "many/preview/bob/swapped_user/None": 0,
    "many/preview/bob/swapped_user/['fr']": 0,
    "many/preview/visitor/anonymous/None": 0,
    "many/preview/visitor/anonymous/['fr']": 0,
    "many/preview/visitor/session/None": 0,
    "many/preview/visitor/session/['fr']": 0,
    "many/preview/visitor/swapped_user/None": 0,
    "many/preview/visitor/swapped_user/['fr']": 0,
    "many/visitor": 0,
    "preview/alice/anonymous": 0,
    "preview/alice/none": 0,
    "preview/alice/session": 0,
    "preview/alice/swapped_user": 0,
    "preview/bob/anonymous": 0,
    "preview/bob/none": 0,
    "preview/bob/session": 0,
    "preview/bob/swapped_user": 0,
    "preview/visitor/anonymous": 0,
    "preview/visitor/none": 0,
    "preview/visitor/session": 0,
    "preview/visitor/swapped_user": 0,
    "private/card/alice/anonymous": 0,
    "private/card/alice/none": 0,
    "private/card/alice/session": 0,
    "private/card/alice/swapped_user": 0,
    "private/card/bob/anonymous": 0,
    "private/card/bob/none": 0,
    "private/card/bob/session": 0,
    "private/card/bob/swapped_user": 0,
    "private/card/visitor/anonymous": 0,
    "private/card/visitor/none": 0,
    "private/card/visitor/session": 0,
    "private/card/visitor/swapped_user": 0,
    "private/detail/alice/anonymous": 0,
    "private/detail/alice/none": 0,
    "private/detail/alice/session": 0,
    "private/detail/alice/swapped_user": 0,
    "private/detail/bob/anonymous": 0,
    "private/detail/bob/none": 0,
    "private/detail/bob/session": 0,
    "private/detail/bob/swapped_user": 0,
    "private/detail/visitor/anonymous": 0,
    "private/detail/visitor/none": 0,
    "private/detail/visitor/session": 0,
    "private/detail/visitor/swapped_user": 0,
    "public/card/alice/anonymous": 0,
    "public/card/alice/none": 0,
    "public/card/alice/session": 0,
    "public/card/alice/swapped_user": 0,
    "public/card/bob/anonymous": 0,
    "public/card/bob/none": 0,
    "public/card/bob/session": 0,
    "public/card/bob/swapped_user": 0,
    "public/card/visitor/anonymous": 0,
    "public/card/visitor/none": 0,
    "public/card/visitor/session": 0,
    "public/card/visitor/swapped_user": 0,
    "public/detail/alice/anonymous": 0,
    "public/detail/alice/none": 0,
    "public/detail/alice/session": 0,
    "public/detail/alice/swapped_user": 0,
    "public/detail/bob/anonymous": 0,
    "public/detail/bob/none": 0,
    "public/detail/bob/session": 0,
    "public/detail/bob/swapped_user": 0,
    "public/detail/visitor/anonymous": 0,
    "public/detail/visitor/none": 0,
    "public/detail/visitor/session": 0,
    "public/detail/visitor/swapped_user": 0,
    "secret/card/alice/anonymous": 0,
    "secret/card/alice/none": 0,
    "secret/card/alice/session": 0,
    "secret/card/alice/swapped_user": 0,
    "secret/card/bob/anonymous": 0,
    "secret/card/bob/none": 0,
    "secret/card/bob/session": 0,
    "secret/card/bob/swapped_user": 0,
    "secret/card/visitor/anonymous": 0,
    "secret/card/visitor/none": 0,
    "secret/card/visitor/session": 0,
    "secret/card/visitor/swapped_user": 0,
    "secret/detail/alice/anonymous": 0,
    "secret/detail/alice/none": 0,
    "secret/detail/alice/session": 0,
    "secret/detail/alice/swapped_user": 0,
    "secret/detail/bob/anonymous": 0,
    "secret/detail/bob/none": 0,
    "secret/detail/bob/session": 0,
    "secret/detail/bob/swapped_user": 0,
    "secret/detail/visitor/anonymous": 0,
    "secret/detail/visitor/none": 0,
    "secret/detail/visitor/session": 0,
    "secret/detail/visitor/swapped_user": 0,
    "similar/card/anonymous": 0,
    "similar/card/none": 0,
    "similar/card/session": 0,
    "similar/card/swapped_user": 0,
    "similar/detail": 14,
    "similar/library/anonymous": 0,
    "similar/library/none": 0,
    "similar/library/session": 1,
    "similar/library/swapped_user": 1,
    "similar/preview/anonymous": 0,
    "similar/preview/none": 0,
    "similar/preview/session": 0,
    "similar/preview/swapped_user": 0,
}

ANON_IP = "203.0.113.7"


def _build(
    payload: type[ProfiledPayload[Any]], obj: Any, *, many: bool = False, **kwargs: Any
) -> Any:
    """The payload's output for ``obj`` (or for an iterable of them), built with a fresh instance."""
    instance = payload(**kwargs)
    return instance.build_many(obj) if many else instance.build(obj)


def _contexts(viewer: CustomUser | None) -> dict[str, dict[str, Any]]:
    """The request shapes the routers pass: none, an anonymous request, a session user and a token
    user swapped in with ``_ViewerRequest`` (Ninja leaves ``request.user`` anonymous for tokens)."""
    user = viewer if viewer is not None else AnonymousUser()
    anonymous = RequestFactory().get("/", REMOTE_ADDR=ANON_IP)
    anonymous.user = AnonymousUser()
    session = RequestFactory().get("/", REMOTE_ADDR=ANON_IP)
    session.user = user
    token = RequestFactory().get("/", REMOTE_ADDR=ANON_IP)
    return {
        "none": {},
        "anonymous": {"request": anonymous},
        "session": {"request": session},
        "swapped_user": {"request": _ViewerRequest(token, user)},
    }


def _viewer_name(viewer: CustomUser | None) -> str:
    return viewer.username if viewer is not None else "visitor"


def _with_library_bookmark(novel: Novel, owner: CustomUser | None) -> Novel:
    """What the library view attaches to a library item: the owner's bookmark and star rating."""
    if owner is None:
        return novel
    bookmark = (
        NovelBookmark.objects.select_related("folder")
        .filter(user=owner, novel=novel)
        .first()
    )
    if bookmark is not None:
        cast(Any, bookmark).owner_rating = (
            NovelRating.objects.filter(user=owner, novel=novel)
            .values_list("rating", flat=True)
            .first()
        )
        cast(Any, novel).library_bookmark = bookmark
    return novel


class _NovelFixtures(TestCase):
    """Four novels with different shapes, users with a library and lists, and a reader's history."""

    def setUp(self) -> None:
        self.alice = CustomUser.objects.create_user(
            username="alice", email="alice@example.test", password="pw"
        )
        self.alice.profile_pic = "profile_pics/alice.png"
        self.alice.save()
        self.bob = CustomUser.objects.create_user(
            username="bob", email="bob@example.test", password="pw"
        )
        self.reader = CustomUser.objects.create_user(
            username="reader", email="reader@example.test", password="pw"
        )

        # Alpha: two sources, one on a dead site with a non-ASCII title; both have cover files.
        self.alpha = make_novel("Alpha Ünï ✨", "alpha")
        self.alpha_src = NovelFromSource.objects.get(novel=self.alpha)
        NovelFromSource.objects.filter(pk=self.alpha_src.pk).update(
            source_folder="alpha-src",
            cover_file="cover.jpg",
            cover_min_file="cover_min.jpg",
            overview_picture_file="overview.jpg",
            total_views=107,
            upvotes=7,
            downvotes=2,
            chapters_count=4,
            available_chapters_count=3,
        )
        self.french = make_source(
            self.alpha,
            language="fr",
            external=ExternalSource.objects.create(
                source_name="fr-dead", status="dead"
            ),
            title="Dé ✨",
            source_url="http://alpha/fr",
        )
        NovelFromSource.objects.filter(pk=self.french.pk).update(
            source_folder="alpha-fr",
            cover_file="cover.jpg",
            cover_min_file="cover_min.jpg",
            overview_picture_file="overview.jpg",
            total_views=7,
        )
        WeeklySourceView.objects.create(
            source=self.alpha_src, day=timezone.localdate(), views=3
        )
        chapter = Chapter.objects.create(
            novel_from_source=self.alpha_src,
            chapter_id=1,
            url="http://alpha/1",
            title="Un œuf ✨",
            has_content=True,
        )
        ReadingHistory.objects.create(
            user=self.reader,
            novel=self.alpha,
            source=self.alpha_src,
            current_chapter=chapter,
            position=0.4,
        )

        # Beta: one source with no cover files (null images); alice's history on it has no chapter yet.
        self.beta = make_novel("Beta", "beta")
        self.beta_src = NovelFromSource.objects.get(novel=self.beta)
        ReadingHistory.objects.create(
            user=self.alice, novel=self.beta, source=self.beta_src, current_chapter=None
        )

        ReadingHistory.objects.create(
            user=self.reader,
            novel=self.beta,
            source=self.beta_src,
            current_chapter=None,
        )

        # Gamma: no sources at all, so no canonical source and no suggested source.
        self.gamma = bare_novel("gamma")

        # Delta: adult, so the lists drop it for viewers who may not see it.
        self.delta = make_novel("Delta", "delta")
        set_adult(NovelFromSource.objects.get(novel=self.delta))

        # Ratings: alice rates alpha, an anonymous visitor (by IP) rates it too; beta has none.
        NovelRating.objects.create(novel=self.alpha, user=self.alice, rating=4)
        NovelRating.objects.create(novel=self.alpha, ip_address=ANON_IP, rating=2)

        # Library: alice's bookmark on alpha has a folder and a note; bob bookmarks alpha without one.
        folder = LibraryFolder.objects.create(user=self.alice, name="Lecture ✨")
        NovelBookmark.objects.create(
            user=self.alice, novel=self.alpha, folder=folder, note="Très bien"
        )
        NovelBookmark.objects.create(user=self.alice, novel=self.beta, note=None)
        NovelBookmark.objects.create(user=self.bob, novel=self.alpha)

        NovelSimilarity.objects.create(
            from_novel=self.alpha, to_novel=self.beta, similarity=0.8
        )
        NovelSimilarity.objects.create(
            from_novel=self.alpha, to_novel=self.delta, similarity=0.5
        )

        # Reading lists: alice's public list (with an adult item), her private list shared with bob as an
        # editor, an empty public list, and bob's private list that alice cannot see.
        self.public = ReadingList.objects.create(
            title="Picks ✨", description="Déjà lu", user=self.alice, is_public=True
        )
        ReadingListItem.objects.create(
            reading_list=self.public, novel=self.alpha, note="ok", position=1
        )
        ReadingListItem.objects.create(
            reading_list=self.public, novel=self.beta, note=None, position=2
        )
        ReadingListItem.objects.create(
            reading_list=self.public, novel=self.delta, position=3
        )
        self.private = ReadingList.objects.create(
            title="Privée", description=None, user=self.alice, is_public=False
        )
        ReadingListItem.objects.create(
            reading_list=self.private, novel=self.alpha, position=1
        )
        ReadingListCollaborator.objects.create(
            reading_list=self.private,
            user=self.bob,
            role=ReadingListCollaborator.EDITOR,
        )
        self.empty = ReadingList.objects.create(
            title="Vide", user=self.alice, is_public=True
        )
        self.bob_private = ReadingList.objects.create(
            title="Secret de Bob", user=self.bob, is_public=False
        )
        ReadingListItem.objects.create(
            reading_list=self.bob_private, novel=self.beta, position=1
        )

    def viewers(self) -> list[CustomUser | None]:
        return [self.alice, self.bob, None]

    def novel(
        self,
        pk: Any,
        profile: str,
        viewer: CustomUser | None,
        languages: list[str] | None,
    ) -> Novel:
        """The novel as the router fetches it for ``profile``: annotated and prefetched."""
        return novel_queryset(
            Novel.objects.filter(pk=pk),
            user=viewer,
            profile=profile,
            ip=ANON_IP,
            languages=languages,
        ).get()

    def reading_list(self, pk: Any, viewer: CustomUser | None) -> ReadingList:
        return reading_lists_queryset(user=viewer, full=True).get(pk=pk)

    def lists_queryset(self, viewer: CustomUser | None) -> QuerySet[ReadingList]:
        return reading_lists_queryset(user=viewer, full=False).order_by("pk")


def _novel_scenario(
    test: _NovelFixtures,
    novel: Novel,
    profile: str,
    viewer: CustomUser | None,
    context_name: str,
    context: dict[str, Any],
    languages: list[str] | None,
) -> Scenario:
    scoped: dict[str, Any] = dict(context)
    if languages:
        scoped["languages"] = languages
    fetched = test.novel(novel.pk, profile, viewer, languages)
    if profile == "library":
        fetched = _with_library_bookmark(fetched, viewer)
    return (
        f"{novel.slug}/{profile}/{_viewer_name(viewer)}/{context_name}/{languages}",
        f"NovelPayload.{profile}",
        partial(_build, NovelPayload, fetched, profile=profile, context=scoped),
    )


def _card_scenarios(test: _NovelFixtures) -> list[Scenario]:
    scenarios: list[Scenario] = []
    for viewer in test.viewers():
        for context_name, context in _contexts(viewer).items():
            for languages in (None, ["fr"]):
                for profile in ("card", "library", "preview"):
                    for novel in (test.alpha, test.beta, test.gamma, test.delta):
                        scenarios.append(
                            _novel_scenario(
                                test,
                                novel,
                                profile,
                                viewer,
                                context_name,
                                context,
                                languages,
                            )
                        )
    return scenarios


def _bare_scenarios(test: _NovelFixtures) -> list[Scenario]:
    """Without the card annotations only the profiles that read none of them build; card and detail
    fail loudly (AttributeError) and are asserted by the tests. Un-annotated alpha detail is skipped:
    detail lists the sources first, and each source's ``external_source`` lazy-loads, which queryguard
    fails as an N+1 first. Production always annotates (``novel_queryset``)."""
    scenarios: list[Scenario] = []
    context: dict[str, Any] = {"request": None}
    for profile in NovelPayload.profiles:
        if profile in ("card", "detail"):
            continue
        novels = (test.alpha, test.gamma)
        for novel in novels:
            scenarios.append(
                (
                    f"bare/{novel.slug}/{profile}",
                    f"NovelPayload.{profile}",
                    partial(
                        _build,
                        NovelPayload,
                        Novel.objects.get(pk=novel.pk),
                        profile=profile,
                        context=context,
                    ),
                )
            )
    return scenarios


def _detail_scenario(
    test: _NovelFixtures,
    viewer: CustomUser | None,
    context_name: str,
    languages: list[str] | None,
    novel: Novel,
) -> Scenario:
    """One detail build. Each detail case is its own test: queryguard flags the similar-novel
    prefetch when one test repeats it, so a test builds the detail profile once."""
    context = dict(_contexts(viewer)[context_name])
    if languages:
        context["languages"] = languages
    fetched = test.novel(novel.pk, "detail", viewer, languages)
    return (
        f"detail/{novel.slug}/{_viewer_name(viewer)}/{context_name}/{languages}",
        "NovelPayload.detail",
        partial(_build, NovelPayload, fetched, profile="detail", context=context),
    )


def _many_scenario(
    test: _NovelFixtures,
    profile: str,
    viewer: CustomUser | None,
    context_name: str,
    languages: list[str] | None,
) -> Scenario:
    """The fixture novels as one router page, annotated and prefetched. Library items get the bookmark and
    the ``user_bookmarks`` flag that ``services/library.py`` sets."""
    context = dict(_contexts(viewer)[context_name])
    if languages:
        context["languages"] = languages
    novels = list(
        novel_queryset(
            Novel.objects.order_by("pk"),
            user=viewer,
            profile=profile,
            ip=ANON_IP,
            languages=languages,
        )
    )
    if profile == "library":
        for novel in novels:
            _with_library_bookmark(novel, viewer)
            cast(Any, novel).user_bookmarks = (
                [True] if getattr(novel, "library_bookmark", None) else []
            )
    return (
        f"many/{profile}/{_viewer_name(viewer)}/{context_name}/{languages}",
        f"many:NovelPayload.{profile}",
        partial(
            _build, NovelPayload, novels, many=True, profile=profile, context=context
        ),
    )


class NovelPayloadParityTests(_NovelFixtures):
    def test_card_library_and_preview_match_their_snapshots(self) -> None:
        for measured in measure(_card_scenarios(self)):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_bare_novel_matches_the_profiles_that_read_no_counters(self) -> None:
        for measured in measure(_bare_scenarios(self)):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)
        for profile in ("card", "detail"):
            for novel in (self.alpha, self.gamma):
                if profile == "detail" and novel is self.alpha:
                    continue
                with self.assertRaisesMessage(AttributeError, "card_"):
                    _build(
                        NovelPayload,
                        Novel.objects.get(pk=novel.pk),
                        profile=profile,
                        context={"request": None},
                    )

    def _assert_detail(
        self,
        viewer: CustomUser | None,
        context_name: str,
        languages: list[str] | None,
        novel: Novel,
    ) -> None:
        scenario = _detail_scenario(self, viewer, context_name, languages, novel)
        for measured in measure([scenario]):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_detail_alice_no_request(self) -> None:
        self._assert_detail(self.alice, "none", None, self.alpha)

    def test_detail_alice_anonymous_request(self) -> None:
        self._assert_detail(self.alice, "anonymous", None, self.alpha)

    def test_detail_alice_session(self) -> None:
        self._assert_detail(self.alice, "session", None, self.alpha)

    def test_detail_alice_token_swapped_user(self) -> None:
        self._assert_detail(self.alice, "swapped_user", None, self.alpha)

    def test_detail_bob_session_bookmark_without_folder(self) -> None:
        self._assert_detail(self.bob, "session", None, self.alpha)

    def test_detail_bob_token_swapped_user(self) -> None:
        self._assert_detail(self.bob, "swapped_user", None, self.alpha)

    def test_detail_anonymous_rated_by_ip(self) -> None:
        self._assert_detail(None, "anonymous", None, self.alpha)

    def test_detail_language_scope_french(self) -> None:
        self._assert_detail(self.alice, "session", ["fr"], self.alpha)

    def test_detail_novel_without_sources(self) -> None:
        self._assert_detail(self.alice, "session", None, self.gamma)

    def test_detail_without_prefetched_history_matches_its_snapshot(self) -> None:
        """The viewer's progress is not prefetched (``user=None``), so the payload looks it up itself and
        memoises it for ``get_reading_history`` and ``get_reading_source``. Alice's history is on beta."""
        fetched = novel_queryset(
            Novel.objects.filter(pk=self.beta.pk),
            user=None,
            profile="detail",
            ip=ANON_IP,
        ).get()
        scenario = (
            "detail/beta/unprefetched-history",
            "NovelPayload.detail",
            partial(
                _build,
                NovelPayload,
                fetched,
                profile="detail",
                context=_contexts(self.alice)["session"],
            ),
        )
        for measured in measure([scenario]):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_similar_novel_detail_matches_its_snapshot(self) -> None:
        """The similarity-carrying card, in the one profile whose similar-novel list it builds."""
        scoped = {**_contexts(self.alice)["session"], "similarity": 0.8}
        fetched = self.novel(self.beta.pk, "detail", self.alice, None)
        scenario = (
            "similar/detail",
            "SimilarNovelPayload.detail",
            partial(
                _build,
                SimilarNovelPayload,
                fetched,
                profile="detail",
                context=scoped,
            ),
        )
        for measured in measure([scenario]):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_similar_novel_cards_match_their_snapshots(self) -> None:
        scenarios: list[Scenario] = []
        for profile in ("card", "library", "preview"):
            for context_name, context in _contexts(self.alice).items():
                scoped = {**context, "similarity": 0.8}
                fetched = self.novel(self.beta.pk, profile, self.alice, None)
                scenarios.append(
                    (
                        f"similar/{profile}/{context_name}",
                        f"SimilarNovelPayload.{profile}",
                        partial(
                            _build,
                            SimilarNovelPayload,
                            fetched,
                            profile=profile,
                            context=scoped,
                        ),
                    )
                )
        for measured in measure(scenarios):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_snapshot_keys_are_the_profile_fields(self) -> None:
        for payload_class, key in (
            (NovelPayload, "NovelPayload"),
            (SimilarNovelPayload, "SimilarNovelPayload"),
            (ReadingHistoryListItemPayload, "ReadingHistoryListItemPayload"),
        ):
            for profile, names in payload_class.profiles.items():
                snapshot = SHAPES[f"{key}.{profile}"]
                self.assertEqual([k for k, _ in snapshot], names, f"{key}:{profile}")

    def test_unknown_profile_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            NovelPayload(profile="nope")
        with self.assertRaises(ValueError):
            SimilarNovelPayload(profile="nope")


class NovelBuildManyParityTests(_NovelFixtures):
    """``build_many`` is what the routers call (novel cards, the pinned novels of ``/me``), so each profile is
    checked as one many-novel page."""

    def _assert_profile_over_every_viewer(self, profile: str) -> None:
        scenarios: list[Scenario] = []
        for viewer in self.viewers():
            for context_name in ("anonymous", "session", "swapped_user"):
                for languages in (None, ["fr"]):
                    scenarios.append(
                        _many_scenario(self, profile, viewer, context_name, languages)
                    )
        for measured in measure(scenarios):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_many_cards_match_their_snapshot(self) -> None:
        self._assert_profile_over_every_viewer("card")

    def test_many_previews_match_their_snapshot(self) -> None:
        self._assert_profile_over_every_viewer("preview")

    def test_many_library_items_match_their_snapshot(self) -> None:
        self._assert_profile_over_every_viewer("library")


class ReadingHistoryListItemParityTests(_NovelFixtures):
    def test_rows_and_list_match_their_snapshot(self) -> None:
        scenarios: list[Scenario] = []
        for context_name, context in _contexts(self.reader).items():
            rows = list(history_queryset(self.reader))
            self.assertEqual(len(rows), 2, context_name)
            for index, row in enumerate(rows):
                scenarios.append(
                    (
                        f"history/{context_name}/row{index}",
                        "ReadingHistoryListItemPayload.card",
                        partial(
                            _build, ReadingHistoryListItemPayload, row, context=context
                        ),
                    )
                )
            scenarios.append(
                (
                    f"history/{context_name}/many",
                    "many:ReadingHistoryListItemPayload.card",
                    partial(
                        _build,
                        ReadingHistoryListItemPayload,
                        list(history_queryset(self.reader)),
                        many=True,
                        context=context,
                    ),
                )
            )
        for measured in measure(scenarios):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)


class ReadingListParityTests(_NovelFixtures):
    def test_every_profile_matches_its_snapshot_for_every_list_and_viewer(
        self,
    ) -> None:
        lists = {
            "public": self.public,
            "private": self.private,
            "empty": self.empty,
            "secret": self.bob_private,
        }
        scenarios: list[Scenario] = []
        for viewer in self.viewers():
            for context_name, context in _contexts(viewer).items():
                for list_name, reading_list in lists.items():
                    for profile in ReadingListPayload.profiles:
                        scenarios.append(
                            (
                                f"{list_name}/{profile}/{_viewer_name(viewer)}/{context_name}",
                                f"ReadingListPayload.{profile}",
                                partial(
                                    _build,
                                    ReadingListPayload,
                                    self.reading_list(reading_list.pk, viewer),
                                    profile=profile,
                                    context=context,
                                ),
                            )
                        )
        for measured in measure(scenarios):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_many_lists_match_their_snapshot(self) -> None:
        scenarios: list[Scenario] = []
        for viewer in self.viewers():
            context = _contexts(viewer)["session"]
            scenarios.append(
                (
                    f"many/{_viewer_name(viewer)}",
                    "many:ReadingListPayload.card",
                    partial(
                        _build,
                        ReadingListPayload,
                        list(self.lists_queryset(viewer)),
                        many=True,
                        context=context,
                    ),
                )
            )
        for measured in measure(scenarios):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_items_preview_and_collaborators_match_their_snapshots(self) -> None:
        scenarios: list[Scenario] = []
        for viewer in self.viewers():
            for context_name, context in _contexts(viewer).items():
                label = f"{_viewer_name(viewer)}/{context_name}"
                items = list(
                    cast(Any, self.reading_list(self.public.pk, viewer)).visible_items
                )
                scenarios.append(
                    (
                        f"items/{label}",
                        "many:ReadingListItemPayload.default",
                        partial(
                            _build,
                            ReadingListItemPayload,
                            items,
                            many=True,
                            context=context,
                        ),
                    )
                )
                first = cast(
                    Any, self.reading_list(self.public.pk, viewer)
                ).visible_items[0]
                scenarios.append(
                    (
                        f"preview/{label}",
                        "ReadingListPreviewItemPayload.default",
                        partial(
                            _build,
                            ReadingListPreviewItemPayload,
                            first,
                            context=context,
                        ),
                    )
                )
                collaborators = list(
                    ReadingListCollaborator.objects.filter(
                        reading_list=self.private
                    ).order_by("pk")
                )
                scenarios.append(
                    (
                        f"collaborators/{label}",
                        "many:ReadingListCollaboratorPayload.default",
                        partial(
                            _build,
                            ReadingListCollaboratorPayload,
                            collaborators,
                            many=True,
                            context=context,
                        ),
                    )
                )
        for measured in measure(scenarios):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_null_description_empty_list_and_collaborator_role(self) -> None:
        bob_view = _contexts(self.bob)["session"]
        detail = ReadingListPayload(profile="detail", context=bob_view).build(
            self.reading_list(self.private.pk, self.bob)
        )
        self.assertIsNone(detail["description"])
        self.assertEqual(detail["user_role"], "editor")
        alice_view = _contexts(self.alice)["session"]
        empty = ReadingListPayload(profile="card", context=alice_view).build(
            self.reading_list(self.empty.pk, self.alice)
        )
        self.assertEqual(empty["items_count"], 0)
        self.assertIsNone(empty["first_item"])
        self.assertEqual(empty["items_ids"], [])

    def test_snapshot_keys_are_the_profile_fields(self) -> None:
        for profile, names in ReadingListPayload.profiles.items():
            snapshot = SHAPES[f"ReadingListPayload.{profile}"]
            self.assertEqual([k for k, _ in snapshot], names, profile)

    def test_unknown_profile_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ReadingListPayload(profile="nope")
