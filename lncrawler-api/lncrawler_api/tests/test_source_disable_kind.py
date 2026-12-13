"""`reason` on every disabled site.

A disabled site is now mostly data: one row of `sources/disabled.yaml` whose `reason` is
the `disable_kind` enum and whose `disable_reason` is the free text the deleted stub
carried. A site disabled in code (a full implementation kept as a `.py`) carries the same
two fields on its class. This test holds both representations to the same rule: every
disabled site has a valid kind, no enabled site has one, and the four sites whose stub
recorded no reason at all are `other` with a null text.

The vocabulary lives on the base `Crawler` (`lncrawl.core.crawler.DISABLE_KINDS`) because
it is Django-free: the crawler package must not import the API.
"""

from typing import ClassVar

from django.test import SimpleTestCase

from ..utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()
from lncrawl.core.crawler import DISABLE_KINDS, Crawler
from lncrawl.core.sources import (
    DisabledEntry,
    get_crawler_by_url,
    get_disabled_entry,
    load_disabled,
    load_sources,
    parse_disabled_text,
)

# The four stubs that said nothing at all: they are fixed at `other`, "no reason
# recorded" — now rows whose `disable_reason` is null. Listed by domain so the test fails
# when one of them grows a reason.
NO_REASON_DOMAINS = ("inkitt.com", "pratilipi.com", "vtruyen.vn", "fujossy.jp")

# Read again after the sweep, because the first pass leaned on how each reason opened: a coin
# paywall (kbm), bodies withheld from anonymous readers (noveltoon) and a server-side
# truncation (bilinovel — a site defect, no wall to get past) are not `blocked`.
REVIEWED = {
    "kbm.id": "paywall",
    "noveltoon.mobi": "paywall",
    "bilinovel.com": "other",
}

# The 254 domains migrated from stubs, which recorded neither a date nor
# how the disabling was tested. They are the allowlist for `date`/`tested` being null:
# the loader cannot tell a migrated row from a new one, so the test below requires
# both fields on every row whose domain is not listed here. Adding a newly disabled
# site means filling its `date`/`tested`, not extending this list.
MIGRATED_DOMAINS = frozenset(
    {
        "17k.com",
        "33bqg.com",
        "8book.com",
        "8novel.com",
        "99csw.com",
        "aileen novel.online",
        "anyaru.com",
        "app.unifans.io",
        "arcadia.jp",
        "b.faloo.com",
        "babelnovel.com",
        "bacalightnovel.co",
        "bcatranslation.com",
        "bellerepository.com",
        "berrys cafe.jp",
        "betwixtedbutterfly.com",
        "bilinovel.com",
        "biqvgeu.cc",
        "bloom tales.com",
        "book.sfacg.com",
        "bookgoodies.com",
        "bookpal.co.kr",
        "bookrix.de",
        "booktoki.net",
        "bookwalker.com.tw",
        "brunch.co.kr",
        "buntls.com",
        "cabaca.id",
        "cangji.net",
        "celestia05.wordpress.com",
        "centralnovel.com",
        "cherrymist.cafe",
        "ciweimao.com",
        "ciyuanji.com",
        "convallariaslibrary.com",
        "coralboutique.xyz",
        "crazypanda712696579.wordpress.com",
        "daotranslate.com",
        "deimostranslations.wordpress.com",
        "dndtranslation.blogspot.com",
        "easternwordsmith.com",
        "ebooklist.ir",
        "efpfanfic.net",
        "elibraryofcambodia.org",
        "estar.jp",
        "famtl.vercel.app",
        "fanfic.es",
        "fanfiction.pl",
        "fanfictions.fr",
        "fanfiktion.de",
        "fanmtl.com",
        "fanqienovel.com",
        "fenrirealm.com",
        "fictionlog.co",
        "flying lines.com",
        "foxaholic.com",
        "foxteller.com",
        "fujossy.jp",
        "genesistudio.com",
        "global.novelpia.com",
        "glucosetl.xyz",
        "gooddreamer.id",
        "goodnovel.com",
        "guazitl.blogspot.com",
        "hetushu.com",
        "hongxiu.com",
        "hostednovel.com",
        "hottruyen.vn",
        "indolightnovel.com",
        "inkitt.com",
        "inner child reads.com",
        "jaybrooke0.wordpress.com",
        "jjwxc.net",
        "jnovels.com",
        "joara.com",
        "justlightnovels.com",
        "katreadingcafe.com",
        "kawebook.com",
        "kbm.id",
        "kinokura.wordpress.com",
        "kisahnovel.com",
        "kitenovel.com",
        "kkaebi.io",
        "kscans.xyz",
        "lightnovel.app",
        "lightnovel.de",
        "lightnovelfr.com",
        "lightnovelstranslations.com",
        "lightnovelworld.com",
        "ln.hako.vn",
        "lnmtl.com",
        "lorenovels.com",
        "lunarx.to",
        "m.webnovel.com",
        "machineslicedbread.xyz",
        "maho.jp",
        "masiro.me",
        "meionovel.id",
        "metruyenchu.com.vn",
        "midnightsnacktranslations.wordpress.com",
        "mijiashu.com",
        "mitemin.net",
        "momotranslations.com",
        "monogatary.com",
        "motokare.xyz",
        "mtlarabic.com",
        "mtlbooks.com",
        "mugexnovels.com",
        "munpia.com",
        "myanbooklibrary.blogspot.com",
        "mydramanovel.com",
        "n.ziyouz.com",
        "ncs69.blogspot.com",
        "neopage.com",
        "neverlandtls.wordpress.com",
        "nextnovels.com",
        "noicetranslations.com",
        "northbladetl.com",
        "novel land.com",
        "novel.fc2.com",
        "novel4up.com",
        "novelabo.net",
        "novelaenespanol.com",
        "novelasligeras.net",
        "novelasmtl.com",
        "novelba.com",
        "novelcat.net",
        "noveldex.io",
        "noveldrama.com",
        "novelfr.com",
        "novelfrance.fr",
        "novelgo.id",
        "novelhall.com",
        "novelingua.com",
        "novelku.id",
        "novellive.app",
        "novelmtl.app",
        "novelmultiverse.com",
        "noveloku.com",
        "novelpia.com",
        "novelping.com",
        "novelplus.my",
        "novels108.com",
        "novelsnet.com",
        "novelterjemahan.com",
        "noveltoon.mobi",
        "noveltr.com",
        "novelturk.com",
        "novelupdates.com",
        "novelyra.com",
        "novema.jp",
        "nulltranslation.com",
        "nunubook.com",
        "oceanofepub.net",
        "omofictions.com",
        "ookbee.com",
        "otakuscrolls.com",
        "page.kakao.com",
        "peachpitting.com",
        "peachtea.agency",
        "pearlandreef.com",
        "peonynoveltl.blogspot.com",
        "pink grapes.blogspot.com",
        "pomelopup.com",
        "postype.com",
        "pratilipi.com",
        "purrfiction.io",
        "qidian.com",
        "qinkan.net",
        "qiufengshuwu.com",
        "quykiep.com",
        "racoochoco.com",
        "rainylotus.com",
        "ranobes.top",
        "raysvault.com",
        "readawrite.com",
        "readhive.org",
        "readingruoye.blogspot.com",
        "readmoo.com",
        "readnovelmtl.com",
        "readwn.com",
        "rekhta.org",
        "requiemtls.com",
        "ridibooks.com",
        "roman farsi.ir",
        "sakhyulations.com",
        "sakuranovel.id",
        "sangtacviet.vip",
        "scrollerspub.com",
        "series.naver.com",
        "shallotnoodle.wordpress.com",
        "sharramycats.wordpress.com",
        "shuhaige.net",
        "shumilou.net",
        "shynovels.com",
        "silkscrolls.wordpress.com",
        "sinhalaebooks.com",
        "skydemonorder.com",
        "skynovelvault.com",
        "sonicmtl.com",
        "souzoukai.home.blog",
        "speeddrivezone.web.id",
        "spiritfanfiction.com",
        "sstruyen.vn",
        "storiesecho.com",
        "storylog.co",
        "storyseedling.com",
        "suzurantranslations.wordpress.com",
        "sylver135.wordpress.com",
        "syosetu.org",
        "tadu.com",
        "tangerinearchive.com",
        "tapas.io",
        "tapread.com",
        "telling.asia",
        "telugubooks.in",
        "tinytranslation.xyz",
        "tiramisutl.com",
        "topwebfiction.com",
        "truyen.free.fr",
        "truyen.tangthuvien.vn",
        "truyen.vn",
        "truyenchu.vn",
        "truyencv.com",
        "truyendich.vn",
        "truyenfull.live",
        "truyenmoi.vn",
        "ttkan.co",
        "tunovelaligera.com",
        "tunwalai.com",
        "tuoverse.com",
        "ushwood.ru",
        "vampiramtl.com",
        "vanishintofiction.com",
        "volarenovels.com",
        "vtruyen.vn",
        "vynovel.com",
        "watashiwasugoidesu.com",
        "webnovel.com.tr",
        "webnovelpub.com",
        "wetriedtls.com",
        "wuxia.city",
        "wuxiabox.com",
        "wuxiaspot.com",
        "xbiquge.so",
        "xianhuatales.com",
        "xsbiquge.la",
        "xtraordinarytl.com",
        "yomu.com.br",
        "yoru.world",
        "yourhiddenpoem.blogspot.com",
        "yousuu.com",
        "zenithtls.com",
        "zongheng.com",
    }
)


class DisableKindTests(SimpleTestCase):
    crawlers: ClassVar[list[type[Crawler]]]
    rows: ClassVar[list[DisabledEntry]]
    by_domain: ClassVar[dict[str, DisabledEntry]]

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.crawlers = load_sources()
        cls.rows = load_disabled(force=True)
        cls.by_domain = {row.domain: row for row in cls.rows}

    def disabled_crawlers(self) -> list[type[Crawler]]:
        return [c for c in self.crawlers if c.is_disabled or c.disable_reason]

    def test_the_vocabulary_is_the_specs(self) -> None:
        self.assertEqual(
            DISABLE_KINDS,
            ("mtl", "paywall", "dead", "blocked", "not_novel", "mirror", "other"),
        )
        # Django-free: the crawler package must not import the API.
        self.assertIsNone(Crawler.disable_kind)

    def test_every_disabled_site_has_a_kind(self) -> None:
        bad_rows = [row.domain for row in self.rows if row.reason not in DISABLE_KINDS]
        self.assertEqual(bad_rows, [])
        bad_classes = sorted(
            c.file_path
            for c in self.disabled_crawlers()
            if c.disable_kind not in DISABLE_KINDS
        )
        self.assertEqual(bad_classes, [])

    def test_an_enabled_source_has_no_kind(self) -> None:
        enabled = [
            c.file_path
            for c in self.crawlers
            if not (c.is_disabled or c.disable_reason) and c.disable_kind is not None
        ]
        self.assertEqual(enabled, [])

    def test_no_enabled_crawler_is_a_yaml_row(self) -> None:
        # The other half of the collision rule, stated exactly: a live crawler's own
        # normalized handles never appear in disabled.yaml (load_sources already
        # refuses the collision; this pins it against the API-side normalization too).
        from lncrawl.core.keys import normalize_source_name
        from lncrawl.core.sources import disabled_map

        for crawler in self.crawlers:
            if crawler.is_disabled or crawler.disable_reason:
                continue
            handles = {
                normalize_source_name(crawler.key),
                normalize_source_name(crawler.source_name or ""),
            }
            with self.subTest(source=crawler.file_path):
                self.assertFalse(handles & set(disabled_map))

    def test_bad_disable_kind_is_zero_across_both_representations(self) -> None:
        bad = (
            sum(1 for row in self.rows if row.reason not in DISABLE_KINDS)
            + sum(
                1
                for c in self.disabled_crawlers()
                if c.disable_kind not in DISABLE_KINDS
            )
            + sum(
                1
                for c in self.crawlers
                if not (c.is_disabled or c.disable_reason)
                and c.disable_kind is not None
            )
        )
        self.assertEqual(bad, 0)

    def test_a_site_without_a_recorded_reason_is_other(self) -> None:
        for domain in NO_REASON_DOMAINS:
            with self.subTest(domain=domain):
                row = self.by_domain[domain]
                self.assertIsNone(row.disable_reason)
                self.assertEqual(row.reason, "other")

    def test_the_values_riddled_out_by_reading_the_reasons_again(self) -> None:
        for domain, kind in REVIEWED.items():
            with self.subTest(domain=domain):
                self.assertEqual(self.by_domain[domain].reason, kind)

    def test_the_sites_disabled_for_mtl_say_so_in_their_reason(self) -> None:
        # `mtl` only when the reason says the site's content is machine-translated.
        for row in self.rows:
            if row.reason != "mtl":
                continue
            with self.subTest(domain=row.domain):
                reason = (row.disable_reason or "").lower()
                self.assertTrue(
                    any(
                        word in reason
                        for word in ("mtl", "machine-translat", "machine translat")
                    ),
                    f"{row.domain} is `mtl` without saying so: {row.disable_reason!r}",
                )

    def test_the_classified_sites_cover_the_whole_catalogue(self) -> None:
        counts: dict[str | None, int] = {}
        for row in self.rows:
            counts[row.reason] = counts.get(row.reason, 0) + 1
        for crawler in self.disabled_crawlers():
            counts[crawler.disable_kind] = counts.get(crawler.disable_kind, 0) + 1
        # 255 disabled sources were classified; 254 of them moved to
        # disabled.yaml and kept the one full implementation (wtrlab) in code. A much
        # smaller total means rows were lost in the migration.
        self.assertEqual(len(self.rows) + len(self.disabled_crawlers()), 255)
        self.assertEqual(len(self.rows), 254)
        self.assertEqual(sum(counts.values()), 255)
        self.assertGreater(counts.get("mtl", 0), 20)
        self.assertGreater(counts.get("paywall", 0), 20)
        self.assertGreater(counts.get("blocked", 0), 20)

    def test_a_yaml_host_resolves_as_disabled_with_its_kind_and_text(self) -> None:
        entry = get_disabled_entry("https://www.33bqg.com/book/1")
        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertEqual(entry.domain, "33bqg.com")
        self.assertEqual(entry.reason, "blocked")
        assert entry.disable_reason is not None
        self.assertIn("user/verify.html", entry.disable_reason)
        # An alias host resolves to the same row.
        self.assertIs(get_disabled_entry("m.33bqg.com"), entry)

    def test_a_yaml_host_is_not_a_crawler(self) -> None:
        self.assertIsNone(get_crawler_by_url("https://inkitt.com/novel/x"))
        self.assertNotIn(
            "inkitt.com",
            {c.key for c in self.crawlers},
        )

    def test_newly_disabled_rows_record_date_and_tested(self) -> None:
        # `date`/`tested` are REQUIRED for a newly disabled site (file header,
        # SOURCE_GUIDE) but the 254 migrated rows recorded neither, so
        # MIGRATED_DOMAINS allowlists exactly those. The loader stays tolerant (it
        # cannot know which rows are migrated); this test is the enforcement: any
        # row beyond the allowlist must carry both, and an allowlisted row must
        # still be the null pair it was migrated as.
        self.assertEqual(len(MIGRATED_DOMAINS), 254)
        self.assertEqual(
            {row.domain for row in self.rows} & MIGRATED_DOMAINS, MIGRATED_DOMAINS
        )
        for row in self.rows:
            with self.subTest(domain=row.domain):
                if row.domain in MIGRATED_DOMAINS:
                    self.assertIsNone(row.date)
                    self.assertIsNone(row.tested)
                else:
                    self.assertIsNotNone(
                        row.date, f"{row.domain}: a newly disabled site needs a `date`"
                    )
                    self.assertIsNotNone(
                        row.tested,
                        f"{row.domain}: a newly disabled site needs `tested`",
                    )


class DisabledYamlValidationTests(SimpleTestCase):
    """`load_disabled`'s file rules, on throwaway text (the real file is covered above)."""

    def assertRejected(self, text: str) -> None:
        # Resolve the class (and the parser) per call, never the module-level import:
        # `test_source_keys` reloads `lncrawl.core.sources` in place, after which the
        # parser raises the post-reload class while this module still binds the
        # pre-reload one, and `assertRaises` on the stale class would miss it (the
        # two labels in that order failed with 8 errors).
        from lncrawl.core.sources import DisabledRegistryError as Err
        from lncrawl.core.sources import parse_disabled_text as parse

        with self.assertRaises(Err):
            parse(text, "test.yaml")

    def test_an_unknown_reason_fails(self) -> None:
        self.assertRejected('- domain: "x.example"\n  reason: "bogus"\n')

    def test_a_missing_reason_fails(self) -> None:
        self.assertRejected('- domain: "x.example"\n  disable_reason: "gone"\n')

    def test_a_missing_domain_fails(self) -> None:
        self.assertRejected('- reason: "dead"\n')

    def test_a_duplicate_host_fails(self) -> None:
        self.assertRejected(
            '- domain: "x.example"\n  reason: "dead"\n'
            '- domain: "x.example"\n  reason: "blocked"\n'
        )

    def test_an_alias_claimed_twice_fails(self) -> None:
        self.assertRejected(
            '- domain: "x.example"\n  hosts: ["shared.example"]\n  reason: "dead"\n'
            '- domain: "y.example"\n  hosts: ["shared.example"]\n  reason: "dead"\n'
        )

    def test_a_non_normalized_host_fails(self) -> None:
        self.assertRejected('- domain: "WWW.X.example"\n  reason: "dead"\n')
        self.assertRejected('- domain: "https://x.example/"\n  reason: "dead"\n')

    def test_an_unknown_key_fails(self) -> None:
        self.assertRejected(
            '- domain: "x.example"\n  reason: "dead"\n  colour: "blue"\n'
        )

    def test_bare_values_fail(self) -> None:
        # The file's own contract: double-quoted strings, `null`, or a flow list.
        # A bare token used to be kept verbatim, so a trailing ` # comment` became
        # part of a host (which then matched no host at all) and `none` read as text.
        cases = {
            "domain with a trailing comment": '- domain: a.com # my site\n  reason: "dead"\n',
            "a plain disable_reason": '- domain: "a.com"\n  reason: "dead"\n  disable_reason: plain text # why\n',
            "tested: none": '- domain: "a.com"\n  reason: "dead"\n  tested: none\n',
        }
        for label, text in cases.items():
            with self.subTest(case=label):
                self.assertRejected(text)

    def test_a_bad_date_fails_and_a_real_one_passes(self) -> None:
        self.assertRejected(
            '- domain: "x.example"\n  reason: "dead"\n  date: "yesterday"\n'
        )
        rows = parse_disabled_text(
            '- domain: "x.example"\n  reason: "dead"\n  date: "2026-01-31"\n'
            '  tested: "curl_cffi, home and one chapter"\n',
            "test.yaml",
        )
        self.assertEqual(rows[0].date, "2026-01-31")
        self.assertEqual(rows[0].tested, "curl_cffi, home and one chapter")
