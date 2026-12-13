"""`verify --live`: the live half, driven offline on captured pages.

The network on this box is unreliable, so the suite never opens a connection. The live mode is
exercised through its one seam, `verify.sources.build_crawler_class`:

- a **real source** (`witchculttranslation`) parsing a **captured** table of contents
  (`data/witchculttranslation_toc.html.gz`, 2026-12-11): the crawler, `read_novel_info`,
  `format_novel`, the v2 adapter's record, the `search` result and `browse_novels`, and three
  chapter bodies;
- a **small fake crawler** for what that page cannot show: a cover download (a small one, so
  the check fails as it should), a source without `browse_novels`, and the error path when no
  novel can be found at all;
- the live-only checks themselves (`search`, `browse`, `cover`) as pure functions.

**Not exercised live, and said so here rather than implied:** TLS and redirects, rate limits
and 429/503 slowdowns, a real cover download over HTTP, a real `browse_novels` page, and a
site that changes its markup under the parser. The verify sweep is what covers those.
"""

import gzip
import importlib.util
import io
import tempfile
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any, ClassVar, cast
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase
from PIL import Image

from lncrawler_api.utils.crawler_path import CRAWLER_DIR, ensure_crawler_on_path
from lncrawler_api.verify import Scorecard, VerifyError, verify_live
from lncrawler_api.verify import sources as verify_sources
from lncrawler_api.verify.checks import (
    FAIL,
    INFO,
    NA,
    PASS,
    Check,
    Cover,
    browse,
    cover,
    search,
)

ensure_crawler_on_path()
from typing import Never

from lncrawl.core.crawler import Crawler

DATA = Path(__file__).with_name("data")

BODIES = [
    "The lamp room smelled of hot brass and salt, and the sea moved in long grey folds. "
    * 12,
    "Mira unlocked the shop at four and the ovens were already warm from the banked fire. "
    * 12,
    "The map said the ridge ran north for another mile before it turned, and the map was wrong. "
    * 12,
]


def only(scorecard: Scorecard, name: str) -> Check:
    for item in scorecard.checks:
        if item.name == name:
            return item
    raise AssertionError(
        f"{name} is not in the scorecard: {[c.name for c in scorecard.checks]}"
    )


class LiveCaptureTests(SimpleTestCase):
    """A real source over its captured table of contents: the live run, no network."""

    module: ClassVar[Any]
    html: ClassVar[bytes]

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        path = Path(CRAWLER_DIR) / "sources/en/w/witchculttranslation.py"
        spec = importlib.util.spec_from_file_location("test_verify_live_source", path)
        assert spec is not None
        cls.module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(cls.module)
        with gzip.open(DATA / "witchculttranslation_toc.html.gz", "rb") as handle:
            cls.html = handle.read()

    def captured_source(self) -> Any:
        module, html = self.module, self.html

        def get_soup(self: Any, url: str, **kwargs: Any) -> Any:
            return self.make_soup(html)

        def download_chapter_body(self: Any, chapter: Any) -> str:
            return BODIES[int(chapter["id"]) % len(BODIES)]

        def browse_novels(self: Any, offset: int = 0, limit: int = 50) -> Any:
            return [{"title": "Re:Zero", "url": module.TOC_URL}]

        return type(
            "Captured",
            (module.WitchCultTranslationsCrawler,),
            {
                "get_soup": get_soup,
                "download_chapter_body": download_chapter_body,
                "browse_novels": browse_novels,
            },
        )

    def verify(self, query: str | None = None) -> Scorecard:
        captured = self.captured_source()
        with mock.patch.object(
            verify_sources, "build_crawler_class", lambda source, name=None: captured
        ):
            return verify_live(
                "en/w/witchculttranslation", url=self.module.TOC_URL, query=query
            )

    def test_a_live_run_produces_the_same_scorecard(self) -> None:
        scorecard = self.verify(query="re-")
        self.assertEqual(scorecard.mode, "live")
        self.assertGreater(scorecard.chapters, 400)
        self.assertEqual(only(scorecard, "record").verdict, PASS)
        self.assertEqual(scorecard.bodies_read, 3)
        self.assertEqual(only(scorecard, "language").verdict, PASS)
        self.assertEqual(only(scorecard, "mtl_flags").verdict, INFO)

    def test_the_live_only_checks_answer_from_the_run(self) -> None:
        scorecard = self.verify(query="re-")
        # The source's own search_novel and the patched browse_novels both list a novel.
        # Both are informational now — measured and reported, never gating.
        self.assertEqual(only(scorecard, "search").verdict, INFO)
        self.assertEqual(only(scorecard, "search").threshold, PASS)
        self.assertEqual(only(scorecard, "browse").verdict, INFO)
        self.assertEqual(only(scorecard, "browse").threshold, PASS)
        # The captured page states no cover, so there is nothing to download and open.
        self.assertEqual(only(scorecard, "cover").verdict, NA)
        self.assertIn("no cover_url", only(scorecard, "cover").detail)

    def test_a_v2_crawler_reports_the_unrepresentable_checks_na(self) -> None:
        # A live run's record comes through the v2 adapter, so `genres`, `groups`,
        # `volume_covers` and `chapter_numbers` are not representable → n/a, never FAIL.
        # Checks a v2 record can answer (`number_parse`, from the adapter's parser) run.
        scorecard = self.verify()
        for name in ("genres", "groups", "volume_covers", "chapter_numbers"):
            with self.subTest(check=name):
                item = only(scorecard, name)
                self.assertEqual(item.verdict, NA)
                self.assertIn("v2 record — not representable", item.detail)
        self.assertEqual(only(scorecard, "number_parse").verdict, INFO)
        self.assertEqual(only(scorecard, "number_parse").threshold, PASS)


class FakeCrawler(Crawler):
    """A crawler shaped like a source, for the things a captured page cannot show."""

    base_url: ClassVar[str | list[str]] = ["https://fake.test/"]
    language = "en"
    cover_size = (90, 90)

    def search_novel(self, query: str) -> Any:
        return [{"title": "The Storm", "url": "https://fake.test/novel/the-storm"}]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> Any:
        raise NotImplementedError()

    def read_novel_info(self) -> None:
        self.novel_title = "The Storm"
        self.novel_author = "A. Writer"
        self.novel_cover = "https://fake.test/cover.jpg"
        self.novel_synopsis = ""
        self.novel_tags = ["Action"]
        self.volumes = cast(Any, [{"id": 1, "title": "Volume 1"}])
        for index in range(1, 4):
            self.chapters.append(
                cast(
                    Any,
                    {
                        "id": index,
                        "url": f"https://fake.test/novel/the-storm/{index}",
                        "title": f"Chapter {index}: The Storm",
                        "volume": 1,
                    },
                )
            )

    def download_chapter_body(self, chapter: Any) -> str:
        return BODIES[int(chapter["id"]) % len(BODIES)]

    def download_image(
        self, url: str, headers: MutableMapping[str, Any] | None = None, **kwargs: Any
    ) -> Image.Image:
        return Image.new("RGB", self.cover_size)


class FakeCrawlerLiveTests(SimpleTestCase):
    def verify(
        self,
        source: str = "fake.test",
        cls: type[Crawler] = FakeCrawler,
        **arguments: Any,
    ) -> Scorecard:
        with mock.patch.object(
            verify_sources, "build_crawler_class", lambda value, name=None: cls
        ):
            return verify_live(source, **arguments)

    def test_a_small_cover_fails_the_cover_check(self) -> None:
        scorecard = self.verify(query="storm")
        cover_check = only(scorecard, "cover")
        self.assertEqual(cover_check.verdict, FAIL)
        # `cover` is a gate check (live): it alone fails the run.
        self.assertFalse(scorecard.passes)
        self.assertEqual([item.name for item in scorecard.failures], ["cover"])
        self.assertIn("90x90", cover_check.detail)
        self.assertIn("need ≥100x100", cover_check.detail)

    def test_a_small_cover_exits_one_through_the_command(self) -> None:
        # The live gate clause, end to end: the small cover is the only gate failure,
        # so the command exits 1 (2 would mean the run could not be made).
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(
                verify_sources,
                "build_crawler_class",
                lambda source, name=None: FakeCrawler,
            ),
            self.assertRaises(SystemExit) as raised,
        ):
            call_command(
                "verify",
                "fake.test",
                "--live",
                "--query",
                "storm",
                stdout=out,
                stderr=err,
            )
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("FAIL  cover", out.getvalue())
        self.assertIn("1 gate failure", out.getvalue())

    def test_a_novel_url_as_the_source_is_the_novel_to_crawl(self) -> None:
        scorecard = self.verify("https://fake.test/novel/the-storm", query="storm")
        self.assertEqual(scorecard.record, "https://fake.test/novel/the-storm")

    def test_a_source_without_browsing_is_not_applicable(self) -> None:
        scorecard = self.verify(query="storm")
        self.assertEqual(only(scorecard, "browse").verdict, NA)
        self.assertIn("implements no browsing", only(scorecard, "browse").detail)
        self.assertEqual(only(scorecard, "search").verdict, INFO)
        self.assertEqual(only(scorecard, "search").threshold, PASS)
        self.assertEqual(only(scorecard, "volumes").verdict, INFO)
        self.assertEqual(only(scorecard, "volumes").threshold, PASS)

    def test_a_big_cover_passes(self) -> None:
        class BigCover(FakeCrawler):
            cover_size = (400, 600)

        scorecard = self.verify(cls=BigCover, query="storm")
        self.assertEqual(only(scorecard, "cover").verdict, PASS)
        self.assertIn("400x600", only(scorecard, "cover").detail)

    def test_a_failed_download_fails_the_cover_check(self) -> None:
        class BrokenCover(FakeCrawler):
            def download_image(
                self,
                url: str,
                headers: MutableMapping[str, Any] | None = None,
                **kwargs: Any,
            ) -> Never:
                raise ValueError("not an image")

        scorecard = self.verify(cls=BrokenCover, query="storm")
        self.assertEqual(only(scorecard, "cover").verdict, FAIL)
        self.assertFalse(scorecard.passes)
        self.assertIn("not an image", only(scorecard, "cover").detail)

    def test_a_crawler_crash_is_a_framework_error_not_a_failed_check(self) -> None:
        # A network/parse failure inside a crawler call means the run could not be
        # made: VerifyError (exit 2), never a traceback exiting 1 like a failed check.
        class Crashing(FakeCrawler):
            def read_novel_info(self) -> Never:
                raise ConnectionError("site unreachable")

        with self.assertRaises(VerifyError):
            self.verify(cls=Crashing, query="storm")

    def test_a_live_crash_exits_two_through_the_command(self) -> None:
        class Crashing(FakeCrawler):
            def search_novel(self, query: str) -> Never:
                raise ConnectionError("site unreachable")

        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(
                verify_sources,
                "build_crawler_class",
                lambda source, name=None: Crashing,
            ),
            self.assertRaises(SystemExit) as raised,
        ):
            call_command(
                "verify",
                "fake.test",
                "--live",
                "--query",
                "storm",
                stdout=out,
                stderr=err,
            )
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("verify:", err.getvalue())
        self.assertIn("site unreachable", err.getvalue())

    def test_no_novel_url_at_all_is_a_framework_error(self) -> None:
        class NothingFound(FakeCrawler):
            def search_novel(self, query: str) -> Any:
                return []

        with self.assertRaises(VerifyError):
            self.verify(cls=NothingFound, query="storm")


class LiveOnlyCheckTests(SimpleTestCase):
    """The three live-only checks as pure functions: n/a, empty, and failing evidence."""

    def test_search_and_browse(self) -> None:
        # Informational — an empty result is reported `info` (threshold `fail`),
        # never `fail`, so it cannot move the exit code; `n/a` stays `n/a`.
        for check in (search, browse):
            with self.subTest(check=check.__name__):
                self.assertEqual(check(None).verdict, NA)  # offline
                self.assertEqual(check(None, live=True).verdict, NA)  # nothing asked
                empty = check([], live=True)
                self.assertEqual(empty.verdict, INFO)
                self.assertEqual(empty.threshold, FAIL)
                found = check([{"title": "x"}], live=True)
                self.assertEqual(found.verdict, INFO)
                self.assertEqual(found.threshold, PASS)

    def test_cover(self) -> None:
        self.assertEqual(cover(None, live=True).verdict, NA)
        self.assertEqual(cover(Cover(url=""), live=True).verdict, NA)
        self.assertEqual(cover(Cover(url="u", error="boom"), live=True).verdict, FAIL)
        self.assertEqual(
            cover(Cover(url="u", width=99, height=400), live=True).verdict, FAIL
        )
        self.assertEqual(
            cover(Cover(url="u", width=100, height=100), live=True).verdict, PASS
        )
        # Offline the check has nothing to look at, whatever the record says.
        self.assertEqual(cover(Cover(url="u", width=400, height=600)).verdict, NA)


class SourceResolutionTests(SimpleTestCase):
    """`verify <source>` has to find the crawler from what a person types."""

    def test_a_source_file_resolves_to_its_crawler(self) -> None:
        path = Path(CRAWLER_DIR) / "sources/en/w/witchculttranslation.py"
        cls = verify_sources.build_crawler_class(str(path))
        self.assertEqual(cls.__name__, "WitchCultTranslationsCrawler")
        # The loader `build_crawler_class` delegates to, in its `verify` home.
        loaded = verify_sources._load_class_from_file(
            str(path), "WitchCultTranslationsCrawler"
        )
        self.assertEqual(loaded.__name__, "WitchCultTranslationsCrawler")

    def test_a_class_loaded_from_a_file_runs_a_live_check(self) -> None:
        # `verify --live <file.py>` end to end, offline: the class comes from the
        # file alone (no registry, no mock of `build_crawler_class`) and the run
        # scores it. The fake source file only ever sees its own methods.
        source = """
from lncrawl.core.crawler import Crawler


class FileFakeCrawler(Crawler):
    base_url = ['https://fake.test/']
    language = 'en'

    def search_novel(self, query):
        return [{'title': 'The Storm', 'url': 'https://fake.test/novel/the-storm'}]

    def browse_novels(self, offset: int = 0, limit: int = 50) -> Any:
        raise NotImplementedError()

    def read_novel_info(self):
        self.novel_title = 'The Storm'
        self.novel_author = 'A. Writer'
        self.novel_cover = ''
        self.novel_synopsis = ''
        self.novel_tags = ['Action']
        self.volumes = [{'id': 1, 'title': 'Volume 1'}]
        for index in range(1, 4):
            self.chapters.append({
                'id': index,
                'url': f'https://fake.test/novel/the-storm/{index}',
                'title': f'Chapter {index}: The Storm',
                'volume': 1,
            })

    def download_chapter_body(self, chapter):
        return 'word ' * 100
"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fake_source.py"
            path.write_text(source, encoding="utf-8")
            scorecard = verify_live(str(path), query="storm")
        self.assertEqual(scorecard.mode, "live")
        self.assertEqual(only(scorecard, "record").verdict, PASS)
        self.assertEqual(only(scorecard, "search").threshold, PASS)
        self.assertEqual(scorecard.bodies_read, 3)

    def test_a_registered_host_resolves_to_its_crawler(self) -> None:
        cls = verify_sources.build_crawler_class("witchculttranslation.com")
        self.assertEqual(cls.__name__, "WitchCultTranslationsCrawler")

    def test_an_unknown_source_is_a_framework_error(self) -> None:
        with self.assertRaises(VerifyError):
            verify_sources.build_crawler_class("no-such-source.example")
