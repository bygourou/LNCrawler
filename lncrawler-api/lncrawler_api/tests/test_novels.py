"""Characterization tests for the novels catalogue operations.

Pinned against DRF first, then kept green unchanged on Ninja: exact
statuses, bodies (including key order), validation texts and viewer
behaviour for list/detail/rate/autocomplete/home/search, probed
anonymously and authenticated (session and token), with the exact
query strings the frontend sends (repeated array params, omitted
optionals, blank markers).
"""

import json
from datetime import timedelta
from typing import Any, cast, get_args
from unittest import mock

from django.core.cache import cache
from django.db import IntegrityError
from django.test import Client, RequestFactory, TestCase
from django.utils import timezone

from auth_app.models import ApiToken, CustomUser
from lncrawler_api.languages import SHARED_CONSTANTS
from lncrawler_api.models import (
    Author,
    Chapter,
    ExternalSource,
    Novel,
    NovelAlias,
    NovelBookmark,
    NovelFromSource,
    NovelRating,
    NovelSimilarity,
    ReadingHistory,
    Review,
    Tag,
    TagAlias,
)
from lncrawler_api.models.sources_models import refresh_novel_adult
from lncrawler_api.models.users_models import (
    ReadingList,
    ReadingListCollaborator,
    ReadingListItem,
)
from lncrawler_api.schemas.novels import NovelSort, NovelStatusFilter, SearchNovelsQuery
from lncrawler_api.serializers.novels_serializers import NovelSerializer
from lncrawler_api.serializers.reviews_serializers import ReviewSerializer
from lncrawler_api.serializers.sources_serializers import NovelSourceSerializer
from lncrawler_api.services.novels import (
    home_sections,
    list_novels_queryset,
    novel_detail_novel,
    resolve_search_params,
    search_novels_queryset,
)
from lncrawler_api.tests.helpers import (
    assert_same_json,
    bare_novel,
    drf_json,
    make_novel,
    make_source,
    payload,
)


def _post_raw(client: Client, url: str, body: Any) -> Any:
    if isinstance(body, (bytes, str)):
        data = body
    else:
        data = json.dumps(body)
    return client.post(url, data=data, content_type="application/json")


CARD_KEYS = [
    "id",
    "slug",
    "avg_rating",
    "rating_count",
    "total_views",
    "weekly_views",
    "suggested_source",
    "languages",
    "is_adult",
    "is_bookmarked",
    "comment_count",
    "reading_history",
    "reading_source",
    "is_dmca",
    "created_at",
]

DETAIL_KEYS = [
    "id",
    "slug",
    "sources",
    "avg_rating",
    "rating_count",
    "user_rating",
    "total_views",
    "weekly_views",
    "suggested_source",
    "is_adult",
    "is_bookmarked",
    "comment_count",
    "reading_history",
    "reading_source",
    "similar_novels",
    "reading_lists",
    "is_dmca",
]


class NovelsCatalogueBase(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = CustomUser.objects.create_user(
            username="viewer", email="v@example.com", password="x"
        )
        self.alpha = make_novel(title="Alpha Tale", slug="alpha", novel_path="alpha")
        self.beta = make_novel(title="Beta Tale", slug="beta", novel_path="beta")


class ListNovelsCharacterizationTests(NovelsCatalogueBase):
    def test_envelope_and_card_shape_anonymous(self) -> None:
        response = self.client.get("/novels/")
        self.assertEqual(response.status_code, 200, response.content)
        data = payload(response)
        self.assertEqual(
            list(data), ["count", "next", "previous", "total_pages", "results"]
        )
        self.assertEqual((data["count"], data["total_pages"]), (2, 1))
        self.assertIsNone(data["next"])
        self.assertIsNone(data["previous"])
        self.assertEqual([n["slug"] for n in data["results"]], ["alpha", "beta"])
        card = data["results"][0]
        self.assertEqual(list(card), CARD_KEYS)
        self.assertIsNone(card["is_bookmarked"])
        self.assertIsNone(card["reading_history"])
        self.assertIsNone(card["reading_source"])
        self.assertEqual(card["languages"], ["en"])
        self.assertEqual(card["rating_count"], 0)
        self.assertIsNone(card["avg_rating"])

    def test_authenticated_bookmark_and_token_viewer(self) -> None:
        NovelBookmark.objects.create(novel=self.alpha, user=self.user)
        self.client.force_login(self.user)
        data = payload(self.client.get("/novels/"))
        by_slug = {n["slug"]: n for n in data["results"]}
        self.assertIs(by_slug["alpha"]["is_bookmarked"], True)
        self.assertIs(by_slug["beta"]["is_bookmarked"], False)

        self.client.logout()
        token = ApiToken.objects.create(user=self.user)
        response = self.client.get(
            "/novels/", headers={"authorization": f"Token {token.key}"}
        )
        self.assertEqual(response.status_code, 200, response.content)
        by_slug = {n["slug"]: n for n in payload(response)["results"]}
        self.assertIs(by_slug["alpha"]["is_bookmarked"], True)

    def test_invalid_token_is_401(self) -> None:
        response = self.client.get("/novels/", headers={"authorization": "Token bogus"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(payload(response)["code"], "authentication_failed")

    def test_adult_hidden_unless_allowed(self) -> None:
        adult = bare_novel("adult-one", "adult-one")
        make_source(
            adult,
            external=ExternalSource.objects.create(source_name="adult-src"),
            title="Adult One",
            is_adult=True,
        )
        refresh_novel_adult()
        anon = payload(self.client.get("/novels/"))
        self.assertNotIn("adult-one", [n["slug"] for n in anon["results"]])
        self.assertEqual(anon["count"], 2)

        self.user.show_r18 = "yes"
        self.user.save(update_fields=["show_r18"])
        self.client.force_login(self.user)
        authed = payload(self.client.get("/novels/"))
        self.assertIn("adult-one", [n["slug"] for n in authed["results"]])

    def test_pagination_edges(self) -> None:
        for params, message in (
            ({"page": "abc"}, "Must be a positive integer."),
            ({"page": "0"}, "Must be a positive integer."),
            ({"page": "-1"}, "Must be a positive integer."),
            ({"page": "1_0"}, "Must be a positive integer."),
            ({"page_size": "abc"}, "Must be a positive integer."),
            ({"page_size": "0"}, "Must be a positive integer."),
            ({"page_size": "51"}, "Must be at most 50."),
        ):
            with self.subTest(params=params):
                response = self.client.get("/novels/", params)
                self.assertEqual(response.status_code, 400, response.content)
                field = next(iter(params))
                self.assertEqual(
                    payload(response)["errors"], {field: [message]}, params
                )
        response = self.client.get("/novels/", {"page_size": "1", "page": "3"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(payload(response)["code"], "not_found")
        # Repeated page params: the last value wins (QueryDict.get).
        response = self.client.get("/novels/?page=1&page=2&page_size=1")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(payload(response)["results"][0]["slug"], "beta")
        self.assertIsNotNone(payload(response)["previous"])

    def test_post_is_405_json(self) -> None:
        response = self.client.post("/novels/")
        self.assertEqual(response.status_code, 405)
        self.assertIn("method_not_allowed", response.content.decode())


class NovelDetailCharacterizationTests(NovelsCatalogueBase):
    def test_shape_anonymous(self) -> None:
        response = self.client.get("/novels/alpha/")
        self.assertEqual(response.status_code, 200, response.content)
        data = payload(response)
        self.assertEqual(list(data), DETAIL_KEYS)
        self.assertEqual(data["slug"], "alpha")
        self.assertIsNone(data["user_rating"])
        self.assertIsNone(data["is_bookmarked"])
        self.assertIsNone(data["reading_history"])
        self.assertIsNone(data["reading_source"])
        self.assertIsInstance(data["sources"], list)
        self.assertEqual(len(data["sources"]), 1)
        self.assertEqual(list(data["sources"][0])[:3], ["id", "title", "source_slug"])
        self.assertEqual(data["reading_lists"], [])
        self.assertEqual(data["sources"][0]["title"], "Alpha Tale")

    def test_unknown_slug_404_and_bad_language_first(self) -> None:
        response = self.client.get("/novels/no-such-novel/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            payload(response),
            {
                "detail": "No novel found matching 'no-such-novel'.",
                "code": "not_found",
            },
        )
        # Query validation runs before slug resolution.
        response = self.client.get("/novels/no-such-novel/?languages=xx")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(
            payload(response)["errors"],
            {"languages": ["Unsupported language: xx."]},
        )

    def test_unmatched_slug_shape_is_json_404(self) -> None:
        # A dot is outside the slug converter: Django's JSON 404, not a 400.
        response = self.client.get("/novels/al.pha/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(payload(response)["code"], "not_found")

    def test_slug_alias_resolves(self) -> None:
        NovelAlias.objects.create(slug="old-alpha", novel=self.alpha)
        response = self.client.get("/novels/old-alpha/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(payload(response)["slug"], "alpha")

    def test_languages_query_forms(self) -> None:
        # Blank values are skipped; codes normalize; comma and repeated agree.
        for url in (
            "/novels/alpha/?languages=",
            "/novels/alpha/?languages=en",
            "/novels/alpha/?languages=EN",
            "/novels/alpha/?languages=en,fr",
            "/novels/alpha/?languages=en&languages=fr",
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200, url)

    def test_languages_filter_picks_suggested_source(self) -> None:
        fr = make_source(
            self.alpha,
            language="fr",
            external=ExternalSource.objects.create(source_name="fr-alpha"),
            title="Alpha FR",
        )
        self.assertIsNotNone(fr)
        data = payload(self.client.get("/novels/alpha/?languages=fr"))
        self.assertEqual(data["suggested_source"]["title"], "Alpha FR")
        # No matching source: falls back to the canonical source.
        data = payload(self.client.get("/novels/alpha/?languages=de"))
        self.assertEqual(data["suggested_source"]["language"], "en")

    def test_viewer_fields_authenticated_and_ip_rating(self) -> None:
        source = cast(NovelFromSource, self.alpha.sources.first())  # ty: ignore[missing-attribute] -- fixture relation
        chapter = Chapter.objects.create(
            novel_from_source=source, chapter_id=1, url="http://x/1", title="One"
        )
        history = ReadingHistory.objects.create(
            user=self.user,
            novel=self.alpha,
            source=source,
            current_chapter=chapter,
            position=0.5,
        )
        self.assertIsNotNone(history)
        NovelBookmark.objects.create(novel=self.alpha, user=self.user)
        NovelRating.objects.create(novel=self.alpha, user=self.user, rating=5)
        NovelRating.objects.create(
            novel=self.alpha, user=None, ip_address="127.0.0.1", rating=2
        )

        self.client.force_login(self.user)
        data = payload(self.client.get("/novels/alpha/"))
        self.assertIs(data["is_bookmarked"], True)
        self.assertEqual(data["user_rating"], 5)
        self.assertIsNotNone(data["reading_history"])
        self.assertEqual(next(iter(data["reading_history"])), "id")
        self.assertIsNotNone(data["reading_source"])

        self.client.logout()
        data = payload(self.client.get("/novels/alpha/"))
        self.assertIsNone(data["is_bookmarked"])
        # Anonymous viewers see their IP-keyed rating.
        self.assertEqual(data["user_rating"], 2)
        self.assertIsNone(data["reading_history"])

    def test_reading_lists_visibility(self) -> None:
        public = ReadingList.objects.create(
            title="Public List", user=self.user, is_public=True
        )
        private = ReadingList.objects.create(
            title="Private List", user=self.user, is_public=False
        )
        ReadingListItem.objects.create(reading_list=public, novel=self.alpha)
        ReadingListItem.objects.create(reading_list=private, novel=self.alpha)

        anon = payload(self.client.get("/novels/alpha/"))
        self.assertEqual(
            [lst["title"] for lst in anon["reading_lists"]], ["Public List"]
        )

        self.client.force_login(self.user)
        authed = payload(self.client.get("/novels/alpha/"))
        self.assertEqual(
            sorted(lst["title"] for lst in authed["reading_lists"]),
            ["Private List", "Public List"],
        )


class RateNovelCharacterizationTests(NovelsCatalogueBase):
    URL = "/novels/alpha/rate/"

    def test_anonymous_ip_rating_and_summary(self) -> None:
        response = _post_raw(self.client, self.URL, {"rating": 4})
        self.assertEqual(response.status_code, 200, response.content)
        data = payload(response)
        self.assertEqual(list(data), ["avg_rating", "rating_count", "user_rating"])
        self.assertEqual(data, {"avg_rating": 4.0, "rating_count": 1, "user_rating": 4})
        row = NovelRating.objects.get(novel=self.alpha)
        self.assertIsNone(row.user)
        self.assertEqual(row.ip_address, "127.0.0.1")

        # Re-rating from the same IP updates the same row.
        response = _post_raw(self.client, self.URL, {"rating": 2})
        data = payload(response)
        self.assertEqual(data, {"avg_rating": 2.0, "rating_count": 1, "user_rating": 2})
        self.assertEqual(NovelRating.objects.filter(novel=self.alpha).count(), 1)

    def test_authenticated_user_rating_and_average_rounding(self) -> None:
        NovelRating.objects.create(
            novel=self.alpha, user=None, ip_address="9.9.9.9", rating=5
        )
        NovelRating.objects.create(
            novel=self.alpha, user=None, ip_address="8.8.8.8", rating=4
        )
        self.client.force_login(self.user)
        response = _post_raw(self.client, self.URL, {"rating": 4})
        self.assertEqual(response.status_code, 200, response.content)
        data = payload(response)
        # (5 + 4 + 4) / 3 = 4.333 -> 4.3
        self.assertEqual(data, {"avg_rating": 4.3, "rating_count": 3, "user_rating": 4})
        row = NovelRating.objects.get(novel=self.alpha, user=self.user)
        self.assertIsNone(row.ip_address)

    def test_insert_race_falls_back_to_update(self) -> None:
        # A concurrent first rating wins the insert between get and create:
        # the IntegrityError fallback updates that row instead of a 500.
        NovelRating.objects.create(novel=self.alpha, ip_address="127.0.0.1", rating=1)
        with mock.patch.object(
            NovelRating.objects,
            "update_or_create",
            side_effect=IntegrityError("duplicate key"),
        ):
            response = _post_raw(self.client, self.URL, {"rating": 5})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(payload(response)["user_rating"], 5)
        self.assertEqual(NovelRating.objects.get(novel=self.alpha).rating, 5)

    def test_token_user_rating_needs_no_csrf_but_session_does(self) -> None:
        token = ApiToken.objects.create(user=self.user)
        response = self.client.post(
            self.URL,
            data=json.dumps({"rating": 3}),
            content_type="application/json",
            headers={"authorization": f"Token {token.key}"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        row = NovelRating.objects.get(novel=self.alpha, user=self.user)
        self.assertIsNone(row.ip_address)

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        response = _post_raw(csrf_client, self.URL, {"rating": 3})
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(payload(response)["code"], "permission_denied")

    def test_invalid_token_is_401(self) -> None:
        response = self.client.post(
            self.URL,
            data=json.dumps({"rating": 3}),
            content_type="application/json",
            headers={"authorization": "Token bogus"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(payload(response)["code"], "authentication_failed")

    def test_get_on_rate_url_is_405_json(self) -> None:
        response = self.client.get(self.URL)
        self.assertEqual(response.status_code, 405)
        self.assertIn("method_not_allowed", response.content.decode())

    def test_validation_texts(self) -> None:
        cases: list[tuple[Any, dict[str, list[str]]]] = [
            ({}, {"rating": ["This field is required."]}),
            ({"rating": None}, {"rating": ["This field may not be null."]}),
            (
                {"rating": 0},
                {"rating": ["Ensure this value is greater than or equal to 1."]},
            ),
            (
                {"rating": 6},
                {"rating": ["Ensure this value is less than or equal to 5."]},
            ),
            ({"rating": "abc"}, {"rating": ["A valid integer is required."]}),
            ({"rating": 3.5}, {"rating": ["A valid integer is required."]}),
            ({"rating": True}, {"rating": ["A valid integer is required."]}),
            ({"rating": [3]}, {"rating": ["A valid integer is required."]}),
            ({"rating": {"v": 3}}, {"rating": ["A valid integer is required."]}),
            (
                {"rating": 2147483648},
                {"rating": ["Ensure this value is less than or equal to 5."]},
            ),
        ]
        for body, errors in cases:
            with self.subTest(body=body):
                response = _post_raw(self.client, self.URL, body)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(payload(response)["errors"], errors)

    def test_coercions_accepted(self) -> None:
        for body in ({"rating": "3"}, {"rating": 3.0}, {"rating": "3.0"}):
            with self.subTest(body=body):
                response = _post_raw(self.client, self.URL, body)
                self.assertEqual(response.status_code, 200, (body, response.content))
                self.assertEqual(payload(response)["user_rating"], 3)

    def test_non_object_bodies(self) -> None:
        cases: list[tuple[Any, str]] = [
            ([], "Invalid data. Expected a dictionary, but got list."),
            ('"x"', "Invalid data. Expected a dictionary, but got str."),
            (123, "Invalid data. Expected a dictionary, but got int."),
            (True, "Invalid data. Expected a dictionary, but got bool."),
        ]
        for body, message in cases:
            with self.subTest(body=body):
                response = _post_raw(self.client, self.URL, body)
                self.assertEqual(response.status_code, 400, response.content)
                # non_field_errors flatten to the top-level detail only.
                self.assertEqual(
                    payload(response), {"detail": message, "code": "invalid"}
                )
        response = _post_raw(self.client, self.URL, b"null")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(
            payload(response), {"detail": "No data provided", "code": "invalid"}
        )
        # Empty body parses as {} then fails the required check.
        response = _post_raw(self.client, self.URL, b"")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(
            payload(response)["errors"], {"rating": ["This field is required."]}
        )

    def test_malformed_json_and_unknown_slug_order(self) -> None:
        response = _post_raw(self.client, self.URL, b"{not json")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(payload(response)["code"], "parse_error")

        response = _post_raw(self.client, "/novels/nope/rate/", {"rating": 3})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(payload(response)["code"], "not_found")
        # Body validation runs before slug resolution.
        response = _post_raw(self.client, "/novels/nope/rate/", {"rating": 9})
        self.assertEqual(response.status_code, 400, response.content)


class AutocompleteCharacterizationTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.action = Tag.objects.create(name="Action", novel_count=5)
        self.adventure = Tag.objects.create(name="Adventure", novel_count=5)
        TagAlias.objects.create(name="Act", tag=self.action)

    def test_tag_suggestions_with_alias_and_order(self) -> None:
        response = self.client.get("/novels/autocomplete/?type=tag&query=a")
        self.assertEqual(response.status_code, 200, response.content)
        data = payload(response)
        self.assertEqual(
            data,
            [
                {"name": "Action", "count": 5, "alias": "Act"},
                {"name": "Adventure", "count": 5},
            ],
        )
        self.assertEqual(list(data[0]), ["name", "count", "alias"])
        self.assertEqual(list(data[1]), ["name", "count"])

    def test_empty_and_missing_query(self) -> None:
        for url in (
            "/novels/autocomplete/?type=tag&query=",
            "/novels/autocomplete/?type=tag",
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(payload(response), [])

    def test_validation_texts(self) -> None:
        cases = [
            ("/novels/autocomplete/?query=x", {"type": ["This field is required."]}),
            (
                "/novels/autocomplete/?type=&query=x",
                {"type": ['"" is not a valid choice.']},
            ),
            (
                "/novels/autocomplete/?type=bogus&query=x",
                {"type": ['"bogus" is not a valid choice.']},
            ),
            (
                "/novels/autocomplete/?type=tag&query=x&limit=abc",
                {"limit": ["A valid integer is required."]},
            ),
            (
                "/novels/autocomplete/?type=tag&query=x&limit=0",
                {"limit": ["Ensure this value is greater than or equal to 1."]},
            ),
            (
                "/novels/autocomplete/?type=tag&query=x&limit=51",
                {"limit": ["Ensure this value is less than or equal to 50."]},
            ),
            (
                "/novels/autocomplete/?type=tag&query=x&limit=99999999999999999999",
                {"limit": ["Ensure this value is less than or equal to 50."]},
            ),
        ]
        for url, errors in cases:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(payload(response)["errors"], errors)

    def test_limit_decimal_string(self) -> None:
        response = self.client.get("/novels/autocomplete/?type=tag&query=a&limit=1.0")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(payload(response)), 1)

    def test_null_character_in_query_is_400(self) -> None:
        response = self.client.get("/novels/autocomplete/?type=tag&query=%00")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(
            response.json(),
            {
                "detail": "Null characters are not allowed.",
                "code": "invalid",
                "errors": {"query": ["Null characters are not allowed."]},
            },
        )

    def test_limit_text_over_the_cap_is_refused_like_drf(self) -> None:
        # DRF IntegerField refuses text over 1000 characters before parsing it.
        response = self.client.get(
            "/novels/autocomplete/?type=tag&query=a&limit=" + "1" * 1001
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(
            response.json(),
            {
                "detail": "String value too large.",
                "code": "invalid",
                "errors": {"limit": ["String value too large."]},
            },
        )


class HomeCharacterizationTests(NovelsCatalogueBase):
    def test_sections_shape_anonymous(self) -> None:
        # recently_updated orders by last_chapter_update only: date alpha's
        # source so the first card does not depend on how Postgres breaks a tie.
        NovelFromSource.objects.filter(novel=self.alpha).update(
            last_chapter_update=timezone.now()
        )
        response = self.client.get("/novels/home/")
        self.assertEqual(response.status_code, 200, response.content)
        data = payload(response)
        self.assertEqual(
            list(data),
            [
                "top_novels",
                "trending_novels",
                "top_rated_novels",
                "recently_added",
                "recently_updated",
                "recent_reviews",
                "recommended_novels",
            ],
        )
        self.assertEqual(data["recommended_novels"], [])
        self.assertEqual(data["recent_reviews"], [])
        self.assertEqual(list(data["top_novels"][0]), CARD_KEYS)
        # recently_updated carries source cards.
        self.assertEqual(data["recently_updated"][0]["novel_slug"], "alpha")
        self.assertIn("authors", data["recently_updated"][0])

    def test_languages_forms_and_errors(self) -> None:
        for url in (
            "/novels/home/?languages=",
            "/novels/home/?languages=fr,en",
            "/novels/home/?languages=fr&languages=en",
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.get("/novels/home/?languages=xx")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response)["errors"],
            {"languages": ["Unsupported language: xx."]},
        )
        response = self.client.get("/novels/home/?languages=fr&languages=%00en")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            {
                "detail": "Null characters are not allowed.",
                "code": "invalid",
                "errors": {"languages.1": ["Null characters are not allowed."]},
            },
        )

    def test_recommended_only_for_authenticated_with_history(self) -> None:
        self.client.force_login(self.user)
        data = payload(self.client.get("/novels/home/"))
        self.assertEqual(data["recommended_novels"], [])
        source = cast(NovelFromSource, self.alpha.sources.first())  # ty: ignore[missing-attribute] -- fixture relation
        ReadingHistory.objects.create(user=self.user, novel=self.alpha, source=source)
        data = payload(self.client.get("/novels/home/"))
        # The only read novel is excluded; beta can be recommended.
        slugs = [n["slug"] for n in data["recommended_novels"]]
        self.assertNotIn("alpha", slugs)


class SearchCharacterizationTests(NovelsCatalogueBase):
    def test_envelope_extras_and_defaults(self) -> None:
        response = self.client.get("/novels/search/")
        self.assertEqual(response.status_code, 200, response.content)
        data = payload(response)
        self.assertEqual(
            list(data),
            [
                "hidden_adult",
                "filters",
                "count",
                "next",
                "previous",
                "total_pages",
                "results",
            ],
        )
        self.assertEqual(data["hidden_adult"], 0)
        self.assertEqual(
            data["filters"],
            {"statuses": ["Ongoing", "Completed", "Unknown", "On Hiatus", "Cancelled"]},
        )
        self.assertEqual(data["count"], 2)

    def test_validation_texts(self) -> None:
        cases: list[tuple[str, dict[str, list[str]]]] = [
            (
                "/novels/search/?sort_by=bogus",
                {"sort_by": ['"bogus" is not a valid choice.']},
            ),
            (
                "/novels/search/?sort_order=sideways",
                {"sort_order": ['"sideways" is not a valid choice.']},
            ),
            (
                "/novels/search/?min_rating=abc",
                {"min_rating": ["A valid number is required."]},
            ),
            (
                "/novels/search/?min_rating=99",
                {"min_rating": ["Ensure this value is less than or equal to 5."]},
            ),
            (
                "/novels/search/?min_rating=-1",
                {"min_rating": ["Ensure this value is greater than or equal to 0."]},
            ),
            (
                "/novels/search/?status=Bogus",
                {"status": ['"Bogus" is not a valid choice.']},
            ),
            (
                "/novels/search/?adult=maybe",
                {"adult": ['"maybe" is not a valid choice.']},
            ),
            (
                "/novels/search/?languages=xx",
                {"languages": ["Unsupported language: xx."]},
            ),
            (
                "/novels/search/?language=xx",
                {"language": ["Unsupported language: xx."]},
            ),
            (
                "/novels/search/?min_rating=nan",
                {"min_rating": ["A valid number is required."]},
            ),
            (
                "/novels/search/?min_rating=inf",
                {"min_rating": ["A valid number is required."]},
            ),
            (
                "/novels/search/?min_rating=1_0",
                {"min_rating": ["Ensure this value is less than or equal to 5."]},
            ),
            (
                "/novels/search/?tag=%00x",
                {"tag.0": ["Null characters are not allowed."]},
            ),
            (
                "/novels/search/?languages=%00en",
                {"languages.0": ["Null characters are not allowed."]},
            ),
            (
                "/novels/search/?query=%00abc",
                {"query": ["Null characters are not allowed."]},
            ),
        ]
        for url, errors in cases:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 400, (url, response.content))
                self.assertEqual(payload(response)["errors"], errors, url)

    def test_exact_bodies_for_choices_and_text(self) -> None:
        cases: list[tuple[str, dict[str, Any]]] = [
            (
                "/novels/search/?sort_by=bogus",
                {
                    "detail": '"bogus" is not a valid choice.',
                    "code": "invalid",
                    "errors": {"sort_by": ['"bogus" is not a valid choice.']},
                },
            ),
            (
                "/novels/search/?sort_order=sideways",
                {
                    "detail": '"sideways" is not a valid choice.',
                    "code": "invalid",
                    "errors": {"sort_order": ['"sideways" is not a valid choice.']},
                },
            ),
            (
                "/novels/search/?author=%00x",
                {
                    "detail": "Null characters are not allowed.",
                    "code": "invalid",
                    "errors": {"author.0": ["Null characters are not allowed."]},
                },
            ),
            (
                "/novels/search/?genre=ok&genre=%00x",
                {
                    "detail": "Null characters are not allowed.",
                    "code": "invalid",
                    "errors": {"genre.1": ["Null characters are not allowed."]},
                },
            ),
            (
                "/novels/search/?exclude_tag=%00x",
                {
                    "detail": "Null characters are not allowed.",
                    "code": "invalid",
                    "errors": {"exclude_tag.0": ["Null characters are not allowed."]},
                },
            ),
            (
                "/novels/search/?status=Bogus&adult=maybe",
                {
                    "detail": '"Bogus" is not a valid choice.',
                    "code": "invalid",
                    "errors": {
                        "status": ['"Bogus" is not a valid choice.'],
                        "adult": ['"maybe" is not a valid choice.'],
                    },
                },
            ),
        ]
        for url, body in cases:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(response.json(), body)

    def test_literal_choices_match_their_sources(self) -> None:
        # The Literal aliases are static (for the type checker and the schema);
        # these tests keep them equal to the runtime lists they mirror.
        self.assertEqual(list(get_args(NovelSort)), SHARED_CONSTANTS["novel_sorts"])
        self.assertEqual(
            list(get_args(NovelStatusFilter)),
            [value for value, _label in NovelFromSource.STATUS_CHOICES] + [""],
        )

    def test_blank_and_repeated_values(self) -> None:
        # Blank status is the no-filter default; blank query matches all.
        # Blank sort_by/sort_order/adult are treated as absent by DRF's
        # required=False choice fields, so their defaults apply.
        for url in (
            "/novels/search/?status=",
            "/novels/search/?query=",
            "/novels/search/?query=%20%20",
            "/novels/search/?sort_by=",
            "/novels/search/?sort_order=",
            "/novels/search/?adult=",
            "/novels/search/?min_rating=",
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(payload(response)["count"], 2)
        # Surrounding whitespace is tolerated by the float parser.
        response = self.client.get("/novels/search/?min_rating=%204.5%20")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(payload(response)["count"], 0)
        # A blank tag value matches nothing (it is a value like any other).
        response = self.client.get("/novels/search/?tag=")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["count"], 0)
        # Repeated tags intersect; comma is NOT split for tags.
        tag = Tag.objects.create(name="Action")
        cast(NovelFromSource, self.alpha.sources.first()).tags.add(tag)  # ty: ignore[missing-attribute] -- fixture relation
        for url, expected in (
            ("/novels/search/?tag=Action", ["alpha"]),
            ("/novels/search/?tag=Action&tag=Action", ["alpha"]),
            ("/novels/search/?tag=Action,Other", []),
        ):
            with self.subTest(url=url):
                data = payload(self.client.get(url))
                self.assertEqual([n["slug"] for n in data["results"]], expected)

    def test_languages_merge_and_legacy_language(self) -> None:
        fr = make_source(
            self.beta,
            language="fr",
            external=ExternalSource.objects.create(source_name="fr-beta"),
            title="Beta FR",
        )
        self.assertIsNotNone(fr)
        # languages + legacy language merge.
        data = payload(self.client.get("/novels/search/?languages=en&language=fr"))
        self.assertEqual(data["count"], 2)
        # Comma form inside languages.
        data = payload(self.client.get("/novels/search/?languages=fr,de"))
        self.assertEqual([n["slug"] for n in data["results"]], ["beta"])
        # Repeated legacy language param.
        data = payload(self.client.get("/novels/search/?language=fr&language=de"))
        self.assertEqual([n["slug"] for n in data["results"]], ["beta"])

    def test_sort_orders(self) -> None:
        # Default sort is popularity (both novels unviewed -> slug tie-break).
        data = payload(self.client.get("/novels/search/"))
        self.assertEqual([n["slug"] for n in data["results"]], ["alpha", "beta"])
        # Title sort defaults to ascending (only popularity defaults to desc).
        data = payload(self.client.get("/novels/search/?sort_by=title"))
        self.assertEqual([n["slug"] for n in data["results"]], ["alpha", "beta"])
        data = payload(self.client.get("/novels/search/?sort_by=title&sort_order=desc"))
        self.assertEqual([n["slug"] for n in data["results"]], ["beta", "alpha"])
        # Rating floor reads the projection: creators set it directly.
        Novel.objects.filter(pk=self.alpha.pk).update(rank_avg_rating=4.5)
        data = payload(self.client.get("/novels/search/?min_rating=4.5"))
        self.assertEqual([n["slug"] for n in data["results"]], ["alpha"])
        # min_rating=0 still applies the >= 1 floor: unrated novels project
        # to 0 and stay excluded.
        data = payload(self.client.get("/novels/search/?min_rating=0"))
        self.assertEqual(data["count"], 1)

    def test_sort_defaults_are_pinned(self) -> None:
        # The schema default of sort_by is popularity (blank too); sort_order
        # and adult stay None in the schema and are derived by the service.
        cases: tuple[tuple[dict[str, str], str, str], ...] = (
            ({}, "popularity", "desc"),
            ({"sort_by": "title"}, "title", "asc"),
            ({"sort_by": ""}, "popularity", "desc"),
        )
        for raw, sort_by, sort_order in cases:
            with self.subTest(raw=raw):
                params = resolve_search_params(
                    SearchNovelsQuery.model_validate(raw), None
                )
                self.assertEqual(params.sort_by, sort_by)
                self.assertEqual(params.sort_order, sort_order)

    def test_query_and_page_errors_are_reported_together(self) -> None:
        # Validation runs before the queryset: a bad page_size is reported
        # with the bad sort_by, and a bad page alone is a 400 with no results.
        response = self.client.get("/novels/search/?page_size=abc&sort_by=bogus")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(set(payload(response)["errors"]), {"page_size", "sort_by"})
        response = self.client.get("/novels/search/?page=abc")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(set(payload(response)["errors"]), {"page"})

    def test_frontend_search_replay(self) -> None:
        # The exact parameter set ``searchRequestFromUrl`` sends: repeated
        # arrays, page_size=24, omitted optionals already dropped.
        tag = Tag.objects.create(name="Action")
        cast(NovelFromSource, self.alpha.sources.first()).tags.add(tag)  # ty: ignore[missing-attribute] -- fixture relation
        url = (
            "/novels/search/?query=Tale&page=1&page_size=24&tag=Action"
            "&languages=en&status=&sort_by=popularity"
            "&sort_order=desc&adult=hide"
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.content)
        data = payload(response)
        self.assertEqual([n["slug"] for n in data["results"]], ["alpha"])
        self.assertEqual(data["filters"]["statuses"][0], "Ongoing")

    def test_adult_default_from_viewer_setting(self) -> None:
        adult = bare_novel("adult-one", "adult-one")
        make_source(
            adult,
            external=ExternalSource.objects.create(source_name="adult-src"),
            title="Adult One",
            is_adult=True,
        )
        refresh_novel_adult()
        # Anonymous default hides.
        data = payload(self.client.get("/novels/search/"))
        self.assertEqual((data["count"], data["hidden_adult"]), (2, 1))
        # A blur/show_r18 viewer defaults to show.
        self.user.show_r18 = "blur"
        self.user.save(update_fields=["show_r18"])
        self.client.force_login(self.user)
        data = payload(self.client.get("/novels/search/"))
        self.assertEqual((data["count"], data["hidden_adult"]), (3, 0))
        # An explicit hide still hides for them.
        data = payload(self.client.get("/novels/search/?adult=hide"))
        self.assertEqual((data["count"], data["hidden_adult"]), (2, 1))


class NovelPayloadContractTests(NovelsCatalogueBase):
    """Ninja payloads are byte-identical to DRF's on rich authenticated data.

    Each response is compared, key order at every nesting level and
    values included, against the DRF ``NovelSerializer`` output for
    the same objects (fetched through the same service querysets the
    routers use) and the same viewer, rendered through DRF's
    JSONRenderer. The fixture exercises the nested shapes the sparse
    characterization tests leave null or empty: a latest-chapter
    pointer on every source, a finished reading position whose resume
    opens the next chapter, similar novels, a reading list with a
    collaborator and a first item, a review with its user, and a
    suggested source picked by a language filter.
    """

    def setUp(self) -> None:
        super().setUp()
        self.collaborator = CustomUser.objects.create_user(
            username="collaborator", email="c@example.com", password="x"
        )
        self.en_source = NovelFromSource.objects.get(novel=self.alpha, language="en")
        self.fr_source = make_source(
            self.alpha,
            language="fr",
            external=ExternalSource.objects.create(source_name="fr-rich"),
            title="Alpha FR",
        )
        self.beta_source = NovelFromSource.objects.get(novel=self.beta, language="en")

        def chapter(source: NovelFromSource, number: int, url: str) -> Chapter:
            return Chapter.objects.create(
                novel_from_source=source,
                chapter_id=number,
                url=url,
                title=f"Chapter {number}",
                has_content=True,
            )

        en_chapters = {
            number: chapter(self.en_source, number, f"http://alpha-en/{number}")
            for number in (1, 2, 3)
        }
        fr_chapters = {
            number: chapter(self.fr_source, number, f"http://alpha-fr/{number}")
            for number in (1, 2)
        }
        beta_chapter = chapter(self.beta_source, 1, "http://beta-en/1")

        now = timezone.now()
        for source, latest, count, updated in (
            (self.en_source, en_chapters[3], 3, now - timedelta(hours=1)),
            (self.fr_source, fr_chapters[2], 2, now - timedelta(hours=2)),
            (self.beta_source, beta_chapter, 1, now - timedelta(hours=3)),
        ):
            source.latest_available_chapter = latest
            source.chapters_count = count
            source.available_chapters_count = count
            source.last_chapter_update = updated
            source.save(
                update_fields=[
                    "latest_available_chapter",
                    "chapters_count",
                    "available_chapters_count",
                    "last_chapter_update",
                ]
            )

        self.en_source.authors.add(Author.objects.create(name="Ada Rich"))
        self.en_source.tags.add(Tag.objects.create(name="Rich Tag"))

        # Finished on chapter 1: resume opens chapter 2 from the top.
        ReadingHistory.objects.create(
            user=self.user,
            novel=self.alpha,
            source=self.en_source,
            current_chapter=en_chapters[1],
            position=0.96,
        )
        NovelBookmark.objects.create(novel=self.alpha, user=self.user)
        NovelRating.objects.create(novel=self.alpha, user=self.user, rating=5)
        NovelSimilarity.objects.create(
            from_novel=self.alpha, to_novel=self.beta, similarity=0.87
        )

        reading_list = ReadingList.objects.create(
            title="Rich List",
            description="Rich description",
            user=self.user,
            is_public=True,
        )
        ReadingListCollaborator.objects.create(
            reading_list=reading_list,
            user=self.collaborator,
            role=ReadingListCollaborator.EDITOR,
        )
        ReadingListItem.objects.create(
            reading_list=reading_list,
            novel=self.alpha,
            note="First pick",
            position=0,
        )
        ReadingListItem.objects.create(
            reading_list=reading_list, novel=self.beta, position=1
        )
        Review.objects.create(
            novel=self.alpha,
            user=self.collaborator,
            title="Rich review",
            content="Loved it",
            rating=5,
        )
        self.client.force_login(self.user)

    def _context(self, languages: list[str] | None = None) -> dict[str, Any]:
        request = RequestFactory().get("/")
        request.user = self.user
        context: dict[str, Any] = {"request": request}
        if languages:
            context["languages"] = languages
        return context

    def test_list_matches_drf_cards(self) -> None:
        response = self.client.get("/novels/")
        self.assertEqual(response.status_code, 200, response.content)
        data = payload(response)
        alpha = data["results"][0]
        self.assertEqual(alpha["reading_history"]["resume"]["chapter"]["chapter_id"], 2)
        self.assertEqual(
            alpha["suggested_source"]["latest_available_chapter"]["chapter_id"], 3
        )

        novels, total = list_novels_queryset(self.user)
        expected = {
            "count": total,
            "next": None,
            "previous": None,
            "total_pages": 1,
            "results": drf_json(
                NovelSerializer(list(novels), many=True, context=self._context()).data
            ),
        }
        assert_same_json(self, data, expected)

    def test_detail_matches_drf_detail(self) -> None:
        response = self.client.get("/novels/alpha/")
        self.assertEqual(response.status_code, 200, response.content)
        data = payload(response)
        # The rich nested shapes are really present, not null/empty.
        self.assertEqual(data["reading_history"]["resume"]["chapter"]["chapter_id"], 2)
        self.assertEqual(data["reading_history"]["resume"]["progress"], 0)
        self.assertEqual(data["similar_novels"][0]["slug"], "beta")
        self.assertEqual(data["similar_novels"][0]["similarity"], 0.87)
        listing = data["reading_lists"][0]
        self.assertEqual(
            listing["collaborators"][0]["user"]["username"], "collaborator"
        )
        self.assertEqual(listing["first_item"]["novel"]["id"], str(self.alpha.id))

        novel = novel_detail_novel("alpha", self.user, "127.0.0.1")
        expected = drf_json(
            NovelSerializer(novel, profile="detail", context=self._context()).data
        )
        assert_same_json(self, data, expected)

    def test_detail_suggested_source_filtered_by_language_matches_drf(self) -> None:
        response = self.client.get("/novels/alpha/?languages=fr")
        self.assertEqual(response.status_code, 200, response.content)
        data = payload(response)
        self.assertEqual(data["suggested_source"]["title"], "Alpha FR")
        self.assertEqual(data["suggested_source"]["language"], "fr")
        self.assertEqual(
            data["suggested_source"]["latest_available_chapter"]["chapter_id"], 2
        )

        novel = novel_detail_novel("alpha", self.user, "127.0.0.1")
        expected = drf_json(
            NovelSerializer(novel, profile="detail", context=self._context(["fr"])).data
        )
        assert_same_json(self, data, expected)

    def test_home_matches_drf_sections(self) -> None:
        response = self.client.get("/novels/home/")
        self.assertEqual(response.status_code, 200, response.content)
        data = payload(response)
        self.assertEqual(data["recent_reviews"][0]["user"]["username"], "collaborator")
        self.assertEqual(
            data["recently_updated"][0]["latest_available_chapter"]["chapter_id"],
            3,
        )
        self.assertEqual([n["slug"] for n in data["recommended_novels"]], ["beta"])

        context = self._context()
        sections = home_sections(self.user, [])
        expected = {
            "top_novels": drf_json(
                NovelSerializer(sections.top_novels, many=True, context=context).data
            ),
            "trending_novels": drf_json(
                NovelSerializer(
                    sections.trending_novels, many=True, context=context
                ).data
            ),
            "top_rated_novels": drf_json(
                NovelSerializer(
                    sections.top_rated_novels, many=True, context=context
                ).data
            ),
            "recently_added": drf_json(
                NovelSerializer(
                    sections.recently_added, many=True, context=context
                ).data
            ),
            "recently_updated": drf_json(
                NovelSourceSerializer(
                    sections.recently_updated,
                    many=True,
                    context=context,
                    profile="card",
                ).data
            ),
            "recent_reviews": drf_json(
                ReviewSerializer(
                    sections.recent_reviews,
                    many=True,
                    context=context,
                    profile="card",
                ).data
            ),
            "recommended_novels": drf_json(
                NovelSerializer(
                    list(sections.recommended_novels), many=True, context=context
                ).data
            ),
        }
        assert_same_json(self, data, expected)

    def test_search_matches_drf_cards_filtered_by_language(self) -> None:
        response = self.client.get("/novels/search/?languages=fr")
        self.assertEqual(response.status_code, 200, response.content)
        data = payload(response)
        self.assertEqual(data["results"][0]["suggested_source"]["title"], "Alpha FR")
        self.assertEqual(data["results"][0]["languages"], ["fr"])

        params = resolve_search_params(
            SearchNovelsQuery.model_validate({"languages": ["fr"]}), self.user
        )
        novels, total, hidden_adult = search_novels_queryset(params, self.user)
        expected = {
            "hidden_adult": hidden_adult,
            "filters": {
                "statuses": [
                    "Ongoing",
                    "Completed",
                    "Unknown",
                    "On Hiatus",
                    "Cancelled",
                ]
            },
            "count": total,
            "next": None,
            "previous": None,
            "total_pages": 1,
            "results": drf_json(
                NovelSerializer(
                    list(novels),
                    many=True,
                    context=self._context(params.languages),
                ).data
            ),
        }
        assert_same_json(self, data, expected)
