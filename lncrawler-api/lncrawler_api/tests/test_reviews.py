"""Review endpoints: listing pagination and the write endpoints' validation."""

from typing import Any

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from auth_app.models import CustomUser
from lncrawler_api.models.reviews_models import Review
from lncrawler_api.tests.helpers import make_novel, payload


class ReviewEndpointTests(TestCase):
    def setUp(self) -> None:
        self.client = APIClient()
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
        url = reverse("novel_reviews", kwargs={"novel_slug": "reviewed"})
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
        url = reverse("novel_reviews", kwargs={"novel_slug": "reviewed"})
        response = self.client.get(url, {"page": 1, "page_size": 4})
        self.assertEqual(response.status_code, 200, payload(response))

    def test_add_rejects_an_out_of_range_rating(self) -> None:
        self.client.force_login(
            CustomUser.objects.create_user(
                username="other-reviewer",
                email="other-reviewer@example.com",
                password="pw12345!",
            )
        )
        url = reverse("add_review", kwargs={"novel_slug": "reviewed"})
        response = self.client.post(
            url,
            {"title": "Bad", "content": "Nope", "rating": 6},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Review.objects.count(), 1)

    def test_add_reaction_rejects_an_unknown_reaction(self) -> None:
        url = reverse("add_reaction", kwargs={"review_id": self.review.id})
        response = self.client.post(url, {"reaction": "whatever"}, format="json")
        self.assertEqual(response.status_code, 400)
