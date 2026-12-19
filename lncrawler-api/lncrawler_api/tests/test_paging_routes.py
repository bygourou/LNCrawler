"""Every paginated route answers a bad ``page``/``page_size`` with the exact 400 body.

The page params are ``Query[PageQuery]`` on each paginated route, so Ninja checks
them after auth and before the view runs: the 400 comes before any lookup. The
matrix runs against real objects, so each request would reach the paginator
(and its 404/403 checks) if the params were valid.
"""

from typing import Any
from urllib.parse import urlencode

from django.contrib.auth import get_user_model

from lncrawler_api.models import (
    Chapter,
    ChatMessage,
    ExternalSource,
    Job,
    NovelBookmark,
    ReadingHistory,
    ReadingList,
    Review,
)
from lncrawler_api.models.users_models import Friendship
from lncrawler_api.tests.helpers import MergeTestCase, bare_novel

POSITIVE = "Must be a positive integer."

# Values every page/page_size param is refused for. The last one is a number
# longer than Python's int-from-str digit limit, so it is refused as not parsable.
BAD_VALUES = ["", "-1", "0", "1_0", "1.5", "abc", "9" * 5000]

# (name, path, needs login, the route's page_size max). Routes without an
# ``auth=`` argument are login-only (Ninja's default auth); the rest take
# ``OptionalAuth``, so they are called anonymously. The profile routes are
# called as the profile's owner: a stranger gets 403 on a private section
# before the paginator runs, so the owner is the one who reaches it.
ROUTES: list[tuple[str, str, bool, int]] = [
    ("list_chat", "/chat/", False, 100),
    ("list_jobs", "/downloader/jobs/", False, 100),
    ("list_novels", "/novels/", False, 50),
    ("novel_search", "/novels/search/", False, 50),
    ("novel_chapters", "/novels/novel-a/source-a/chapters/", False, 500),
    ("chapter_comments", "/novels/novel-a/source-a/chapter/1/comments/", False, 100),
    ("source_gallery", "/novels/novel-a/source-a/gallery/", False, 100),
    ("novel_comments", "/novels/novel-a/comments/", False, 100),
    ("novel_reviews", "/novels/novel-a/reviews/", False, 50),
    ("list_reading_lists", "/reading-lists/", False, 100),
    ("user_comments", "/users/profile/pager/comments/", True, 100),
    ("user_friends", "/users/profile/pager/friends/", True, 100),
    ("user_library", "/users/profile/pager/library/", True, 100),
    ("user_reading_lists", "/users/profile/pager/reading-lists/", True, 100),
    ("user_reviews", "/users/profile/pager/reviews/", True, 50),
    ("list_friends", "/friends/", True, 50),
    ("list_friend_requests", "/friends/requests/", True, 100),
    ("list_bookmarked_novels", "/users/bookmarks/novels/", True, 100),
    ("list_reading_history", "/users/reading-history/", True, 50),
    ("list_user_reading_lists", "/users/reading-lists/", True, 100),
]


def _matrix(max_page_size: int) -> list[tuple[str, str, str]]:
    """(param, value, exact message) for every bad value, plus page_size over the max."""
    cases = [("page", value, POSITIVE) for value in BAD_VALUES]
    cases += [("page_size", value, POSITIVE) for value in BAD_VALUES]
    over = f"Must be at most {max_page_size}."
    cases.append(("page_size", str(max_page_size + 1), over))
    return cases


def _body(field: str, message: str) -> dict[str, Any]:
    return {"detail": message, "code": "invalid", "errors": {field: [message]}}


class PagingRouteTests(MergeTestCase):
    def setUp(self) -> None:
        super().setUp()
        user_model = get_user_model()
        self.pager = user_model.objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="pager", email="pager@example.com"
        )
        friend = user_model.objects.create_user(  # ty: ignore[missing-attribute] -- as above
            username="bob", email="bob@example.com"
        )
        requester = user_model.objects.create_user(  # ty: ignore[missing-attribute] -- as above
            username="carol", email="carol@example.com"
        )
        # A profile whose library is private: anonymous readers get 403 there.
        shy = user_model.objects.create_user(  # ty: ignore[missing-attribute] -- as above
            username="shy", email="shy@example.com"
        )
        shy.privacy_settings = {"library": "private"}
        shy.save(update_fields=["privacy_settings"])

        novel = bare_novel("novel-a", novel_path="novel-a")
        source = self.make_source(
            novel,
            ExternalSource.objects.create(source_name="site"),
            title="Novel A",
            url="http://novel-a/1",
            novel_folder="novel-a",
            source_folder="source-a",
            chapters=1,
        )
        Chapter.objects.filter(novel_from_source=source).update(images=["a.jpg"])
        chapter = Chapter.objects.get(novel_from_source=source, chapter_id=1)
        ReadingHistory.objects.create(
            user=self.pager, novel=novel, source=source, current_chapter=chapter
        )
        NovelBookmark.objects.create(user=self.pager, novel=novel)
        Review.objects.create(
            novel=novel, user=self.pager, title="T", content="C", rating=4
        )
        ReadingList.objects.create(title="Mine", user=self.pager, is_public=True)
        ChatMessage.objects.create(user=self.pager, message="hi")
        Job.objects.create(status=Job.STATUS_CREATED, query="q")
        Friendship.objects.create(
            requester=friend, addressee=self.pager, status=Friendship.ACCEPTED
        )
        Friendship.objects.create(requester=requester, addressee=self.pager)

    def test_every_paginated_route_refuses_each_bad_value(self) -> None:
        checked = 0
        for name, path, needs_login, max_page_size in ROUTES:
            if needs_login:
                self.client.force_login(self.pager)
            else:
                self.client.logout()
            for param, value, message in _matrix(max_page_size):
                query = urlencode({param: value})
                with self.subTest(route=name, query=f"{param}={value[:20]}"):
                    response = self.client.get(f"{path}?{query}")
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json(), _body(param, message))
                    checked += 1
        self.assertEqual(checked, len(ROUTES) * (2 * len(BAD_VALUES) + 1))

    def test_bad_page_on_a_missing_or_forbidden_object_is_400(self) -> None:
        # Validation runs before the lookup and the privacy check: 400, not 404/403.
        missing = [
            "/novels/no-such/source-a/chapters/?page=abc",
            "/novels/no-such/source-a/gallery/?page_size=0",
            "/novels/no-such/comments/?page=abc",
            "/novels/novel-a/source-a/chapter/99/comments/?page=abc",
            "/users/profile/nobody/library/?page=abc",
        ]
        forbidden = ["/users/profile/shy/library/?page=abc"]
        self.client.logout()
        for path in missing + forbidden:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 400)
                field = "page_size" if "page_size" in path else "page"
                self.assertEqual(response.json(), _body(field, POSITIVE))
