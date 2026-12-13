"""Tests for the server-rendered SEO pages (structured data + language)."""

import json
import re
from typing import Any

from django.urls import reverse

from lncrawler_api.models import AlternativeTitle, Chapter, NovelFromSource, Tag
from lncrawler_api.tests.helpers import LanguageAwareSourceTestCase


def _ld(response: Any) -> Any:
    html = response.content.decode()
    start = html.index('application/ld+json">') + len('application/ld+json">')
    return json.loads(html[start : html.index("</script>", start)])


class SeoNovelJsonLdTests(LanguageAwareSourceTestCase):
    def setUp(self) -> None:
        super().setUp()
        # Slugs must be distinct within a novel (unique per novel constraint).
        self.en_source.source_slug = "src-en"
        self.en_source.save(update_fields=["source_slug"])
        self.fr_source.source_slug = "src-fr"
        self.fr_source.save(update_fields=["source_slug"])
        # The canonical source (English, the naming language) drives the Book node.
        self.en_source.refresh_from_db()
        self.en_source.novelupdates_url = (
            "https://www.novelupdates.com/series/bilingue/"
        )
        self.en_source.original_publisher = "Example Publisher"
        self.en_source.save()
        self.en_source.alternative_titles.add(
            AlternativeTitle.objects.create(name="バイリンガル")
        )

    def _book(self, response: Any) -> tuple[Any, Any]:
        blocks = _ld(response)
        return blocks, next(b for b in blocks if b.get("@type") == "Book")

    def test_novel_emits_entity_grounding(self) -> None:
        response = self.client.get(reverse("seo_novel", args=[self.novel.slug]))
        self.assertEqual(response.status_code, 200)
        blocks, book = self._book(response)

        org = next(b for b in blocks if b.get("@type") == "Organization")
        self.assertEqual(org["sameAs"], ["https://github.com/jere344/LNCrawler"])
        self.assertEqual(
            book["sameAs"], "https://www.novelupdates.com/series/bilingue/"
        )
        self.assertIn("バイリンガル", book["alternateName"])
        self.assertEqual(book["publisher"]["name"], "Example Publisher")
        self.assertEqual(book["inLanguage"], ["en", "fr"])

    def test_html_lang_and_about_block_follow_primary_source(self) -> None:
        html = self.client.get(
            reverse("seo_novel", args=[self.novel.slug])
        ).content.decode()
        self.assertIn('lang="en"', html)
        self.assertIn("About English", html)
        self.assertIn("en, fr", html)

    def test_inlanguage_falls_back_when_sources_have_no_language(self) -> None:
        NovelFromSource.objects.filter(novel=self.novel).update(language="")
        response = self.client.get(reverse("seo_novel", args=[self.novel.slug]))
        _, book = self._book(response)
        self.assertEqual(book["inLanguage"], "en")


class SeoJsonLdGenreTests(LanguageAwareSourceTestCase):
    """JSON-LD ``genre``: the source's ``is_genre`` tags when it has any, else its tags."""

    def setUp(self) -> None:
        super().setUp()
        self.en_source.source_slug = "src-en"
        self.en_source.save(update_fields=["source_slug"])
        self.en_source.tags.add(Tag.objects.create(name="Weak to Strong"))

    def _page(self, source_slug: str | None = None) -> Any:
        if source_slug is None:
            url = reverse("seo_novel", args=[self.novel.slug])
        else:
            url = reverse("seo_source", args=[self.novel.slug, source_slug])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response

    def _book_for(self, source_slug: str | None = None) -> tuple[Any, Any]:
        blocks = _ld(self._page(source_slug))
        return blocks, next(b for b in blocks if b.get("@type") == "Book")

    def test_is_genre_tags_win_over_plain_tags(self) -> None:
        # Inserted out of order: the JSON-LD list is name-sorted, not insertion order.
        for name in ("Isekai", "Fantasy"):
            tag = Tag.objects.create(name=name, is_genre=True)
            self.en_source.tags.add(tag)
            self.en_source.genres.add(tag)

        response = self._page()
        blocks = _ld(response)
        book = next(b for b in blocks if b.get("@type") == "Book")

        self.assertEqual(book["genre"], ["Fantasy", "Isekai"])
        self.assertNotIn("Weak to Strong", book["genre"])
        self.assertEqual(blocks[0]["@context"], "https://schema.org")
        # The tag still reaches the page's keywords: the genre list replaced it in
        # ``genre`` only, so folding ``tags`` into ``_book_genres`` would empty them.
        match = re.search(
            r'<meta name="keywords" content="([^"]*)"', response.content.decode()
        )
        assert match is not None
        keywords = match.group(1)
        self.assertIn("Weak to Strong", keywords.split(", "))

    def test_genre_list_and_tag_fallback_are_both_cut_at_fifteen(self) -> None:
        for index in range(16):
            tag = Tag.objects.create(name=f"Mapped {index:02d}", is_genre=True)
            self.en_source.tags.add(tag)
            self.en_source.genres.add(tag)
        _, book = self._book_for()
        self.assertEqual(len(book["genre"]), 15)  # the is_genre branch

        Tag.objects.filter(is_genre=True).update(is_genre=False)
        # setUp already added one tag, so this is 16 and the cut applies here too.
        for index in range(15):
            self.en_source.tags.add(Tag.objects.create(name=f"Fallback {index:02d}"))
        _, book = self._book_for()
        self.assertEqual(len(book["genre"]), 15)  # the tag branch

    def test_tags_are_the_fallback_while_no_tag_is_flagged_a_genre(self) -> None:
        blocks, book = self._book_for()

        self.assertEqual(book["genre"], ["Weak to Strong"])
        self.assertEqual(blocks[0]["@context"], "https://schema.org")

    def test_source_page_uses_the_same_rule(self) -> None:
        _, fallback = self._book_for("src-en")
        self.assertEqual(fallback["genre"], ["Weak to Strong"])

        tag = Tag.objects.create(name="Fantasy", is_genre=True)
        self.en_source.tags.add(tag)
        self.en_source.genres.add(tag)
        _, with_genre = self._book_for("src-en")
        self.assertEqual(with_genre["genre"], ["Fantasy"])

    def test_genre_is_omitted_when_there_is_neither_genre_nor_tag(self) -> None:
        self.en_source.tags.clear()

        _, book = self._book_for()

        self.assertNotIn("genre", book)
        self.assertEqual(book["@type"], "Book")


class SeoChapterListDeadLinkTests(LanguageAwareSourceTestCase):
    def test_chapter_without_content_is_listed_but_not_linked(self) -> None:
        self.en_source.source_slug = "src"
        self.en_source.save()
        Chapter.objects.create(
            novel_from_source=self.en_source,
            chapter_id=1,
            title="Live",
            has_content=True,
        )
        Chapter.objects.create(
            novel_from_source=self.en_source,
            chapter_id=2,
            title="Dead",
            has_content=False,
        )

        html = self.client.get(
            reverse("seo_chapterlist", args=[self.novel.slug, "src"])
        ).content.decode()

        self.assertIn("/chapter/1/", html)
        self.assertNotIn("/chapter/2/", html)
        self.assertIn("Dead", html)
