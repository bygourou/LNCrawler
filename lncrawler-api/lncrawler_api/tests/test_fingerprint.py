"""Chapter fingerprints: determinism, the token rules, storage folding.

The hash is what makes two sources' chapters comparable across processes (the crawler hashes,
the importer and the purge compare), so determinism is checked in a subprocess too: Python's
`hash()` is salted per process, `xxhash` is not.
"""

import random
import subprocess
import sys
from collections.abc import Sequence
from math import comb

from django.test import SimpleTestCase

from lncrawler_api.utils.crawler_path import CRAWLER_DIR, ensure_crawler_on_path

ensure_crawler_on_path()
from lncrawl.core import fingerprint as fp

PLAIN = "word " * 240


class FingerprintTests(SimpleTestCase):
    def test_a_body_hashes_and_reports_its_shingle_count(self) -> None:
        hashed = fp.fingerprint(PLAIN)
        assert hashed is not None
        value, length = hashed
        # 240 words make 240 - 3 + 1 = 238 word 3-gram shingles.
        self.assertEqual(length, 238)
        self.assertGreaterEqual(value, 0)
        self.assertLess(value, 2**64)

    def test_the_200_shingle_floor(self) -> None:
        # The floor counts shingles, not words: 201 identical words are only 199 shingles.
        self.assertIsNone(fp.fingerprint("word " * 199))
        self.assertIsNone(fp.fingerprint("word " * 201))
        self.assertIsNotNone(fp.fingerprint("word " * 202))
        hashed = fp.fingerprint("word " * 202)
        assert hashed is not None
        self.assertEqual(hashed[1], 200)

    def test_the_same_body_hashes_the_same_in_another_process(self) -> None:
        script = (
            f"import sys; sys.path.insert(0, {str(CRAWLER_DIR)!r})\n"
            "from lncrawl.core.fingerprint import fingerprint\n"
            f"print(fingerprint({PLAIN!r}))\n"
        )
        output = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, check=True
        ).stdout.strip()
        self.assertEqual(output, str(fp.fingerprint(PLAIN)))

    def test_hamming_is_64_bit_whatever_the_storage_fold(self) -> None:
        # A signed value reaching the comparison must not read as "same text": both foldings
        # of one hash are distance 0, and two different hashes stay 64-bit apart.
        top = 2**64 - 1
        self.assertEqual(fp.hamming(top, fp.to_signed(top)), 0)
        self.assertEqual(fp.hamming(fp.to_signed(top), 0), 64)
        self.assertEqual(fp.hamming(fp.to_signed(1), 1), 0)
        self.assertFalse(fp.near_duplicate(fp.to_signed(top), 250, 0, 250))
        self.assertEqual(fp.to_signed(top), -1)

    def test_a_body_hashes_the_same_whatever_its_markup(self) -> None:
        # Markup, case and punctuation are normalized away before hashing, so the crawler's
        # HTML bodies and any plain-text copy of them fingerprint identically.
        plain = "the quick brown fox jumps over the lazy dog " * 40
        marked = "".join(
            "<p>" + sentence.upper() + "!</p>" for sentence in plain.split(". ")
        )
        self.assertEqual(fp.fingerprint(plain), fp.fingerprint(marked))
        # Normalization drops tags, punctuation, symbols, digits and case.
        self.assertEqual(fp.normalize("<p>Hello, world! 123</p>"), "hello world")

    def test_the_placeholder_body_has_no_tokens(self) -> None:
        self.assertEqual(fp.normalize(f"<p><i>{fp.FAIL_MESSAGE}</i></p>"), "")
        self.assertIsNone(fp.fingerprint(fp.FAIL_MESSAGE * 40))

    def test_a_han_body_is_shingled_as_character_three_grams(self) -> None:
        text = "天地玄黄宇宙洪荒" * 20
        tokens = fp.tokens(text)
        self.assertEqual(len(tokens), len(text) - 2)
        self.assertEqual(tokens[0], "天地玄")

    def test_a_kana_body_is_shingled_as_character_four_grams(self) -> None:
        text = "これはテストです" * 20
        tokens = fp.tokens(text)
        self.assertEqual(len(tokens), len(text) - 3)
        self.assertEqual(tokens[0], "これはテ")

    def test_a_latin_body_is_shingled_as_word_three_grams(self) -> None:
        tokens = fp.tokens("sun moon star river " * 50)
        self.assertEqual(
            tokens[:3], ["sun moon star", "moon star river", "star river sun"]
        )
        self.assertEqual(len(tokens), 200 - 2)

    def test_a_cyrillic_body_is_shingled_as_word_three_grams(self) -> None:
        tokens = fp.tokens("магия солнца и луны " * 50)
        self.assertEqual(tokens[0], "магия солнца и")
        self.assertEqual(len(tokens), 200 - 2)

    def test_a_vietnamese_body_is_shingled_as_word_three_grams(self) -> None:
        tokens = fp.tokens("cuộc đời của một chàng trai trẻ " * 40)
        self.assertEqual(tokens[0], "cuộc đời của")
        self.assertEqual(len(tokens), 280 - 2)

    def test_a_thai_body_is_shingled_as_character_seven_grams(self) -> None:
        text = "สวัสดีชาวโลกนี่คือการทดสอบ " * 20
        tokens = fp.tokens(text)
        spaceless = fp.normalize(text).replace(" ", "")
        self.assertEqual(len(tokens), len(spaceless) - 6)
        self.assertEqual(tokens[0], spaceless[:7])

    def test_norm_length_counts_shingles_in_every_script(self) -> None:
        hashed = fp.fingerprint("alpha beta gamma delta " * 100)
        assert hashed is not None
        self.assertEqual(hashed[1], 400 - 2)
        han = "天地玄黄宇宙洪荒日月山川" * 30
        han_hashed = fp.fingerprint(han)
        assert han_hashed is not None
        self.assertEqual(han_hashed[1], len(han) - 2)

    def test_arabic_tashkeel_does_not_change_the_fingerprint(self) -> None:
        plain = "كتاب المدرسة كبير جدا وجميل" * 30
        with_tashkeel = "كِتَابُ الْمَدْرَسَةِ كَبِيرٌ جِدًّا وَجَمِيلٌ" * 30
        self.assertEqual(fp.normalize(plain), fp.normalize(with_tashkeel))
        self.assertEqual(fp.fingerprint(plain), fp.fingerprint(with_tashkeel))


class NearDuplicateTests(SimpleTestCase):
    def test_the_same_text_spots_itself(self) -> None:
        hashed = fp.fingerprint(PLAIN)
        assert hashed is not None
        value, length = hashed
        self.assertTrue(fp.near_duplicate(value, length, value, length))
        self.assertFalse(fp.near_duplicate(None, length, value, length))
        self.assertFalse(fp.near_duplicate(value, 0, value, 0))

    def test_the_hamming_rule(self) -> None:
        self.assertEqual(fp.hamming(0b1011, 0b1001), 1)
        self.assertEqual(fp.NEAR_DUPLICATE_BITS, 8)
        hashed = fp.fingerprint(PLAIN)
        assert hashed is not None
        value, length = hashed
        # Eight bits apart is still the same text, nine is not.
        self.assertTrue(fp.near_duplicate(value, length, value ^ 0xFF, length))
        self.assertFalse(fp.near_duplicate(value, length, value ^ 0x1FF, length))

    def test_the_length_rule(self) -> None:
        hashed = fp.fingerprint(PLAIN)
        assert hashed is not None
        value, _length = hashed
        # The guard is +-20 % of the longer count: 190/1000 passes, 210/1000 fails.
        self.assertTrue(fp.near_duplicate(value, 810, value, 1000))
        self.assertFalse(fp.near_duplicate(value, 790, value, 1000))
        self.assertEqual(fp.LENGTH_TOLERANCE, 0.20)

    def test_the_threshold_is_pinned_to_its_derivation(self) -> None:
        # Post-fix measured negatives (dev library, stratified up to 60 chapters per novel,
        # 7 novels): the smallest distance over 20,256 same-novel and different-novel pairs
        # was 15 bits, so no measured negative falls at <= t + 2 for t = 8. The binomial
        # bound at the largest measured pair, 4707 chapters against 4707, passes at t = 8
        # (0.0062 <= 0.01) and fails at t = 9 (0.0392 > 0.01): the two numbers must move
        # together, so re-measure before editing either.
        bits = fp.NEAR_DUPLICATE_BITS
        self.assertEqual(bits, 8)
        pairs = 4707 * 4707
        tail = sum(comb(64, k) for k in range(bits + 1)) / 2**64
        self.assertLessEqual(tail * pairs, 0.01)
        tail_next = sum(comb(64, k) for k in range(bits + 2)) / 2**64
        self.assertGreater(tail_next * pairs, 0.01)
        self.assertGreater(15, bits + 2)

    def test_two_different_chapters_are_not_the_same_text(self) -> None:
        first = fp.fingerprint("sun moon star river " * 60)
        second = fp.fingerprint("blade dragon kingdom shadow " * 60)
        assert first is not None
        assert second is not None
        self.assertFalse(fp.near_duplicate(*first, *second))

    def test_an_edited_chapter_is_still_the_same_text(self) -> None:
        base = "the quick brown fox jumps over the lazy dog " * 40
        edited = base + "a short new paragraph closes the chapter " * 3
        base_hashed = fp.fingerprint(base)
        edited_hashed = fp.fingerprint(edited)
        assert base_hashed is not None
        assert edited_hashed is not None
        self.assertTrue(fp.near_duplicate(*base_hashed, *edited_hashed))


def _templated_chapter(
    seed: int,
    names: Sequence[str],
    places: Sequence[str],
    verbs: Sequence[str],
    objects_: Sequence[str],
) -> list[str]:
    """A long, prose-like chapter: 50 paragraphs of templated sentences (seeded)."""
    rng = random.Random(seed)  # noqa: S311 -- fixture data, not a security token

    def sentence() -> str:
        return (
            f"{rng.choice(names)} {rng.choice(verbs)} {rng.choice(objects_)} "
            f"when the rains came to {rng.choice(places)} and everyone in the valley "
            f"listened in silence during the long winter evening"
        )

    paragraphs = [" ".join(sentence() for _ in range(4)) for _ in range(50)]
    return paragraphs


class PerturbedPositivesTests(SimpleTestCase):
    NAMES = (
        "Elara",
        "Milo",
        "Sanna",
        "Tomas",
        "Priya",
        "Kenji",
        "Olga",
        "Rashid",
        "Inez",
        "Boris",
    )
    PLACES = (
        "the harbor",
        "a mountain village",
        "the old library",
        "a quiet valley",
        "the northern road",
        "a walled garden",
        "the river town",
        "a dark forest",
    )
    VERBS = (
        "found",
        "carried",
        "remembered",
        "described",
        "protected",
        "visited",
        "mentioned",
        "guarded",
        "opened",
        "followed",
    )
    OBJECTS = (
        "a silver key",
        "the lost letter",
        "an ancient map",
        "a small wooden box",
        "the royal seal",
        "a bundle of papers",
        "her journal",
        "the broken compass",
    )

    def setUp(self) -> None:
        self.paragraphs = _templated_chapter(
            1, self.NAMES, self.PLACES, self.VERBS, self.OBJECTS
        )
        self.base = "\n".join(f"<p>{paragraph}</p>" for paragraph in self.paragraphs)
        base_fp = fp.fingerprint(self.base)
        assert base_fp is not None
        self.base_fp: tuple[int, int] = base_fp

    def assert_same_text(self, body: str) -> None:
        hashed = fp.fingerprint(body)
        assert hashed is not None
        self.assertLessEqual(
            fp.hamming(self.base_fp[0], hashed[0]), fp.NEAR_DUPLICATE_BITS
        )
        self.assertTrue(fp.near_duplicate(*self.base_fp, *hashed))

    def test_a_footer_stays_the_same_text(self) -> None:
        footer = " ".join(
            [
                "thank",
                "you",
                "for",
                "reading",
                "this",
                "chapter",
                "at",
                "our",
                "website",
                "please",
                "support",
                "the",
                "translator",
                "by",
                "visiting",
                "the",
                "original",
                "site",
                "today",
            ]
            * 6
        )
        self.assertEqual(len(footer.split()), 114)
        self.assert_same_text(self.base + "\n" + footer)

    def test_an_ad_line_every_twenty_paragraphs_stays_the_same_text(self) -> None:
        with_ads = []
        for index, paragraph in enumerate(self.paragraphs):
            with_ads.append(paragraph)
            if (index + 1) % 20 == 0:
                with_ads.append(
                    "advertisement visit our sponsor for cheap coins and gems today only"
                )
        self.assert_same_text("\n".join(with_ads))

    def test_a_dropped_paragraph_stays_the_same_text(self) -> None:
        dropped = self.paragraphs[:25] + self.paragraphs[26:]
        self.assert_same_text("\n".join(dropped))

    def test_mangled_quotes_and_punctuation_stay_the_same_text(self) -> None:
        mangled = (
            self.base.replace(",", ";")
            .replace(".", "!")
            .replace("winter", "“winter”")
            .replace("valley", "‘valley’")
        )
        self.assert_same_text(mangled)

    def test_a_different_chapter_is_not_the_same_text(self) -> None:
        other = _templated_chapter(
            7,
            ["Amara", "Felix", "Nadia", "Ruben", "Tessa", "Uriel", "Vera", "Willem"],
            [
                "a desert oasis",
                "the glacier camp",
                "a floating market",
                "the salt flats",
                "a hidden canyon",
                "the lighthouse point",
                "a volcanic shore",
            ],
            ["buried", "painted", "shipped", "hidden", "traded", "planted", "sealed"],
            [
                "a crystal vial",
                "the bronze astrolabe",
                "a roll of silk",
                "the iron bell",
                "a pouch of saffron",
                "the carved drum",
            ],
        )
        hashed = fp.fingerprint("\n".join(other))
        assert hashed is not None
        self.assertGreater(
            fp.hamming(self.base_fp[0], hashed[0]), fp.NEAR_DUPLICATE_BITS
        )
        self.assertFalse(fp.near_duplicate(*self.base_fp, *hashed))


class SignedStorageTests(SimpleTestCase):
    def test_signed_folding_round_trips(self) -> None:
        for value in (0, 1, 2**63 - 1, 2**63, 2**64 - 1, 0xDEADBEEFCAFEBABE):
            with self.subTest(value=value):
                signed = fp.to_signed(value)
                self.assertGreaterEqual(signed, -(2**63))
                self.assertLess(signed, 2**63)
                self.assertEqual(fp.from_signed(signed), value)
