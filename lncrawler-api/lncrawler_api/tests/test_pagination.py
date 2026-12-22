"""``paginate_items``: the shared envelope, strict page/page_size and the count override."""

from typing import Any
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.http import HttpRequest
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import include, path
from ninja import NinjaAPI, Query, Schema

from api_project.ninja_api import ninja_api
from lncrawler_api.api_errors import NotFound, ValidationError
from lncrawler_api.pagination import (
    PageData,
    PageQuery,
    page_schema,
    page_size_of,
    paginate_items,
)
from lncrawler_api.schemas.chat import ChatMessage, ChatMessagePage

factory = RequestFactory()


def _paging(request: HttpRequest) -> PageQuery:
    """The ``Query[PageQuery]`` a route gets for ``request`` (valid values only)."""
    raw = request.GET
    return PageQuery(
        page=int(raw["page"]) if "page" in raw else None,
        page_size=int(raw["page_size"]) if "page_size" in raw else None,
    )


def _paginate(request: HttpRequest, items: Any, **kwargs: Any) -> PageData[Any]:
    """``paginate_items`` with the page params of ``request``, as the route passes them."""
    return paginate_items(request, items, paging=_paging(request), **kwargs)


ITEMS: list[dict[str, str]] = [{"username": f"user{i:02d}"} for i in range(1, 26)]


class Widget(Schema):
    username: str


class WidgetExtras(Schema):
    hidden: int
    # Collides with the envelope: the envelope definition must win.
    count: str = "envelope wins"


# Throwaway Ninja endpoint on the production exception handlers (test-only
# sharing of the registry dict, as in test_ninja_contract).
_items_api = NinjaAPI(
    title="pagination",
    version="1.0.0",
    docs_url=None,
    openapi_url=None,
    urls_namespace="pagination_test",
)
_items_api._exception_handlers = ninja_api._exception_handlers


@_items_api.get("/items/")
def _items(request: HttpRequest, paging: Query[PageQuery]) -> dict[str, Any]:
    page = paginate_items(request, ITEMS, paging=paging, page_size=2, max_page_size=100)
    return page.envelope(page.items)


_items_patterns, _items_app_name, _items_namespace = _items_api.urls
urlpatterns: list[Any] = [
    path("", include((_items_patterns, _items_app_name), namespace=_items_namespace)),
]

_TEST_URLCONF = "lncrawler_api.tests.test_pagination"


class PaginateItemsTests(SimpleTestCase):
    """The framework-free core behind the Ninja routers."""

    def test_envelope_fields_and_slicing(self) -> None:
        page = _paginate(
            factory.get("/items/?q=abc&status=open&page=2&page_size=2"),
            ITEMS,
            page_size=2,
            max_page_size=100,
        )
        self.assertEqual(page.items, [{"username": "user03"}, {"username": "user04"}])
        self.assertEqual(page.count, 25)
        self.assertEqual(page.total_pages, 13)
        assert page.next is not None and page.previous is not None
        next_params = parse_qs(urlparse(page.next).query)
        self.assertEqual(next_params["page"], ["3"])
        self.assertEqual(next_params["q"], ["abc"])
        self.assertEqual(next_params["status"], ["open"])
        previous_params = parse_qs(urlparse(page.previous).query)
        self.assertNotIn("page", previous_params)  # page-1 links drop it
        self.assertTrue(page.next.startswith("http://testserver/items/?"))

    def test_last_page_has_no_next(self) -> None:
        page = _paginate(
            factory.get("/items/?q=abc&page=13&page_size=2"),
            ITEMS,
            page_size=2,
            max_page_size=100,
        )
        self.assertEqual(page.items, [{"username": "user25"}])
        self.assertIsNone(page.next)
        assert page.previous is not None
        self.assertIn("page=12", page.previous)
        self.assertEqual(parse_qs(urlparse(page.previous).query)["q"], ["abc"])

    def test_page_size_at_max_is_allowed(self) -> None:
        page = _paginate(
            factory.get("/items/?page_size=100"), ITEMS, page_size=2, max_page_size=100
        )
        self.assertEqual(len(page.items), 25)
        self.assertEqual(page.total_pages, 1)

    def test_defaults_when_params_missing(self) -> None:
        page = _paginate(factory.get("/items/"), ITEMS)
        self.assertEqual(len(page.items), 20)
        self.assertEqual(page.count, 25)
        self.assertEqual(page.total_pages, 2)
        assert page.next is not None
        self.assertIn("page=2", page.next)
        self.assertIsNone(page.previous)

    def test_empty_and_unpaginated(self) -> None:
        empty: PageData[Any] = _paginate(factory.get("/items/"), [])
        self.assertEqual(
            (empty.count, empty.total_pages, empty.items, empty.next),
            (0, 1, [], None),
        )
        whole = _paginate(
            factory.get("/items/?page=1&page_size=2"),
            ITEMS,
            page_size=2,
            unpaginated=True,
        )
        self.assertEqual(len(whole.items), 25)
        self.assertEqual(whole.total_pages, 1)
        self.assertIsNone(whole.next)
        with self.assertRaises(NotFound):
            _paginate(factory.get("/items/?page=2"), ITEMS, unpaginated=True)

    def test_unpaginated_still_checks_the_page_size_cap(self) -> None:
        with self.assertRaises(ValidationError) as raised:
            paginate_items(
                factory.get("/items/?page_size=101"),
                ITEMS,
                paging=PageQuery(page=None, page_size=101),
                unpaginated=True,
            )
        self.assertEqual(
            raised.exception.detail, {"page_size": ["Must be at most 100."]}
        )

    def test_empty_list_past_page_one_is_not_found(self) -> None:
        with self.assertRaises(NotFound):
            _paginate(factory.get("/items/?page=2"), [])

    def test_page_override_and_bad_arguments(self) -> None:
        page = _paginate(
            factory.get("/items/?page=1&page_size=2"), ITEMS, page_size=2, page=3
        )
        self.assertEqual(page.items[0], {"username": "user05"})
        self.assertIn("page=2", page.previous or "")
        with self.assertRaises(ValidationError) as raised:
            _paginate(factory.get("/items/"), ITEMS, page=0)
        self.assertEqual(raised.exception.detail, {"page": ["Must be at least 1."]})
        with self.assertRaises(ValueError):
            _paginate(factory.get("/items/"), ITEMS, count=-1)
        with self.assertRaises(ValueError):
            _paginate(factory.get("/items/"), ITEMS, page_size=0)

    def test_range_and_list_sequences(self) -> None:
        page = _paginate(
            factory.get("/items/?page=2&page_size=3"), range(10), page_size=3
        )
        self.assertEqual(page.items, [3, 4, 5])
        self.assertEqual(page.count, 10)
        self.assertEqual(page.total_pages, 4)

    def test_envelope_has_no_extras_and_rejects_them_loudly(self) -> None:
        page = _paginate(
            factory.get("/items/?page_size=1"), ITEMS, page_size=1, count=999
        )
        envelope = page.envelope([{"username": "user01"}])
        self.assertEqual(
            set(envelope),
            {"count", "next", "previous", "total_pages", "results"},
        )
        self.assertEqual(envelope["count"], 999)
        self.assertEqual(envelope["total_pages"], 999)
        # Extras must be declared on the response schema (to_page);
        # the dict helper refuses them instead of silently losing
        # them to pydantic's undeclared-key dropping downstream.
        envelope_fn: Any = (
            page.envelope
        )  # Any: calling with the removed kwarg on purpose
        with self.assertRaises(TypeError):
            envelope_fn([{"username": "user01"}], extra={"hidden": 7})

    def test_to_page_emits_declared_extras_and_rejects_undeclared(self) -> None:
        page = _paginate(
            factory.get("/items/?page_size=1"), ITEMS, page_size=1, count=999
        )
        with_extra = page_schema(Widget, extras=WidgetExtras)
        built: Any = page.to_page(
            with_extra, results=[{"username": "user01"}], extras={"hidden": 7}
        )
        dumped = built.model_dump()
        self.assertEqual(dumped["hidden"], 7)
        self.assertEqual(dumped["count"], 999)
        self.assertEqual(dumped["total_pages"], 999)
        self.assertEqual(dumped["results"][0]["username"], "user01")
        self.assertIn("hidden", with_extra.model_json_schema()["properties"])

        plain = page_schema(Widget)
        with self.assertRaisesRegex(ValueError, "Undeclared page extras"):
            page.to_page(plain, results=[], extras={"hidden": 7})
        with self.assertRaisesRegex(ValueError, "collide with envelope"):
            page.to_page(with_extra, results=[], extras={"count": 1})

    def test_plain_django_request_and_defaults(self) -> None:
        request = RequestFactory().get("/items/")
        page = _paginate(request, ITEMS)
        self.assertEqual(len(page.items), 20)
        self.assertEqual(page.count, 25)
        self.assertEqual(page.total_pages, 2)
        assert page.next is not None
        self.assertIn("page=2", page.next)
        self.assertIsNone(page.previous)

    def test_page_size_of_reads_the_paging_and_caps_it(self) -> None:
        self.assertEqual(page_size_of(PageQuery(page=3, page_size=7), 20, 100), 7)
        self.assertEqual(
            page_size_of(PageQuery(page=None, page_size=None), 20, 100), 20
        )
        with self.assertRaises(ValidationError) as raised:
            page_size_of(PageQuery(page=None, page_size=101), 20, 100)
        self.assertEqual(
            raised.exception.detail, {"page_size": ["Must be at most 100."]}
        )

    def test_custom_max_page_size_rejects_larger_sizes(self) -> None:
        with self.assertRaises(ValidationError) as raised:
            _paginate(
                factory.get("/items/?page_size=3"),
                ITEMS,
                page_size=2,
                max_page_size=2,
            )
        self.assertEqual(raised.exception.detail, {"page_size": ["Must be at most 2."]})

    def test_past_last_page_is_not_found(self) -> None:
        with self.assertRaises(NotFound) as raised:
            _paginate(factory.get("/items/?page=99&page_size=2"), ITEMS)
        self.assertEqual(str(raised.exception.detail), "Invalid page.")


class PaginateItemsCountTests(TestCase):
    def test_count_override_skips_count_query(self) -> None:
        user_model = get_user_model()
        for index in range(3):
            user_model.objects.create_user(  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
                username=f"itemuser{index}", email=f"itemuser{index}@example.com"
            )
        queryset = user_model.objects.order_by("username")
        with self.assertNumQueries(1):
            page = _paginate(
                factory.get("/users/?page_size=2"),
                queryset,
                page_size=2,
                count=3,
            )
        self.assertEqual(page.count, 3)
        self.assertEqual(page.total_pages, 2)
        self.assertEqual(len(page.items), 2)

    def test_count_override_when_unpaginated(self) -> None:
        page = _paginate(factory.get("/items/"), ITEMS, unpaginated=True, count=42)
        self.assertEqual(page.count, 42)
        self.assertEqual(page.total_pages, 1)

    def test_count_override_sets_total_pages_and_slices_items(self) -> None:
        page = _paginate(
            factory.get("/items/?page=2&page_size=2"), ITEMS, page_size=2, count=42
        )
        self.assertEqual(page.count, 42)
        self.assertEqual(page.total_pages, 21)
        self.assertEqual(page.items, [{"username": "user03"}, {"username": "user04"}])
        assert page.next is not None
        self.assertIn("page=3", page.next)

    def test_zero_count_is_kept(self) -> None:
        empty: list[dict[str, str]] = []
        page = _paginate(
            factory.get("/items/?page_size=2"), empty, page_size=2, count=0
        )
        self.assertEqual(page.count, 0)
        self.assertEqual(page.total_pages, 1)


@override_settings(ROOT_URLCONF=_TEST_URLCONF)
class StrictValidationTests(SimpleTestCase):
    """The strict page/page_size contract end to end, through a Ninja route."""

    def test_invalid_page_texts_give_the_exact_400_body(self) -> None:
        cases = [
            ("page=abc", {"page": ["Must be a positive integer."]}),
            ("page=0", {"page": ["Must be a positive integer."]}),
            ("page=1_0", {"page": ["Must be a positive integer."]}),
            ("page=1.5", {"page": ["Must be a positive integer."]}),
            ("page_size=0", {"page_size": ["Must be a positive integer."]}),
            ("page_size=101", {"page_size": ["Must be at most 100."]}),
            (
                "page=abc&page_size=0",
                {
                    "page": ["Must be a positive integer."],
                    "page_size": ["Must be a positive integer."],
                },
            ),
        ]
        for query, errors in cases:
            with self.subTest(query=query):
                response = self.client.get(f"/items/?{query}")
                message = next(iter(errors.values()))[0]
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.json(),
                    {"detail": message, "code": "invalid", "errors": errors},
                )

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

    def test_past_last_page_gives_404(self) -> None:
        response = self.client.get("/items/?page=99&page_size=2")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["code"], "not_found")


class PageSchemaTests(SimpleTestCase):
    def test_plain_page_schema_name_shape_and_caching(self) -> None:
        plain = page_schema(Widget)
        self.assertIs(plain, page_schema(Widget))
        self.assertEqual(plain.__name__, "WidgetPage")
        schema = plain.model_json_schema()
        self.assertEqual(schema.get("description"), (plain.__doc__ or "").strip())
        self.assertEqual(
            set(schema["properties"]),
            {"count", "next", "previous", "total_pages", "results"},
        )
        self.assertEqual(
            set(schema["required"]),
            {"count", "next", "previous", "total_pages", "results"},
        )
        self.assertEqual(schema["properties"]["count"]["type"], "integer")
        self.assertEqual(schema["properties"]["next"]["format"], "uri")
        self.assertEqual(
            schema["properties"]["results"]["items"],
            {"$ref": "#/$defs/Widget"},
        )
        instance = plain(
            count=1,
            next=None,
            previous=None,
            total_pages=1,
            results=[{"username": "user01"}],
        )
        self.assertEqual(instance.results[0].username, "user01")

    def test_extra_fields_first_and_envelope_wins_collisions(self) -> None:
        with_extra = page_schema(Widget, WidgetExtras)
        self.assertIsNot(with_extra, page_schema(Widget))
        self.assertEqual(with_extra.__name__, "WidgetWidgetExtrasPage")
        self.assertEqual(
            list(with_extra.model_fields),
            ["hidden", "count", "next", "previous", "total_pages", "results"],
        )
        # The colliding extra "count: str" lost to the envelope's int.
        self.assertEqual(with_extra.model_fields["count"].annotation, int)
        with_extra_any: Any = with_extra
        instance = with_extra_any(
            hidden=7,
            count=1,
            next=None,
            previous=None,
            total_pages=1,
            results=[],
        )
        self.assertEqual(instance.hidden, 7)

    def test_extras_as_fields_mapping(self) -> None:
        mapped = page_schema(
            Widget,
            extras={"hidden": (int, ...), "label": (str, "x"), "needed": int},
            name="WidgetFieldExtrasPage",
        )
        self.assertEqual(mapped.__name__, "WidgetFieldExtrasPage")
        self.assertEqual(
            list(mapped.model_fields),
            [
                "hidden",
                "label",
                "needed",
                "count",
                "next",
                "previous",
                "total_pages",
                "results",
            ],
        )
        page = _paginate(factory.get("/items/?page_size=1"), ITEMS, page_size=1)
        built: Any = page.to_page(mapped, results=[], extras={"hidden": 3, "needed": 4})
        dumped = built.model_dump()
        self.assertEqual(
            (dumped["hidden"], dumped["label"], dumped["needed"]), (3, "x", 4)
        )
        # Bare annotations are required fields on the schema.
        self.assertIn("needed", mapped.model_json_schema()["required"])

    def test_explicit_name_and_chat_message_page(self) -> None:
        named = page_schema(Widget, name="CustomPage")
        self.assertEqual(named.__name__, "CustomPage")
        # The pilot consumer: the published component for chat.
        self.assertEqual(ChatMessagePage.__name__, "ChatMessagePage")
        self.assertIs(ChatMessagePage, page_schema(ChatMessage))
        schema = ChatMessagePage.model_json_schema()
        self.assertIn("ChatMessage", schema["$defs"])
        # The published schema has user as allOf+readOnly (no nullable) while
        # parent is nullable -- both shapes are pinned here.
        chat = schema["$defs"]["ChatMessage"]
        user_prop = chat["properties"]["user"]
        self.assertEqual(list(user_prop), ["allOf", "readOnly"])
        self.assertEqual(user_prop["allOf"], [{"$ref": "#/$defs/UserCompact"}])
        self.assertIn("anyOf", chat["properties"]["parent"])
        self.assertEqual(
            set(chat["required"]),
            {"author_name", "created_at", "edited", "id", "message", "parent", "user"},
        )
