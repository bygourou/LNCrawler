"""The v2 compatibility adapter: crawler objects → a v3 `Record`.

The adapter is what lets the ~700 v2 sources run unchanged on the v3 contract, so these tests
pin the mapping field by field, then run it on real data: a real source
(`witchculttranslation`) parsing a captured page. The mapping of a v2 `meta.json` file
was deleted with the API-side v2 importer, so it is not tested here
any more; the crawler adapter itself stays.

What is deliberately *not* here: `word_count`/`fingerprint`/`norm_length` (filled by the
backfill for a chapter whose body was counted and hashed) and the URL-based legacy matching of
the importer.
"""

import gzip
import json
import os
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, cast

from django.test import SimpleTestCase

from lncrawler_api.utils.crawler_path import CRAWLER_DIR, ensure_crawler_on_path

ensure_crawler_on_path()
from lncrawl.core.keys import chapter_key as default_chapter_key
from lncrawl.core.record import Record
from lncrawl.legacy_v2 import adapter
from lncrawl.models import Chapter, Novel, NovelStatus, Volume

DATA = Path(__file__).with_name("data")
STATION = "https://example.test/novel/the-storm"


def novel(**overrides: Any) -> Novel:
    fields: dict[str, Any] = {"url": STATION, "title": "The Storm"}
    fields.update(overrides)
    return Novel(**fields)


def one(**overrides: Any) -> Record:
    """The record of a novel holding one chapter, with ``overrides`` over the chapter."""
    fields: dict[str, Any] = {
        "id": 1,
        "url": STATION + "/chapter-1",
        "title": "Chapter 1: The Storm",
        "volume": 1,
    }
    fields.update(overrides)
    return adapter.record_from_novel(
        novel(
            chapters=[Chapter(**fields)],
            volumes=[Volume(id=1, title="Volume 1")],
            authors=["A. Writer"],
            language="en",
            status=NovelStatus.ongoing,
        ),
        source_key="example.test",
    )


def crawler(**overrides: Any) -> Any:
    """A crawler-shaped object, as `novel_from_crawler` reads it (the v2 attribute names)."""
    fields: dict[str, Any] = {
        "novel_url": STATION,
        "novel_title": "The Storm",
        "novel_author": "A. Writer, B. Writer",
        "novel_cover": None,
        "novel_synopsis": "",
        "language": "en",
        "novel_tags": ["Action"],
        "genres": [],
        "tags": [],
        "alternative_titles": [],
        "editors": [],
        "translators": [],
        "novelupdates_url": None,
        "novel_edition": "",
        "original_publisher": None,
        "english_publisher": None,
        "is_rtl": False,
        "has_manga": False,
        "has_mtl": False,
        "is_adult": False,
        "status": NovelStatus.ongoing,
        "volumes": [{"id": 1, "title": "Volume 1"}],
        "chapters": [
            {"id": 1, "url": STATION + "/chapter-1", "title": "Chapter 1", "volume": 1}
        ],
        "version": 3,
        "key": "example.test",
        "chapter_key": default_chapter_key,
        "rate_limited": False,
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


class StatusMappingTests(SimpleTestCase):
    def test_every_crawler_status_becomes_a_database_value(self) -> None:
        expected = {
            NovelStatus.ongoing: "Ongoing",
            NovelStatus.completed: "Completed",
            NovelStatus.unknown: "Unknown",
            NovelStatus.cancelled: "Cancelled",
            # The crawler's own value is not a STATUS_CHOICES value.
            NovelStatus.hiatus: "On Hiatus",
        }
        for status, value in expected.items():
            with self.subTest(status=status):
                record = adapter.record_from_novel(
                    novel(status=status), source_key="example.test"
                )
                self.assertEqual(record.novel.translation_status, value)
                self.assertIsNone(record.novel.original_status)

    def test_the_stored_meta_spelling_is_mapped_too(self) -> None:
        # A v2 meta.json holds the enum's *value* ("Hiatus"), not the member.
        for spelling, value in (
            ("Hiatus", "On Hiatus"),
            ("Ongoing", "Ongoing"),
            ("Unknown", "Unknown"),
            ("On Hiatus", "On Hiatus"),
        ):
            with self.subTest(spelling=spelling):
                record = adapter.record_from_novel(
                    novel(status=spelling), source_key="x.test"
                )
                self.assertEqual(record.novel.translation_status, value)

    def test_a_source_that_says_nothing_reports_nothing(self) -> None:
        for status in (None, "", "no idea"):
            with self.subTest(status=status):
                record = adapter.record_from_novel(
                    novel(status=status), source_key="x.test"
                )
                self.assertIsNone(record.novel.translation_status)


class DateMappingTests(SimpleTestCase):
    def test_a_chapter_publication_time_is_parsed_and_aware(self) -> None:
        for text in ("2023-05-01T10:30:00Z", "2023-05-01T10:30:00+02:00", "2023-05-01"):
            with self.subTest(text=text):
                published = one(published_at=text).chapters[0].published_at
                self.assertIsNotNone(published)
                assert published is not None
                self.assertIsNotNone(published.tzinfo)
                self.assertEqual(
                    (published.year, published.month, published.day), (2023, 5, 1)
                )

    def test_a_volume_release_date_is_parsed(self) -> None:
        record = adapter.record_from_novel(
            novel(volumes=[Volume(id=1, release_date="2023年5月1日")]),
            source_key="x.test",
        )
        self.assertEqual(str(record.volumes[0].release_date), "2023-05-01")

    def test_an_unreadable_date_stays_empty(self) -> None:
        # '01/05/2023' is ambiguous (day-first or month-first); a wrong date is worse than none.
        for text in ("01/05/2023", "soon", "", None):
            with self.subTest(text=text):
                record = one(published_at=text)
                self.assertIsNone(record.chapters[0].published_at)

    def test_the_year_is_read_when_the_source_sets_one(self) -> None:
        self.assertEqual(
            adapter.record_from_novel(novel(year=2021), source_key="x.test").novel.year,
            2021,
        )
        self.assertEqual(
            adapter.record_from_novel(
                novel(year="Published 2019"), source_key="x.test"
            ).novel.year,
            2019,
        )
        self.assertIsNone(
            adapter.record_from_novel(novel(), source_key="x.test").novel.year
        )


class GenreTagSplitTests(SimpleTestCase):
    def test_a_source_that_sets_both_keeps_them_apart(self) -> None:
        # `format_novel` merges genres + tags into `novel_tags`; the split is the source's own.
        record = adapter.record_from_novel(
            novel(
                genres=["Fantasy"],
                tags=["Weak to Strong"],
                novel_tags=["Fantasy", "Weak to Strong", "Magic"],
            ),
            source_key="x.test",
        )
        self.assertEqual(record.novel.genres, ["Fantasy"])
        self.assertEqual(record.novel.tags, ["Weak to Strong", "Magic"])

    def test_a_source_with_genres_only_keeps_the_rest_as_tags(self) -> None:
        record = adapter.record_from_novel(
            novel(genres=["Fantasy"], novel_tags=["Fantasy", "Magic"]),
            source_key="x.test",
        )
        self.assertEqual(record.novel.genres, ["Fantasy"])
        self.assertEqual(record.novel.tags, ["Magic"])

    def test_a_merged_tag_list_stays_tags(self) -> None:
        record = adapter.record_from_novel(
            novel(novel_tags=["Action", "Fantasy"]), source_key="x.test"
        )
        self.assertEqual(record.novel.genres, [])
        self.assertEqual(record.novel.tags, ["Action", "Fantasy"])

    def test_a_comma_separated_string_is_split(self) -> None:
        # One dev novel stored its tags as one string (novlove).
        record = adapter.record_from_novel(
            novel(novel_tags="Action, Magic"), source_key="x.test"
        )
        self.assertEqual(record.novel.tags, ["Action", "Magic"])

    def test_duplicates_are_dropped(self) -> None:
        record = adapter.record_from_novel(
            novel(genres=["Fantasy", "Fantasy"], tags=["Magic", "Magic"]),
            source_key="x.test",
        )
        self.assertEqual(record.novel.genres, ["Fantasy"])
        self.assertEqual(record.novel.tags, ["Magic"])


class TranslationTypeTests(SimpleTestCase):
    def test_the_sites_own_label_makes_the_novel_mtl(self) -> None:
        # `readnovel_eu`, `truyenyy` and `baobeitranslation6` set `has_mtl` per novel.
        record = adapter.record_from_novel(novel(has_mtl=True), source_key="x.test")
        self.assertEqual(record.novel.translation_type, "mtl")

    def test_a_disclosure_in_the_synopsis_makes_it_mtl(self) -> None:
        # The other route: the disclosure regex on the novel's own blurb.
        for synopsis in (
            "This will be an MTL after chapter 100.",
            "This is an edited MTL.",
        ):
            with self.subTest(synopsis=synopsis):
                record = adapter.record_from_novel(
                    novel(synopsis=synopsis), source_key="x.test"
                )
                self.assertEqual(record.novel.translation_type, "mtl")

    def test_a_denial_or_a_comparison_is_not_a_disclosure(self) -> None:
        for synopsis in (
            "Better than MTL, this one is hand-translated.",
            "No MTL here.",
        ):
            with self.subTest(synopsis=synopsis):
                record = adapter.record_from_novel(
                    novel(synopsis=synopsis), source_key="x.test"
                )
                self.assertEqual(record.novel.translation_type, "unknown")

    def test_a_synopsis_that_merely_mentions_mtl_is_not_a_disclosure(self) -> None:
        # `translation_type = 'mtl'` is the deletion predicate, and only
        # the disclosure regex authorises it (no bare acronym, no CJK/Vietnamese/French phrases): a
        # novel that talks about MTL without saying it *is* one must not be purged. Calls the
        # adapter's own helper: the mapping is what this pins, not a re-implementation.
        for synopsis in (
            "The previous translator dropped it; read the MTL on Wuxiaworld before chapter 50.",
            "This MTL is better than the official one.",
            "Machine-translated? No, hand-translated. We mention MTL only to deny it.",
            "MTL version, chapters are unedited.",
            "Bản dịch này là dịch máy.",  # the claim in another language: a flag
        ):
            with self.subTest(synopsis=synopsis):
                self.assertEqual(
                    adapter._translation_type(cast(Any, {"synopsis": synopsis})),
                    "unknown",
                )
                record = adapter.record_from_novel(
                    novel(synopsis=synopsis), source_key="x.test"
                )
                self.assertEqual(record.novel.translation_type, "unknown")

    def test_nothing_said_stays_unknown(self) -> None:
        record = adapter.record_from_novel(
            novel(has_mtl=False, synopsis="A boy finds a lantern."), source_key="x.test"
        )
        self.assertEqual(record.novel.translation_type, "unknown")


class ChapterMappingTests(SimpleTestCase):
    def test_the_key_comes_from_the_default_builder(self) -> None:
        record = one(url=STATION + "/chapter-1/?b=2&utm_source=x&a=1#top")
        self.assertEqual(record.chapters[0].key, "/novel/the-storm/chapter-1?a=1&b=2")

    def test_the_number_is_parsed_from_the_title(self) -> None:
        record = one(title="Chapter 12.5: A Darker Sky")
        self.assertEqual(record.chapters[0].number, Decimal("12.5"))
        self.assertEqual(record.chapters[0].number_source, "parsed")

    def test_an_unparsable_title_has_no_number(self) -> None:
        record = one(title="Here be dragons")
        self.assertIsNone(record.chapters[0].number)
        self.assertEqual(record.chapters[0].number_source, "none")

    def test_the_kind_defaults_to_main(self) -> None:
        # The parser's own kind is the structural upgrade's; a v2 source has none.
        record = one(title="Prologue: The Beginning")
        self.assertEqual(record.chapters[0].kind, "main")
        self.assertEqual(record.chapters[0].number_source, "none")

    def test_a_kind_the_source_sets_is_kept(self) -> None:
        self.assertEqual(one(kind="side").chapters[0].kind, "side")
        # An unknown word must not reach the schema.
        self.assertEqual(one(kind="interlude").chapters[0].kind, "main")

    def test_volume_zero_means_no_volume(self) -> None:
        # `format_chapters` writes 0 for "this chapter has no volume".
        self.assertIsNone(one(volume=0).chapters[0].volume)
        self.assertEqual(one(volume=2).chapters[0].volume, 2)

    def test_a_locked_chapter_is_flagged(self) -> None:
        self.assertTrue(one(locked=True).chapters[0].locked)
        self.assertFalse(one().chapters[0].locked)

    def test_a_fingerprint_pair_is_copied_whole_or_not_at_all(self) -> None:
        record = one(fingerprint=123, norm_length=250)
        chapter = record.chapters[0]
        self.assertEqual((chapter.fingerprint, chapter.norm_length), (123, 250))
        half = one(fingerprint=123)
        self.assertEqual(
            (half.chapters[0].fingerprint, half.chapters[0].norm_length), (None, None)
        )

    def test_a_word_count_is_copied_when_the_crawler_counted_it(self) -> None:
        self.assertEqual(one(word_count=1200).chapters[0].word_count, 1200)
        self.assertIsNone(one(word_count=-1).chapters[0].word_count)


class CrawlerAdaptationTests(SimpleTestCase):
    def test_the_novel_fields_come_from_the_crawler(self) -> None:
        record = adapter.adapt_crawler(crawler())
        self.assertEqual(record.novel.title, "The Storm")
        self.assertEqual(record.novel.authors, ["A. Writer", "B. Writer"])
        self.assertEqual(record.novel.language, "en")
        self.assertEqual(record.novel.source_key, "example.test")
        self.assertEqual(record.novel.source_version, 3)
        self.assertEqual(record.novel.translation_status, "Ongoing")

    def test_a_dict_chapter_is_accepted(self) -> None:
        # Some sources append plain dicts (truyenyy, witchculttranslation), not `Chapter`s.
        record = adapter.adapt_crawler(crawler())
        self.assertEqual(record.chapters[0].key, "/novel/the-storm/chapter-1")

    def test_the_crawlers_key_builder_wins(self) -> None:
        def builder(url: str) -> str:
            return "site-id:" + url.rsplit("/", 1)[-1]

        record = adapter.adapt_crawler(crawler(chapter_key=builder))
        self.assertEqual(record.chapters[0].key, "site-id:chapter-1")

    def test_without_a_registry_key_the_url_host_is_used(self) -> None:
        record = adapter.adapt_crawler(crawler(key=""))
        self.assertEqual(record.novel.source_key, "example.test")

    def test_the_crawl_flags_are_carried(self) -> None:
        record = adapter.adapt_crawler(crawler(rate_limited=True), completed=True)
        self.assertTrue(record.crawl.rate_limited)
        self.assertTrue(record.crawl.completed)
        quiet = adapter.adapt_crawler(crawler())
        self.assertFalse(quiet.crawl.rate_limited)
        self.assertFalse(quiet.crawl.completed)

    def test_the_edition_and_editors_are_fields_since_d22(self) -> None:
        record = adapter.adapt_crawler(
            crawler(
                novel_edition="Light Novel",
                editors=["E. Ditor", "F. Ditor"],
                translators=["T. Lator"],
            )
        )
        self.assertEqual(record.novel.edition, "Light Novel")
        self.assertEqual(record.novel.editors, ["E. Ditor", "F. Ditor"])
        self.assertEqual(record.novel.groups, ["T. Lator"])
        self.assertEqual(record.novel.work_type, "unknown")

    def test_a_source_that_states_no_edition_leaves_it_empty(self) -> None:
        # 131 sources set `novel_edition`, 33 `editors`; the rest must not invent one.
        for edition in (None, "", "   "):
            with self.subTest(edition=edition):
                record = adapter.adapt_crawler(
                    crawler(novel_edition=edition, editors=[])
                )
                self.assertEqual(record.novel.edition, "")
                self.assertEqual(record.novel.editors, [])

    def test_an_adult_novel_is_r18(self) -> None:
        self.assertEqual(
            adapter.adapt_crawler(crawler(is_adult=True)).novel.age_rating, "r18"
        )
        self.assertIsNone(adapter.adapt_crawler(crawler()).novel.age_rating)

    def test_missing_fields_stay_empty(self) -> None:
        record = adapter.adapt_crawler(
            crawler(
                novel_cover=None,
                novel_synopsis="",
                novel_tags=[],
                language="",
                status=None,
                alternative_titles=[],
                novelupdates_url=None,
                original_publisher=None,
                english_publisher=None,
                volumes=[],
                chapters=[],
            )
        )
        self.assertIsNone(record.novel.synopsis)
        self.assertIsNone(record.novel.cover_url)
        self.assertIsNone(record.novel.language)
        # A v2 crawl always states a status; `novel_from_crawler` writes 'Unknown' for none.
        self.assertEqual(record.novel.translation_status, "Unknown")
        self.assertEqual(record.novel.alternative_titles, [])
        self.assertEqual(record.novel.edition, "")
        self.assertEqual(record.novel.editors, [])
        self.assertEqual(record.volumes, [])
        self.assertEqual(record.chapters, [])

    def test_the_record_round_trips_through_json(self) -> None:
        # `model_dump_json` is the only writer of meta.json.
        record = adapter.adapt_crawler(crawler())
        restored = Record.model_validate(json.loads(record.model_dump_json()))
        self.assertEqual(restored, record)


class RealSourceTests(SimpleTestCase):
    module: ClassVar[Any]
    html: ClassVar[bytes]
    """One real source, end to end: its own parser over a captured page, then the adapter.

    The page is the site's table of contents (`witchculttranslation`, one request, no
    template), captured on 2026-12-11 next to this test, gzipped. `get_soup` is the only fake
    part: the parsing, the table-of-contents walk and the adapter are the real code.
    """

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        import importlib.util

        path = os.path.join(CRAWLER_DIR, "sources/en/w/witchculttranslation.py")
        spec = importlib.util.spec_from_file_location("test_witchculttranslation", path)
        assert spec is not None
        cls.module = importlib.util.module_from_spec(spec)
        loader = spec.loader
        assert loader is not None
        loader.exec_module(cls.module)
        with gzip.open(DATA / "witchculttranslation_toc.html.gz") as handle:
            cls.html = handle.read()

    def make_crawler(self) -> Any:
        crawler = self.module.WitchCultTranslationsCrawler()
        self.addCleanup(crawler.close)
        crawler.novel_url = self.module.TOC_URL
        # The source reads its TOC page; serve the capture for any request.
        crawler.get_soup = lambda url, **kwargs: crawler.make_soup(self.html)
        return crawler

    def test_a_real_source_produces_a_valid_record(self) -> None:
        crawler = self.make_crawler()
        crawler.read_novel_info()
        self.assertGreater(len(crawler.chapters), 400)

        record = adapter.adapt_crawler(crawler, completed=False)
        Record.model_validate(json.loads(record.model_dump_json()))
        self.assertEqual(record.novel.title, "Re:Zero - Starting Life in Another World")
        self.assertEqual(record.novel.authors, ["Tappei Nagatsuki"])
        # No key is set outside the registry, so the URL's host names the source.
        self.assertEqual(record.novel.source_key, "witchculttranslation.com")
        self.assertEqual(len(record.chapters), len(crawler.chapters))
        self.assertEqual(
            record.chapters[0].key, "/2021/05/19/prologue-waste-heat-of-the-beginning"
        )
        self.assertEqual(record.chapters[0].url, crawler.chapters[0]["url"])
        self.assertFalse(record.crawl.completed)
        self.assertTrue(all(chapter.kind == "main" for chapter in record.chapters))
        numbered = [
            chapter for chapter in record.chapters if chapter.number is not None
        ]
        self.assertGreater(len(numbered), 400)
