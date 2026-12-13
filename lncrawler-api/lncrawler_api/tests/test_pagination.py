"""The shared ``paginate`` helper and strict ``PageNumberPagination``."""

from typing import Any
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import path
from rest_framework.decorators import api_view
from rest_framework.exceptions import NotFound
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.serializers import (
    CharField,
    IntegerField,
    Serializer,
    SerializerMethodField,
)
from rest_framework.test import APIRequestFactory

from api_project.exception_handler import api_exception_handler
from lncrawler_api.pagination import (
    PageNumberPagination,
    page_of,
    page_serializer,
    page_size_of,
    paginate,
)

factory = APIRequestFactory()

ITEMS: list[dict[str, str]] = [{"username": f"user{i:02d}"} for i in range(1, 26)]


class UsernameSerializer(Serializer[Any]):
    username = CharField()


class NumberSerializer(Serializer[Any]):
    n = SerializerMethodField()

    def get_n(self, obj: Any) -> int:
        return int(obj)


class ExtraSerializer(Serializer[Any]):
    hidden = IntegerField()


class ProfiledUsernameSerializer(Serializer[Any]):
    username = CharField()
    display = SerializerMethodField()

    def __init__(self, *args: Any, profile: str | None = None, **kwargs: Any) -> None:
        self.profile_name = profile
        super().__init__(*args, **kwargs)

    def get_display(self, obj: Any) -> str:
        return f"{obj['username']}:{self.profile_name}"


class ContextUsernameSerializer(Serializer[Any]):
    username = CharField()
    display = SerializerMethodField()

    def get_display(self, obj: Any) -> str:
        return f"{obj['username']}:{self.context.get('suffix', '')}"


@api_view(["GET"])
def _paginated_view(request: Request) -> Response:
    return paginate(request, ITEMS, UsernameSerializer, page_size=2, max_page_size=100)


urlpatterns: list[Any] = [
    path("items/", _paginated_view),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
]

_TEST_URLCONF = "lncrawler_api.tests.test_pagination"


class PaginateHelperTests(SimpleTestCase):
    def _get(self, path: str) -> dict[str, Any]:
        request = factory.get(path)
        response = paginate(
            request, ITEMS, UsernameSerializer, page_size=2, max_page_size=100
        )
        self.assertEqual(response.status_code, 200)
        data: dict[str, Any] = response.data
        return data

    def test_envelope_keys(self) -> None:
        data = self._get("/items/?page=1&page_size=2")
        self.assertEqual(
            set(data), {"count", "next", "previous", "total_pages", "results"}
        )
        self.assertEqual(data["count"], 25)
        self.assertEqual(data["total_pages"], 13)
        self.assertEqual(
            data["results"], [{"username": "user01"}, {"username": "user02"}]
        )
        self.assertIsNone(data["previous"])

    def test_next_previous_keep_other_query_params(self) -> None:
        data = self._get("/items/?q=abc&status=open&page=2&page_size=2")
        self.assertEqual(
            data["results"], [{"username": "user03"}, {"username": "user04"}]
        )
        next_params = parse_qs(urlparse(data["next"]).query)
        self.assertEqual(next_params["page"], ["3"])
        self.assertEqual(next_params["q"], ["abc"])
        self.assertEqual(next_params["status"], ["open"])
        self.assertEqual(next_params["page_size"], ["2"])
        previous_params = parse_qs(urlparse(data["previous"]).query)
        self.assertNotIn("page", previous_params)  # DRF drops page=1 links
        self.assertEqual(previous_params["q"], ["abc"])

    def test_last_page_has_no_next(self) -> None:
        data = self._get("/items/?page=13&page_size=2")
        self.assertEqual(data["results"], [{"username": "user25"}])
        self.assertIsNone(data["next"])
        self.assertIn("page=12", data["previous"])

    def test_defaults_when_params_missing(self) -> None:
        request = factory.get("/items/")
        response = paginate(request, ITEMS, UsernameSerializer)
        data: dict[str, Any] = response.data
        self.assertEqual(len(data["results"]), 20)
        self.assertEqual(data["count"], 25)
        self.assertEqual(data["total_pages"], 2)
        self.assertIn("page=2", data["next"])

    def test_page_size_at_max_is_allowed(self) -> None:
        data = self._get("/items/?page_size=100")
        self.assertEqual(len(data["results"]), 25)

    def test_empty_list_page_one(self) -> None:
        request = factory.get("/items/")
        response = paginate(request, [], UsernameSerializer)
        data: dict[str, Any] = response.data
        self.assertEqual(response.status_code, 200)
        self.assertEqual(data["count"], 0)
        self.assertEqual(data["total_pages"], 1)
        self.assertEqual(data["results"], [])
        self.assertIsNone(data["next"])
        self.assertIsNone(data["previous"])

    def test_page_override_wins_over_query_param(self) -> None:
        request = factory.get("/items/?page=1&page_size=2")
        response = paginate(request, ITEMS, UsernameSerializer, page_size=2, page=3)
        data: dict[str, Any] = response.data
        self.assertEqual(
            data["results"], [{"username": "user05"}, {"username": "user06"}]
        )
        self.assertIn("page=2", data["previous"])

    def test_page_override_without_query_param(self) -> None:
        request = factory.get("/items/?page_size=2")
        response = paginate(request, ITEMS, UsernameSerializer, page_size=2, page=2)
        data: dict[str, Any] = response.data
        self.assertEqual(data["results"][0], {"username": "user03"})

    def test_extra_serializer_data_sits_next_to_results(self) -> None:
        request = factory.get("/items/?page_size=2")
        response = paginate(
            request,
            ITEMS,
            UsernameSerializer,
            page_size=2,
            extra=ExtraSerializer({"hidden": 7}),
        )
        data: dict[str, Any] = response.data
        self.assertEqual(data["hidden"], 7)
        self.assertEqual(data["count"], 25)

    def test_page_serializer_factory_caching_and_fields(self) -> None:
        plain = page_serializer(UsernameSerializer)
        self.assertIs(plain, page_serializer(UsernameSerializer))
        with_extra = page_serializer(UsernameSerializer, extra=ExtraSerializer)
        self.assertIsNot(plain, with_extra)
        self.assertIn("hidden", with_extra().fields)
        self.assertIn("results", with_extra().fields)
        self.assertNotIn("hidden", plain().fields)

    def test_context_reaches_item_serializer(self) -> None:
        request = factory.get("/items/?page_size=1")
        response = paginate(
            request,
            ITEMS,
            ContextUsernameSerializer,
            page_size=1,
            context={"suffix": "x"},
        )
        data: dict[str, Any] = response.data
        self.assertEqual(data["results"][0]["display"], "user01:x")

    def test_unpaginated_returns_whole_list_one_page(self) -> None:
        request = factory.get("/items/?page=1&page_size=2")
        response = paginate(
            request, ITEMS, UsernameSerializer, page_size=2, unpaginated=True
        )
        data: dict[str, Any] = response.data
        self.assertEqual(len(data["results"]), 25)
        self.assertEqual(data["count"], 25)
        self.assertEqual(data["total_pages"], 1)
        self.assertIsNone(data["next"])
        self.assertIsNone(data["previous"])

    def test_unpaginated_still_validates_page_and_page_size(self) -> None:
        for raw, field in (
            ("page=abc", "page"),
            ("page=0", "page"),
            ("page_size=abc", "page_size"),
            ("page_size=0", "page_size"),
            ("page_size=101", "page_size"),
        ):
            with self.subTest(raw=raw):
                request = factory.get(f"/items/?{raw}")
                with self.assertRaises(DRFValidationError) as raised:
                    paginate(request, ITEMS, UsernameSerializer, unpaginated=True)
                response = api_exception_handler(raised.exception, {})
                self.assertIsNotNone(response)
                assert response is not None
                self.assertEqual(response.status_code, 400)
                self.assertEqual(set(response.data["errors"]), {field})

    def test_unpaginated_rejects_page_other_than_one(self) -> None:
        request = factory.get("/items/?page=2")
        with self.assertRaises(NotFound):
            paginate(request, ITEMS, UsernameSerializer, unpaginated=True)

    def test_profile_is_forwarded_to_item_serializer(self) -> None:
        request = factory.get("/items/?page_size=1")
        response = paginate(
            request,
            ITEMS,
            ProfiledUsernameSerializer,
            page_size=1,
            profile="library",
        )
        data: dict[str, Any] = response.data
        self.assertEqual(data["results"][0]["display"], "user01:library")

    def test_page_size_of_and_page_of(self) -> None:
        request = factory.get("/items/?page=3&page_size=7")
        self.assertEqual(page_size_of(request, 20, 100), 7)
        self.assertEqual(page_of(request), 3)
        bare = factory.get("/items/")
        self.assertEqual(page_size_of(bare, 20, 100), 20)
        self.assertIsNone(page_of(bare))
        with self.assertRaises(DRFValidationError):
            page_size_of(factory.get("/items/?page_size=101"), 20, 100)
        with self.assertRaises(DRFValidationError):
            page_of(factory.get("/items/?page=abc"))

    def test_plain_list_and_range_sequences(self) -> None:
        request = factory.get("/items/?page=2&page_size=3")
        response = paginate(request, range(10), NumberSerializer, page_size=3)
        data: dict[str, Any] = response.data
        self.assertEqual(data["results"], [{"n": 3}, {"n": 4}, {"n": 5}])
        self.assertEqual(data["count"], 10)
        self.assertEqual(data["total_pages"], 4)

    def test_pagination_class_defaults(self) -> None:
        pagination = PageNumberPagination()
        self.assertEqual(pagination.page_size_query_param, "page_size")


@override_settings(ROOT_URLCONF=_TEST_URLCONF)
class StrictValidationTests(SimpleTestCase):
    def test_invalid_page_values_give_400_field_errors(self) -> None:
        for raw in ("abc", "0", "-1", "1.5"):
            with self.subTest(page=raw):
                response = self.client.get(f"/items/?page={raw}")
                self.assertEqual(response.status_code, 400)
                body = response.json()
                self.assertEqual(body["code"], "invalid")
                self.assertEqual(set(body["errors"]), {"page"})

    def test_invalid_page_size_values_give_400_field_errors(self) -> None:
        for raw in ("abc", "0", "-5", "1.5", "101"):
            with self.subTest(page_size=raw):
                response = self.client.get(f"/items/?page_size={raw}")
                self.assertEqual(response.status_code, 400)
                body = response.json()
                self.assertEqual(body["code"], "invalid")
                self.assertEqual(set(body["errors"]), {"page_size"})

    def test_page_size_over_custom_max_gives_400(self) -> None:
        request = factory.get("/items/?page_size=3")
        with self.assertRaises(DRFValidationError) as raised:
            paginate(request, ITEMS, UsernameSerializer, page_size=2, max_page_size=2)
        response = api_exception_handler(raised.exception, {})
        self.assertIsNotNone(response)
        assert response is not None
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.data["errors"]), {"page_size"})

    def test_page_override_below_one_gives_400(self) -> None:
        request = factory.get("/items/")
        with self.assertRaises(DRFValidationError) as raised:
            paginate(request, ITEMS, UsernameSerializer, page=0)
        response = api_exception_handler(raised.exception, {})
        self.assertIsNotNone(response)
        assert response is not None
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.data["errors"]), {"page"})

    def test_past_last_page_gives_404(self) -> None:
        response = self.client.get("/items/?page=99&page_size=2")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["code"], "not_found")

    def test_past_last_page_of_empty_list_gives_404(self) -> None:
        with self.assertRaises(NotFound):
            paginate(factory.get("/items/?page=2"), [], UsernameSerializer)


class CountOverrideTests(TestCase):
    def test_count_skips_count_query(self) -> None:
        user_model = get_user_model()
        for index in range(3):
            user_model.objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
                username=f"countuser{index}", email=f"countuser{index}@example.com"
            )
        queryset = user_model.objects.order_by("username")
        request = factory.get("/users/?page_size=2")
        with self.assertNumQueries(1):
            response = paginate(
                request, queryset, UsernameSerializer, page_size=2, count=3
            )
        data: dict[str, Any] = response.data
        self.assertEqual(data["count"], 3)
        self.assertEqual(data["total_pages"], 2)
        self.assertEqual(len(data["results"]), 2)

    def test_count_sets_total_and_total_pages(self) -> None:
        request = factory.get("/items/?page=2&page_size=2")
        response = paginate(request, ITEMS, UsernameSerializer, page_size=2, count=42)
        data: dict[str, Any] = response.data
        self.assertEqual(data["count"], 42)
        self.assertEqual(data["total_pages"], 21)
        self.assertEqual(
            data["results"], [{"username": "user03"}, {"username": "user04"}]
        )

    def test_zero_count_is_kept(self) -> None:
        request = factory.get("/items/?page_size=2")
        response = paginate(request, [], UsernameSerializer, page_size=2, count=0)
        data: dict[str, Any] = response.data
        self.assertEqual(data["count"], 0)
        self.assertEqual(data["total_pages"], 1)

    def test_without_count_the_items_are_counted(self) -> None:
        request = factory.get("/items/?page_size=2")
        response = paginate(request, ITEMS, UsernameSerializer, page_size=2)
        data: dict[str, Any] = response.data
        self.assertEqual(data["count"], 25)

    def test_negative_count_is_rejected(self) -> None:
        request = factory.get("/items/")
        with self.assertRaises(ValueError):
            paginate(request, ITEMS, UsernameSerializer, count=-1)
