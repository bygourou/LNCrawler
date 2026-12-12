"""The shared chapter-title parser: numbers and kinds.

Three kinds of evidence: hand-picked titles per language (the shapes the parser covers), the marker
table's coverage of `shared_constants.json`, and a corpus of real chapter titles, whose parse
rate is reported per language — the number `verify` reports.

The corpus holds one row per language of `shared_constants.json`. Seven rows are a sample of
the dev database (2026-12-10: en, es, id, ja, ru, vi, zh — the other thirteen have no crawled
novel there); the rest are titles written in the shape those sites publish. Both are plain
data, and the real rows are the ones that measure reality; a real row that loses its number
is a regression, which is what the 80 % floor below is for.
"""

from decimal import Decimal

from django.test import SimpleTestCase

from ..languages import SHARED_CONSTANTS
from ..utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()
from lncrawl.core import numbering

CORPUS = {
    "en": [
        "1355 Chapter 1355 - Wrapping Up The Matter",
        "Chapter 106: A Necromancer’S Deception",
        "273 Handing Out A Formula",
        "1408 Chapter 1408 - In Modern Day 6",
        "129 Chapter 129 - Rampager",
        "Chapter 270: Ego",
        "255 Chapter 255 - Photography Expert",
        "867 Chapter 867 - Investigation Mission",
        "843 Magical Mushroom",
        "Chapter 115: Realization",
    ],
    "es": [
        "DR - Capítulo 343",
        "DR - Capitulo 105",
        "DR - Capítulo 549",
        "DR - Capítulo 534",
        "DR - Capítulo 468",
        "DR - Capítulo 202",
        "DR - Capítulo 338",
        "DR - Capítulo 490",
        "DR - Capítulo 459",
        "DR - Capítulo 292",
    ],
    "id": [
        "Reincarnation Of The Strongest Sword God – Chapter 337 – Unfathomably Deep",
        "Reincarnation Of The Strongest Sword God – Chapter 2733 – Garrisoning Twin Towers",
        "Reincarnation Of The Strongest Sword God – Chapter 3844 – 918 – Nineteenth Goddess Tablet",
        "Reincarnation Of The Strongest Sword God – Chapter 1295 – Instant Judgment",
        "Reincarnation Of The Strongest Sword God – Chapter 743 – Seven Sins’ Defeat",
        "Reincarnation Of The Strongest Sword God – Chapter 3252 – Invincible Among Tier 4",
        "Reincarnation Of The Strongest Sword God – Chapter 1809 – C.1809",
        "Reincarnation Of The Strongest Sword God – Chapter 436 – Combat Power Soars",
        "Reincarnation Of The Strongest Sword God – Chapter 1826 – Vulcan’s Sigh",
        "Reincarnation Of The Strongest Sword God – Chapter 710 – The Mysterious Shi Feng",
    ],
    "ja": [
        "第20話 好蟹楼にて",
        "第28話 暗殺者",
        "第14話 愁一3と星宇（シンユー）",
        "第11話 別離",
        "第9話 上野",
        "第24話 燻り",
        "第3話 希佳（シージャ）1",
        "第25話 過保護",
        "第29話 衝動抑制",
        "第31話 やるべき事",
    ],
    "ru": [
        "Глава 3. «Ночь» магов",
        "Эпилог",
        "Послесловие",
        "Пролог",
        "Глава 6. Конец мага",
        "Глава 1. Маги, на выезд!",
        "Глава 2. Конкурс магов",
        "Глава 7. Глаз мага",
        "Глава 5. Облик мага",
        "Глава 4. Табу магов",
    ],
    "vi": [
        "Chương 03 - Có Phải Là Kiểu Mẫu Thường Khi Bị Ăn Hành Trong Dungeon Không Nhỉ?",
        "Chương 00 - Lời Mở Đầu",
        "Chương 01 - Triệu Hồi",
        "Chương 02 - Phong Ấn",
    ],
    "zh": [
        # The dev database's zh novels are English-titled; the rest are what a zh site lists.
        "Chapter 655",
        "Chapter 1095",
        "Chapter 899",
        "Chapter 1284",
        "Chapter 222",
        "第655章 大结局",
        "第12章 出发",
        "第一百零五章 归来",
        "番外 3",
        "序章",
    ],
    "fr": [
        "Chapitre 12 : La tempête",
        "Chapitre 12.5",
        "Chapitre IV",
        "Prologue",
        "Épilogue",
    ],
    "de": ["Kapitel 7: Der Sturm", "Kapitel 12.5", "Kapitel IV", "Prolog", "Epilog"],
    "it": [
        "Capitolo 7 — La tempesta",
        "Capitolo 15",
        "Capitolo IV",
        "Prologo",
        "Epilogo",
    ],
    "pt": [
        "Capítulo 120: A Tempestade",
        "Capítulo 5",
        "Prólogo",
        "Epílogo",
        "Capítulo IV",
    ],
    "ko": ["제7화 출발", "12화", "3화 탈출", "프롤로그", "에필로그"],
    "ar": ["الفصل 7", "الفصل 12: العاصفة", "الفصل 4", "مقدمة", "خاتمة"],
    "hi": ["अध्याय 7", "अध्याय 12", "अध्याय 4", "प्रस्तावना", "उपसंहार"],
    "th": ["บทที่ 7", "บทที่ 12", "บทที่ 4", "บทนำ", "บทส่งท้าย"],
    "tr": ["Bölüm 7", "Bölüm 12.5", "Bölüm IV", "Önsöz", "Sonsöz"],
    "pl": ["Rozdział 7", "Rozdział 12", "Rozdział 4", "Prolog", "Epilog"],
    "nl": ["Hoofdstuk 7", "Hoofdstuk 12", "Hoofdstuk 4", "Proloog", "Epiloog"],
    "sv": ["Kapitel 7", "Kapitel 12", "Kapitel 4", "Prolog", "Epilog"],
    "da": ["Kapitel 7", "Kapitel 12", "Kapitel 4", "Prolog", "Epilog"],
}

# (title, number, kind) — every shape the parser covers, in several languages.
CASES = [
    ("Chapter 12", 12, numbering.KIND_MAIN),
    ("Chapter 12: The Storm", 12, numbering.KIND_MAIN),
    ("Ch. 12", 12, numbering.KIND_MAIN),
    ("CHAPTER 12", 12, numbering.KIND_MAIN),
    ("Chapter 12.5", Decimal("12.5"), numbering.KIND_MAIN),
    ("Chapter 12,5", Decimal("12.5"), numbering.KIND_MAIN),
    ("Chapter 1,000", 1000, numbering.KIND_MAIN),
    ("Chapter 12,345", 12345, numbering.KIND_MAIN),
    ("Chapter 12½", Decimal("12.5"), numbering.KIND_MAIN),
    ("Chapter IV", 4, numbering.KIND_MAIN),
    ("Chapter XII", 12, numbering.KIND_MAIN),
    ("Chapter MCMXCIX", 1999, numbering.KIND_MAIN),
    ("12. The Storm", 12, numbering.KIND_MAIN),
    ("12 - The Storm", 12, numbering.KIND_MAIN),
    ("12: The Storm", 12, numbering.KIND_MAIN),
    ("12 The Storm", 12, numbering.KIND_MAIN),
    ("Vol 3 Ch 4", 4, numbering.KIND_MAIN),
    ("Part 2", 2, numbering.KIND_MAIN),
    ("第12章", 12, numbering.KIND_MAIN),
    ("第十二章", 12, numbering.KIND_MAIN),
    ("第一百零五章", 105, numbering.KIND_MAIN),
    ("第3話 出発", 3, numbering.KIND_MAIN),
    ("12화", 12, numbering.KIND_MAIN),
    ("제7화", 7, numbering.KIND_MAIN),
    ("Chapitre 7", 7, numbering.KIND_MAIN),
    ("Capítulo 7", 7, numbering.KIND_MAIN),
    ("Kapitel 7", 7, numbering.KIND_MAIN),
    ("Capitolo 7", 7, numbering.KIND_MAIN),
    ("Глава 7", 7, numbering.KIND_MAIN),
    ("Rozdział 7", 7, numbering.KIND_MAIN),
    ("Hoofdstuk 7", 7, numbering.KIND_MAIN),
    ("Bölüm 7", 7, numbering.KIND_MAIN),
    ("Bab 7", 7, numbering.KIND_MAIN),
    ("Chương 7", 7, numbering.KIND_MAIN),
    ("الفصل 7", 7, numbering.KIND_MAIN),
    ("अध्याय 7", 7, numbering.KIND_MAIN),
    ("บทที่ 7", 7, numbering.KIND_MAIN),
    # Kinds, with the number of the run they belong to when the title says it.
    ("Prologue", None, numbering.KIND_PROLOGUE),
    ("Prologue: the storm", None, numbering.KIND_PROLOGUE),
    ("プロローグ", None, numbering.KIND_PROLOGUE),
    ("序章", None, numbering.KIND_PROLOGUE),
    ("프롤로그", None, numbering.KIND_PROLOGUE),
    ("Epilogue", None, numbering.KIND_EPILOGUE),
    ("Epilogue: after the war", None, numbering.KIND_EPILOGUE),
    ("エピローグ", None, numbering.KIND_EPILOGUE),
    ("Epílogo", None, numbering.KIND_EPILOGUE),
    ("Extra 5: Home", 5, numbering.KIND_SIDE),
    ("Side Story Chapter 3", 3, numbering.KIND_SIDE),
    ("番外編 2", 2, numbering.KIND_SIDE),
    ("Illustration", None, numbering.KIND_ILLUSTRATION),
    ("挿絵", None, numbering.KIND_ILLUSTRATION),
    ("Announcement", None, numbering.KIND_NOTICE),
    ("お知らせ", None, numbering.KIND_NOTICE),
    # No number stated, or stated ambiguously: the reader then sees the position.
    ("The Storm", None, numbering.KIND_MAIN),
    ("The 3 Kingdoms", None, numbering.KIND_MAIN),
    ("Noticeable Differences", None, numbering.KIND_MAIN),
    ("", None, numbering.KIND_MAIN),
    # A Roman numeral is only read when it is one *and* capitalised; these are names and
    # ordinary words, and a wrong number (143 for "Civil War") is worse than none.
    ("Chapter Civil War", None, numbering.KIND_MAIN),
    ("Chapter MC's Return", None, numbering.KIND_MAIN),
    ("Chapter Mix-Up", None, numbering.KIND_MAIN),
    ("Chapter Liv", None, numbering.KIND_MAIN),
    ("Chapter xii", None, numbering.KIND_MAIN),
    ("Bonus Chapter:I’m Gonna Start a Dry Cleaner!", None, None),
]


class ParseTitleTests(SimpleTestCase):
    def test_the_shapes_of_the_spec(self) -> None:
        for title, number, kind in CASES:
            parsed = numbering.parse_title(title)
            with self.subTest(title=title):
                self.assertEqual(
                    parsed.number, None if number is None else Decimal(number)
                )
                if kind is not None:
                    self.assertEqual(parsed.kind, kind)
                self.assertEqual(
                    parsed.number_source,
                    numbering.NUMBER_SOURCE_NONE
                    if number is None
                    else numbering.NUMBER_SOURCE_PARSED,
                )

    def test_a_roman_numeral_is_only_a_number_when_it_is_one(self) -> None:
        # The failure this guards: `_ROMAN` accepts every word spelled with i/v/x/l/c/d/m.
        self.assertIsNone(numbering.parse_title("Chapter Civil War").number)
        self.assertEqual(numbering.parse_title("Chapter VI").number, Decimal(6))
        self.assertEqual(numbering.parse_title("Chapter L").number, Decimal(50))

    def test_a_marker_only_matches_the_start_of_the_title(self) -> None:
        # "art"/"notice" must not swallow a real title that merely contains the word.
        self.assertEqual(
            numbering.parse_title("Noticeable Differences").kind, numbering.KIND_MAIN
        )
        self.assertEqual(
            numbering.parse_title("The Art of War").kind, numbering.KIND_MAIN
        )
        self.assertEqual(
            numbering.parse_title("Extraordinary Measures").kind, numbering.KIND_MAIN
        )

    def test_a_marker_word_wins_over_a_standalone_number(self) -> None:
        # The chapter marker disambiguates; the leading number of the title does not.
        self.assertEqual(numbering.parse_title("150 Chapter 42").number, Decimal(42))

    def test_the_number_is_none_without_a_source(self) -> None:
        parsed = numbering.parse_title("The Storm")
        self.assertIsNone(parsed.number)
        self.assertEqual(parsed.number_source, numbering.NUMBER_SOURCE_NONE)

    def test_the_corpus_covers_every_language(self) -> None:
        self.assertEqual(sorted(CORPUS), sorted(SHARED_CONSTANTS["languages"]))

    def test_the_corpus_is_parsed_per_language(self) -> None:
        report = {}
        for language, titles in CORPUS.items():
            parsed = [numbering.parse_title(title) for title in titles]
            main = [item for item in parsed if item.kind == numbering.KIND_MAIN]
            self.assertTrue(
                main, f"{language}: the corpus needs a main chapter to measure"
            )
            numbered = sum(item.number is not None for item in main)
            report[language] = f"{numbered}/{len(main)}"
            self.assertGreaterEqual(
                numbered / len(main),
                0.8,
                f"{language}: {report[language]} titles numbered",
            )
        print(
            "parse rate per language:", ", ".join(f"{k} {v}" for k, v in report.items())
        )


class MarkerTableTests(SimpleTestCase):
    def test_every_language_of_the_shared_constants_has_its_markers(self) -> None:
        self.assertEqual(
            sorted(numbering.MARKERS),
            sorted(SHARED_CONSTANTS["languages"]),
            "every language the site offers needs a marker row",
        )

    def test_every_row_names_every_kind_at_least_once(self) -> None:
        kinds = {
            numbering.KIND_PROLOGUE,
            numbering.KIND_EPILOGUE,
            numbering.KIND_SIDE,
            numbering.KIND_ILLUSTRATION,
            numbering.KIND_NOTICE,
        }
        for language, row in numbering.MARKERS.items():
            with self.subTest(language=language):
                self.assertEqual(set(row), kinds)
                for kind, markers in row.items():
                    self.assertTrue(markers, f"{language}/{kind}")
                    self.assertTrue(all(marker == marker.lower() for marker in markers))
