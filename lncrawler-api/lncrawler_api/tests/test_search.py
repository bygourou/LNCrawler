from typing import Any

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from lncrawler_api.models import (
    AlternativeTitle,
    ExternalSource,
    Novel,
    NovelFromSource,
    Tag,
    TagAlias,
)
from lncrawler_api.models.sources_models import refresh_novel_adult
from lncrawler_api.services.novel_naming import refresh_naming
from lncrawler_api.tests.helpers import bare_novel, make_novel, make_source, payload
from lncrawler_api.utils.query_helpers import filter_genres


class FuzzyTitleSearchTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        make_novel(
            title="Bungou Stray Dogs",
            slug="bungou-stray-dogs",
            novel_path="b",
        )

    def _titles(self, query: str) -> list[str]:
        response = self.client.get(reverse("api:search_novels"), {"query": query})
        self.assertEqual(response.status_code, 200)
        return [n["suggested_source"]["title"] for n in payload(response)["results"]]

    def test_exact_title_matches(self) -> None:
        self.assertIn("Bungou Stray Dogs", self._titles("bungou stray dogs"))

    def test_near_miss_spelling_matches(self) -> None:
        self.assertIn("Bungou Stray Dogs", self._titles("bungo stray dogs"))


class HiddenAdultCountTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        clean = bare_novel("clean", "clean")
        adult = bare_novel("smutty", "smutty")
        make_source(
            clean,
            external=ExternalSource.objects.create(source_name="clean-src"),
            title="Clean Story",
            source_url="http://clean/1",
            language="en",
        )
        make_source(
            adult,
            external=ExternalSource.objects.create(source_name="adult-src"),
            title="Smutty Story",
            source_url="http://adult/1",
            language="en",
            is_adult=True,
        )
        refresh_novel_adult()

    def _search(self, **params: Any) -> Any:
        response = self.client.get(reverse("api:search_novels"), params)
        self.assertEqual(response.status_code, 200)
        return payload(response)

    def test_hide_counts_the_adult_matches_it_drops(self) -> None:
        data = self._search(adult="hide")
        self.assertEqual(data["count"], 1)
        self.assertEqual(
            [n["suggested_source"]["title"] for n in data["results"]], ["Clean Story"]
        )
        self.assertEqual(data["hidden_adult"], 1)

    def test_hidden_count_follows_the_other_filters(self) -> None:
        self.assertEqual(self._search(adult="hide", query="Clean")["hidden_adult"], 0)
        self.assertEqual(self._search(adult="hide", query="Story")["hidden_adult"], 1)

    def test_show_and_only_hide_nothing(self) -> None:
        self.assertEqual(self._search(adult="show")["hidden_adult"], 0)
        only = self._search(adult="only")
        self.assertEqual(only["hidden_adult"], 0)
        self.assertEqual(
            [n["suggested_source"]["title"] for n in only["results"]], ["Smutty Story"]
        )


class MultiTitleSearchTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        # Main title differs from the source title the reader searches for.
        novel_a = make_novel(title="Dövüş Zirvesi", slug="dovus", novel_path="dovus")
        NovelFromSource.objects.create(
            novel=novel_a,
            external_source=ExternalSource.objects.create(source_name="en-martial"),
            title="Martial Peak",
            source_url="http://martial/1",
            language="en",
        )
        novel_b = make_novel(
            title="Martial God", slug="martial-god", novel_path="martial-god"
        )
        NovelFromSource.objects.create(
            novel=novel_b,
            external_source=ExternalSource.objects.create(source_name="en-god"),
            title="Martial God",
            source_url="http://god/1",
            language="en",
        )
        make_novel(title="Celestial Peak", slug="celestial", novel_path="celestial")
        novel_d = make_novel(title="Le Roi", slug="le-roi", novel_path="le-roi")
        source_d = NovelFromSource.objects.create(
            novel=novel_d,
            external_source=ExternalSource.objects.create(source_name="fr-roi"),
            title="Le Roi",
            source_url="http://roi/1",
            language="fr",
        )
        source_d.alternative_titles.add(
            AlternativeTitle.objects.create(name="L'Épée du Roi")
        )

    def _titles(self, query: str) -> list[str]:
        response = self.client.get(
            reverse("api:search_novels"), {"query": query, "adult": "show"}
        )
        self.assertEqual(response.status_code, 200)
        return [n["suggested_source"]["title"] for n in payload(response)["results"]]

    def test_source_title_match_ranks_first(self) -> None:
        self.assertEqual(self._titles("martial peak")[0], "Dövüş Zirvesi")

    def test_source_title_typo_ranks_first(self) -> None:
        self.assertEqual(self._titles("Matial peak")[0], "Dövüş Zirvesi")

    def test_main_title_matches_without_accents(self) -> None:
        self.assertIn("Dövüş Zirvesi", self._titles("dovus zirvesi"))

    def test_alternative_title_matches_without_accents(self) -> None:
        self.assertIn("Le Roi", self._titles("epee du roi"))

    def test_alternative_title_typo_matches(self) -> None:
        self.assertIn("Le Roi", self._titles("l'epee du rio"))

    def test_wildcard_characters_in_query_are_literal(self) -> None:
        # "100%_x" can't be used here: its "100" word fuzzy-matches the title on purpose.
        # Unescaped, "%_" would LIKE-match every title, and "%" / "_" would too.
        make_novel(
            title="Chapter 100 X", slug="chapter-100-x", novel_path="chapter-100-x"
        )
        self.assertEqual(self._titles("%_"), [])
        self.assertEqual(self._titles("%"), [])
        self.assertEqual(self._titles("_"), [])

    def test_synopsis_only_match_comes_after_title_match(self) -> None:
        synopsis_novel = make_novel(
            title="Quiet Hall", slug="quiet-hall", novel_path="quiet-hall"
        )
        NovelFromSource.objects.create(
            novel=synopsis_novel,
            external_source=ExternalSource.objects.create(source_name="quiet-src"),
            title="Quiet Hall",
            source_url="http://quiet/1",
            language="en",
            synopsis="A tale of dragon riders over the sea.",
        )
        make_novel(
            title="Dragon Riders", slug="dragon-riders", novel_path="dragon-riders"
        )
        self.assertEqual(
            self._titles("dragon riders")[:2], ["Dragon Riders", "Quiet Hall"]
        )

    def test_text_query_with_last_updated_sort(self) -> None:
        novel = make_novel(
            title="Sorted Story", slug="sorted-story", novel_path="sorted-story"
        )
        NovelFromSource.objects.create(
            novel=novel,
            external_source=ExternalSource.objects.create(source_name="sorted-src"),
            title="Sorted Story",
            source_url="http://sorted/1",
            language="en",
        )
        response = self.client.get(
            reverse("api:search_novels"),
            {
                "query": "sorted story",
                "adult": "show",
                "sort_by": "last_updated",
                "sort_order": "desc",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [n["slug"] for n in payload(response)["results"]], ["sorted-story"]
        )

    def test_sort_breaks_ties_between_equal_title_matches(self) -> None:
        for slug, views in (("twin-a", 10), ("twin-b", 500)):
            novel = Novel.objects.create(
                slug=slug, novel_path=slug, rank_total_views=views
            )
            NovelFromSource.objects.create(
                novel=novel,
                external_source=ExternalSource.objects.create(source_name=slug),
                title="Twin Title",
                source_url=f"http://{slug}/1",
                language="en",
            )
            refresh_naming(novel)
        response = self.client.get(
            reverse("api:search_novels"),
            {
                "query": "twin title",
                "adult": "show",
                "sort_by": "popularity",
                "sort_order": "desc",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [n["slug"] for n in payload(response)["results"]][:2], ["twin-b", "twin-a"]
        )


class HiddenAdultDistinctCountTests(TestCase):
    """Counts with tag and language filters: a novel with several matching sources counts once."""

    def setUp(self) -> None:
        cache.clear()
        action = Tag.objects.create(name="Action")
        for title, slug, is_adult in (
            ("Clean Dup", "clean-dup", False),
            ("Adult Dup", "adult-dup", True),
        ):
            novel = make_novel(title=title, slug=slug, novel_path=slug)
            for index in range(2):
                source = make_source(
                    novel,
                    external=ExternalSource.objects.create(
                        source_name=f"{slug}-{index}"
                    ),
                    source_url=f"http://{slug}/{index}",
                    is_adult=is_adult,
                )
                source.tags.add(action)
        refresh_novel_adult()

    def _data(self, **params: Any) -> Any:
        response = self.client.get(reverse("api:search_novels"), params)
        self.assertEqual(response.status_code, 200)
        return payload(response)

    def test_tag_filter_counts_each_novel_once(self) -> None:
        self.assertEqual(self._data(adult="show", tag="Action")["count"], 2)
        only = self._data(adult="only", tag="Action")
        self.assertEqual((only["count"], only["hidden_adult"]), (1, 0))
        hide = self._data(adult="hide", tag="Action")
        self.assertEqual((hide["count"], hide["hidden_adult"]), (1, 1))
        self.assertEqual(
            [n["suggested_source"]["title"] for n in hide["results"]], ["Clean Dup"]
        )

    def test_language_filter_counts_each_novel_once(self) -> None:
        self.assertEqual(self._data(adult="show", languages="en")["count"], 2)
        only = self._data(adult="only", languages="en")
        self.assertEqual((only["count"], only["hidden_adult"]), (1, 0))
        hide = self._data(adult="hide", languages="en")
        self.assertEqual((hide["count"], hide["hidden_adult"]), (1, 1))

    def test_tag_and_language_filters_together(self) -> None:
        hide = self._data(adult="hide", tag="Action", languages="en")
        self.assertEqual((hide["count"], hide["hidden_adult"]), (1, 1))
        self.assertEqual(hide["total_pages"], 1)
        show = self._data(adult="show", tag="Action", languages="en")
        self.assertEqual((show["count"], show["hidden_adult"]), (2, 0))


class GenreFilterTests(TestCase):
    """The ``genre`` search filter, and the decision that a chapter ``number`` is not a filter."""

    def setUp(self) -> None:
        cache.clear()
        self.fantasy = Tag.objects.create(name="Fantasy", is_genre=True)
        self.isekai = Tag.objects.create(name="Isekai", is_genre=True)
        self.fantasy_source = make_source(
            make_novel(
                title="Fantasy Story", slug="fantasy-story", novel_path="fantasy-story"
            )
        )
        self.isekai_source = make_source(
            make_novel(
                title="Isekai Story", slug="isekai-story", novel_path="isekai-story"
            )
        )
        make_source(
            make_novel(
                title="Plain Story", slug="plain-story", novel_path="plain-story"
            )
        )
        self.fantasy_source.tags.add(self.fantasy)
        self.fantasy_source.genres.add(self.fantasy)
        self.isekai_source.tags.add(self.isekai)
        self.isekai_source.genres.add(self.isekai)

    def _data(self, **params: Any) -> Any:
        response = self.client.get(reverse("api:search_novels"), params)
        self.assertEqual(response.status_code, 200)
        return payload(response)

    def _titles(self, **params: Any) -> list[str]:
        return sorted(
            n["suggested_source"]["title"] for n in self._data(**params)["results"]
        )

    def test_one_genre_returns_only_its_novels(self) -> None:
        self.assertEqual(self._titles(genre="Fantasy"), ["Fantasy Story"])

    def test_empty_autocomplete_query_returns_an_empty_list(self) -> None:
        response = self.client.get(
            reverse("api:autocomplete_suggestion"), {"type": "tag", "query": ""}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response), [])

    def test_genre_autocomplete_offers_only_flagged_tags(self) -> None:
        Tag.objects.create(
            name="Fantasy Tales"
        )  # matching name, but not flagged a genre
        response = self.client.get(
            reverse("api:autocomplete_suggestion"),
            {"type": "genre", "query": "fantasy"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual([s["name"] for s in payload(response)], ["Fantasy"])

    def test_several_genres_intersect(self) -> None:
        # One chained filter per value: a novel must carry every requested genre,
        # so only the source with both matches (a union would return both stories).
        self.fantasy_source.tags.add(self.isekai)
        self.fantasy_source.genres.add(self.isekai)
        self.assertEqual(self._titles(genre=["Fantasy", "Isekai"]), ["Fantasy Story"])

    def test_genre_autocomplete_alias_branch_only_offers_genre_tags(self) -> None:
        # Aliases of a flagged tag surface it; aliases of a plain tag do not.
        TagAlias.objects.create(name="Fantasia", tag=self.fantasy)
        dragons = Tag.objects.create(name="Dragons")
        TagAlias.objects.create(name="Wyverns", tag=dragons)

        genre_alias = self.client.get(
            reverse("api:autocomplete_suggestion"),
            {"type": "genre", "query": "fantasia"},
        )
        self.assertEqual(genre_alias.status_code, 200)
        self.assertEqual([s["name"] for s in payload(genre_alias)], ["Fantasy"])
        self.assertEqual(payload(genre_alias)[0].get("alias"), "Fantasia")

        plain_alias = self.client.get(
            reverse("api:autocomplete_suggestion"), {"type": "genre", "query": "wyvern"}
        )
        self.assertEqual(plain_alias.status_code, 200)
        self.assertEqual(payload(plain_alias), [])

    def test_genres_intersect_across_the_sources_of_one_novel(self) -> None:
        # Pinned chained-filter semantics: source1 carries Fantasy, source2 of
        # the same novel carries Isekai, and ?genre=Fantasy&genre=Isekai matches.
        second = make_source(self.fantasy_source.novel)
        second.tags.add(self.isekai)
        second.genres.add(self.isekai)

        self.assertEqual(self._titles(genre=["Fantasy", "Isekai"]), ["Fantasy Story"])

    def test_a_non_genre_tag_name_still_matches_as_genre(self) -> None:
        # Pinned decision: `is_genre` is not re-checked by the genre filter, so
        # a plain tag name given as ?genre= still matches its novels.
        dragons = Tag.objects.create(name="Dragons")
        self.fantasy_source.tags.add(dragons)

        self.assertEqual(self._titles(genre="Dragons"), ["Fantasy Story"])

    def test_genre_names_are_case_insensitive_and_ids_are_not_accepted(self) -> None:
        self.assertEqual(self._titles(genre="fantasy"), ["Fantasy Story"])
        # An id is just a name no tag bears: it resolves to nothing and matches nothing.
        self.assertEqual(self._titles(genre=str(self.isekai.pk)), [])

    def test_an_unknown_genre_matches_nothing_without_an_error(self) -> None:
        data = self._data(genre="No Such Genre")
        self.assertEqual(data["count"], 0)
        self.assertEqual(data["results"], [])

    def test_a_non_ascii_digit_is_a_name_not_an_id(self) -> None:
        # "²".isdigit() is true but int("²") raises: reading such a value as a primary key
        # turned an unauthenticated query string into a 500.
        self.assertEqual(self._data(genre="\u00b2")["count"], 0)

    def test_a_blank_genre_matches_nothing(self) -> None:
        # A blank value is a value like any other, as it is for `tag`: it resolves to no
        # genre and matches nothing rather than meaning "no genre filter".
        for blank in ("", " "):
            data = self._data(genre=blank)
            self.assertEqual(data["count"], 0, repr(blank))
            self.assertEqual(data["results"], [], repr(blank))

    def test_a_none_genre_element_matches_nothing(self) -> None:
        # A None element is a blank value (the pre-batching guard was
        # ``value and value.strip()``): it must match nothing, not raise.
        values: list[Any] = ["Fantasy", None]
        self.assertEqual(list(filter_genres(Novel.objects.all(), values)), [])

    def test_a_novel_with_two_sources_of_the_genre_counts_once(self) -> None:
        second = make_source(self.fantasy_source.novel)
        second.tags.add(self.fantasy)
        second.genres.add(self.fantasy)

        self.assertEqual(self._data(genre="Fantasy")["count"], 1)

    def test_number_is_not_a_search_filter(self) -> None:
        # Chapter numbers are display data, not searchable. A stray
        # ``number`` in the query string must change nothing, so nobody re-adds it as a filter.
        baseline = self._data()
        self.assertEqual(baseline["count"], 3)
        for params in ({"number": "1"}, {"chapter_number": "2"}, {"number": "1.5"}):
            with_number = self._data(**params)
            self.assertEqual(with_number["count"], baseline["count"])
            self.assertEqual(
                [n["slug"] for n in with_number["results"]],
                [n["slug"] for n in baseline["results"]],
            )


class SearchQueryValidationTests(TestCase):
    """Invalid search/autocomplete query values are a 400, never silently defaulted."""

    def test_invalid_search_params_are_400(self) -> None:
        for params in (
            {"sort_by": "bogus"},
            {"sort_order": "sideways"},
            {"min_rating": "abc"},
            {"min_rating": "99"},
            {"status": "Bogus"},
            {"adult": "maybe"},
            {"languages": "xx"},
            {"language": "xx"},
        ):
            response = self.client.get(reverse("api:search_novels"), params)
            self.assertEqual(response.status_code, 400, params)

    def test_invalid_autocomplete_params_are_400(self) -> None:
        cases: list[dict[str, str]] = [
            {"type": "bogus", "query": "x"},
            {"query": "x"},
            {"type": "tag", "query": "x", "limit": "abc"},
            {"type": "tag", "query": "x", "limit": "51"},
            {"type": "tag", "query": "x", "limit": "0"},
        ]
        for params in cases:
            response = self.client.get(reverse("api:autocomplete_suggestion"), params)
            self.assertEqual(response.status_code, 400, params)


class NovelsPaginationEnvelopeTests(TestCase):
    """The shared envelope on the novels list and the search, with their extras."""

    def setUp(self) -> None:
        cache.clear()
        for index in range(3):
            make_novel(
                title=f"Env Story {index}",
                slug=f"env-{index}",
                novel_path=f"env-{index}",
            )

    def test_list_envelope_keys(self) -> None:
        response = self.client.get(reverse("api:list_novels"))
        self.assertEqual(response.status_code, 200)
        data = payload(response)
        self.assertEqual(
            set(data), {"count", "next", "previous", "total_pages", "results"}
        )
        self.assertEqual((data["count"], data["total_pages"]), (3, 1))
        self.assertEqual(len(data["results"]), 3)

    def test_search_envelope_keys_and_extras(self) -> None:
        response = self.client.get(reverse("api:search_novels"), {"query": "Env"})
        self.assertEqual(response.status_code, 200)
        data = payload(response)
        self.assertEqual(
            set(data),
            {
                "count",
                "next",
                "previous",
                "total_pages",
                "results",
                "hidden_adult",
                "filters",
            },
        )
        self.assertEqual(data["hidden_adult"], 0)
        self.assertEqual(
            data["filters"]["statuses"],
            ["Ongoing", "Completed", "Unknown", "On Hiatus", "Cancelled"],
        )

    def test_bad_page_size_is_400_with_a_field_error(self) -> None:
        for name in ("api:list_novels", "api:search_novels"):
            with self.subTest(endpoint=name):
                response = self.client.get(reverse(name), {"page_size": "51"})
                self.assertEqual(response.status_code, 400)
                self.assertIn("page_size", payload(response)["errors"])

    def test_page_past_the_last_is_404(self) -> None:
        for name in ("api:list_novels", "api:search_novels"):
            with self.subTest(endpoint=name):
                response = self.client.get(
                    reverse(name), {"page": "2", "page_size": "20"}
                )
                self.assertEqual(response.status_code, 404)
