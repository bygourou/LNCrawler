"""Tests for the friends endpoints: friend lists, requests and responses."""

import json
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
        self.alice = get_user_model().objects.create_user(
            username="alicef", email="alicef@example.com", password="pw12345!"
        )
        self.bob = get_user_model().objects.create_user(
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
