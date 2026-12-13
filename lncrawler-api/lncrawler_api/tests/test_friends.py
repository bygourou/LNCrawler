"""Tests for the friends endpoints: friend lists, requests and responses."""

import json
from typing import ClassVar
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError
from django.test import TestCase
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
        response = self.client.get(reverse("list_friend_requests"), {"type": "bogus"})
        self.assertEqual(response.status_code, 400, payload(response))

        for direction in ("incoming", "outgoing"):
            ok = self.client.get(reverse("list_friend_requests"), {"type": direction})
            self.assertEqual(ok.status_code, 200, payload(ok))

    def test_list_friends_invalid_page_size_is_400(self) -> None:
        for params in ({"page_size": "abc"}, {"page_size": "0"}, {"page_size": "51"}):
            with self.subTest(params=params):
                response = self.client.get(reverse("list_friends"), params)
                self.assertEqual(response.status_code, 400, payload(response))

    def test_public_profile_carries_the_incoming_friendship_id(self) -> None:
        # No pending incoming request: no id to act on.
        profile_url = reverse("user_public_profile", kwargs={"username": "bobf"})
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
                        "respond_friend_request",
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
            reverse("respond_friend_request", kwargs={"friendship_id": friendship.id}),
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
            reverse("respond_friend_request", kwargs={"friendship_id": friendship.id}),
            data=json.dumps({"action": "decline"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertFalse(Friendship.objects.filter(pk=friendship.id).exists())

    def test_send_request_returns_the_friendship(self) -> None:
        response = self.client.post(
            reverse("send_friend_request", kwargs={"username": "bobf"})
        )
        self.assertEqual(response.status_code, 201, payload(response))
        body = payload(response)
        self.assertEqual(body["status"], Friendship.PENDING)
        self.assertEqual(body["requester"]["username"], "alicef")
        self.assertEqual(body["addressee"]["username"], "bobf")

        # Sending again is idempotent: the same pending friendship, at 200.
        again = self.client.post(
            reverse("send_friend_request", kwargs={"username": "bobf"})
        )
        self.assertEqual(again.status_code, 200, payload(again))
        self.assertEqual(payload(again)["id"], body["id"])
        self.assertEqual(payload(again)["status"], Friendship.PENDING)

    def test_send_request_integrity_error_without_row_is_409(self) -> None:
        with patch.object(
            Friendship.objects, "create", side_effect=IntegrityError("race")
        ):
            response = self.client.post(
                reverse("send_friend_request", kwargs={"username": "bobf"})
            )
        self.assertEqual(response.status_code, 409, payload(response))
        self.assertFalse(Friendship.objects.exists())

    def test_send_request_accepts_a_reverse_pending_request(self) -> None:
        Friendship.objects.create(requester=self.bob, addressee=self.alice)
        response = self.client.post(
            reverse("send_friend_request", kwargs={"username": "bobf"})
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
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200, payload(response))
                self.assertEqual(set(payload(response)), self.ENVELOPE_KEYS)
                self.assertEqual(payload(response)["count"], 1)
                self.assertEqual(len(payload(response)["results"]), 1)

    def test_profile_friends_envelope(self) -> None:
        self.alice.privacy_settings = {"friends": "public"}
        self.alice.save()
        response = self.client.get(
            reverse("user_friends", kwargs={"username": "alicee"})
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(set(payload(response)), self.ENVELOPE_KEYS)
        self.assertEqual(payload(response)["results"][0]["username"], "bobe")

    def test_bad_page_size_and_past_last_page(self) -> None:
        self.assertEqual(
            self.client.get(reverse("list_friends"), {"page_size": 51}).status_code,
            400,
        )
        self.assertEqual(
            self.client.get(reverse("list_friends"), {"page": 2}).status_code, 404
        )
        self.assertEqual(
            self.client.get(
                reverse("list_friend_requests"), {"page_size": 101}
            ).status_code,
            400,
        )
