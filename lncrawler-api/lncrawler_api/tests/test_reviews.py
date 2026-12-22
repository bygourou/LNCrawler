"""Review endpoints: listing pagination and the write endpoints' validation.

The ``ReviewCharacterizationTests`` class pins the published behaviour of every
reviews operation (exact status + body) so the Django Ninja port can be
checked against it; accepted Ninja differences are pinned in place with a
comment where the port cannot reproduce the published behaviour.
"""

import json
import uuid
from typing import Any, cast

from django.test import Client, TestCase
from django.urls import reverse

from auth_app.models import ApiToken, CustomUser
from lncrawler_api.models.reviews_models import Review, ReviewReaction
from lncrawler_api.tests.helpers import make_novel, payload


class ReviewEndpointTests(TestCase):
    def setUp(self) -> None:
        self.client = Client()
        self.novel = make_novel("Reviewed", "reviewed")
        self.user = CustomUser.objects.create_user(
            username="reviewer", email="reviewer@example.com", password="pw12345!"
        )
        self.review = Review.objects.create(
            novel=self.novel,
            user=self.user,
            title="Great",
            content="Loved it",
            rating=5,
        )

    def test_list_rejects_invalid_pagination_params(self) -> None:
        url = reverse("api:novel_reviews", kwargs={"novel_slug": "reviewed"})
        cases: list[dict[str, Any]] = [
            {"page": "abc"},
            {"page": 0},
            {"page_size": "abc"},
            {"page_size": 51},
        ]
        for params in cases:
            with self.subTest(params=params):
                response = self.client.get(url, params)
                self.assertEqual(response.status_code, 400)

    def test_list_accepts_valid_pagination_params(self) -> None:
        url = reverse("api:novel_reviews", kwargs={"novel_slug": "reviewed"})
        response = self.client.get(url, {"page": 1, "page_size": 4})
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(
            set(body), {"count", "next", "previous", "total_pages", "results"}
        )
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["total_pages"], 1)
        self.assertEqual(
            [item["id"] for item in body["results"]], [str(self.review.id)]
        )

    def test_list_past_last_page_is_404(self) -> None:
        url = reverse("api:novel_reviews", kwargs={"novel_slug": "reviewed"})
        response = self.client.get(url, {"page": 2})
        self.assertEqual(response.status_code, 404)

    def test_add_rejects_an_out_of_range_rating(self) -> None:
        self.client.force_login(
            CustomUser.objects.create_user(
                username="other-reviewer",
                email="other-reviewer@example.com",
                password="pw12345!",
            )
        )
        url = reverse("api:add_review", kwargs={"novel_slug": "reviewed"})
        response = self.client.post(
            url,
            {"title": "Bad", "content": "Nope", "rating": 6},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Review.objects.count(), 1)

    def test_add_reaction_rejects_an_unknown_reaction(self) -> None:
        url = reverse("api:add_reaction", kwargs={"review_id": self.review.id})
        response = self.client.post(
            url, {"reaction": "whatever"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)

    def test_add_reaction_creates_then_updates_then_toggles_off(self) -> None:
        url = reverse("api:add_reaction", kwargs={"review_id": self.review.id})

        created = self.client.post(
            url, {"reaction": "heart"}, content_type="application/json"
        )
        self.assertEqual(created.status_code, 201, payload(created))
        self.assertEqual(payload(created)["reaction"], "heart")
        self.assertIn("id", payload(created))

        updated = self.client.post(
            url, {"reaction": "laugh"}, content_type="application/json"
        )
        self.assertEqual(updated.status_code, 200, payload(updated))
        self.assertEqual(payload(updated)["id"], payload(created)["id"])
        self.assertEqual(payload(updated)["reaction"], "laugh")

        removed = self.client.post(
            url, {"reaction": "laugh"}, content_type="application/json"
        )
        self.assertEqual(removed.status_code, 204)
        self.assertEqual(removed.content, b"")

    def test_remove_reaction_returns_an_empty_204(self) -> None:
        ReviewReaction.objects.create(
            review=self.review,
            ip_address="127.0.0.1",
            reaction="heart",
        )
        url = reverse("api:remove_reaction", kwargs={"review_id": self.review.id})
        response = self.client.delete(url)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertFalse(ReviewReaction.objects.exists())


def _invalid(errors: dict[str, str]) -> dict[str, Any]:
    messages = list(errors.values())
    return {
        "detail": messages[0],
        "code": "invalid",
        "errors": {field: [msg] for field, msg in errors.items()},
    }


def _non_field(message: str) -> dict[str, Any]:
    return {"detail": message, "code": "invalid"}


NOT_AUTHENTICATED = {
    "detail": "Authentication credentials were not provided.",
    "code": "not_authenticated",
}
OWNERSHIP = {
    "detail": "You can only modify your own reviews.",
    "code": "permission_denied",
}
MALFORMED_ID = {"detail": "Not found.", "code": "not_found"}
NO_REVIEW = {"detail": "No Review matches the given query.", "code": "not_found"}
NO_REACTION = {
    "detail": "No ReviewReaction matches the given query.",
    "code": "not_found",
}


class ReviewCharacterizationTests(TestCase):
    """Published behaviour of the six reviews operations."""

    def setUp(self) -> None:
        self.client = Client()
        self.novel = make_novel("Reviewed", "reviewed")
        self.author = CustomUser.objects.create_user(
            username="author", email="author@example.com", password="pw12345!"
        )
        self.other = CustomUser.objects.create_user(
            username="other", email="other@example.com", password="pw12345!"
        )
        self.review = Review.objects.create(
            novel=self.novel,
            user=self.author,
            title="Great",
            content="Loved it",
            rating=5,
        )
        self.list_url = reverse("api:novel_reviews", kwargs={"novel_slug": "reviewed"})
        self.add_url = reverse("api:add_review", kwargs={"novel_slug": "reviewed"})
        self.detail_url = reverse(
            "api:review_detail", kwargs={"review_id": self.review.id}
        )
        self.react_url = reverse(
            "api:add_reaction", kwargs={"review_id": self.review.id}
        )
        self.unreact_url = reverse(
            "api:remove_reaction", kwargs={"review_id": self.review.id}
        )

    def _post(self, url: str, data: Any, **extra: Any) -> Any:
        return self.client.post(
            url,
            data=data if isinstance(data, (str, bytes)) else json.dumps(data),
            content_type="application/json",
            **extra,
        )

    def _put(self, url: str, data: Any, **extra: Any) -> Any:
        return self.client.put(
            url,
            data=data if isinstance(data, (str, bytes)) else json.dumps(data),
            content_type="application/json",
            **extra,
        )

    def _item(self, response: Any) -> dict[str, Any]:
        self.assertEqual(response.status_code, 200, payload(response))
        return cast(dict[str, Any], payload(response)["results"][0])

    # -- list ----------------------------------------------------------

    def test_list_populated_review_shape_and_reactions(self) -> None:
        mine = ReviewReaction.objects.create(
            review=self.review,
            user=self.author,
            ip_address="127.0.0.1",
            reaction="heart",
        )
        anon = ReviewReaction.objects.create(
            review=self.review, ip_address="127.0.0.1", reaction="laugh"
        )
        item = self._item(self.client.get(self.list_url))
        self.assertEqual(
            list(item),
            [
                "id",
                "novel_title",
                "novel_slug",
                "user",
                "title",
                "content",
                "rating",
                "created_at",
                "updated_at",
                "reaction_count",
                "reactions",
                "current_user_reaction",
            ],
        )
        self.assertEqual(item["id"], str(self.review.id))
        self.assertEqual(item["novel_title"], "Reviewed")
        self.assertEqual(item["novel_slug"], "reviewed")
        self.assertEqual(
            item["user"],
            {"id": self.author.id, "username": "author", "profile_pic": None},
        )
        self.assertEqual(item["title"], "Great")
        self.assertEqual(item["content"], "Loved it")
        self.assertEqual(item["rating"], 5)
        self.assertEqual(item["reaction_count"], 2)
        self.assertEqual(
            {r["id"]: r["reaction"] for r in item["reactions"]},
            {str(mine.id): "heart", str(anon.id): "laugh"},
        )
        # Anonymous viewer on the same IP sees the IP reaction as theirs.
        self.assertEqual(
            item["current_user_reaction"],
            {"id": str(anon.id), "reaction": "laugh"},
        )
        self.assertIsInstance(item["created_at"], str)
        self.assertIsInstance(item["updated_at"], str)

    def test_list_current_user_reaction_by_token_session_and_ip(self) -> None:
        ReviewReaction.objects.create(
            review=self.review,
            user=self.author,
            ip_address="127.0.0.1",
            reaction="heart",
        )
        ReviewReaction.objects.create(
            review=self.review, ip_address="203.0.113.9", reaction="laugh"
        )
        # Author (session): their own reaction, not the IP one.
        self.client.force_login(self.author)
        item = self._item(self.client.get(self.list_url))
        self.assertEqual(item["current_user_reaction"]["reaction"], "heart")
        # Other user (session): no reaction of their own -> null.
        self.client.force_login(self.other)
        item = self._item(self.client.get(self.list_url))
        self.assertIsNone(item["current_user_reaction"])
        self.client.logout()
        # Anonymous from the reacted IP: the IP reaction.
        item = self._item(
            self.client.get(self.list_url, HTTP_X_FORWARDED_FOR="203.0.113.9")
        )
        self.assertEqual(item["current_user_reaction"]["reaction"], "laugh")
        # Anonymous from a fresh IP: null.
        item = self._item(self.client.get(self.list_url))
        self.assertIsNone(item["current_user_reaction"])

    def test_list_pagination_edges_exact_bodies(self) -> None:
        bad_page = self.client.get(self.list_url, {"page": "abc"})
        self.assertEqual(bad_page.status_code, 400)
        self.assertEqual(
            payload(bad_page), _invalid({"page": "Must be a positive integer."})
        )
        zero = self.client.get(self.list_url, {"page": 0})
        self.assertEqual(
            payload(zero), _invalid({"page": "Must be a positive integer."})
        )
        underscore = self.client.get(self.list_url, {"page": "1_0"})
        self.assertEqual(underscore.status_code, 400)
        too_big = self.client.get(self.list_url, {"page_size": 51})
        self.assertEqual(
            payload(too_big), _invalid({"page_size": "Must be at most 50."})
        )
        past = self.client.get(self.list_url, {"page": 2})
        self.assertEqual(past.status_code, 404)
        self.assertEqual(
            payload(past), {"detail": "Invalid page.", "code": "not_found"}
        )
        # Repeated params: the last value wins.
        repeated = self.client.get(f"{self.list_url}?page=1&page=2")
        self.assertEqual(repeated.status_code, 404)
        ok = self.client.get(self.list_url, {"page_size": 50})
        self.assertEqual(ok.status_code, 200, payload(ok))

    def test_list_unknown_and_malformed_slug_and_bad_token(self) -> None:
        unknown = self.client.get(
            reverse("api:novel_reviews", kwargs={"novel_slug": "nope"})
        )
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(
            payload(unknown),
            {"detail": "No novel found matching 'nope'.", "code": "not_found"},
        )
        malformed = self.client.get("/novels/not.a.slug/reviews/")
        self.assertEqual(malformed.status_code, 404)
        self.assertEqual(payload(malformed), MALFORMED_ID)
        bad_token = self.client.get(self.list_url, HTTP_AUTHORIZATION="Token deadbeef")
        self.assertEqual(bad_token.status_code, 401)
        self.assertEqual(
            payload(bad_token),
            {"detail": "Invalid token.", "code": "authentication_failed"},
        )

    # -- add -----------------------------------------------------------

    def test_add_anonymous_is_401_with_header(self) -> None:
        response = self._post(self.add_url, {"title": "T", "content": "C", "rating": 3})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(payload(response), NOT_AUTHENTICATED)
        self.assertEqual(response.headers.get("WWW-Authenticate"), "Token")
        self.assertEqual(Review.objects.count(), 1)

    def test_add_success_shape_and_unknown_fields_ignored(self) -> None:
        self.client.force_login(self.other)
        response = self._post(
            self.add_url,
            {
                "title": "Mine",
                "content": "Body",
                "rating": 4,
                "surprise": 1,
                "user": 999,
                "id": str(uuid.uuid4()),
            },
        )
        self.assertEqual(response.status_code, 201, payload(response))
        body = payload(response)
        self.assertEqual(body["title"], "Mine")
        self.assertEqual(body["content"], "Body")
        self.assertEqual(body["rating"], 4)
        self.assertEqual(body["novel_slug"], "reviewed")
        self.assertEqual(body["user"]["username"], "other")
        self.assertEqual(body["reactions"], [])
        self.assertEqual(body["reaction_count"], 0)
        self.assertIsNone(body["current_user_reaction"])
        self.assertNotEqual(body["id"], str(uuid.uuid4()))

    def test_add_duplicate_is_a_non_field_400(self) -> None:
        self.client.force_login(self.author)
        response = self._post(self.add_url, {"title": "T", "content": "C", "rating": 3})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            payload(response),
            _non_field(
                "You have already reviewed this novel. "
                "Edit your existing review instead."
            ),
        )
        # Characterization (accepted, pinned): a present-but-invalid
        # field is validated before the duplicate guard runs, where
        # The published API reported the duplicate first. Missing fields keep the
        # published order (duplicate first, as here).
        invalid = self._post(self.add_url, {"title": "T", "content": "C", "rating": 6})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(
            payload(invalid),
            _invalid({"rating": "Ensure this value is less than or equal to 5."}),
        )
        missing = self._post(self.add_url, {})
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(
            payload(missing),
            _non_field(
                "You have already reviewed this novel. "
                "Edit your existing review instead."
            ),
        )

    def test_add_validation_errors_exact_bodies(self) -> None:
        self.client.force_login(self.other)
        cases: list[tuple[Any, dict[str, Any]]] = [
            (
                {},
                _invalid(
                    {
                        "title": "This field is required.",
                        "content": "This field is required.",
                        "rating": "This field is required.",
                    }
                ),
            ),
            (
                {"title": None, "content": None, "rating": None},
                _invalid(
                    {
                        "title": "This field may not be null.",
                        "content": "This field may not be null.",
                        "rating": "This field may not be null.",
                    }
                ),
            ),
            (
                {"title": "", "content": "   ", "rating": 3},
                _invalid(
                    {
                        "title": "This field may not be blank.",
                        "content": "This field may not be blank.",
                    }
                ),
            ),
            (
                {"title": "x" * 201, "content": "C", "rating": 3},
                _invalid(
                    {"title": "Ensure this field has no more than 200 characters."}
                ),
            ),
            (
                {"title": "T", "content": "C", "rating": 0},
                _invalid(
                    {"rating": "Ensure this value is greater than or equal to 1."}
                ),
            ),
            (
                {"title": "T", "content": "C", "rating": 6},
                _invalid({"rating": "Ensure this value is less than or equal to 5."}),
            ),
            (
                {"title": "T", "content": "C", "rating": "abc"},
                _invalid({"rating": "A valid integer is required."}),
            ),
            (
                {"title": "T", "content": "C", "rating": 3.5},
                _invalid({"rating": "A valid integer is required."}),
            ),
            (
                {"title": "T", "content": "C", "rating": True},
                _invalid({"rating": "A valid integer is required."}),
            ),
            (
                {"title": "T", "content": "C", "rating": [3]},
                _invalid({"rating": "A valid integer is required."}),
            ),
            (
                {"title": ["T"], "content": "C", "rating": 3},
                _invalid({"title": "Not a valid string."}),
            ),
        ]
        for data, expected in cases:
            with self.subTest(data=data):
                response = self._post(self.add_url, data)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), expected)
        self.assertEqual(Review.objects.count(), 1)

    def test_add_coerces_numeric_strings_and_numbers(self) -> None:
        self.client.force_login(self.other)
        cases = [
            ("coerce-a", {"title": 123, "content": "C", "rating": "3"}, "123", 3),
            ("coerce-b", {"title": "T", "content": 42, "rating": 3.0}, "T", 3),
            ("coerce-c", {"title": "T", "content": "C", "rating": "4.0"}, "T", 4),
        ]
        for slug, data, title, rating in cases:
            with self.subTest(slug=slug):
                make_novel(f"Novel {slug}", slug)
                url = reverse("api:add_review", kwargs={"novel_slug": slug})
                response = self._post(url, data)
                self.assertEqual(response.status_code, 201, payload(response))
                self.assertEqual(payload(response)["title"], title)
                self.assertEqual(payload(response)["rating"], rating)

    def test_add_nonobject_malformed_and_empty_bodies(self) -> None:
        self.client.force_login(self.other)
        for raw, typename in (
            ("[1, 2]", "list"),
            ('"x"', "str"),
            ("123", "int"),
            ("true", "bool"),
        ):
            with self.subTest(raw=raw):
                response = self._post(self.add_url, raw)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(
                    payload(response),
                    _non_field(
                        f"Invalid data. Expected a dictionary, but got {typename}."
                    ),
                )
        null_body = self._post(self.add_url, "null")
        self.assertEqual(null_body.status_code, 400)
        self.assertEqual(payload(null_body), _non_field("No data provided"))
        malformed = self._post(self.add_url, "{not json")
        self.assertEqual(malformed.status_code, 400)
        self.assertEqual(payload(malformed)["code"], "parse_error")
        self.assertTrue(payload(malformed)["detail"].startswith("JSON parse error - "))
        empty = self.client.post(
            self.add_url, data=b"", content_type="application/json"
        )
        self.assertEqual(empty.status_code, 400)
        # Characterization (accepted, pinned): a zero-byte body never
        # reaches the view (Ninja reports the missing payload), so the
        # per-field required errors the published API produced for "{}" collapse to
        # the generic invalid body. Still a 400, and nothing is created.
        self.assertEqual(payload(empty), _non_field("Invalid input."))
        self.assertEqual(Review.objects.count(), 1)

    def test_add_unknown_novel_is_404(self) -> None:
        self.client.force_login(self.other)
        url = reverse("api:add_review", kwargs={"novel_slug": "nope"})
        response = self._post(url, {"title": "T", "content": "C", "rating": 3})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            payload(response),
            {"detail": "No novel found matching 'nope'.", "code": "not_found"},
        )

    # -- detail PUT/DELETE ----------------------------------------------

    def test_detail_auth_ownership_and_unknown_ids(self) -> None:
        anon = self._put(self.detail_url, {"title": "X"})
        self.assertEqual(anon.status_code, 401)
        self.assertEqual(payload(anon), NOT_AUTHENTICATED)
        self.client.force_login(self.other)
        forbidden = self._put(self.detail_url, {"title": "X"})
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(payload(forbidden), OWNERSHIP)
        unknown = reverse("api:review_detail", kwargs={"review_id": uuid.uuid4()})
        missing = self._put(unknown, {"title": "X"})
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(payload(missing), NO_REVIEW)
        malformed = self._put("/reviews/not-a-uuid/", {"title": "X"})
        self.assertEqual(malformed.status_code, 404)
        self.assertEqual(payload(malformed), MALFORMED_ID)

    def test_put_form_and_zero_byte_bodies_characterization(self) -> None:
        self.client.force_login(self.author)
        # Characterization (accepted, pinned; same as chat/friends):
        # Ninja parses JSON bodies only, so a form-encoded PUT (which
        # the published API accepted) fails JSON parsing.
        form = self.client.put(self.detail_url, {"title": "Formy"})
        self.assertEqual(form.status_code, 400, payload(form))
        self.assertEqual(payload(form)["code"], "parse_error")
        self.review.refresh_from_db()
        self.assertEqual(self.review.title, "Great")
        # Characterization (accepted, pinned): a zero-byte PUT body
        # never reaches the view (Ninja reports the missing payload),
        # where the published API parsed it as {} and no-oped with a 200. An "{}"
        # JSON body still no-ops (see the partial-update test).
        empty = self.client.put(
            self.detail_url, data=b"", content_type="application/json"
        )
        self.assertEqual(empty.status_code, 400, payload(empty))
        self.assertEqual(payload(empty), _non_field("Invalid input."))

    def test_put_is_partial_and_empty_body_is_a_noop(self) -> None:
        self.client.force_login(self.author)
        titled = self._put(self.detail_url, {"title": "New"})
        self.assertEqual(titled.status_code, 200, payload(titled))
        body = payload(titled)
        self.assertEqual(body["title"], "New")
        self.assertEqual(body["content"], "Loved it")
        self.assertEqual(body["rating"], 5)
        rated = self._put(self.detail_url, {"rating": 2})
        self.assertEqual(payload(rated)["rating"], 2)
        self.assertEqual(payload(rated)["title"], "New")
        empty = self._put(self.detail_url, {})
        self.assertEqual(empty.status_code, 200, payload(empty))
        self.assertEqual(payload(empty)["title"], "New")
        self.assertEqual(payload(empty)["rating"], 2)
        self.review.refresh_from_db()
        self.assertEqual(self.review.title, "New")
        self.assertEqual(self.review.rating, 2)

    def test_put_validation_errors_exact_bodies(self) -> None:
        self.client.force_login(self.author)
        cases: list[tuple[Any, dict[str, Any]]] = [
            (
                {"rating": 6},
                _invalid({"rating": "Ensure this value is less than or equal to 5."}),
            ),
            (
                {"rating": 0},
                _invalid(
                    {"rating": "Ensure this value is greater than or equal to 1."}
                ),
            ),
            ({"rating": None}, _invalid({"rating": "This field may not be null."})),
            ({"title": "  "}, _invalid({"title": "This field may not be blank."})),
            ({"content": None}, _invalid({"content": "This field may not be null."})),
            (
                {"title": "x" * 201},
                _invalid(
                    {"title": "Ensure this field has no more than 200 characters."}
                ),
            ),
            ({"rating": "abc"}, _invalid({"rating": "A valid integer is required."})),
        ]
        for data, expected in cases:
            with self.subTest(data=data):
                response = self._put(self.detail_url, data)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), expected)
        self.review.refresh_from_db()
        self.assertEqual(self.review.title, "Great")
        self.assertEqual(self.review.rating, 5)

    def test_put_nonobject_body_and_validation_before_lookup(self) -> None:
        self.client.force_login(self.author)
        nonobject = self._put(self.detail_url, "[1]")
        self.assertEqual(nonobject.status_code, 400, payload(nonobject))
        self.assertEqual(
            payload(nonobject),
            _non_field("Invalid data. Expected a dictionary, but got list."),
        )
        # Characterization (accepted, pinned; same as friends/chat):
        # Ninja validates the body before the view looks the review up,
        # where the published API 404'd first. A valid body on an unknown id is a 404.
        unknown = reverse("api:review_detail", kwargs={"review_id": uuid.uuid4()})
        response = self._put(unknown, {"rating": 6})
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response),
            _invalid({"rating": "Ensure this value is less than or equal to 5."}),
        )
        valid = self._put(unknown, {"rating": 3})
        self.assertEqual(valid.status_code, 404)
        self.assertEqual(payload(valid), NO_REVIEW)

    def test_delete_flow(self) -> None:
        anon = self.client.delete(self.detail_url)
        self.assertEqual(anon.status_code, 401)
        self.assertEqual(payload(anon), NOT_AUTHENTICATED)
        self.client.force_login(self.other)
        forbidden = self.client.delete(self.detail_url)
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(payload(forbidden), OWNERSHIP)
        self.client.force_login(self.author)
        unknown = self.client.delete(
            reverse("api:review_detail", kwargs={"review_id": uuid.uuid4()})
        )
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(payload(unknown), NO_REVIEW)
        self.assertEqual(Review.objects.count(), 1)
        deleted = self.client.delete(self.detail_url)
        self.assertEqual(deleted.status_code, 204)
        self.assertEqual(deleted.content, b"")
        self.assertFalse(Review.objects.exists())

    # -- reactions -------------------------------------------------------

    def test_reaction_toggle_anonymous_by_ip(self) -> None:
        created = self._post(self.react_url, {"reaction": "heart"})
        self.assertEqual(created.status_code, 201, payload(created))
        body = payload(created)
        self.assertEqual(list(body), ["id", "reaction"])
        self.assertEqual(body["reaction"], "heart")
        row = ReviewReaction.objects.get(id=body["id"])
        self.assertIsNone(row.user)
        self.assertEqual(row.ip_address, "127.0.0.1")
        updated = self._post(self.react_url, {"reaction": "laugh"})
        self.assertEqual(updated.status_code, 200, payload(updated))
        self.assertEqual(payload(updated)["id"], body["id"])
        self.assertEqual(payload(updated)["reaction"], "laugh")
        removed = self._post(self.react_url, {"reaction": "laugh"})
        self.assertEqual(removed.status_code, 204)
        self.assertEqual(removed.content, b"")
        self.assertFalse(ReviewReaction.objects.exists())

    def test_reaction_authed_identity_is_separate_from_ip(self) -> None:
        ReviewReaction.objects.create(
            review=self.review, ip_address="127.0.0.1", reaction="heart"
        )
        self.client.force_login(self.other)
        created = self._post(self.react_url, {"reaction": "sparkle"})
        self.assertEqual(created.status_code, 201, payload(created))
        row = ReviewReaction.objects.get(id=payload(created)["id"])
        self.assertEqual(row.user, self.other)
        self.assertEqual(row.ip_address, "127.0.0.1")
        self.assertEqual(ReviewReaction.objects.count(), 2)
        # Same reaction again: only the user's own row toggles off.
        removed = self._post(self.react_url, {"reaction": "sparkle"})
        self.assertEqual(removed.status_code, 204)
        remaining = ReviewReaction.objects.get()
        self.assertIsNone(remaining.user)
        self.assertEqual(remaining.reaction, "heart")

    def test_reaction_validation_errors_exact_bodies(self) -> None:
        cases: list[tuple[Any, dict[str, Any]]] = [
            ({}, _invalid({"reaction": "This field is required."})),
            (
                {"reaction": None},
                _invalid({"reaction": "This field may not be null."}),
            ),
            (
                {"reaction": "whatever"},
                _invalid({"reaction": '"whatever" is not a valid choice.'}),
            ),
            (
                {"reaction": ""},
                _invalid({"reaction": '"" is not a valid choice.'}),
            ),
            (
                {"reaction": 123},
                _invalid({"reaction": '"123" is not a valid choice.'}),
            ),
            (
                {"reaction": True},
                _invalid({"reaction": '"True" is not a valid choice.'}),
            ),
        ]
        for data, expected in cases:
            with self.subTest(data=data):
                response = self._post(self.react_url, data)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(payload(response), expected)
        self.assertFalse(ReviewReaction.objects.exists())

    def test_reaction_nonobject_malformed_and_unknown_review(self) -> None:
        # Characterization (accepted, pinned; same as library
        # folders/chat/friends): the published API detailed "Invalid data. Expected a
        # dictionary, but got list."; Ninja reports the missing inner
        # field instead and cannot reconstruct the received type.
        nonobject = self._post(self.react_url, "[1]")
        self.assertEqual(nonobject.status_code, 400, payload(nonobject))
        self.assertEqual(
            payload(nonobject), _invalid({"reaction": "This field is required."})
        )
        malformed = self._post(self.react_url, "{not json")
        self.assertEqual(malformed.status_code, 400)
        self.assertEqual(payload(malformed)["code"], "parse_error")
        unknown_url = reverse("api:add_reaction", kwargs={"review_id": uuid.uuid4()})
        unknown = self._post(unknown_url, {"reaction": "heart"})
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(payload(unknown), NO_REVIEW)
        # Characterization (accepted, pinned): the body is validated
        # before the review lookup, where the published API 404'd first.
        invalid = self._post(unknown_url, {"reaction": "whatever"})
        self.assertEqual(invalid.status_code, 400, payload(invalid))
        self.assertEqual(
            payload(invalid),
            _invalid({"reaction": '"whatever" is not a valid choice.'}),
        )
        bad_id = self._post("/reviews/not-a-uuid/reactions/add/", {"reaction": "heart"})
        self.assertEqual(bad_id.status_code, 404)
        self.assertEqual(payload(bad_id), MALFORMED_ID)

    def test_reaction_without_ip_is_a_400(self) -> None:
        response = self._post(self.react_url, {"reaction": "heart"}, REMOTE_ADDR="")
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response),
            _non_field("Could not determine client IP address"),
        )
        self.assertFalse(ReviewReaction.objects.exists())
        # Characterization (accepted, pinned): an invalid reaction is
        # validated before the missing-IP guard, where the published API checked
        # the IP first.
        invalid = self._post(self.react_url, {"reaction": "whatever"}, REMOTE_ADDR="")
        self.assertEqual(invalid.status_code, 400, payload(invalid))
        self.assertEqual(
            payload(invalid),
            _invalid({"reaction": '"whatever" is not a valid choice.'}),
        )

    def test_reaction_add_session_csrf_enforced_and_token_bypasses(self) -> None:
        token = ApiToken.objects.create(user=self.other)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.other)
        # Fetch the csrftoken cookie first (like the frontend): without it
        # the CSRF reason would be "CSRF cookie not set." instead of the
        # missing-token reason asserted below (see test_ninja_contract).
        csrf_client.get("/csrf-token/")
        denied = csrf_client.post(
            self.react_url,
            data=json.dumps({"reaction": "heart"}),
            content_type="application/json",
        )
        self.assertEqual(denied.status_code, 403, payload(denied))
        denied_body = payload(denied)
        self.assertTrue(denied_body["detail"].startswith("CSRF Failed:"))
        self.assertEqual(
            denied_body,
            {"detail": "CSRF Failed: CSRF token missing.", "code": "permission_denied"},
        )
        self.assertFalse(ReviewReaction.objects.exists())

        created = csrf_client.post(
            self.react_url,
            data=json.dumps({"reaction": "heart"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Token {token.key}",
        )
        self.assertEqual(created.status_code, 201, payload(created))
        self.assertEqual(payload(created)["reaction"], "heart")

    def test_remove_reaction_flow_and_404s(self) -> None:
        missing = self.client.delete(self.unreact_url)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(payload(missing), NO_REACTION)
        ReviewReaction.objects.create(
            review=self.review, ip_address="127.0.0.1", reaction="heart"
        )
        # An authenticated user without their own reaction gets the 404,
        # not the anonymous IP row.
        self.client.force_login(self.other)
        denied = self.client.delete(self.unreact_url)
        self.assertEqual(denied.status_code, 404)
        self.assertEqual(payload(denied), NO_REACTION)
        self.assertTrue(ReviewReaction.objects.exists())
        self.client.logout()
        removed = self.client.delete(self.unreact_url)
        self.assertEqual(removed.status_code, 204)
        self.assertEqual(removed.content, b"")
        self.assertFalse(ReviewReaction.objects.exists())
        unknown = self.client.delete(
            reverse("api:remove_reaction", kwargs={"review_id": uuid.uuid4()})
        )
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(payload(unknown), NO_REVIEW)
        bad_id = self.client.delete("/reviews/not-a-uuid/reactions/remove/")
        self.assertEqual(bad_id.status_code, 404)
        self.assertEqual(payload(bad_id), MALFORMED_ID)
