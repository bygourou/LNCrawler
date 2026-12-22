"""Snapshots of the chapter, reading-history and source payloads.

``SHAPES`` pins, per payload class and profile, the key order, leaf types and nulls seen across the
scenarios (``helpers.matches_shape`` reads them). ``ITEMS`` pins the length of every list scenario and
``QUERIES`` the query count of every scenario. The scenarios are the fixtures' chapters, histories and sources crossed with the
viewers and profiles the routers use, each run against a cold cache.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal
from functools import partial
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.test import RequestFactory, TestCase

from auth_app.models import CustomUser
from lncrawler_api.models import (
    AlternativeTitle,
    Author,
    Chapter,
    Editor,
    ExternalSource,
    Novel,
    NovelFromSource,
    ReadingHistory,
    SourceVote,
    Tag,
    Translator,
    Volume,
)
from lncrawler_api.models.comments_models import Comment
from lncrawler_api.payloads import _repr
from lncrawler_api.payloads._base import ProfiledPayload
from lncrawler_api.payloads.chapters import ChapterPayload, ChapterTopCommentPayload
from lncrawler_api.payloads.reading_history import (
    ReadingHistoryPayload,
    ReadingResumePayload,
)
from lncrawler_api.payloads.sources import (
    NovelSourcePayload,
    SourceDetailPayload,
    VolumeSummaryPayload,
)
from lncrawler_api.routers.sources import _ViewerRequest
from lncrawler_api.tests.helpers import (
    Scenario,
    assert_snapshot,
    make_novel,
    make_source,
    measure,
    nullable,
)
from lncrawler_api.utils.query_helpers import (
    annotate_reading_history,
    novel_queryset,
    sources_queryset,
)

# The request contexts a payload is built with: none, and a request as the routers pass it.
CONTEXTS: dict[str, dict[str, Any]] = {
    "none": {},
    "request": {"request": RequestFactory().get("/")},
}


# @@SNAPSHOTS@@
SHAPES: dict[str, Any] = {
    "ChapterPayload.card": (
        ("id", "int"),
        ("chapter_id", "int"),
        ("number", "float|int"),
        ("title", "str"),
        ("display_title", "str"),
        ("url", "str"),
        ("volume", "int"),
        ("volume_title", "str?"),
        ("has_content", "bool"),
    ),
    "ChapterPayload.content": (
        ("id", "int"),
        ("chapter_id", "int"),
        ("number", "float|int"),
        ("title", "str"),
        ("display_title", "str"),
        ("url", "str"),
        ("novel_title", "str"),
        ("novel_id", "str"),
        ("novel_slug", "str"),
        ("source_id", "str"),
        ("source_name", "str"),
        ("source_slug", "str"),
        ("language", "str"),
        ("body", "NoneType"),
        ("prev_chapter", "int?"),
        ("next_chapter", "int?"),
        ("next_chapter_number", "int?"),
        ("prev_chapter_id", "int?"),
        ("next_chapter_id", "int?"),
        ("images_path", "str?"),
        ("source_overview_image_url", "NoneType"),
        ("comment_count", "int"),
        (
            "top_comment",
            nullable(
                (
                    ("id", "str"),
                    ("author_name", "str"),
                    ("message", "str?"),
                    ("contains_spoiler", "bool"),
                    ("vote_score", "int"),
                )
            ),
        ),
    ),
    "ChapterPayload.unavailable": (
        ("chapter_id", "int"),
        ("number", "float|int"),
        ("title", "str"),
        ("display_title", "str"),
        ("novel_title", "str"),
        ("prev_chapter", "int?"),
        ("next_chapter", "int?"),
    ),
    "NovelSourcePayload.card": (
        ("id", "int"),
        ("title", "str"),
        ("source_slug", "str"),
        ("novel_slug", "str"),
        ("novel_id", "str"),
        ("cover_min_url", "str?"),
        ("authors", ("str",)),
        ("tags", ("str",)),
        ("chapters_count", "int"),
        ("available_chapters_count", "int"),
        ("last_chapter_update", "str?"),
        (
            "latest_available_chapter",
            nullable(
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
                )
            ),
        ),
        ("is_adult", "bool"),
        ("edition", "str?"),
    ),
    "NovelSourcePayload.detail": (
        ("id", "int"),
        ("title", "str"),
        ("source_url", "str"),
        ("source_name", "str"),
        ("source_slug", "str"),
        ("edition", "str?"),
        ("authors", ("str",)),
        ("tags", ("str",)),
        ("genres", ("str",)),
        ("work_type", "str"),
        ("translation_type", "str"),
        ("language", "str"),
        ("synopsis", "str?"),
        ("has_crawler", "bool"),
        ("chapters_count", "int"),
        ("available_chapters_count", "int"),
        (
            "volumes",
            (
                (
                    ("volume_id", "int"),
                    ("title", "str"),
                    ("start_chapter", "int?"),
                    ("final_chapter", "int?"),
                    ("chapter_count", "int"),
                ),
            ),
        ),
        ("last_chapter_update", "str?"),
        ("upvotes", "int"),
        ("downvotes", "int"),
        ("vote_score", "int"),
        ("user_vote", "str?"),
        ("novel_id", "str"),
        ("novel_slug", "str"),
        ("novel_title", "str"),
        ("cover_url", "str?"),
        (
            "latest_available_chapter",
            nullable(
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
                )
            ),
        ),
        (
            "first_available_chapter",
            nullable(
                (
                    ("id", "int"),
                    ("chapter_id", "int"),
                    ("number", "float"),
                    ("title", "str"),
                    ("display_title", "str"),
                    ("url", "str"),
                    ("volume", "int"),
                    ("volume_title", "str"),
                    ("has_content", "bool"),
                )
            ),
        ),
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
                    (
                        "source_latest_chapter",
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
                )
            ),
        ),
        ("overview_url", "str?"),
        ("novelupdates_url", "str?"),
        ("status", "str"),
        ("editors", ("str",)),
        ("translators", ("str",)),
        ("alternative_titles", ("str",)),
        ("original_publisher", "NoneType"),
        ("english_publisher", "str?"),
        ("is_adult", "bool"),
        ("adult_tags", ("str",)),
    ),
    "NovelSourcePayload.library": (
        ("title", "str"),
        ("source_slug", "str"),
        ("novel_slug", "str"),
        ("novel_id", "str"),
        ("cover_min_url", "str?"),
        ("available_chapters_count", "int"),
        (
            "latest_available_chapter",
            nullable(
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
                )
            ),
        ),
        ("is_adult", "bool"),
    ),
    "NovelSourcePayload.preview": (
        ("id", "int"),
        ("title", "str"),
        ("cover_min_url", "str?"),
    ),
    "NovelSourcePayload.summary": (
        ("id", "int"),
        ("title", "str"),
        ("source_slug", "str"),
        ("novel_slug", "str"),
        ("source_name", "str"),
        ("edition", "str?"),
        ("cover_min_url", "str?"),
        ("language", "str"),
        ("chapters_count", "int"),
        ("available_chapters_count", "int"),
        (
            "latest_available_chapter",
            nullable(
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
                )
            ),
        ),
        ("last_chapter_update", "str?"),
        ("vote_score", "int"),
        ("user_vote", "str?"),
        ("is_disabled", "bool"),
    ),
    "ReadingHistoryPayload.card": (
        ("id", "str"),
        (
            "current_chapter",
            nullable(
                (
                    ("id", "int"),
                    ("chapter_id", "int"),
                    ("number", "float|int"),
                    ("title", "str"),
                    ("display_title", "str"),
                    ("url", "str"),
                    ("volume", "int"),
                    ("volume_title", "str?"),
                    ("has_content", "bool"),
                )
            ),
        ),
        ("position", "float"),
        ("last_read_at", "str"),
    ),
    "ReadingHistoryPayload.detail": (
        ("id", "str"),
        ("novel_slug", "str"),
        ("source_slug", "str"),
        ("source_name", "str"),
        (
            "current_chapter",
            nullable(
                (
                    ("id", "int"),
                    ("chapter_id", "int"),
                    ("number", "float|int"),
                    ("title", "str"),
                    ("display_title", "str"),
                    ("url", "str"),
                    ("volume", "int"),
                    ("volume_title", "str?"),
                    ("has_content", "bool"),
                )
            ),
        ),
        ("position", "float"),
        ("last_read_at", "str"),
        (
            "resume",
            nullable(
                (
                    (
                        "chapter",
                        (
                            ("id", "int"),
                            ("chapter_id", "int"),
                            ("number", "float|int"),
                            ("title", "str"),
                            ("display_title", "str"),
                            ("url", "str"),
                            ("volume", "int"),
                            ("volume_title", "str?"),
                            ("has_content", "bool"),
                        ),
                    ),
                    ("progress", "float|int"),
                )
            ),
        ),
        ("unread_chapters", "int?"),
        (
            "source_latest_chapter",
            nullable(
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
                )
            ),
        ),
    ),
    "ReadingHistoryPayload.library": (
        ("source_slug", "str"),
        ("source_name", "str"),
        (
            "current_chapter",
            nullable(
                (
                    ("id", "int"),
                    ("chapter_id", "int"),
                    ("number", "float|int"),
                    ("title", "str"),
                    ("display_title", "str"),
                    ("url", "str"),
                    ("volume", "int"),
                    ("volume_title", "str?"),
                    ("has_content", "bool"),
                )
            ),
        ),
        ("position", "float"),
        ("unread_chapters", "int?"),
        (
            "source_latest_chapter",
            nullable(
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
                )
            ),
        ),
        (
            "resume",
            nullable(
                (
                    (
                        "chapter",
                        (
                            ("id", "int"),
                            ("chapter_id", "int"),
                            ("number", "float|int"),
                            ("title", "str"),
                            ("display_title", "str"),
                            ("url", "str"),
                            ("volume", "int"),
                            ("volume_title", "str?"),
                            ("has_content", "bool"),
                        ),
                    ),
                    ("progress", "float|int"),
                )
            ),
        ),
    ),
    "SourceDetailPayload.detail": (
        ("id", "int"),
        ("title", "str"),
        ("source_url", "str"),
        ("source_name", "str"),
        ("source_slug", "str"),
        ("edition", "str?"),
        ("authors", ("str",)),
        ("tags", ("str",)),
        ("genres", ("str",)),
        ("work_type", "str"),
        ("translation_type", "str"),
        ("language", "str"),
        ("synopsis", "str?"),
        ("has_crawler", "bool"),
        ("chapters_count", "int"),
        ("available_chapters_count", "int"),
        (
            "volumes",
            (
                (
                    ("volume_id", "int"),
                    ("title", "str"),
                    ("start_chapter", "int?"),
                    ("final_chapter", "int?"),
                    ("chapter_count", "int"),
                ),
            ),
        ),
        ("last_chapter_update", "str?"),
        ("upvotes", "int"),
        ("downvotes", "int"),
        ("vote_score", "int"),
        ("user_vote", "str?"),
        ("novel_id", "str"),
        ("novel_slug", "str"),
        ("novel_title", "str"),
        ("cover_url", "str?"),
        (
            "latest_available_chapter",
            nullable(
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
                )
            ),
        ),
        (
            "first_available_chapter",
            nullable(
                (
                    ("id", "int"),
                    ("chapter_id", "int"),
                    ("number", "float"),
                    ("title", "str"),
                    ("display_title", "str"),
                    ("url", "str"),
                    ("volume", "int"),
                    ("volume_title", "str"),
                    ("has_content", "bool"),
                )
            ),
        ),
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
                    (
                        "source_latest_chapter",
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
                )
            ),
        ),
        ("overview_url", "str?"),
        ("novelupdates_url", "str?"),
        ("status", "str"),
        ("editors", ("str",)),
        ("translators", ("str",)),
        ("alternative_titles", ("str",)),
        ("original_publisher", "NoneType"),
        ("english_publisher", "str?"),
        ("is_adult", "bool"),
        ("adult_tags", ("str",)),
        (
            "novel",
            (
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
                            ("edition", "str?"),
                            ("cover_min_url", "str?"),
                            ("language", "str"),
                            ("chapters_count", "int"),
                            ("available_chapters_count", "int"),
                            (
                                "latest_available_chapter",
                                nullable(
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
                                    )
                                ),
                            ),
                            ("last_chapter_update", "str?"),
                            ("vote_score", "int"),
                            ("user_vote", "str?"),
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
                        ("edition", "str"),
                        ("cover_min_url", "str"),
                        ("language", "str"),
                        ("chapters_count", "int"),
                        ("available_chapters_count", "int"),
                        (
                            "latest_available_chapter",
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
                        ("last_chapter_update", "str"),
                        ("vote_score", "int"),
                        ("user_vote", "str"),
                        ("is_disabled", "bool"),
                    ),
                ),
                ("is_adult", "bool"),
                ("is_bookmarked", "bool"),
                ("comment_count", "int"),
                (
                    "reading_history",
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
                        (
                            "source_latest_chapter",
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
                    ),
                ),
                (
                    "reading_source",
                    (
                        ("id", "int"),
                        ("title", "str"),
                        ("source_slug", "str"),
                        ("novel_slug", "str"),
                        ("source_name", "str"),
                        ("edition", "str"),
                        ("cover_min_url", "str"),
                        ("language", "str"),
                        ("chapters_count", "int"),
                        ("available_chapters_count", "int"),
                        (
                            "latest_available_chapter",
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
                        ("last_chapter_update", "str"),
                        ("vote_score", "int"),
                        ("user_vote", "str"),
                        ("is_disabled", "bool"),
                    ),
                ),
                ("similar_novels", ()),
                ("reading_lists", ()),
                ("is_dmca", "bool"),
            ),
        ),
    ),
    "VolumeSummaryPayload.default": (
        ("volume_id", "int"),
        ("title", "str"),
        ("start_chapter", "int?"),
        ("final_chapter", "int?"),
        ("chapter_count", "int"),
    ),
}
ITEMS: dict[str, int] = {
    "chapter list card": 4,
    "history list parity card": 5,
    "history list parity detail": 5,
    "history list parity library": 5,
    "history list unset detail": 1,
    "history list unset library": 1,
    "source list card": 2,
    "source list detail": 2,
    "source list library": 2,
    "source list preview": 2,
    "source list summary": 2,
}

QUERIES: dict[str, int] = {
    "chapter 1 card none": 0,
    "chapter 1 card request": 0,
    "chapter 1 content none": 3,
    "chapter 1 content request": 3,
    "chapter 1 unavailable none": 1,
    "chapter 1 unavailable request": 1,
    "chapter 2 card none": 0,
    "chapter 2 card request": 0,
    "chapter 2 content none": 3,
    "chapter 2 content request": 3,
    "chapter 2 unavailable none": 1,
    "chapter 2 unavailable request": 1,
    "chapter 3 card none": 0,
    "chapter 3 card request": 0,
    "chapter 3 content none": 3,
    "chapter 3 content request": 3,
    "chapter 3 unavailable none": 1,
    "chapter 3 unavailable request": 1,
    "chapter 4 card none": 0,
    "chapter 4 card request": 0,
    "chapter 4 content none": 3,
    "chapter 4 content request": 3,
    "chapter 4 unavailable none": 1,
    "chapter 4 unavailable request": 1,
    "chapter list card": 0,
    "history done annotated=False card none": 0,
    "history done annotated=False card request": 0,
    "history done annotated=False detail none": 2,
    "history done annotated=False detail request": 2,
    "history done annotated=False library none": 2,
    "history done annotated=False library request": 2,
    "history done annotated=True card none": 0,
    "history done annotated=True card request": 0,
    "history done annotated=True detail none": 0,
    "history done annotated=True detail request": 0,
    "history done annotated=True library none": 0,
    "history done annotated=True library request": 0,
    "history end annotated=False card none": 0,
    "history end annotated=False card request": 0,
    "history end annotated=False detail none": 2,
    "history end annotated=False detail request": 2,
    "history end annotated=False library none": 2,
    "history end annotated=False library request": 2,
    "history end annotated=True card none": 0,
    "history end annotated=True card request": 0,
    "history end annotated=True detail none": 0,
    "history end annotated=True detail request": 0,
    "history end annotated=True library none": 0,
    "history end annotated=True library request": 0,
    "history list parity card": 0,
    "history list parity detail": 0,
    "history list parity library": 0,
    "history list unset detail": 0,
    "history list unset library": 0,
    "history lone annotated=False detail none": 1,
    "history lone annotated=False detail request": 1,
    "history lone annotated=False library none": 1,
    "history lone annotated=False library request": 1,
    "history lone annotated=True detail none": 0,
    "history lone annotated=True detail request": 0,
    "history lone annotated=True library none": 0,
    "history lone annotated=True library request": 0,
    "history mid annotated=False card none": 0,
    "history mid annotated=False card request": 0,
    "history mid annotated=False detail none": 1,
    "history mid annotated=False detail request": 1,
    "history mid annotated=False library none": 1,
    "history mid annotated=False library request": 1,
    "history mid annotated=True card none": 0,
    "history mid annotated=True card request": 0,
    "history mid annotated=True detail none": 0,
    "history mid annotated=True detail request": 0,
    "history mid annotated=True library none": 0,
    "history mid annotated=True library request": 0,
    "history none annotated=False card none": 0,
    "history none annotated=False card request": 0,
    "history none annotated=False detail none": 0,
    "history none annotated=False detail request": 0,
    "history none annotated=False library none": 0,
    "history none annotated=False library request": 0,
    "history none annotated=True card none": 0,
    "history none annotated=True card request": 0,
    "history none annotated=True detail none": 0,
    "history none annotated=True detail request": 0,
    "history none annotated=True library none": 0,
    "history none annotated=True library request": 0,
    "history start annotated=False card none": 0,
    "history start annotated=False card request": 0,
    "history start annotated=False detail none": 1,
    "history start annotated=False detail request": 1,
    "history start annotated=False library none": 1,
    "history start annotated=False library request": 1,
    "history start annotated=True card none": 0,
    "history start annotated=True card request": 0,
    "history start annotated=True detail none": 0,
    "history start annotated=True detail request": 0,
    "history start annotated=True library none": 0,
    "history start annotated=True library request": 0,
    "source dead card anonymous annotated=False": 3,
    "source dead card anonymous annotated=True": 0,
    "source dead card none annotated=False": 3,
    "source dead card none annotated=True": 0,
    "source dead card session annotated=False": 3,
    "source dead card session annotated=True": 0,
    "source dead card swapped_user annotated=False": 3,
    "source dead card swapped_user annotated=True": 0,
    "source dead detail anonymous annotated=False": 11,
    "source dead detail anonymous annotated=True": 0,
    "source dead detail none annotated=False": 10,
    "source dead detail none annotated=True": 0,
    "source dead detail session annotated=False": 12,
    "source dead detail session annotated=True": 0,
    "source dead detail swapped_user annotated=False": 12,
    "source dead detail swapped_user annotated=True": 0,
    "source dead library anonymous annotated=False": 1,
    "source dead library anonymous annotated=True": 0,
    "source dead library none annotated=False": 1,
    "source dead library none annotated=True": 0,
    "source dead library session annotated=False": 1,
    "source dead library session annotated=True": 0,
    "source dead library swapped_user annotated=False": 1,
    "source dead library swapped_user annotated=True": 0,
    "source dead preview anonymous annotated=False": 0,
    "source dead preview anonymous annotated=True": 0,
    "source dead preview none annotated=False": 0,
    "source dead preview none annotated=True": 0,
    "source dead preview session annotated=False": 0,
    "source dead preview session annotated=True": 0,
    "source dead preview swapped_user annotated=False": 0,
    "source dead preview swapped_user annotated=True": 0,
    "source dead summary anonymous annotated=False": 3,
    "source dead summary anonymous annotated=True": 0,
    "source dead summary none annotated=False": 2,
    "source dead summary none annotated=True": 0,
    "source dead summary session annotated=False": 3,
    "source dead summary session annotated=True": 0,
    "source dead summary swapped_user annotated=False": 3,
    "source dead summary swapped_user annotated=True": 0,
    "source detail dead anonymous annotated=False": 15,
    "source detail dead anonymous annotated=True": 4,
    "source detail dead none annotated=False": 13,
    "source detail dead none annotated=True": 3,
    "source detail dead session annotated=False": 16,
    "source detail dead session annotated=True": 4,
    "source detail dead swapped_user annotated=False": 16,
    "source detail dead swapped_user annotated=True": 4,
    "source detail main anonymous annotated=False": 17,
    "source detail main anonymous annotated=True": 4,
    "source detail main none annotated=False": 15,
    "source detail main none annotated=True": 3,
    "source detail main session annotated=False": 18,
    "source detail main session annotated=True": 4,
    "source detail main swapped_user annotated=False": 18,
    "source detail main swapped_user annotated=True": 4,
    "source list card": 0,
    "source list detail": 0,
    "source list library": 0,
    "source list preview": 0,
    "source list summary": 0,
    "source main card anonymous annotated=False": 4,
    "source main card anonymous annotated=True": 0,
    "source main card none annotated=False": 4,
    "source main card none annotated=True": 0,
    "source main card session annotated=False": 4,
    "source main card session annotated=True": 0,
    "source main card swapped_user annotated=False": 4,
    "source main card swapped_user annotated=True": 0,
    "source main detail anonymous annotated=False": 13,
    "source main detail anonymous annotated=True": 0,
    "source main detail none annotated=False": 12,
    "source main detail none annotated=True": 0,
    "source main detail session annotated=False": 14,
    "source main detail session annotated=True": 0,
    "source main detail swapped_user annotated=False": 14,
    "source main detail swapped_user annotated=True": 0,
    "source main library anonymous annotated=False": 2,
    "source main library anonymous annotated=True": 0,
    "source main library none annotated=False": 2,
    "source main library none annotated=True": 0,
    "source main library session annotated=False": 2,
    "source main library session annotated=True": 0,
    "source main library swapped_user annotated=False": 2,
    "source main library swapped_user annotated=True": 0,
    "source main preview anonymous annotated=False": 1,
    "source main preview anonymous annotated=True": 0,
    "source main preview none annotated=False": 1,
    "source main preview none annotated=True": 0,
    "source main preview session annotated=False": 1,
    "source main preview session annotated=True": 0,
    "source main preview swapped_user annotated=False": 1,
    "source main preview swapped_user annotated=True": 0,
    "source main summary anonymous annotated=False": 4,
    "source main summary anonymous annotated=True": 0,
    "source main summary none annotated=False": 3,
    "source main summary none annotated=True": 0,
    "source main summary session annotated=False": 4,
    "source main summary session annotated=True": 0,
    "source main summary swapped_user annotated=False": 4,
    "source main summary swapped_user annotated=True": 0,
    "volume 1": 0,
    "volume 2": 0,
}


def _build(
    payload: type[ProfiledPayload[Any]], obj: Any, *, many: bool = False, **kwargs: Any
) -> Any:
    """The payload's output for ``obj`` (or for an iterable of them), built with a fresh instance."""
    instance = payload(**kwargs)
    return instance.build_many(obj) if many else instance.build(obj)


def _cold_build(payload: type[ProfiledPayload[Any]], obj: Any, **kwargs: Any) -> Any:
    """``_build`` against an empty cache: the nested novel's similar-novel lookup is cached."""
    cache.clear()
    return _build(payload, obj, **kwargs)


class _Fixtures(TestCase):
    """A novel with four chapters (a gap at 2, a v3 number at 1, a bare last one) and their comments."""

    def setUp(self) -> None:
        self.novel = make_novel("Parity", "parity")
        self.source = NovelFromSource.objects.get(novel=self.novel)
        self.chapters = {
            1: Chapter.objects.create(
                novel_from_source=self.source,
                chapter_id=1,
                url="http://parity/1",
                title="Un œuf ✨",
                number=Decimal("1.50"),
                volume_title="Volume 1",
                images=["cover.jpg"],
                has_content=True,
            ),
            2: Chapter.objects.create(
                novel_from_source=self.source,
                chapter_id=2,
                url="http://parity/2",
                title="Deux 二",
                has_content=False,
            ),
            3: Chapter.objects.create(
                novel_from_source=self.source,
                chapter_id=3,
                url="http://parity/3",
                title="Three",
                has_content=True,
            ),
            4: Chapter.objects.create(
                novel_from_source=self.source,
                chapter_id=4,
                url="http://parity/4",
                title="Four",
                has_content=True,
            ),
        }
        # Chapter 1's top comment is non-spoiler and long, so its message is cut to 160 characters.
        Comment.objects.create(
            chapter=self.chapters[1],
            author_name="Spoiler",
            message="spoiler",
            contains_spoiler=True,
            upvotes=2,
        )
        Comment.objects.create(
            chapter=self.chapters[1],
            author_name="Zoë 李",
            message="é" * 200,
            upvotes=5,
        )
        # Chapter 3's only comment is a spoiler: the summary hides its text.
        Comment.objects.create(
            chapter=self.chapters[3],
            author_name="Spoiler",
            message="secret",
            contains_spoiler=True,
            upvotes=1,
        )
        NovelFromSource.objects.filter(pk=self.source.pk).update(
            latest_available_chapter=self.chapters[4]
        )
        self.source.refresh_from_db()

    def chapter_fetch(self, chapter_id: int) -> Callable[[], Chapter]:
        def fetch() -> Chapter:
            return Chapter.objects.select_related(
                "novel_from_source__novel", "novel_from_source__external_source"
            ).get(pk=self.chapters[chapter_id].pk)

        return fetch


def _chapter_scenarios(test: _Fixtures) -> list[Scenario]:
    scenarios: list[Scenario] = []
    for context_name, context in CONTEXTS.items():
        for profile in ChapterPayload.profiles:
            for chapter_id in test.chapters:
                # A fresh chapter per scenario: the neighbour memo lives on the instance.
                chapter = test.chapter_fetch(chapter_id)()
                scenarios.append(
                    (
                        f"chapter {chapter_id} {profile} {context_name}",
                        f"ChapterPayload.{profile}",
                        partial(
                            _build,
                            ChapterPayload,
                            chapter,
                            profile=profile,
                            context=context,
                        ),
                    )
                )
    return scenarios


def _chapter_list_scenario(test: _Fixtures) -> Scenario:
    # Card only: the content and unavailable profiles look up their neighbours per row, a cost
    # queryguard rightly flags. No router lists those profiles.
    chapters = list(
        Chapter.objects.filter(novel_from_source=test.source).select_related(
            "novel_from_source__novel", "novel_from_source__external_source"
        )
    )
    return (
        "chapter list card",
        "many:ChapterPayload.card",
        partial(_build, ChapterPayload, chapters, many=True, profile="card"),
    )


class _HistoryFixtures(_Fixtures):
    """``_Fixtures`` plus one user per reading state, each with a history on the novel."""

    def setUp(self) -> None:
        super().setUp()
        self.users = {
            name: CustomUser.objects.create_user(
                username=name, email=f"{name}@parity.test", password="x"
            )
            for name in ("mid", "done", "end", "start", "none")
        }
        for name, current, position in (
            ("mid", 1, 0.5),
            ("done", 1, 1.0),
            ("end", 4, 1.0),
            ("start", 1, 0.0),
            ("none", None, 0.0),
        ):
            ReadingHistory.objects.create(
                user=self.users[name],
                novel=self.novel,
                source=self.source,
                current_chapter=self.chapters[current] if current else None,
                position=position,
            )

    def history_fetch(
        self, name: str, *, annotated: bool
    ) -> Callable[[], ReadingHistory]:
        def fetch() -> ReadingHistory:
            queryset = ReadingHistory.objects.filter(user=self.users[name])
            if annotated:
                queryset = annotate_reading_history(queryset)
            return queryset.select_related(
                "novel",
                "source__external_source",
                "source__latest_available_chapter",
                "current_chapter",
            ).get()

        return fetch

    def add_unset_source(self) -> Novel:
        """A source whose latest_available_chapter was never set, read by one user ("lone")."""
        novel = make_novel("Unset", "unset")
        source = NovelFromSource.objects.get(novel=novel)
        current = Chapter.objects.create(
            novel_from_source=source,
            chapter_id=1,
            url="http://unset/1",
            title="Première ✨",
            has_content=True,
        )
        user = CustomUser.objects.create_user(
            username="lone", email="lone@parity.test", password="x"
        )
        ReadingHistory.objects.create(
            user=user, novel=novel, source=source, current_chapter=current, position=0.5
        )
        self.users["lone"] = user
        return novel


def _history_scenarios(
    test: _HistoryFixtures, names: list[str], profiles: list[str] | tuple[str, ...]
) -> list[Scenario]:
    scenarios: list[Scenario] = []
    for context_name, context in CONTEXTS.items():
        for profile in profiles:
            for name in names:
                for annotated in (False, True):
                    history = test.history_fetch(name, annotated=annotated)()
                    scenarios.append(
                        (
                            f"history {name} annotated={annotated} {profile} {context_name}",
                            f"ReadingHistoryPayload.{profile}",
                            partial(
                                _build,
                                ReadingHistoryPayload,
                                history,
                                profile=profile,
                                context=context,
                            ),
                        )
                    )
    return scenarios


def _history_list_scenario(
    test: _HistoryFixtures, novel: Novel, profile: str
) -> Scenario:
    histories = list(
        annotate_reading_history(ReadingHistory.objects.filter(novel=novel))
        .select_related(
            "novel",
            "source__external_source",
            "source__latest_available_chapter",
            "current_chapter",
        )
        .order_by("user__username")
    )
    return (
        f"history list {novel.slug} {profile}",
        f"many:ReadingHistoryPayload.{profile}",
        partial(_build, ReadingHistoryPayload, histories, many=True, profile=profile),
    )


class ChapterParityTests(_Fixtures):
    def test_every_profile_matches_its_snapshot(self) -> None:
        for measured in measure(_chapter_scenarios(self)):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_build_many_matches_its_snapshot(self) -> None:
        for measured in measure([_chapter_list_scenario(self)]):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_fixture_values_are_literal(self) -> None:
        # The snapshot allows a null volume_title and both number types, so the values behind them are
        # pinned: chapter 2 has no volume, and chapter 1's number is the float 1.5 (Decimal("1.50")),
        # chapter 2's the int of its position.
        built = {
            chapter_id: ChapterPayload(profile="card").build(
                self.chapter_fetch(chapter_id)()
            )
            for chapter_id in (1, 2)
        }
        self.assertEqual(built[1]["title"], "Un œuf ✨")
        self.assertEqual(built[1]["url"], "http://parity/1")
        self.assertEqual(built[1]["volume_title"], "Volume 1")
        self.assertIs(type(built[1]["number"]), float)
        self.assertEqual(built[1]["number"], 1.5)
        self.assertEqual(built[2]["title"], "Deux 二")
        self.assertIsNone(built[2]["volume_title"])
        self.assertIs(type(built[2]["number"]), int)
        self.assertEqual(built[2]["number"], 2)

    def test_top_comment_summary_has_its_profile_fields(self) -> None:
        top = (
            Comment.objects.filter(chapter=self.chapters[1])
            .order_by("-upvotes")
            .first()
        )
        self.assertIsNotNone(top)
        assert top is not None
        built = ChapterTopCommentPayload().build(top)
        self.assertEqual(built["message"], "é" * 160)
        self.assertEqual(built["author_name"], "Zoë 李")
        self.assertEqual(
            list(built),
            ["id", "author_name", "message", "contains_spoiler", "vote_score"],
        )
        self.assertEqual(list(built), ChapterTopCommentPayload.profiles["summary"])


class ReadingHistoryParityTests(_HistoryFixtures):
    """Histories cover a mid-chapter position, a finished chapter with a gap ahead, a finished
    last chapter (no resume), and no current chapter (nulls)."""

    def test_every_profile_matches_its_snapshot(self) -> None:
        scenarios = _history_scenarios(
            self, list(self.users), list(ReadingHistoryPayload.profiles)
        )
        for measured in measure(scenarios):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_build_many_matches_its_snapshot(self) -> None:
        for profile in ReadingHistoryPayload.profiles:
            for measured in measure(
                [_history_list_scenario(self, self.novel, profile)]
            ):
                assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_resume_profile_fields(self) -> None:
        self.assertEqual(
            ReadingResumePayload.profiles["default"], ["chapter", "progress"]
        )

    def test_in_progress_at_zero_resumes_from_the_top_as_a_float(self) -> None:
        # Position 0.0 is in progress, not finished: Continue opens the current chapter at 0.0.
        for profile in ("library", "detail"):
            built = ReadingHistoryPayload(profile=profile).build(
                self.history_fetch("start", annotated=False)()
            )
            self.assertIs(type(built["resume"]["progress"]), float, profile)
            self.assertEqual(built["resume"]["progress"], 0.0, profile)
            self.assertEqual(built["resume"]["chapter"]["chapter_id"], 1, profile)

    def test_source_without_latest_chapter_matches_its_snapshot(self) -> None:
        # A source whose latest_available_chapter was never set: source_latest_chapter is null.
        novel = self.add_unset_source()
        source = NovelFromSource.objects.get(novel=novel)
        self.assertIsNone(
            NovelFromSource.objects.get(pk=source.pk).latest_available_chapter
        )
        scenarios = _history_scenarios(self, ["lone"], ("library", "detail"))
        for measured in measure(scenarios):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)
        for profile in ("library", "detail"):
            for measured in measure([_history_list_scenario(self, novel, profile)]):
                assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)
        built = ReadingHistoryPayload(profile="library").build(
            self.history_fetch("lone", annotated=False)()
        )
        self.assertIsNone(built["source_latest_chapter"])


class ProfileFieldSetTests(TestCase):
    def test_snapshot_keys_are_the_profile_fields(self) -> None:
        for payload_class, prefix in (
            (ChapterPayload, "ChapterPayload"),
            (ReadingHistoryPayload, "ReadingHistoryPayload"),
        ):
            for profile, names in payload_class.profiles.items():
                snapshot = SHAPES[f"{prefix}.{profile}"]
                self.assertEqual(
                    [key for key, _ in snapshot], names, f"{prefix}:{profile}"
                )

    def test_unknown_profile_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ChapterPayload(profile="nope")
        with self.assertRaises(ValueError):
            ReadingHistoryPayload(profile="nope")


# --- Source payloads (NovelSourcePayload, SourceDetailPayload, VolumeSummaryPayload) ---

SOURCE_IP = "127.0.0.1"  # RequestFactory's REMOTE_ADDR: the vote the fixtures cast


def _viewer_contexts(viewer: CustomUser) -> dict[str, dict[str, Any]]:
    """No request, an anonymous request, a session request and a request with ``viewer`` swapped in."""
    anonymous = RequestFactory().get("/")
    anonymous.user = AnonymousUser()
    session = RequestFactory().get("/")
    session.user = viewer
    return {
        "none": {},
        "anonymous": {"request": anonymous},
        "session": {"request": session},
        "swapped_user": {"request": _ViewerRequest(RequestFactory().get("/"), viewer)},
    }


def _source_fetch(
    pk: int, profile: str, *, annotated: bool, viewer: CustomUser
) -> Callable[[], NovelFromSource]:
    """The source as the routers fetch it (annotated, with the profile's prefetches) or bare."""

    def fetch() -> NovelFromSource:
        if annotated:
            return sources_queryset(profile, ip=SOURCE_IP, user=viewer).get(pk=pk)
        return NovelFromSource.objects.get(pk=pk)

    return fetch


class _SourceFixtures(_Fixtures):
    """``_Fixtures`` plus what the source payloads read: people and tags, two volumes, a vote from
    ``SOURCE_IP``, a reader's history, and a second source on a dead site with no latest chapter and
    no volume (its edition unset, its title non-ASCII)."""

    def setUp(self) -> None:
        super().setUp()
        source = self.source
        NovelFromSource.objects.filter(pk=source.pk).update(
            source_folder="parity-source",  # with the novel's path: the folder the images sit in
            cover_file="cover.jpg",
            cover_min_file="cover_min.jpg",
            overview_picture_file="overview.jpg",
            edition="Light Novel",
            synopsis="Résumé ✨",
            source_url="http://parity/source",
            novelupdates_url="https://www.novelupdates.test/series/parity",
            english_publisher="Éditions Parité",
            status="Ongoing",
            work_type="light_novel",
            translation_type="fan_tl",
            last_chapter_update=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
            upvotes=7,
            downvotes=2,
            chapters_count=4,
            available_chapters_count=3,
            first_available_chapter=self.chapters[1],
        )
        genre = Tag.objects.create(name="Fantasy")
        Tag.objects.filter(pk=genre.pk).update(is_genre=True)
        source.tags.add(
            genre,
            Tag.objects.create(name="Harem R18", is_adult=True),
            Tag.objects.create(name="Isekai"),
        )
        source.authors.add(Author.objects.create(name="Zoë Ünï"))
        source.editors.add(Editor.objects.create(name="Édit"))
        source.translators.add(Translator.objects.create(name="Tr 李"))
        source.alternative_titles.add(AlternativeTitle.objects.create(name="Alt 李"))
        Volume.objects.create(
            novel_from_source=source,
            volume_id=1,
            title="Volume 1",
            start_chapter=1,
            final_chapter=3,
            chapter_count=3,
        )
        Volume.objects.create(
            novel_from_source=source, volume_id=2, title="Volume 2 ✨", chapter_count=0
        )
        SourceVote.objects.create(source=source, ip_address=SOURCE_IP, vote_type="up")
        self.reader = CustomUser.objects.create_user(
            username="reader", email="reader@parity.test", password="x"
        )
        ReadingHistory.objects.create(
            user=self.reader,
            novel=self.novel,
            source=source,
            current_chapter=self.chapters[2],
            position=0.4,
        )
        dead = ExternalSource.objects.create(source_name="parity-dead", status="dead")
        self.second = make_source(
            self.novel,
            language="fr",
            external=dead,
            title="Dé ✨",
            source_url="http://parity/dead",
        )

    def sources(self) -> list[tuple[str, int]]:
        """The two sources under test, labelled by role (their primary keys change per run)."""
        return [("main", self.source.pk), ("dead", self.second.pk)]


def _source_scenarios(test: _SourceFixtures) -> list[Scenario]:
    scenarios: list[Scenario] = []
    for context_name, context in _viewer_contexts(test.reader).items():
        for profile in NovelSourcePayload.profiles:
            for role, pk in test.sources():
                for annotated in (False, True):
                    source = _source_fetch(
                        pk, profile, annotated=annotated, viewer=test.reader
                    )()
                    scenarios.append(
                        (
                            f"source {role} {profile} {context_name} annotated={annotated}",
                            f"NovelSourcePayload.{profile}",
                            partial(
                                _build,
                                NovelSourcePayload,
                                source,
                                profile=profile,
                                context=context,
                            ),
                        )
                    )
    return scenarios


def _source_list_scenario(test: _SourceFixtures, profile: str) -> Scenario:
    sources = list(
        sources_queryset(profile, ip=SOURCE_IP, user=test.reader)
        .filter(novel=test.novel)
        .order_by("pk")
    )
    context = _viewer_contexts(test.reader)["session"]
    return (
        f"source list {profile}",
        f"many:NovelSourcePayload.{profile}",
        partial(
            _build,
            NovelSourcePayload,
            sources,
            many=True,
            profile=profile,
            context=context,
        ),
    )


def _detail_scenarios(test: _SourceFixtures) -> list[Scenario]:
    """The routers' detail context: the novel fetched at detail profile, and the request's languages."""
    scenarios: list[Scenario] = []
    for context_name, context in _viewer_contexts(test.reader).items():
        for role, pk in test.sources():
            for annotated in (False, True):
                source = _source_fetch(
                    pk, "detail", annotated=annotated, viewer=test.reader
                )()
                novel = novel_queryset(
                    Novel.objects.filter(pk=test.novel.pk),
                    test.reader,
                    profile="detail",
                    ip=SOURCE_IP,
                ).get()
                detail_context = {**context, "languages": ["en"], "novel": novel}
                scenarios.append(
                    (
                        f"source detail {role} {context_name} annotated={annotated}",
                        "SourceDetailPayload.detail",
                        partial(
                            _cold_build,
                            SourceDetailPayload,
                            source,
                            context=detail_context,
                        ),
                    )
                )
    return scenarios


def _volume_scenarios(test: _SourceFixtures) -> list[Scenario]:
    volumes = list(
        Volume.objects.filter(novel_from_source=test.source).order_by("volume_id")
    )
    return [
        (
            f"volume {volume.volume_id}",
            "VolumeSummaryPayload.default",
            partial(_build, VolumeSummaryPayload, volume),
        )
        for volume in volumes
    ]


class SourcePayloadParityTests(_SourceFixtures):
    def test_every_profile_matches_its_snapshot(self) -> None:
        for measured in measure(_source_scenarios(self)):
            assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_build_many_matches_its_snapshot(self) -> None:
        for profile in NovelSourcePayload.profiles:
            for measured in measure([_source_list_scenario(self, profile)]):
                assert_snapshot(self, measured, SHAPES, QUERIES, ITEMS)

    def test_source_detail_matches_its_snapshot(self) -> None:
        measured = measure(_detail_scenarios(self))
        for item in measured:
            assert_snapshot(self, item, SHAPES, QUERIES, ITEMS)
        # Literal values behind the shape, in every viewer context and both annotations: the
        # fixtures set them (the viewer-dependent fields are left out).
        main = [
            item for item in measured if item.label.startswith("source detail main ")
        ]
        self.assertEqual(len(main), 8)
        expected: dict[str, Any] = {
            "title": "Parity",
            "source_url": "http://parity/source",
            "language": "en",
            "edition": "Light Novel",
            "synopsis": "Résumé ✨",
            "status": "Ongoing",
            "work_type": "light_novel",
            "translation_type": "fan_tl",
            "novel_slug": "parity",
            "novel_title": "Parity",
            "chapters_count": 4,
            "available_chapters_count": 3,
            # The fixture's 7 upvotes plus the vote SOURCE_IP casts (the vote bumps the counter).
            "upvotes": 8,
            "downvotes": 2,
            "vote_score": 6,
            "genres": ["Fantasy"],
            "adult_tags": ["Harem R18"],
            "authors": ["Zoë Ünï"],
            "editors": ["Édit"],
            "translators": ["Tr 李"],
            "alternative_titles": ["Alt 李"],
            "volumes": [
                {
                    "volume_id": 1,
                    "title": "Volume 1",
                    "start_chapter": 1,
                    "final_chapter": 3,
                    "chapter_count": 3,
                },
                {
                    "volume_id": 2,
                    "title": "Volume 2 ✨",
                    "start_chapter": None,
                    "final_chapter": None,
                    "chapter_count": 0,
                },
            ],
        }
        for item in main:
            for key, value in expected.items():
                self.assertEqual(item.output[key], value, f"{item.label}: {key}")
            self.assertEqual(item.output["latest_available_chapter"]["chapter_id"], 4)
            self.assertEqual(item.output["first_available_chapter"]["chapter_id"], 1)

    def test_volumes_match_their_snapshot(self) -> None:
        scenarios = _volume_scenarios(self)
        self.assertEqual(len(scenarios), 2)
        measured = measure(scenarios)
        for item in measured:
            assert_snapshot(self, item, SHAPES, QUERIES, ITEMS)
        outputs = {item.label: item.output for item in measured}
        # Start and final chapter differ on volume 1, so a swap of the two changes the output.
        self.assertEqual(
            outputs["volume 1"],
            {
                "volume_id": 1,
                "title": "Volume 1",
                "start_chapter": 1,
                "final_chapter": 3,
                "chapter_count": 3,
            },
        )
        self.assertEqual(
            outputs["volume 2"],
            {
                "volume_id": 2,
                "title": "Volume 2 ✨",
                "start_chapter": None,
                "final_chapter": None,
                "chapter_count": 0,
            },
        )

    def test_dead_site_without_latest_chapter_or_volumes(self) -> None:
        built = NovelSourcePayload(profile="detail").build(
            NovelFromSource.objects.get(pk=self.second.pk)
        )
        self.assertIsNone(built["latest_available_chapter"])
        self.assertIsNone(built["first_available_chapter"])
        self.assertEqual(built["volumes"], [])
        self.assertIsNone(built["edition"])
        # is_disabled is a summary field: the other-sources list dims the dead site.
        summary = NovelSourcePayload(profile="summary").build(
            NovelFromSource.objects.get(pk=self.second.pk)
        )
        self.assertTrue(summary["is_disabled"])

    def test_reading_history_and_vote_for_the_swapped_user(self) -> None:
        built = NovelSourcePayload(
            profile="detail",
            context={"request": _ViewerRequest(RequestFactory().get("/"), self.reader)},
        ).build(
            sources_queryset("detail", ip=SOURCE_IP, user=self.reader).get(
                pk=self.source.pk
            )
        )
        self.assertEqual(built["user_vote"], "up")
        self.assertEqual(built["reading_history"]["current_chapter"]["chapter_id"], 2)
        self.assertEqual(built["adult_tags"], ["Harem R18"])
        self.assertEqual(built["genres"], ["Fantasy"])

    def test_image_urls_come_from_the_source_folder(self) -> None:
        # Without these the snapshots would accept None for the three image URLs.
        # Each profile emits its own image URLs: cover_min_url is not in ``detail``.
        for profile, keys in (
            ("detail", ("cover_url", "overview_url")),
            ("card", ("cover_min_url",)),
        ):
            built = NovelSourcePayload(profile=profile).build(
                sources_queryset(profile, ip=SOURCE_IP, user=self.reader).get(
                    pk=self.source.pk
                )
            )
            for key in keys:
                self.assertIsNotNone(built[key], f"{profile}:{key}")


class SourceProfileFieldSetTests(TestCase):
    def test_snapshot_keys_are_the_profile_fields(self) -> None:
        # SourceDetailPayload declares only ``detail``, the one profile the router builds.
        for profile, names in NovelSourcePayload.profiles.items():
            snapshot = SHAPES[f"NovelSourcePayload.{profile}"]
            self.assertEqual([k for k, _ in snapshot], names, profile)
        snapshot = SHAPES["SourceDetailPayload.detail"]
        self.assertEqual(
            [k for k, _ in snapshot], SourceDetailPayload.profiles["detail"]
        )

    def test_volume_summary_snapshot_keys_are_its_fields(self) -> None:
        snapshot = SHAPES["VolumeSummaryPayload.default"]
        self.assertEqual(
            [key for key, _ in snapshot], VolumeSummaryPayload.profiles["default"]
        )

    def test_unknown_profile_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            NovelSourcePayload(profile="nope")
        with self.assertRaises(ValueError):
            SourceDetailPayload(profile="nope")


class ReprHelperTests(TestCase):
    """Each helper returns the value the replaced field used to produce (pinned literally)."""

    def test_scalar_helpers(self) -> None:
        self.assertEqual(_repr.char("text"), "text")
        self.assertEqual(_repr.char(""), "")
        self.assertEqual(_repr.integer(7), 7)
        self.assertIs(type(_repr.floating(0)), float)
        self.assertEqual(_repr.floating(0.25), 0.25)
        self.assertIs(_repr.boolean(False), False)
        self.assertIs(_repr.boolean(True), True)
        self.assertEqual(_repr.decimal_value(Decimal("2.50")), Decimal("2.50"))
        self.assertIs(type(_repr.decimal_value(Decimal("2.50"))), Decimal)
        self.assertEqual(_repr.choice("a"), "a")

    def test_uuid_and_fk_helpers(self) -> None:
        value = UUID("12345678-1234-5678-1234-567812345678")
        self.assertEqual(_repr.uuid_str(value), "12345678-1234-5678-1234-567812345678")
        self.assertEqual(_repr.fk_pk(SimpleNamespace(pk=5)), 5)

    def test_datetime_is_iso_with_a_z_for_utc(self) -> None:
        aware_utc = datetime(2026, 12, 18, 10, 30, 1, 5, tzinfo=UTC)
        aware_paris = aware_utc.astimezone(dt_timezone(timedelta(hours=1)))
        naive = datetime(2026, 12, 18, 10, 30, 1, 5)  # noqa: DTZ001 -- naive on purpose: the naive branch is what this case pins
        self.assertEqual(_repr.datetime_iso(aware_utc), "2026-12-18T10:30:01.000005Z")
        self.assertEqual(_repr.datetime_iso(aware_paris), "2026-12-18T10:30:01.000005Z")
        self.assertEqual(_repr.datetime_iso(naive), "2026-12-18T10:30:01.000005Z")
        self.assertIsNone(_repr.datetime_iso(None))

    def test_image_url_with_and_without_request(self) -> None:
        file = SimpleNamespace(url="/media/cover.jpg")
        request = SimpleNamespace(build_absolute_uri=lambda url: f"https://host{url}")
        self.assertEqual(_repr.image_url(file), "/media/cover.jpg")
        self.assertEqual(_repr.image_url(file, request), "https://host/media/cover.jpg")
        self.assertIsNone(_repr.image_url(None))
