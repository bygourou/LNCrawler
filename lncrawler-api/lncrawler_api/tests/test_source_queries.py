"""The source query parsers (``services/novels``) against the DRF query serializers they replace.

Each case runs the DRF serializer (``SourceDetailQuerySerializer``, ``NovelChaptersBySourceQuerySerializer``,
``SourceEpubQuerySerializer``) and the plain parser on the same query string. Valid input must give the
same values; invalid input must raise our ``ValidationError`` with the same response (status, body, headers)
once both are rendered by ``ninja_api.on_exception``, the handler the router's errors go through.
"""

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from django.http import HttpResponse, JsonResponse, QueryDict
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse
from rest_framework import serializers
from rest_framework.exceptions import ValidationError as DrfValidationError

from api_project.ninja_api import ninja_api
from lncrawler_api import api_errors
from lncrawler_api.models import NovelFromSource
from lncrawler_api.serializers.sources_serializers import (
    NovelChaptersBySourceQuerySerializer,
    SourceDetailQuerySerializer,
    SourceEpubQuerySerializer,
)
from lncrawler_api.services.novels import (
    parse_chapters_by_source_params,
    parse_source_detail_languages,
    parse_source_epub_volume,
)
from lncrawler_api.tests.helpers import make_novel

Pairs = list[tuple[str, str]]

CHAPTER_CASES: list[Pairs] = [
    [],
    [("search", "  abc  ")],
    [("search", "   ")],
    [("search", "")],
    [("search", "a\x00b")],
    [("search", "first"), ("search", "last")],
    [("around", "12")],
    [("around", "12.0")],
    [("around", " 5 ")],
    [("around", "1_000")],
    [("around", "")],
    [("around", "1e3")],
    [("around", "0")],
    [("around", "-1")],
    [("around", "9223372036854775807")],
    [("around", "9223372036854775808")],
    [("around", "1" * 1001)],
    [("search", "a\x00"), ("around", "zz")],
    [("search", "ok"), ("around", "3")],
    [("around", " ")],  # ``around=%20``: whitespace only
    [("around", "\t")],
    [("search", "李 ✨"), ("around", "7")],
    [("search", "Été 二")],
    [("search", " ")],  # no-break space: blank or not, both sides must agree
]

SOURCE_DETAIL_CASES: list[Pairs] = [
    [],
    [("languages", "")],
    [("languages", "en,fr")],
    [("languages", "en"), ("languages", "fr,en")],
    [("languages", " en ")],
    [("languages", "en, xx")],
    [("languages", "zz")],
    [("languages", "en\x00")],
    [("languages", "EN")],
    [("languages", "En,FR")],
    [("languages", "")],
    [("languages", ""), ("languages", "")],
    [("languages", ""), ("languages", "en")],
    [("languages", "en"), ("languages", "")],
    [("languages", "en,"), ("languages", "fr")],
]

EPUB_CASES: list[Pairs] = [
    [],
    [("volume", "3")],
    [("volume", "2.0")],
    [("volume", "")],
    [("volume", "-1")],
    [("volume", "abc")],
    [("volume", "1" * 1001)],
    [("volume", "5"), ("volume", "x")],
    [("volume", " ")],
    [("volume", "")],
    [("search", "李")],
]


def _query(pairs: Pairs) -> QueryDict:
    return QueryDict(urlencode(pairs))


def _render(exc: Exception) -> HttpResponse:
    return ninja_api.on_exception(RequestFactory().get("/"), exc)


def _drf_render(exc: DrfValidationError) -> HttpResponse:
    """DRF's rendering of a serializer's errors: the oracle, as in ``test_api_errors_module``.

    Reproduces what the DRF exception handler sent before E2 removed it from ``ninja_api``: status
    400 and the validation body. The body formatter is ``api_errors.validation_error_body``; its
    shapes are pinned literally in the api_errors tests.
    """
    return JsonResponse(
        api_errors.validation_error_body(exc.detail, "invalid"), status=400
    )


class _ParityMixin(SimpleTestCase):
    def assert_same_outcome(
        self,
        serializer_class: type[serializers.Serializer[Any]],
        parse: Callable[[QueryDict], Any],
        pairs: Pairs,
        compare: Callable[[Any, dict[str, Any]], None],
    ) -> None:
        query = _query(pairs)
        drf = serializer_class(data=query)
        drf_valid = drf.is_valid()
        try:
            parsed = parse(query)
        except api_errors.ValidationError as exc:
            self.assertFalse(drf_valid, pairs)
            expected = _drf_render(DrfValidationError(drf.errors))
            actual = _render(exc)
            self.assertEqual(actual.status_code, expected.status_code, pairs)
            self.assertEqual(actual.content, expected.content, pairs)
            self.assertEqual(actual["Content-Type"], expected["Content-Type"], pairs)
            self.assertEqual(dict(actual.headers), dict(expected.headers), pairs)
            return
        self.assertTrue(drf_valid, pairs)
        compare(parsed, drf.validated_data)


class ChapterQueryParityTests(_ParityMixin):
    def test_every_case_matches_the_drf_serializer(self) -> None:
        def compare(parsed: Any, validated: dict[str, Any]) -> None:
            self.assertEqual(parsed.search, validated["search"])
            self.assertEqual(parsed.around, validated.get("around"))

        for pairs in CHAPTER_CASES:
            with self.subTest(pairs=pairs):
                self.assert_same_outcome(
                    NovelChaptersBySourceQuerySerializer,
                    parse_chapters_by_source_params,
                    pairs,
                    compare,
                )

    def test_invalid_around_pins_the_body(self) -> None:
        with self.assertRaises(api_errors.ValidationError) as caught:
            parse_chapters_by_source_params(_query([("around", "zz")]))
        response = _render(caught.exception)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            json.loads(response.content),
            {
                "detail": "A valid integer is required.",
                "code": "invalid",
                "errors": {"around": ["A valid integer is required."]},
            },
        )

    def test_errors_keep_the_field_order_of_the_serializer(self) -> None:
        with self.assertRaises(api_errors.ValidationError) as caught:
            parse_chapters_by_source_params(
                _query([("around", "0"), ("search", "a\x00")])
            )
        body = caught.exception.error_body()
        self.assertEqual(list(body.get("errors", {})), ["search", "around"])

    def test_too_large_around_pins_the_bound_message(self) -> None:
        with self.assertRaises(api_errors.ValidationError) as caught:
            parse_chapters_by_source_params(_query([("around", "9223372036854775808")]))
        message = "Ensure this value is less than or equal to 9223372036854775807."
        self.assertEqual(
            json.loads(_render(caught.exception).content),
            {"detail": message, "code": "invalid", "errors": {"around": [message]}},
        )


class SourceDetailQueryParityTests(_ParityMixin):
    def test_every_case_matches_the_drf_serializer(self) -> None:
        def compare(parsed: Any, validated: dict[str, Any]) -> None:
            self.assertEqual(parsed, validated["languages"])

        for pairs in SOURCE_DETAIL_CASES:
            with self.subTest(pairs=pairs):
                self.assert_same_outcome(
                    SourceDetailQuerySerializer,
                    parse_source_detail_languages,
                    pairs,
                    compare,
                )


class EpubQueryParityTests(_ParityMixin):
    def test_every_case_matches_the_drf_serializer(self) -> None:
        def compare(parsed: Any, validated: dict[str, Any]) -> None:
            self.assertEqual(parsed, validated.get("volume"))

        for pairs in EPUB_CASES:
            with self.subTest(pairs=pairs):
                self.assert_same_outcome(
                    SourceEpubQuerySerializer,
                    parse_source_epub_volume,
                    pairs,
                    compare,
                )


class SourceQueryEndpointTests(TestCase):
    """The three routes answer an invalid query with the body the DRF serializer produced."""

    def setUp(self) -> None:
        self.novel = make_novel("Query Errors", "query-errors")
        self.source = NovelFromSource.objects.get(novel=self.novel)
        self.source.source_slug = "query-src"
        self.source.save(update_fields=["source_slug"])

    def _drf_response(self, serializer_class: type, pairs: Pairs) -> HttpResponse:
        drf = serializer_class(data=_query(pairs))
        drf.is_valid()
        return _drf_render(DrfValidationError(drf.errors))

    def _assert_same_error(self, response: Any, expected: HttpResponse) -> None:
        # Byte for byte: the client contract includes the key order of the error body.
        # ``response`` is the test client's response, which is not an ``HttpResponse`` subclass.
        self.assertEqual(response.status_code, expected.status_code)
        self.assertEqual(response["Content-Type"], expected["Content-Type"])
        self.assertEqual(response.content, expected.content)

    def test_source_detail_rejects_an_unsupported_language(self) -> None:
        url = reverse(
            "api:source_detail",
            kwargs={
                "novel_slug": self.novel.slug,
                "source_slug": self.source.source_slug,
            },
        )
        response = self.client.get(url, {"languages": "zz"})
        self._assert_same_error(
            response,
            self._drf_response(SourceDetailQuerySerializer, [("languages", "zz")]),
        )

    def test_chapters_by_source_rejects_a_bad_around(self) -> None:
        url = reverse(
            "api:novel_chapters_by_source",
            kwargs={
                "novel_slug": self.novel.slug,
                "source_slug": self.source.source_slug,
            },
        )
        response = self.client.get(url, {"around": "0"})
        self._assert_same_error(
            response,
            self._drf_response(NovelChaptersBySourceQuerySerializer, [("around", "0")]),
        )

    def test_epub_rejects_a_bad_volume(self) -> None:
        url = reverse(
            "api:download_source_epub",
            kwargs={
                "novel_slug": self.novel.slug,
                "source_slug": self.source.source_slug,
            },
        )
        response = self.client.get(url, {"volume": "abc"})
        self._assert_same_error(
            response,
            self._drf_response(SourceEpubQuerySerializer, [("volume", "abc")]),
        )
