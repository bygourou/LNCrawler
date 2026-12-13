"""The deterministic MTL flags: disclosure, CJK residue, LLM leftovers.

These are report lines for `verify` and the triage script, never an action, so the tests pin
what each flag looks at and where the site-level threshold sits — not a verdict.

`mtl_flags` holds two regexes and the last class keeps them apart: `DISCLOSURE_RE` is the
disclosure, which the v2 adapter and the three sources use to set a novel-level
`translation_type = 'mtl'` (and the purge deletes on it), while `FLAG_DISCLOSURE_RE` is the step-3
evidence set. A mention of MTL ("read the MTL on Wuxiaworld") is evidence, never a verdict.
"""

from django.test import SimpleTestCase

from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()
from lncrawl.core import mtl_flags

CLEAN = "The captain raised his sword and the hall fell silent. " * 20


class ChapterFlagTests(SimpleTestCase):
    def test_a_clean_chapter_has_no_flag(self) -> None:
        self.assertEqual(mtl_flags.chapter_flags(CLEAN, "en"), set())

    def test_the_sites_own_disclosure(self) -> None:
        for body in (
            "Translator note: this is an MTL of the original.",
            "This was an edited-MTL, read at your own risk.",
            "机翻, please excuse the quality.",
            "Bản dịch này là dịch máy.",
            "MTL version, chapters are unedited.",
        ):
            with self.subTest(body=body):
                self.assertIn(
                    "disclosure", mtl_flags.chapter_flags(body + " " + CLEAN, "en")
                )

    def test_a_site_denying_mtl_is_not_a_disclosure(self) -> None:
        # The flag set lists the bare token `MTL`; the guards apply to it too, or the one flag
        # that decides a site on its own would fire on "no MTL here, all hand-translated".
        for body in (
            "It is better than MTL.",
            "No MTL: every chapter here is hand-translated.",
            "This is not an MTL.",
            "Unlike MTL, we keep the honorifics.",
            "MTL readers will like this one.",
        ):
            with self.subTest(body=body):
                self.assertIsNone(mtl_flags.DISCLOSURE_RE.search(body))
                self.assertNotIn(
                    "disclosure", mtl_flags.chapter_flags(CLEAN + " " + body, "en")
                )
        # The plain claim, the acronym alone, and the other catalogue languages still fire.
        for body in (
            "It is an MTL.",
            "MTL version, unedited.",
            "This was an edited-MTL.",
        ):
            with self.subTest(body=body):
                self.assertIn(
                    "disclosure", mtl_flags.chapter_flags(CLEAN + " " + body, "en")
                )

    def test_cjk_residue_only_outside_a_cjk_language(self) -> None:
        residue = CLEAN + "天海夜行" * 8
        self.assertIn("cjk_residue", mtl_flags.chapter_flags(residue, "en"))
        self.assertNotIn("cjk_residue", mtl_flags.chapter_flags(residue, "zh"))
        self.assertNotIn("cjk_residue", mtl_flags.chapter_flags(residue, "ja"))
        self.assertNotIn("cjk_residue", mtl_flags.chapter_flags(residue, "ko"))
        # Under the 1 % share, and an unknown language counts as non-CJK.
        self.assertNotIn("cjk_residue", mtl_flags.chapter_flags(CLEAN + "天海", "en"))
        self.assertIn("cjk_residue", mtl_flags.chapter_flags(residue, None))

    def test_llm_leftovers(self) -> None:
        for body in (
            "Here is the translation: the captain raised his sword.",
            "As an AI language model, I cannot translate this chapter.",
            "Note: this translation was produced automatically.",
        ):
            with self.subTest(body=body):
                self.assertIn("llm_leftover", mtl_flags.chapter_flags(body, "en"))


class VerdictVersusFlagTests(SimpleTestCase):
    """The regex convicts a novel; the flag set only bears witness."""

    # Three real shapes a synopsis or a chapter uses while *mentioning* MTL, not disclosing it.
    MENTIONS = (
        "The previous translator dropped it; read the MTL on Wuxiaworld before chapter 50.",
        "This MTL is better than the official one.",
        "Machine-translated? No, hand-translated. We mention MTL only to deny it.",
        # The naked acronym is evidence too: the regex wants a disclosure phrase around it.
        "MTL version, chapters are unedited.",
    )

    def test_the_verdict_regex_rejects_a_mention(self) -> None:
        for text in self.MENTIONS:
            with self.subTest(text=text):
                self.assertIsNone(mtl_flags.DISCLOSURE_RE.search(text))

    def test_the_flag_set_still_sees_a_mention(self) -> None:
        for text in self.MENTIONS:
            with self.subTest(text=text):
                self.assertIsNotNone(mtl_flags.FLAG_DISCLOSURE_RE.search(text))
                self.assertIn("disclosure", mtl_flags.chapter_flags(text, "en"))

    def test_a_disclosure_is_both(self) -> None:
        for text in (
            "This is an MTL.",
            "This was an edited-MTL.",
            "This will be an MTL.",
        ):
            with self.subTest(text=text):
                self.assertIsNotNone(mtl_flags.DISCLOSURE_RE.search(text))
                self.assertIsNotNone(mtl_flags.FLAG_DISCLOSURE_RE.search(text))


class FlagsReportTests(SimpleTestCase):
    def test_the_report_counts_every_flag(self) -> None:
        report = mtl_flags.flags_report(
            [
                CLEAN,
                CLEAN,
                CLEAN + "天海夜行" * 8,
                "Here is the translation.",
                "This is an MTL.",
            ],
            "en",
        )
        self.assertEqual(report["chapters"], 5)
        self.assertEqual(report["cjk_residue"], 1)
        self.assertEqual(report["llm_leftover"], 1)
        self.assertEqual(report["disclosure"], 1)
        self.assertTrue(mtl_flags.flagged(report))

    def test_the_threshold_counts_chapters_not_flags(self) -> None:
        # The count is a per-chapter union: one chapter showing both is still one chapter.
        bodies = [CLEAN] * 9 + [CLEAN + "天海夜行" * 8 + " Here is the translation."]
        report = mtl_flags.flags_report(bodies, "en")
        self.assertEqual((report["cjk_residue"], report["llm_leftover"]), (1, 1))
        self.assertEqual(report["residue_or_leftover"], 1)
        self.assertFalse(mtl_flags.flagged(report))

    def test_a_site_is_flagged_by_residue_at_a_fifth_of_the_chapters(self) -> None:
        two_of_ten = [CLEAN] * 8 + [CLEAN + "天海夜行" * 8] * 2
        self.assertEqual(mtl_flags.flags_report(two_of_ten, "en")["cjk_residue"], 2)
        self.assertTrue(mtl_flags.flagged(mtl_flags.flags_report(two_of_ten, "en")))
        one_of_ten = [CLEAN] * 9 + [CLEAN + "天海夜行" * 8]
        self.assertFalse(mtl_flags.flagged(mtl_flags.flags_report(one_of_ten, "en")))

    def test_one_disclosure_flags_the_site(self) -> None:
        report = mtl_flags.flags_report(
            [CLEAN] * 49 + ["This was an edited-MTL."], "en"
        )
        self.assertTrue(mtl_flags.flagged(report))

    def test_an_empty_report_flags_nothing(self) -> None:
        self.assertFalse(mtl_flags.flagged(mtl_flags.flags_report([], "en")))
