"""``has_mtl`` on a disabled source is inert and must not be set.

Since migration 0063 ``has_mtl`` is no longer a DB column: it survives only as
a crawler class attribute meaning "this novel is labelled machine-translated
by the site", read on ``read_novel_info`` by enabled sources (e.g.
``readnovel_eu``, ``truyenyy``). A disabled source reads no novel, so setting
it there produces nothing — the site-level MTL fact is carried by the
``mtl`` reason of its `sources/disabled.yaml` row instead, which
sets no per-novel value by construction. Enabled sources keep the attribute,
so this test cannot pass by it being deleted everywhere; the one crawler
still disabled in code since 4.4 keeps the class-side half of the rule honest.
"""

from typing import ClassVar

from django.test import SimpleTestCase

from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()
from lncrawl.core.crawler import Crawler
from lncrawl.core.sources import load_sources


class HasMtlTests(SimpleTestCase):
    crawlers: ClassVar[list[type[Crawler]]]

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.crawlers = load_sources()

    def test_a_disabled_source_sets_no_has_mtl(self) -> None:
        offenders = sorted(
            crawler.file_path
            for crawler in self.crawlers
            if crawler.is_disabled
            and ("has_mtl" in crawler.__dict__ or crawler.has_mtl != Crawler.has_mtl)
        )
        self.assertEqual(offenders, [])

    def test_an_enabled_source_still_sets_has_mtl(self) -> None:
        enabled = [
            crawler.file_path
            for crawler in self.crawlers
            if not crawler.is_disabled and "has_mtl" in crawler.__dict__
        ]
        self.assertTrue(enabled)
