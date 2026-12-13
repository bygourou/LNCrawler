"""Tests for the friends endpoints: friend lists, requests and responses."""

import json

from django.contrib.auth import get_user_model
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
        friendship.refresh_from_db()
        self.assertEqual(friendship.status, Friendship.ACCEPTED)
