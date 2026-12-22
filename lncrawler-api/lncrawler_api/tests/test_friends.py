"""Tests for the friends endpoints: friend lists, requests and responses."""

import json
import uuid
from typing import Any, ClassVar
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from lncrawler_api.models.users_models import Friendship
from lncrawler_api.tests.helpers import payload


class FriendsInputValidationTests(TestCase):
    """Strict input validation: an invalid query param or body field is a 400."""

    def setUp(self) -> None:
        self.alice = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="alicef", email="alicef@example.com", password="pw12345!"
        )
        self.bob = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="bobf", email="bobf@example.com", password="pw12345!"
        )
        self.client.force_login(self.alice)

    def test_list_friend_requests_invalid_type_is_400(self) -> None:
        response = self.client.get(
            reverse("api:list_friend_requests"), {"type": "bogus"}
        )
        self.assertEqual(response.status_code, 400, payload(response))

        for direction in ("incoming", "outgoing"):
            ok = self.client.get(
                reverse("api:list_friend_requests"), {"type": direction}
            )
            self.assertEqual(ok.status_code, 200, payload(ok))

    def test_list_friends_invalid_page_size_is_400(self) -> None:
        for params in ({"page_size": "abc"}, {"page_size": "0"}, {"page_size": "51"}):
            with self.subTest(params=params):
                response = self.client.get(reverse("api:list_friends"), params)
                self.assertEqual(response.status_code, 400, payload(response))

    def test_public_profile_carries_the_incoming_friendship_id(self) -> None:
        # No pending incoming request: no id to act on.
        profile_url = reverse("api:user_public_profile", kwargs={"username": "bobf"})
        body = payload(self.client.get(profile_url))
        self.assertIsNone(body["friendship_id"])

        friendship = Friendship.objects.create(requester=self.bob, addressee=self.alice)
        body = payload(self.client.get(profile_url))
        self.assertEqual(body["friendship_status"], "request_received")
        self.assertEqual(body["friendship_id"], str(friendship.id))

        # The requester sees no id: there is nothing incoming for them to
        # respond to.
        self.client.force_login(self.bob)
        self.assertIsNone(payload(self.client.get(profile_url))["friendship_id"])

    def test_respond_invalid_action_is_400(self) -> None:
        friendship = Friendship.objects.create(requester=self.bob, addressee=self.alice)
        for body in ({"action": "maybe"}, {}, {"action": None}):
            with self.subTest(body=body):
                response = self.client.post(
                    reverse(
                        "api:respond_friend_request",
                        kwargs={"friendship_id": friendship.id},
                    ),
                    data=json.dumps(body),
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 400, payload(response))
        # The refused responses left the request pending.
        friendship.refresh_from_db()
        self.assertEqual(friendship.status, Friendship.PENDING)

    def test_respond_accept_still_works(self) -> None:
        friendship = Friendship.objects.create(requester=self.bob, addressee=self.alice)
        response = self.client.post(
            reverse(
                "api:respond_friend_request", kwargs={"friendship_id": friendship.id}
            ),
            data=json.dumps({"action": "accept"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(str(body["id"]), str(friendship.id))
        self.assertEqual(body["status"], Friendship.ACCEPTED)
        self.assertEqual(body["requester"]["username"], "bobf")
        self.assertEqual(body["addressee"]["username"], "alicef")
        friendship.refresh_from_db()
        self.assertEqual(friendship.status, Friendship.ACCEPTED)

    def test_respond_decline_is_an_empty_204(self) -> None:
        friendship = Friendship.objects.create(requester=self.bob, addressee=self.alice)
        response = self.client.post(
            reverse(
                "api:respond_friend_request", kwargs={"friendship_id": friendship.id}
            ),
            data=json.dumps({"action": "decline"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertFalse(Friendship.objects.filter(pk=friendship.id).exists())

    def test_send_request_returns_the_friendship(self) -> None:
        response = self.client.post(
            reverse("api:send_friend_request", kwargs={"username": "bobf"})
        )
        self.assertEqual(response.status_code, 201, payload(response))
        body = payload(response)
        self.assertEqual(body["status"], Friendship.PENDING)
        self.assertEqual(body["requester"]["username"], "alicef")
        self.assertEqual(body["addressee"]["username"], "bobf")

        # Sending again is idempotent: the same pending friendship, at 200.
        again = self.client.post(
            reverse("api:send_friend_request", kwargs={"username": "bobf"})
        )
        self.assertEqual(again.status_code, 200, payload(again))
        self.assertEqual(payload(again)["id"], body["id"])
        self.assertEqual(payload(again)["status"], Friendship.PENDING)

    def test_send_request_integrity_error_without_row_is_409(self) -> None:
        with patch.object(
            Friendship.objects, "create", side_effect=IntegrityError("race")
        ):
            response = self.client.post(
                reverse("api:send_friend_request", kwargs={"username": "bobf"})
            )
        self.assertEqual(response.status_code, 409, payload(response))
        self.assertFalse(Friendship.objects.exists())

    def _post_send_after_losing_the_create_race(self) -> Any:
        """Send while the create loses the race to a row landing mid-check.

        The winner row already exists but is hidden from the first
        (existence) lookup only, simulating it being committed by the
        other direction between that lookup and the create; the
        pending count and the post-race lookup see the real table.
        """
        real_filter = Friendship.objects.filter
        hidden = True

        def filter_hiding_winner(*args: Any, **kwargs: Any) -> Any:
            nonlocal hidden
            if hidden:
                hidden = False
                return Friendship.objects.none()
            return real_filter(*args, **kwargs)

        with (
            patch.object(
                Friendship.objects, "filter", side_effect=filter_hiding_winner
            ),
            patch.object(
                Friendship.objects, "create", side_effect=IntegrityError("race")
            ),
        ):
            return self.client.post(
                reverse("api:send_friend_request", kwargs={"username": "bobf"})
            )

    def test_send_request_integrity_error_with_reverse_pending_winner(self) -> None:
        winner = Friendship.objects.create(requester=self.bob, addressee=self.alice)
        response = self._post_send_after_losing_the_create_race()
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(body["id"], str(winner.id))
        self.assertEqual(body["status"], Friendship.ACCEPTED)
        self.assertEqual(body["requester"]["username"], "bobf")
        self.assertEqual(body["addressee"]["username"], "alicef")
        winner.refresh_from_db()
        self.assertEqual(winner.status, Friendship.ACCEPTED)

    def test_send_request_integrity_error_with_own_pending_winner(self) -> None:
        winner = Friendship.objects.create(requester=self.alice, addressee=self.bob)
        response = self._post_send_after_losing_the_create_race()
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        self.assertEqual(body["id"], str(winner.id))
        self.assertEqual(body["status"], Friendship.PENDING)

    def test_send_request_integrity_error_with_accepted_winner(self) -> None:
        Friendship.objects.create(
            requester=self.alice,
            addressee=self.bob,
            status=Friendship.ACCEPTED,
        )
        response = self._post_send_after_losing_the_create_race()
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response), {"detail": "Already friends.", "code": "invalid"}
        )

    def test_send_and_respond_lock_only_the_friendship_row(self) -> None:
        # select_related on a select_for_update query would lock the
        # joined user rows too: widened contention and a cross-pair
        # deadlock window (two sends locking the users in opposite
        # orders). The locking statements must name only the
        # friendship table in FOR UPDATE OF, with no JOIN at all.
        def assert_only_friendship_locked(captured: CaptureQueriesContext) -> None:
            statements = [
                query["sql"]
                for query in captured.captured_queries
                if "FOR UPDATE" in query["sql"]
            ]
            self.assertTrue(statements)
            for sql in statements:
                self.assertNotIn("JOIN", sql.upper())
                self.assertIn(f'FOR UPDATE OF "{Friendship._meta.db_table}"', sql)

        # Send against an existing row (the reverse-pending one is
        # accepted by the send).
        Friendship.objects.create(requester=self.bob, addressee=self.alice)
        with CaptureQueriesContext(connection) as captured:
            sent = self.client.post(
                reverse("api:send_friend_request", kwargs={"username": "bobf"})
            )
        self.assertEqual(sent.status_code, 200, payload(sent))
        assert_only_friendship_locked(captured)

        # Respond to a fresh pending row from a third user.
        carol = get_user_model().objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="carolf", email="carolf@example.com", password="pw12345!"
        )
        incoming = Friendship.objects.create(requester=carol, addressee=self.alice)
        with CaptureQueriesContext(connection) as captured:
            responded = self.client.post(
                reverse(
                    "api:respond_friend_request",
                    kwargs={"friendship_id": incoming.id},
                ),
                data=json.dumps({"action": "accept"}),
                content_type="application/json",
            )
        self.assertEqual(responded.status_code, 200, payload(responded))
        assert_only_friendship_locked(captured)

    def test_send_request_accepts_a_reverse_pending_request(self) -> None:
        Friendship.objects.create(requester=self.bob, addressee=self.alice)
        response = self.client.post(
            reverse("api:send_friend_request", kwargs={"username": "bobf"})
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["status"], Friendship.ACCEPTED)


class FriendsEnvelopeTests(TestCase):
    """The shared pagination envelope on the friend lists."""

    ENVELOPE_KEYS: ClassVar[frozenset[str]] = frozenset(
        {"count", "next", "previous", "total_pages", "results"}
    )

    def setUp(self) -> None:
        self.alice = get_user_model().objects.create_user(
            username="alicee", email="alicee@example.com", password="pw12345!"
        )
        self.bob = get_user_model().objects.create_user(
            username="bobe", email="bobe@example.com", password="pw12345!"
        )
        Friendship.objects.create(
            requester=self.alice,
            addressee=self.bob,
            status=Friendship.ACCEPTED,
        )
        carol = get_user_model().objects.create_user(
            username="carole", email="carole@example.com", password="pw12345!"
        )
        Friendship.objects.create(requester=carol, addressee=self.alice)
        self.client.force_login(self.alice)

    def test_friends_and_requests_envelope(self) -> None:
        for name in ("list_friends", "list_friend_requests"):
            with self.subTest(name=name):
                response = self.client.get(reverse(f"api:{name}"))
                self.assertEqual(response.status_code, 200, payload(response))
                self.assertEqual(set(payload(response)), self.ENVELOPE_KEYS)
                self.assertEqual(payload(response)["count"], 1)
                self.assertEqual(len(payload(response)["results"]), 1)

    def test_profile_friends_envelope(self) -> None:
        self.alice.privacy_settings = {"friends": "public"}
        self.alice.save()
        response = self.client.get(
            reverse("api:user_friends", kwargs={"username": "alicee"})
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(set(payload(response)), self.ENVELOPE_KEYS)
        self.assertEqual(payload(response)["results"][0]["username"], "bobe")

    def test_bad_page_size_and_past_last_page(self) -> None:
        self.assertEqual(
            self.client.get(reverse("api:list_friends"), {"page_size": 51}).status_code,
            400,
        )
        self.assertEqual(
            self.client.get(reverse("api:list_friends"), {"page": 2}).status_code, 404
        )
        self.assertEqual(
            self.client.get(
                reverse("api:list_friend_requests"), {"page_size": 101}
            ).status_code,
            400,
        )


NOT_AUTHENTICATED = {
    "detail": "Authentication credentials were not provided.",
    "code": "not_authenticated",
}


class FriendsCharacterizationTests(TestCase):
    """Exact status/body contract of the five friends operations.

    Pinned to the published API before the Ninja port; the
    literal paths (not reverse()) keep the tests valid across it.
    Every assertion stayed green across the port except the accepted
    Ninja differences pinned in place below (non-object, form and
    text/plain bodies on respond).
    """

    def setUp(self) -> None:
        user_model = get_user_model()
        self.alice = user_model.objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="alicec", email="alicec@example.com", password="pw12345!"
        )
        self.bob = user_model.objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="bobc", email="bobc@example.com", password="pw12345!"
        )
        self.carol = user_model.objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
            username="carolc", email="carolc@example.com", password="pw12345!"
        )
        self.client.force_login(self.alice)

    def _respond_url(self, friendship_id: Any) -> str:
        return f"/friends/requests/{friendship_id}/respond/"

    def _post_respond(self, friendship_id: Any, body: Any) -> Any:
        return self.client.post(
            self._respond_url(friendship_id),
            data=json.dumps(body),
            content_type="application/json",
        )

    def test_anonymous_is_401_contract_body_and_header_on_all_ops(self) -> None:
        anon = self.client.__class__()
        friendship_id = uuid.uuid4()
        responses = [
            anon.get("/friends/"),
            anon.get("/friends/requests/"),
            anon.post("/friends/requests/bobc/send/"),
            anon.post(
                self._respond_url(friendship_id),
                data=json.dumps({"action": "accept"}),
                content_type="application/json",
            ),
            anon.delete("/friends/bobc/remove/"),
        ]
        for response in responses:
            self.assertEqual(response.status_code, 401, payload(response))
            self.assertEqual(payload(response), NOT_AUTHENTICATED)
            self.assertEqual(response.headers["WWW-Authenticate"], "Token")

        bad_token = anon.get("/friends/", HTTP_AUTHORIZATION="Token deadbeef")
        self.assertEqual(bad_token.status_code, 401, payload(bad_token))
        self.assertEqual(
            payload(bad_token),
            {"detail": "Invalid token.", "code": "authentication_failed"},
        )
        self.assertEqual(bad_token.headers["WWW-Authenticate"], "Token")

    def test_valid_token_authenticates_without_a_session(self) -> None:
        from auth_app.models import ApiToken

        token = ApiToken.objects.create(user=self.alice)
        anon = self.client.__class__()
        response = anon.post(
            "/friends/requests/bobc/send/",
            HTTP_AUTHORIZATION=f"Token {token.key}",
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(payload(response)["requester"]["username"], "alicec")

    def test_list_friends_pagination_error_bodies(self) -> None:
        positive = {
            "detail": "Must be a positive integer.",
            "code": "invalid",
            "errors": {"page_size": ["Must be a positive integer."]},
        }
        for params, expected in (
            ({"page_size": "abc"}, positive),
            ({"page_size": "0"}, positive),
            ({"page_size": "-1"}, positive),
            ({"page_size": "1_0"}, positive),
            ({"page_size": ""}, positive),
            (
                {"page_size": "51"},
                {
                    "detail": "Must be at most 50.",
                    "code": "invalid",
                    "errors": {"page_size": ["Must be at most 50."]},
                },
            ),
            (
                {"page": "abc"},
                {
                    "detail": "Must be a positive integer.",
                    "code": "invalid",
                    "errors": {"page": ["Must be a positive integer."]},
                },
            ),
            ({"page": "1,2"}, None),  # body asserted below via the page key
        ):
            with self.subTest(params=params):
                response = self.client.get("/friends/", params)
                self.assertEqual(response.status_code, 400, payload(response))
                if expected is not None:
                    self.assertEqual(payload(response), expected)
                else:
                    self.assertEqual(
                        payload(response)["errors"],
                        {"page": ["Must be a positive integer."]},
                    )

        past_end = self.client.get("/friends/", {"page": "2"})
        self.assertEqual(past_end.status_code, 404, payload(past_end))
        self.assertEqual(
            payload(past_end), {"detail": "Invalid page.", "code": "not_found"}
        )

    def test_list_friends_repeated_page_param_last_wins(self) -> None:
        Friendship.objects.create(
            requester=self.alice, addressee=self.bob, status=Friendship.ACCEPTED
        )
        self.assertEqual(self.client.get("/friends/?page=2&page=1").status_code, 200)
        self.assertEqual(self.client.get("/friends/?page=1&page=2").status_code, 404)

    def test_list_friend_requests_page_exact_400(self) -> None:
        response = self.client.get("/friends/requests/", {"page": "abc"})
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response),
            {
                "detail": "Must be a positive integer.",
                "code": "invalid",
                "errors": {"page": ["Must be a positive integer."]},
            },
        )
        # A bad type and a bad page are both reported (query validation runs first).
        response = self.client.get("/friends/requests/?type=bogus&page=abc")
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response),
            {
                "detail": '"bogus" is not a valid choice.',
                "code": "invalid",
                "errors": {
                    "type": ['"bogus" is not a valid choice.'],
                    "page": ["Must be a positive integer."],
                },
            },
        )

    def test_list_friend_requests_type_validation(self) -> None:
        incoming = Friendship.objects.create(requester=self.bob, addressee=self.alice)
        outgoing = Friendship.objects.create(requester=self.alice, addressee=self.carol)

        def result_ids(response: Any) -> list[str]:
            self.assertEqual(response.status_code, 200, payload(response))
            return [row["id"] for row in payload(response)["results"]]

        # Default and blank both mean incoming.
        self.assertEqual(
            result_ids(self.client.get("/friends/requests/")), [str(incoming.id)]
        )
        self.assertEqual(
            result_ids(self.client.get("/friends/requests/", {"type": ""})),
            [str(incoming.id)],
        )
        self.assertEqual(
            result_ids(self.client.get("/friends/requests/", {"type": "outgoing"})),
            [str(outgoing.id)],
        )
        # Repeated params: the last value wins.
        self.assertEqual(
            result_ids(
                self.client.get("/friends/requests/?type=incoming&type=outgoing")
            ),
            [str(outgoing.id)],
        )
        self.assertEqual(
            result_ids(
                self.client.get("/friends/requests/?type=outgoing&type=incoming")
            ),
            [str(incoming.id)],
        )
        for value in ("bogus", "INCOMING", "incoming,outgoing"):
            with self.subTest(type=value):
                response = self.client.get("/friends/requests/", {"type": value})
                self.assertEqual(response.status_code, 400, payload(response))
                message = f'"{value}" is not a valid choice.'
                self.assertEqual(
                    payload(response),
                    {
                        "detail": message,
                        "code": "invalid",
                        "errors": {"type": [message]},
                    },
                )
        too_big = self.client.get("/friends/requests/", {"page_size": "101"})
        self.assertEqual(too_big.status_code, 400, payload(too_big))
        self.assertEqual(
            payload(too_big),
            {
                "detail": "Must be at most 100.",
                "code": "invalid",
                "errors": {"page_size": ["Must be at most 100."]},
            },
        )

    def test_list_friend_requests_newest_first(self) -> None:
        Friendship.objects.create(requester=self.bob, addressee=self.alice)
        Friendship.objects.create(requester=self.carol, addressee=self.alice)
        response = self.client.get("/friends/requests/")
        self.assertEqual(response.status_code, 200, payload(response))
        requesters = [
            row["requester"]["username"] for row in payload(response)["results"]
        ]
        self.assertEqual(requesters, ["carolc", "bobc"])

    def test_send_unknown_self_and_already_friends_bodies(self) -> None:
        unknown = self.client.post("/friends/requests/nobodyc/send/")
        self.assertEqual(unknown.status_code, 404, payload(unknown))
        self.assertEqual(
            payload(unknown),
            {"detail": "No CustomUser matches the given query.", "code": "not_found"},
        )

        self_request = self.client.post("/friends/requests/alicec/send/")
        self.assertEqual(self_request.status_code, 400, payload(self_request))
        self.assertEqual(
            payload(self_request),
            {"detail": "You cannot add yourself.", "code": "invalid"},
        )

        Friendship.objects.create(
            requester=self.alice, addressee=self.bob, status=Friendship.ACCEPTED
        )
        already = self.client.post("/friends/requests/bobc/send/")
        self.assertEqual(already.status_code, 400, payload(already))
        self.assertEqual(
            payload(already), {"detail": "Already friends.", "code": "invalid"}
        )

    def test_send_ignores_the_request_body(self) -> None:
        # The published view never reads the body, so even malformed JSON
        # does not stop the send.
        response = self.client.post(
            "/friends/requests/bobc/send/",
            data="{not json",
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(payload(response)["status"], Friendship.PENDING)

    def test_send_throttled_at_fifty_pending_requests(self) -> None:
        user_model = get_user_model()
        targets = user_model.objects.bulk_create(
            [
                user_model(username=f"pending{i}c", email=f"pending{i}c@example.com")
                for i in range(50)
            ]
        )
        Friendship.objects.bulk_create(
            [Friendship(requester=self.alice, addressee=target) for target in targets]
        )
        response = self.client.post("/friends/requests/carolc/send/")
        self.assertEqual(response.status_code, 429, payload(response))
        self.assertEqual(
            payload(response),
            {
                "detail": "You have too many pending friend requests.",
                "code": "throttled",
            },
        )
        # An already-pending target still returns its friendship (200):
        # the throttle only guards creating a new row.
        again = self.client.post("/friends/requests/pending0c/send/")
        self.assertEqual(again.status_code, 200, payload(again))

    def test_respond_action_validation_bodies(self) -> None:
        friendship = Friendship.objects.create(requester=self.bob, addressee=self.alice)
        cases: tuple[tuple[dict[str, Any], str], ...] = (
            ({}, "This field is required."),
            ({"action": None}, "This field may not be null."),
            ({"action": ""}, '"" is not a valid choice.'),
            ({"action": "ACCEPT"}, '"ACCEPT" is not a valid choice.'),
            ({"action": "maybe"}, '"maybe" is not a valid choice.'),
            ({"action": 123}, '"123" is not a valid choice.'),
            ({"action": True}, '"True" is not a valid choice.'),
            ({"action": ["accept"]}, "\"['accept']\" is not a valid choice."),
        )
        for body, message in cases:
            with self.subTest(body=body):
                response = self._post_respond(friendship.id, body)
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(
                    payload(response),
                    {
                        "detail": message,
                        "code": "invalid",
                        "errors": {"action": [message]},
                    },
                )
        friendship.refresh_from_db()
        self.assertEqual(friendship.status, Friendship.PENDING)

    def test_respond_empty_body_is_the_required_shape(self) -> None:
        friendship = Friendship.objects.create(requester=self.bob, addressee=self.alice)
        response = self.client.post(
            self._respond_url(friendship.id), data=b"", content_type="application/json"
        )
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response),
            {
                "detail": "This field is required.",
                "code": "invalid",
                "errors": {"action": ["This field is required."]},
            },
        )

    def test_respond_malformed_json_is_parse_error(self) -> None:
        friendship = Friendship.objects.create(requester=self.bob, addressee=self.alice)
        response = self.client.post(
            self._respond_url(friendship.id),
            data="{not json",
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(
            payload(response),
            {
                "detail": "JSON parse error - Expecting property name enclosed in "
                "double quotes: line 1 column 2 (char 1)",
                "code": "parse_error",
            },
        )

    def test_respond_nonobject_body(self) -> None:
        # Characterization (accepted, pinned; same as library folders/chat):
        # The published API detailed "Invalid data. Expected a dictionary, but got
        # list."; Ninja reports the missing inner field instead and
        # cannot reconstruct the received type from its errors.
        friendship = Friendship.objects.create(requester=self.bob, addressee=self.alice)
        for raw in ("[1]", '"accept"', "null", "123", "true"):
            with self.subTest(raw=raw):
                response = self.client.post(
                    self._respond_url(friendship.id),
                    data=raw,
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 400, payload(response))
                self.assertEqual(
                    payload(response),
                    {
                        "detail": "This field is required.",
                        "code": "invalid",
                        "errors": {"action": ["This field is required."]},
                    },
                )

    def test_respond_text_plain_json_is_accepted_characterization(self) -> None:
        # Characterization (accepted, pinned; same as library folders/chat):
        # Ninja parses the body as JSON regardless of content type;
        # The published API rejected text/plain with 415.
        friendship = Friendship.objects.create(requester=self.bob, addressee=self.alice)
        response = self.client.post(
            self._respond_url(friendship.id),
            data=json.dumps({"action": "accept"}),
            content_type="text/plain",
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["status"], Friendship.ACCEPTED)

    def test_respond_form_encoded_body_is_rejected_characterization(self) -> None:
        # Characterization (accepted, pinned): the published API accepted
        # this body (200); Ninja only parses JSON bodies, so the form
        # payload fails JSON parsing (400 parse_error).
        friendship = Friendship.objects.create(requester=self.bob, addressee=self.alice)
        response = self.client.post(
            self._respond_url(friendship.id), data={"action": "accept"}
        )
        self.assertEqual(response.status_code, 400, payload(response))
        self.assertEqual(payload(response)["code"], "parse_error")
        self.assertTrue(payload(response)["detail"].startswith("JSON parse error -"))
        friendship.refresh_from_db()
        self.assertEqual(friendship.status, Friendship.PENDING)

    def test_respond_unknown_id_and_validation_before_lookup(self) -> None:
        unknown_id = uuid.uuid4()
        missing = self._post_respond(unknown_id, {"action": "accept"})
        self.assertEqual(missing.status_code, 404, payload(missing))
        self.assertEqual(
            payload(missing),
            {
                "detail": "No Friendship matches the given query.",
                "code": "not_found",
            },
        )
        # The body is validated before the lookup: an invalid action on
        # an unknown id is a 400, not a 404.
        invalid = self._post_respond(unknown_id, {"action": "maybe"})
        self.assertEqual(invalid.status_code, 400, payload(invalid))

        malformed = self._post_respond("not-a-uuid", {"action": "accept"})
        self.assertEqual(malformed.status_code, 404, payload(malformed))
        self.assertEqual(
            payload(malformed), {"detail": "Not found.", "code": "not_found"}
        )

    def test_respond_by_requester_is_404_and_accepted_is_409(self) -> None:
        friendship = Friendship.objects.create(requester=self.bob, addressee=self.alice)
        self.client.force_login(self.bob)
        by_requester = self._post_respond(friendship.id, {"action": "accept"})
        self.assertEqual(by_requester.status_code, 404, payload(by_requester))
        self.assertEqual(
            payload(by_requester),
            {
                "detail": "No Friendship matches the given query.",
                "code": "not_found",
            },
        )

        self.client.force_login(self.alice)
        # Extra fields are ignored.
        accepted = self._post_respond(friendship.id, {"action": "accept", "extra": 1})
        self.assertEqual(accepted.status_code, 200, payload(accepted))
        again = self._post_respond(friendship.id, {"action": "accept"})
        self.assertEqual(again.status_code, 409, payload(again))
        self.assertEqual(
            payload(again),
            {
                "detail": "This friend request is no longer pending.",
                "code": "conflict",
            },
        )

    def test_respond_by_third_party_is_404(self) -> None:
        # Neither the requester (covered above) nor the addressee: a
        # third party gets the same 404 as an unknown id, and the
        # request is left untouched.
        friendship = Friendship.objects.create(requester=self.bob, addressee=self.alice)
        self.client.force_login(self.carol)
        response = self._post_respond(friendship.id, {"action": "accept"})
        self.assertEqual(response.status_code, 404, payload(response))
        self.assertEqual(
            payload(response),
            {
                "detail": "No Friendship matches the given query.",
                "code": "not_found",
            },
        )
        friendship.refresh_from_db()
        self.assertEqual(friendship.status, Friendship.PENDING)

    def test_remove_variants(self) -> None:
        unknown = self.client.delete("/friends/nobodyc/remove/")
        self.assertEqual(unknown.status_code, 404, payload(unknown))
        self.assertEqual(
            payload(unknown),
            {"detail": "No CustomUser matches the given query.", "code": "not_found"},
        )

        for username in ("alicec", "carolc"):
            with self.subTest(username=username):
                missing = self.client.delete(f"/friends/{username}/remove/")
                self.assertEqual(missing.status_code, 404, payload(missing))
                self.assertEqual(
                    payload(missing),
                    {"detail": "No friendship found.", "code": "not_found"},
                )

        # A pending incoming request can be removed too.
        Friendship.objects.create(requester=self.bob, addressee=self.alice)
        removed = self.client.delete("/friends/bobc/remove/")
        self.assertEqual(removed.status_code, 204)
        self.assertEqual(removed.content, b"")
        self.assertFalse(Friendship.objects.exists())

    def test_friendship_payload_shape_and_profile_pic_url(self) -> None:
        self.bob.profile_pic = "profile_pics/bobc.jpg"
        self.bob.save()
        response = self.client.post("/friends/requests/bobc/send/")
        self.assertEqual(response.status_code, 201, payload(response))
        body = payload(response)
        self.assertEqual(
            set(body), {"id", "requester", "addressee", "status", "created_at"}
        )
        self.assertEqual(set(body["requester"]), {"id", "username", "profile_pic"})
        self.assertEqual(
            body["addressee"]["profile_pic"],
            "http://testserver/media/profile_pics/bobc.jpg",
        )
        self.assertEqual(body["requester"]["profile_pic"], None)
        uuid.UUID(body["id"])

        Friendship.objects.filter(pk=body["id"]).update(status=Friendship.ACCEPTED)
        friends = payload(self.client.get("/friends/"))
        self.assertEqual(
            friends["results"][0]["profile_pic"],
            "http://testserver/media/profile_pics/bobc.jpg",
        )

    def test_wrong_methods_are_the_json_405_with_allow(self) -> None:
        cases = (
            ("post", "/friends/", "GET"),
            ("get", "/friends/bobc/remove/", "DELETE"),
            ("get", "/friends/requests/bobc/send/", "POST"),
        )
        for method, url, allowed in cases:
            with self.subTest(method=method, url=url):
                if method == "get":
                    response = self.client.get(url)
                else:
                    response = getattr(self.client, method)(
                        url, data="{}", content_type="application/json"
                    )
                self.assertEqual(response.status_code, 405, payload(response))
                self.assertEqual(
                    payload(response),
                    {
                        "detail": f'Method "{method.upper()}" not allowed.',
                        "code": "method_not_allowed",
                    },
                )
                self.assertIn(allowed, response.headers["Allow"])
