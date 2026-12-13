"""`verify`: one scorecard per source, pass/fail, no human reading.

Two things are pinned here. First the **shape**: every check is reported on every
run, in scorecard order, and a check whose denominator is empty is `n/a` — never a silent
pass. Second the **verdicts**: one deliberately broken record per check family, each asserting
the verdict of *its* check (and that the break did not move the others for free).

The fixture is a `meta.json` plus `json/00001.json` body files in a temporary folder — the
layout a crawl leaves behind — so every test goes through the real read path (`read_record`,
`body_path`, `iter_source_chapters`) rather than through hand-built objects.

Three English passages and three German ones are the bodies. The English ones carry ≥ 200
tokens (the fingerprint floor) and were measured against the rule once: hamming 5, 6, 9, so
no pair is a near-duplicate and the duplicate check starts clean. Nothing here depends on the
network; the live-only checks have their own tests.
"""

import io
import json
import shutil
import subprocess
import tempfile
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, cast
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase

from lncrawler_api.utils import chapter_utils
from lncrawler_api.utils.crawler_path import ensure_crawler_on_path
from lncrawler_api.verify import (
    Check,
    RecordError,
    Scorecard,
    VerifyError,
    load_record,
    verify_offline,
)
from lncrawler_api.verify import checks as verify_checks
from lncrawler_api.verify import language as language_reader
from lncrawler_api.verify.bodies import Bodies
from lncrawler_api.verify.checks import (
    CHECK_NAMES,
    FAIL,
    GATE_CHECKS,
    INFO,
    INFO_CHECKS,
    NA,
    PASS,
)

ensure_crawler_on_path()
from lncrawl.core.record import RECORD_VERSION

BODIES = [
    """The lamp room smelled of hot brass and salt. Elias climbed the last iron stair with the oil can
    hooked over his elbow and set it down beside the lens without a sound, because the gulls nested
    under the gallery and a dropped can would wake every one of them. Outside, the sea moved in long
    grey folds toward the rocks, and the wind carried the sound of a bell buoy three miles out. He
    trimmed the wick, watched the flame take, and turned the crank until the great glass began its
    slow revolution. Light swept the water, picked out the broken teeth of the reef, went on to the
    empty horizon, and came back. Nothing crossed it. He wrote the hour in the log, added the wind's
    direction, the height of the swell, and the fact that the supply boat had not come, then sat on
    the wooden stool with his back to the warm housing. In the morning he would row out to the buoy
    and see what the weather had done to it. For now there was tea in the tin pot, a heel of bread,
    and the patient arithmetic of the light, keeping its appointments with a coast that mostly slept.""",
    """Mira unlocked the shop at four and the ovens were already warm from the banked fire. She
    measured flour into the great wooden trough, added water, salt and the sponge she had left to
    rise the night before, and worked it with both hands until the dough came away clean from the
    boards. The kitchen smelled of yeast and cardamom. Through the window the street lamps still
    burned and a cat sat on the step of the printer's shop, waiting for nothing in particular. She
    shaped the first loaves, scored them with a thin blade, and slid them into the oven on the long
    wooden peel. While they baked she kneaded the sweet dough for the morning buns, rolled it thin,
    brushed it with butter, scattered sugar and cinnamon over the sheet, and coiled it into a dozen
    snails. The bell over the door rang at half past five and old Tomas came in stamping snow from
    his boots, wanting his usual rye and a paper, and told her the river had frozen all the way to
    the mill. By seven the trays were empty again and the whole street smelled of bread, which she
    considered a decent enough monument for a Tuesday. She stacked the last tray by the window,
    wiped the counter twice, and hung the apron on its hook behind the door.""",
    """The map said the ridge ran north for another mile before it turned, and the map was wrong.
    Iona folded it carefully into the oilskin, wedged the packet under the top strap of her pack,
    and followed the stones instead, because stones do not lie about where they have been pushed.
    The slope steepened, the grass gave out, and she crossed a long shelf of black rock still cold
    from the night. Below her the valley held a lake the colour of tin, and above her the summit
    wore a cap of cloud that had not moved since dawn. She set her boots where the scree had
    settled, counted her breaths, and reached the shoulder a little before noon, where the wind
    changed direction and brought the smell of pine and wet stone from the far side of the
    mountain. There she sat, drank the last of the water, and drew what she could see: the fold of
    the pass, the little river braiding through the meadow, the two farms with their roofs of grey
    slate. The true ridge, she wrote in the margin, lies a quarter mile east of the survey, and the
    map would have to be corrected by someone with better boots and a worse temper. The pencil
    broke before she finished the line, so she sharpened it with the small knife and began again,
    more slowly this time.""",
]

GERMAN = [
    """Der Leuchtturmwärter stieg die eiserne Treppe hinauf und stellte die Ölkanne neben die Linse,
    ohne ein Geräusch zu machen, weil die Möwen unter der Galerie nisteten und eine fallende Kanne
    jede von ihnen geweckt hätte. Draußen bewegte sich das Meer in langen grauen Falten gegen die
    Felsen, und der Wind trug das Läuten einer Glocke von See heran. Er putzte den Docht, wartete,
    bis die Flamme faßte, und drehte dann die Kurbel, bis das große Glas langsam zu kreisen begann.
    Das Licht strich über das Wasser, fand die Zähne des Riffs und kehrte zurück.""",
    """Mira öffnete den Laden um vier Uhr, und die Öfen waren von der Glut der Nacht noch warm. Sie
    wog Mehl in den großen Holztrog, gab Wasser, Salz und den Sauerteig vom Vorabend dazu und
    knetete den Teig, bis er sich sauber von den Brettern löste. In der Küche roch es nach Hefe und
    Kardamom, und hinter dem Fenster brannten die Straßenlaternen noch. Sie formte die ersten Laibe,
    ritzte sie mit einer dünnen Klinge und schob sie auf dem langen Holzbrett in den Ofen.""",
    """Die Karte sagte, der Grat liefe noch eine Meile nach Norden, bevor er sich wendete, und die
    Karte war falsch. Iona faltete sie sorgfältig in das Ölzeug, schob das Päckchen unter den
    obersten Riemen ihres Rucksacks und folgte stattdessen den Steinen, weil Steine nicht lügen.
    Der Hang wurde steiler, das Gras hörte auf, und sie überquerte ein langes Band aus schwarzem
    Fels, das von der Nacht noch kalt war. Unter ihr lag ein See von der Farbe des Zinns.""",
]

FOOTER = "<p>Read more of this story at example.test tonight</p>"


def body_of(index: int) -> str:
    return BODIES[index % len(BODIES)]


def chapter(index: int, **overrides: Any) -> dict[str, Any]:
    fields = {
        "key": f"/novel/the-storm/{index}",
        "url": f"https://example.test/novel/the-storm/{index}",
        "title": f"Chapter {index}: The Storm",
        "number": str(index),
        "number_source": "site",
    }
    fields.update(overrides)
    return fields


def record(
    chapters: list[dict[str, Any]] | None = None, **overrides: Any
) -> dict[str, Any]:
    """A healthy v3 record: one volume with a cover, genres, groups, numbered site chapters."""
    payload = {
        "record_version": RECORD_VERSION,
        "novel": {
            "title": "The Storm",
            "url": "https://example.test/novel/the-storm",
            "source_key": "example.test",
            "language": "en",
            "genres": ["Fantasy"],
            "groups": ["The Team"],
        },
        "volumes": [
            {
                "id": 1,
                "number": "1",
                "title": "Volume 1",
                "cover_url": "https://example.test/v1.jpg",
            }
        ],
        "chapters": chapters
        if chapters is not None
        else [chapter(1), chapter(2), chapter(3)],
        "crawl": {"completed": True},
    }
    payload.update(overrides)
    return payload


def v2_meta(chapters: int = 3, **overrides: Any) -> dict[str, Any]:
    """The v2 shape a crawl wrote before records carried a version: no record_version, bodies by position.

    Offline runs refuse it instead of mapping it.
    """
    payload: dict[str, Any] = {
        "novel": {
            "title": "The Storm",
            "url": "https://example.test/novel/the-storm",
            "authors": ["A. Writer"],
            "language": "en",
            "novel_tags": ["Action"],
            "status": "Ongoing",
            "volumes": [{"id": 1, "title": "Volume 1"}],
            "chapters": [
                {
                    "id": index,
                    "url": f"https://example.test/novel/the-storm/{index}",
                    "title": f"Chapter {index}: The Storm",
                    "volume": 1,
                    "success": True,
                }
                for index in range(1, chapters + 1)
            ],
        },
        "session": {"completed": True},
    }
    payload["novel"].update(overrides)
    return payload


class VerifyFixtureTests(SimpleTestCase):
    """A record and its bodies on disk, and the scorecard of verifying that folder."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        # The library layout: <root>/<novel>/<source>/meta.json.
        self.library = Path(self.temporary.name)
        self.folder = self.library / "the storm" / "example.test"
        (self.folder / "json").mkdir(parents=True)

    def write(
        self, payload: dict[str, Any], bodies: Mapping[int, str | None] | None = None
    ) -> Scorecard:
        """Write the record and one body file per chapter, then verify the record."""
        path = self.folder / "meta.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        if bodies is None:
            chapters = (
                payload.get("chapters")
                or (payload.get("novel") or {}).get("chapters")
                or []
            )
            bodies = {
                position: body_of(position - 1)
                for position in range(1, len(chapters) + 1)
            }
        for position, body in bodies.items():
            if body is None:
                continue
            (self.folder / "json" / f"{position:05d}.json").write_text(
                json.dumps({"body": body}), encoding="utf-8"
            )
        return verify_offline(str(path))

    def check(self, scorecard: Scorecard, name: str) -> Check:
        for item in scorecard.checks:
            if item.name == name:
                return item
        self.fail(
            f"{name} is not in the scorecard: {[c.name for c in scorecard.checks]}"
        )

    def verdicts(self, scorecard: Scorecard) -> dict[str, str]:
        return {item.name: item.verdict for item in scorecard.checks}


class ScorecardShapeTests(VerifyFixtureTests):
    def test_a_healthy_record_passes_every_check_it_can_answer(self) -> None:
        scorecard = self.write(record())
        self.assertEqual(
            scorecard.failures, [], [item.detail for item in scorecard.failures]
        )
        # The gate checks say pass/fail; every other answerable check says info
        # (its threshold outcome is in `threshold`, pinned in the JSON test below).
        self.assertEqual(
            self.verdicts(scorecard),
            {
                "record": PASS,
                "title": PASS,
                "volumes": INFO,
                "genres": INFO,
                "groups": INFO,
                "volume_covers": INFO,
                "chapter_numbers": INFO,
                "search": NA,
                "browse": NA,
                "order": INFO,
                "number_parse": INFO,
                "gaps": INFO,
                "duplicate_bodies": PASS,
                "footer_line": PASS,
                "short_chapters": PASS,
                "language": PASS,
                "cover": NA,
                "locked": NA,
                "mtl_flags": INFO,
            },
        )
        self.assertEqual(scorecard.chapters, 3)
        self.assertEqual(scorecard.bodies_read, 3)
        self.assertEqual(scorecard.language, "en")

    def test_every_check_is_reported_in_the_specs_order(self) -> None:
        scorecard = self.write(record())
        self.assertEqual([item.name for item in scorecard.checks], list(CHECK_NAMES))
        self.assertTrue(all(item.detail for item in scorecard.checks))

    def test_the_json_scorecard_carries_the_same_lines(self) -> None:
        scorecard = self.write(record())
        payload = scorecard.to_json()
        self.assertEqual(payload["source"], "example.test")
        self.assertEqual(payload["mode"], "offline")
        self.assertEqual(payload["verdict"], PASS)
        self.assertEqual(payload["counts"], {"pass": 6, "fail": 0, "n/a": 4, "info": 9})
        # The gate mapping, per check: `gate` names the deciding checks, `threshold`
        # keeps the pass/fail outcome an old reader parsed from `verdict`.
        by_name = {item["name"]: item for item in payload["checks"]}
        self.assertTrue(by_name["record"]["gate"])
        self.assertFalse(by_name["volumes"]["gate"])
        self.assertEqual(by_name["volumes"]["threshold"], PASS)
        self.assertEqual(by_name["record"]["threshold"], PASS)
        self.assertEqual(by_name["search"]["threshold"], NA)
        self.assertEqual(
            [item["name"] for item in payload["checks"]], list(CHECK_NAMES)
        )
        self.assertIn("chapters", payload["mtl_flags"])
        self.assertEqual(json.loads(json.dumps(payload)), payload)

    def test_the_text_scorecard_has_one_line_per_check_plus_the_verdict(self) -> None:
        scorecard = self.write(record())
        lines = scorecard.to_text().splitlines()
        self.assertEqual(len(lines), len(CHECK_NAMES) + 2)
        self.assertIn(
            "example.test — offline, 3 chapters, 3 bodies, language en", lines[0]
        )
        self.assertTrue(lines[1].startswith("PASS  record"))
        self.assertTrue(lines[2].startswith("PASS  title"))
        self.assertIn("0 gate failures, 0 notes, 4 n/a — PASS", lines[-1])

    def test_a_failing_check_turns_the_verdict_into_fail(self) -> None:
        # A gate check (here: a short body) fails the run; an informational one does not.
        scorecard = self.write(
            record(), bodies={1: "Only two", 2: BODIES[1], 3: BODIES[2]}
        )
        self.assertFalse(scorecard.passes)
        self.assertEqual([item.name for item in scorecard.failures], ["short_chapters"])
        self.assertTrue(scorecard.to_text().splitlines()[-1].endswith("— FAIL"))
        self.assertIn("1 gate failure, 0 notes", scorecard.to_text().splitlines()[-1])

    def test_a_body_file_named_by_the_record_is_read(self) -> None:
        chapters = [
            chapter(1, body_file="json/deadbeef00000001.json"),
            chapter(2, body_file="json/deadbeef00000002.json"),
            chapter(3, body_file="json/deadbeef00000003.json"),
        ]
        payload = record(chapters=chapters)
        path = self.folder / "meta.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        for index, body in enumerate(BODIES, start=1):
            (self.folder / "json" / f"deadbeef0000000{index}.json").write_text(
                json.dumps({"body": body}), encoding="utf-8"
            )
        scorecard = verify_offline(str(path))
        self.assertEqual(scorecard.bodies_read, 3)
        self.assertEqual(self.check(scorecard, "short_chapters").verdict, PASS)

    def test_a_v2_meta_json_is_refused_cleanly(self) -> None:
        # Offline records are v3-only, so a v2 file fails the `record`
        # check with the clear refusal and every other check is n/a — no body is read.
        scorecard = self.write(v2_meta())
        record_check = self.check(scorecard, "record")
        self.assertEqual(record_check.verdict, FAIL)
        self.assertIn("record_version None", record_check.detail)
        self.assertIn("no longer supported", record_check.detail)
        self.assertEqual(scorecard.bodies_read, 0)
        self.assertEqual(scorecard.chapters, 0)
        others = [item for item in scorecard.checks if item.name != "record"]
        self.assertTrue(
            all(item.verdict == NA for item in others), self.verdicts(scorecard)
        )
        self.assertFalse(scorecard.passes)
        self.assertEqual([item.name for item in scorecard.failures], ["record"])

    def test_a_v3_record_with_empty_fields_reports_info_not_na(self) -> None:
        # A v3 record that happens to carry nothing (no genres, no groups, no volume
        # cover, no site number) reports `info`: emptiness is measured, not `n/a`.
        # The `n/a` side of that boundary is live-only now (an adapter-produced
        # record) and is pinned in test_verify_live.
        payload = record(
            chapters=[chapter(index, number_source="parsed") for index in (1, 2, 3)]
        )
        payload["novel"]["genres"] = []
        payload["novel"]["groups"] = []
        payload["volumes"] = [{"id": 1, "number": "1", "title": "Volume 1"}]
        v3 = self.write(payload)
        for name in ("genres", "groups", "volume_covers", "chapter_numbers"):
            with self.subTest(check=name):
                self.assertEqual(self.check(v3, name).verdict, INFO)
                self.assertEqual(self.check(v3, name).threshold, FAIL)


class BrokenRecordTests(VerifyFixtureTests):
    """One broken record per check family: the matching check must be the one that fails."""

    def test_a_record_that_does_not_validate_fails_only_the_record_check(self) -> None:
        payload = record()
        payload["novel"]["novel_title"] = "a v2 spelling"
        scorecard = self.write(payload)
        self.assertEqual(self.check(scorecard, "record").verdict, FAIL)
        self.assertIn("novel_title", self.check(scorecard, "record").detail)
        others = [item for item in scorecard.checks if item.name != "record"]
        self.assertTrue(
            all(item.verdict == NA for item in others), self.verdicts(scorecard)
        )

    def test_a_record_version_we_do_not_read_fails_the_record_check(self) -> None:
        scorecard = self.write(record(record_version=2))
        self.assertEqual(self.check(scorecard, "record").verdict, FAIL)
        self.assertIn("record_version", self.check(scorecard, "record").detail)
        self.assertEqual(self.check(scorecard, "volumes").verdict, NA)

    def test_no_json_at_all_is_a_record_failure(self) -> None:
        path = self.folder / "meta.json"
        path.write_text("{not json", encoding="utf-8")
        scorecard = verify_offline(str(path))
        self.assertEqual(self.check(scorecard, "record").verdict, FAIL)
        self.assertIn("not JSON", self.check(scorecard, "record").detail)

    def test_a_reduced_table_of_contents_reports_volumes_as_info(self) -> None:
        scorecard = self.write(record(volumes=[]))
        self.assertEqual(self.check(scorecard, "volumes").verdict, INFO)
        self.assertEqual(self.check(scorecard, "volumes").threshold, FAIL)
        self.assertEqual(self.check(scorecard, "volume_covers").verdict, INFO)
        self.assertIn("0 volume(s)", self.check(scorecard, "volumes").detail)
        self.assertEqual(self.check(scorecard, "order").verdict, INFO)
        self.assertEqual(self.check(scorecard, "order").threshold, PASS)
        self.assertTrue(scorecard.passes, [item.detail for item in scorecard.failures])

    def test_no_genres_or_groups_reports_those_two_checks_as_info(self) -> None:
        payload = record()
        payload["novel"]["genres"] = []
        payload["novel"]["groups"] = []
        scorecard = self.write(payload)
        self.assertEqual(self.check(scorecard, "genres").verdict, INFO)
        self.assertEqual(self.check(scorecard, "genres").threshold, FAIL)
        self.assertEqual(self.check(scorecard, "groups").verdict, INFO)
        self.assertEqual(self.check(scorecard, "volumes").verdict, INFO)
        self.assertEqual(self.check(scorecard, "volumes").threshold, PASS)

    def test_no_volume_cover_reports_volume_covers_as_info_only(self) -> None:
        volume = {"id": 1, "number": "1", "title": "Volume 1"}
        scorecard = self.write(record(volumes=[volume]))
        self.assertEqual(self.check(scorecard, "volume_covers").verdict, INFO)
        self.assertEqual(self.check(scorecard, "volume_covers").threshold, FAIL)
        self.assertEqual(self.check(scorecard, "volumes").verdict, INFO)
        self.assertEqual(self.check(scorecard, "volumes").threshold, PASS)

    def test_numbers_the_parser_guessed_report_chapter_numbers_as_info_only(
        self,
    ) -> None:
        chapters = [chapter(index, number_source="parsed") for index in (1, 2, 3)]
        scorecard = self.write(record(chapters=chapters))
        self.assertEqual(self.check(scorecard, "chapter_numbers").verdict, INFO)
        self.assertEqual(self.check(scorecard, "chapter_numbers").threshold, FAIL)
        self.assertIn("0.0%", self.check(scorecard, "chapter_numbers").detail)
        self.assertEqual(self.check(scorecard, "number_parse").verdict, INFO)
        self.assertEqual(self.check(scorecard, "number_parse").threshold, PASS)

    def test_a_numbering_gap_reports_gaps_as_info(self) -> None:
        chapters = [chapter(index) for index in (1, 2, 3, 4, 9)]
        scorecard = self.write(record(chapters=chapters))
        gaps = self.check(scorecard, "gaps")
        self.assertEqual(gaps.verdict, INFO)
        self.assertEqual(gaps.threshold, FAIL)
        self.assertIn("4 of 9 integers missing", gaps.detail)
        self.assertEqual(self.check(scorecard, "order").verdict, INFO)
        self.assertEqual(self.check(scorecard, "order").threshold, PASS)

    def test_a_regressed_number_reports_order_as_info(self) -> None:
        # A chapter reposted under a number already used: the last one drops below the run's
        # top. `gaps` drops the restart, so only `order` has something to say.
        chapters = [chapter(index) for index in (1, 2, 3, 4, 2)]
        scorecard = self.write(record(chapters=chapters))
        order = self.check(scorecard, "order")
        self.assertEqual(order.verdict, INFO)
        self.assertEqual(order.threshold, FAIL)
        self.assertIn("75.0% of 4 adjacent main pairs", order.detail)
        self.assertIn("1 decreasing", order.detail)
        self.assertEqual(self.check(scorecard, "gaps").verdict, INFO)
        self.assertEqual(self.check(scorecard, "gaps").threshold, PASS)

    def test_titles_without_a_number_report_number_parse_as_info_and_empty_the_counting_checks(
        self,
    ) -> None:
        chapters = [
            chapter(
                index,
                title=f"An interlude, the {index}th",
                number=None,
                number_source="none",
            )
            for index in (1, 2, 3)
        ]
        scorecard = self.write(record(chapters=chapters))
        self.assertEqual(self.check(scorecard, "number_parse").verdict, INFO)
        self.assertEqual(self.check(scorecard, "number_parse").threshold, FAIL)
        self.assertIn(
            "0.0% of 3 main chapters", self.check(scorecard, "number_parse").detail
        )
        # Nothing is numbered, so order and gaps have no denominator at all.
        self.assertEqual(self.check(scorecard, "order").verdict, NA)
        self.assertEqual(self.check(scorecard, "gaps").verdict, NA)

    def test_a_duplicated_body_fails_duplicate_bodies(self) -> None:
        scorecard = self.write(
            record(), bodies={1: BODIES[0], 2: BODIES[0], 3: BODIES[1]}
        )
        duplicates = self.check(scorecard, "duplicate_bodies")
        self.assertEqual(duplicates.verdict, FAIL)
        self.assertFalse(scorecard.passes)
        self.assertEqual(
            [item.name for item in scorecard.failures], ["duplicate_bodies"]
        )
        self.assertIn("1 of 3 fingerprinted bodies", duplicates.detail)
        self.assertEqual(self.check(scorecard, "footer_line").verdict, PASS)

    def test_a_leaked_footer_line_fails_footer_line(self) -> None:
        # A shared footer also pulls the fingerprints together (measured: passage 0 and 1
        # drop from hamming 5 to 3 with the footer appended), so this fixture uses the short
        # German bodies and declares German: no pair is fingerprinted, and the footer check is
        # the only one with something to say.
        payload = record()
        payload["novel"]["language"] = "de"
        bodies = {index: GERMAN[index - 1] + FOOTER for index in (1, 2, 3)}
        scorecard = self.write(payload, bodies=bodies)
        footer = self.check(scorecard, "footer_line")
        self.assertEqual(footer.verdict, FAIL)
        self.assertIn("example.test tonight", footer.detail)
        self.assertIn("3/3", footer.detail)
        self.assertEqual(self.check(scorecard, "duplicate_bodies").verdict, NA)
        self.assertEqual(self.check(scorecard, "language").verdict, PASS)
        self.assertFalse(scorecard.passes)
        self.assertEqual([item.name for item in scorecard.failures], ["footer_line"])

    def test_a_short_chapter_fails_short_chapters(self) -> None:
        bodies = {1: BODIES[0], 2: "Only two", 3: BODIES[2]}
        scorecard = self.write(record(), bodies=bodies)
        short = self.check(scorecard, "short_chapters")
        self.assertEqual(short.verdict, FAIL)
        self.assertFalse(scorecard.passes)
        self.assertIn("2 words", short.detail)
        self.assertEqual(self.check(scorecard, "footer_line").verdict, PASS)

    def test_a_body_in_another_language_fails_the_language_check(self) -> None:
        bodies = {index: GERMAN[index - 1] for index in (1, 2, 3)}
        scorecard = self.write(record(), bodies=bodies)
        language = self.check(scorecard, "language")
        self.assertEqual(language.verdict, FAIL)
        self.assertFalse(scorecard.passes)
        self.assertIn("0/3 samples read en", language.detail)

    def test_a_locked_chapter_with_a_body_reports_locked_as_info(self) -> None:
        chapters = [chapter(1), chapter(2, locked=True), chapter(3)]
        scorecard = self.write(record(chapters=chapters))
        locked = self.check(scorecard, "locked")
        self.assertEqual(locked.verdict, INFO)
        self.assertEqual(locked.threshold, FAIL)
        self.assertIn("1 locked chapter(s), 1 with a body", locked.detail)

    def test_a_locked_chapter_without_a_body_meets_the_locked_threshold(self) -> None:
        chapters = [chapter(1), chapter(2, locked=True), chapter(3)]
        scorecard = self.write(
            record(chapters=chapters), bodies={1: BODIES[0], 2: None, 3: BODIES[2]}
        )
        self.assertEqual(self.check(scorecard, "locked").verdict, INFO)
        self.assertEqual(self.check(scorecard, "locked").threshold, PASS)
        self.assertIn(
            "1 locked chapter(s), 0 with a body", self.check(scorecard, "locked").detail
        )

    def test_no_main_chapter_makes_the_main_chapter_checks_not_applicable(self) -> None:
        chapters = [chapter(index, kind="side") for index in (1, 2, 3)]
        scorecard = self.write(record(chapters=chapters))
        for name in ("chapter_numbers", "order", "number_parse", "short_chapters"):
            with self.subTest(check=name):
                self.assertEqual(self.check(scorecard, name).verdict, NA)
        self.assertIn(
            "no kind = main chapter", self.check(scorecard, "number_parse").detail
        )
        # `gaps` is a kind = main check like its neighbours: numbered side chapters
        # (their own "Extra" sequence) must not fill or sink the main numbering.
        self.assertEqual(self.check(scorecard, "gaps").verdict, NA)
        self.assertIn("no numbered main chapter", self.check(scorecard, "gaps").detail)
        # The body checks that are not main-only do not care about the kind.
        self.assertEqual(self.check(scorecard, "footer_line").verdict, PASS)

    def test_a_record_with_no_chapter_at_all_reports_every_check_as_not_applicable(
        self,
    ) -> None:
        scorecard = self.write(record(chapters=[]))
        for name in (
            "chapter_numbers",
            "order",
            "number_parse",
            "gaps",
            "duplicate_bodies",
            "footer_line",
            "short_chapters",
            "language",
        ):
            with self.subTest(check=name):
                self.assertEqual(self.check(scorecard, name).verdict, NA)
        self.assertEqual(self.check(scorecard, "volumes").verdict, INFO)
        self.assertEqual(self.check(scorecard, "volumes").threshold, PASS)
        # ...except `title`, the gate clause "title and ≥ 1 chapter": no chapter listed
        # is a gate failure, not an `n/a`.
        title = self.check(scorecard, "title")
        self.assertEqual(title.verdict, FAIL)
        self.assertIn("0 chapters", title.detail)
        self.assertFalse(scorecard.passes)


class BodyHonestyTests(VerifyFixtureTests):
    """The body checks measure the bodies read — not the record's claims about them."""

    def test_a_record_word_count_cannot_hide_a_short_body(self) -> None:
        # Bodies are 2 words, the record claims 1000: measured from the text, it fails.
        chapters = [chapter(i, word_count=1000) for i in (1, 2, 3)]
        bodies = {1: BODIES[0], 2: "Only two", 3: BODIES[2]}
        scorecard = self.write(record(chapters=chapters), bodies=bodies)
        short = self.check(scorecard, "short_chapters")
        self.assertEqual(short.verdict, FAIL)
        self.assertIn("2 words", short.detail)

    def test_record_fingerprints_cannot_hide_a_duplicated_body(self) -> None:
        # Distinct record fingerprints/norm_lengths, identical bodies: measured, they
        # are near-duplicates and the check fails on the text.
        chapters = [
            chapter(i, fingerprint=1000 * i + 7, norm_length=300 + i) for i in (1, 2, 3)
        ]
        bodies = {1: BODIES[0], 2: BODIES[0], 3: BODIES[1]}
        scorecard = self.write(record(chapters=chapters), bodies=bodies)
        duplicates = self.check(scorecard, "duplicate_bodies")
        self.assertEqual(duplicates.verdict, FAIL)
        self.assertIn("1 of 3 fingerprinted bodies", duplicates.detail)

    def test_a_missing_body_counts_as_zero_words(self) -> None:
        # 1 of 3 bodies present: the two absent unlocked main chapters are 0-word
        # chapters, not invisible — the denominator is the chapters attempted.
        scorecard = self.write(record(), bodies={1: BODIES[0]})
        short = self.check(scorecard, "short_chapters")
        self.assertEqual(short.verdict, FAIL)
        self.assertIn("2 of 3 main bodies under 50 words", short.detail)
        self.assertIn("(0 words)", short.detail)

    def test_a_missing_locked_chapter_is_exempt_from_short_chapters(self) -> None:
        chapters = [chapter(1), chapter(2, locked=True), chapter(3)]
        scorecard = self.write(
            record(chapters=chapters), bodies={1: BODIES[0], 3: BODIES[2]}
        )
        self.assertEqual(self.check(scorecard, "short_chapters").verdict, PASS)
        self.assertEqual(self.check(scorecard, "locked").verdict, INFO)
        self.assertEqual(self.check(scorecard, "locked").threshold, PASS)

    def test_two_chapters_sharing_one_body_file_are_both_attempted(self) -> None:
        # Chapter 2 (locked) shares chapter 1's body_file: the second chapter must not
        # be silently dropped by a name->index map — `locked` sees its body and fails.
        chapters = [
            chapter(1, body_file="json/shared.json"),
            chapter(2, body_file="json/shared.json", locked=True),
            chapter(3),
        ]
        path = self.folder / "meta.json"
        path.write_text(json.dumps(record(chapters=chapters)), encoding="utf-8")
        (self.folder / "json" / "shared.json").write_text(
            json.dumps({"body": BODIES[0]}), encoding="utf-8"
        )
        (self.folder / "json" / "00003.json").write_text(
            json.dumps({"body": BODIES[2]}), encoding="utf-8"
        )
        scorecard = verify_offline(str(path))
        self.assertEqual(scorecard.bodies_read, 3)
        locked = self.check(scorecard, "locked")
        self.assertEqual(locked.verdict, INFO)
        self.assertEqual(locked.threshold, FAIL)
        self.assertIn("1 with a body", locked.detail)

    def test_a_corrupt_archive_discards_every_body(self) -> None:
        # A stream that yields one body then raises poisons the whole source.
        # Nothing accumulated may be trusted: every body check is n/a with the error
        # (never a pass on the poisoned sample), while the record checks still run.
        chapters = [chapter(1), chapter(2, locked=True), chapter(3)]
        path = self.folder / "meta.json"
        path.write_text(json.dumps(record(chapters=chapters)), encoding="utf-8")

        def corrupt_stream(
            _path: Any, wanted_names: Sequence[str] | None = None
        ) -> Iterator[tuple[str, dict[str, str]]]:
            assert wanted_names is not None
            yield wanted_names[0], {"body": BODIES[0]}
            raise chapter_utils.ChapterReadError("archive is corrupt")

        with mock.patch.object(chapter_utils, "iter_source_chapters", corrupt_stream):
            scorecard = verify_offline(str(path))
        self.assertEqual(scorecard.bodies_read, 0)
        for name in (
            "duplicate_bodies",
            "footer_line",
            "short_chapters",
            "language",
            "locked",
            "mtl_flags",
        ):
            with self.subTest(check=name):
                item = self.check(scorecard, name)
                self.assertEqual(item.verdict, NA)
                self.assertIn("archive is corrupt", item.detail)
        # The run was made (a scorecard exists, the record checks passed), so the
        # verdict is not exit 2 — exit 2 is "could not be made" (no record/source).
        self.assertTrue(scorecard.passes, [item.detail for item in scorecard.failures])

    def test_bodies_read_from_a_json_7z_archive(self) -> None:
        # The whole verify suite otherwise only ever uses loose files: pack the same
        # bodies into a real solid json.7z and drop the loose copies.
        if shutil.which("7z") is None:
            self.skipTest("7z is not installed")
        self.write(record())
        subprocess.run(
            ["7z", "a", "-t7z", "json.7z", "json"],
            cwd=self.folder,
            check=True,
            capture_output=True,
        )
        for loose in (self.folder / "json").glob("*.json"):
            loose.unlink()
        scorecard = verify_offline(str(self.folder / "meta.json"))
        self.assertEqual(scorecard.bodies_read, 3)
        self.assertEqual(self.check(scorecard, "short_chapters").verdict, PASS)
        self.assertEqual(self.check(scorecard, "duplicate_bodies").verdict, PASS)


class ThresholdBoundaryTests(VerifyFixtureTests):
    """Each threshold pinned at its exact boundary (not just far from it)."""

    def test_chapter_numbers_exactly_90_percent_meets_the_threshold(self) -> None:
        chapters = [chapter(i) for i in range(1, 11)]
        chapters[9] = chapter(10, number_source="parsed")
        scorecard = self.write(record(chapters=chapters))
        item = self.check(scorecard, "chapter_numbers")
        self.assertEqual(item.verdict, INFO)
        self.assertEqual(item.threshold, PASS)
        self.assertIn("90.0% of 10 main chapters", item.detail)
        # One fewer site number (80%) misses the same threshold — still only `info`.
        chapters[8] = chapter(9, number_source="parsed")
        scorecard = self.write(record(chapters=chapters))
        below = self.check(scorecard, "chapter_numbers")
        self.assertEqual(below.verdict, INFO)
        self.assertEqual(below.threshold, FAIL)

    def test_order_exactly_95_percent_meets_the_threshold_and_below_misses_it(
        self,
    ) -> None:
        # 1..20 then a drop to 1: 19 of 20 adjacent pairs non-decreasing = exactly 95%.
        chapters = [chapter(i) for i in range(1, 21)] + [chapter(21, number="1")]
        scorecard = self.write(record(chapters=chapters))
        item = self.check(scorecard, "order")
        self.assertEqual(item.verdict, INFO)
        self.assertEqual(item.threshold, PASS)
        self.assertIn("95.0% of 20 adjacent main pairs", item.detail)
        # 1..19 then a drop: 18 of 19 pairs = 94.7%, below the threshold.
        chapters = [chapter(i) for i in range(1, 20)] + [chapter(20, number="1")]
        scorecard = self.write(record(chapters=chapters))
        below = self.check(scorecard, "order")
        self.assertEqual(below.verdict, INFO)
        self.assertEqual(below.threshold, FAIL)

    def test_gaps_exactly_5_percent_missing_misses_the_threshold_and_fractional_numbers_do_not_fill(
        self,
    ) -> None:
        # 19 of 20 integers present: 1 of 20 missing = exactly 5%, and the threshold needs < 5%.
        chapters = [chapter(i) for i in list(range(1, 10)) + list(range(11, 21))]
        scorecard = self.write(record(chapters=chapters))
        item = self.check(scorecard, "gaps")
        self.assertEqual(item.verdict, INFO)
        self.assertEqual(item.threshold, FAIL)
        self.assertIn("1 of 20 integers missing", item.detail)
        # 1 of 21 missing = 4.8% meets it.
        chapters = [chapter(i) for i in list(range(1, 10)) + list(range(11, 22))]
        scorecard = self.write(record(chapters=chapters))
        self.assertEqual(self.check(scorecard, "gaps").verdict, INFO)
        self.assertEqual(self.check(scorecard, "gaps").threshold, PASS)
        # 2.5 must not truncate to 2 and fill the integer 2: 1, 2.5, 4 misses 2 and 3.
        chapters = [chapter(1), chapter(2, number="2.5"), chapter(4, number="4")]
        scorecard = self.write(record(chapters=chapters))
        self.assertIn("2 of 4 integers missing", self.check(scorecard, "gaps").detail)

    def test_duplicate_share_exactly_2_percent_fails(self) -> None:
        def bodies(count: int) -> Bodies:
            # Multiplicatively spread hashes: hamming distance ~32 between distinct
            # entries, so only the planted exact duplicate counts.
            entries = [
                (i, (i + 1) * 0x9E3779B97F4A7C15 & ((1 << 64) - 1), 300)
                for i in range(count - 1)
            ]
            entries.append(
                (count - 1, entries[0][1], 300)
            )  # one duplicate of the first
            return Bodies(chapters=count, fingerprints=entries)

        self.assertEqual(
            verify_checks.duplicate_bodies(bodies(50)).verdict, FAIL
        )  # 1/50 = 2%
        self.assertEqual(
            verify_checks.duplicate_bodies(bodies(51)).verdict, PASS
        )  # 1/51 < 2%

    def test_exactly_50_words_passes_short_chapters_and_49_fails(self) -> None:
        fifty = " ".join(["word"] * 50)
        scorecard = self.write(record(), bodies={1: fifty, 2: BODIES[1], 3: BODIES[2]})
        self.assertEqual(self.check(scorecard, "short_chapters").verdict, PASS)
        forty_nine = " ".join(["word"] * 49)
        scorecard = self.write(
            record(), bodies={1: forty_nine, 2: BODIES[1], 3: BODIES[2]}
        )
        self.assertEqual(self.check(scorecard, "short_chapters").verdict, FAIL)

    def test_a_line_in_4_of_5_bodies_fails_footer_line_and_3_of_5_passes(self) -> None:
        line = "a leaked menu line that keeps coming back"
        failing = Bodies(chapters=5, read=5, line_counts=Counter({line: 4}))
        item = verify_checks.footer_line(failing)
        self.assertEqual(item.verdict, FAIL)  # 4/5 = exactly 80%
        passing = Bodies(chapters=5, read=5, line_counts=Counter({line: 3}))
        self.assertEqual(verify_checks.footer_line(passing).verdict, PASS)


class RecordReadingTests(VerifyFixtureTests):
    def test_a_missing_record_is_a_framework_error_not_a_scorecard(self) -> None:
        with self.assertRaises(VerifyError):
            verify_offline(str(self.folder / "nowhere" / "meta.json"))

    def test_a_source_name_finds_its_record_in_the_library(self) -> None:
        # The library root is a setting; pointing it at the fixture folder makes the name
        # lookup run on data this test owns instead of the dev library.
        self.write(record())
        with self.settings(LNCRAWL_OUTPUT_PATH=str(self.library)):
            named = verify_offline("example.test")
        self.assertEqual(named.source, "example.test")
        self.assertEqual(named.chapters, 3)

    def test_verify_offline_accepts_a_folder_or_the_file(self) -> None:
        self.write(record())
        by_file = verify_offline(str(self.folder / "meta.json"))
        by_folder = verify_offline(str(self.folder))
        self.assertEqual(by_file.to_json()["checks"], by_folder.to_json()["checks"])

    def test_load_record_reads_a_v3_record_and_refuses_a_v2_one(self) -> None:
        self.write(record())
        loaded = load_record(self.folder / "meta.json")
        self.assertEqual(loaded.record_version, RECORD_VERSION)
        self.assertEqual(len(loaded.chapters), 3)
        # Offline records are v3-only; a v2 file is a RecordError,
        # which is the failing `record` check of the scorecard.
        self.write(v2_meta())
        with self.assertRaisesRegex(RecordError, "no longer supported"):
            load_record(self.folder / "meta.json")


class LanguageTests(VerifyFixtureTests):
    """The language check degrades to `n/a` rather than to a lie (or an ImportError)."""

    def test_a_record_without_a_language_is_not_applicable(self) -> None:
        payload = record()
        payload["novel"]["language"] = None
        scorecard = self.write(payload)
        self.assertEqual(self.check(scorecard, "language").verdict, NA)
        self.assertIn("declares no language", self.check(scorecard, "language").detail)

    def test_a_language_the_catalogue_does_not_carry_is_not_applicable(self) -> None:
        payload = record()
        payload["novel"]["language"] = "xx"
        scorecard = self.write(payload)
        self.assertEqual(self.check(scorecard, "language").verdict, NA)
        self.assertIn("shared_constants.json", self.check(scorecard, "language").detail)

    def test_missing_lingua_is_not_applicable_not_an_error(self) -> None:
        with (
            mock.patch.object(language_reader, "_detector", None),
            mock.patch.object(
                language_reader,
                "_unavailable",
                "lingua-language-detector is not installed",
            ),
        ):
            scorecard = self.write(record())
        self.assertEqual(self.check(scorecard, "language").verdict, NA)
        self.assertIn("not installed", self.check(scorecard, "language").detail)

    def test_lingua_is_a_qa_dependency_and_never_a_crawl_one(self) -> None:
        # Used by `verify` and the triage script only, never in the crawl path or in a
        # background pass. The crawler tree must not import it at all.
        crawler = Path(settings.BASE_DIR).parent / "lncrawler-crawler" / "lncrawl"
        offenders = [
            path
            for path in crawler.rglob("*.py")
            if "lingua" in path.read_text(encoding="utf-8", errors="replace")
        ]
        self.assertEqual(offenders, [])


class MtlFlagTests(VerifyFixtureTests):
    """The flags are evidence in the scorecard, never a gate."""

    def test_a_disclosure_is_shown_and_the_source_still_passes(self) -> None:
        bodies = {
            1: BODIES[0],
            2: BODIES[1] + " Note: this is an MTL of the original.",
            3: BODIES[2],
        }
        scorecard = self.write(record(), bodies=bodies)
        flags = self.check(scorecard, "mtl_flags")
        self.assertEqual(flags.verdict, INFO)
        self.assertIn("disclosure=1", flags.detail)
        self.assertIn("flagged=yes", flags.detail)
        self.assertTrue(scorecard.passes, [item.detail for item in scorecard.failures])
        self.assertTrue(scorecard.mtl_flags["flagged"])

    def test_a_clean_source_shows_no_flag(self) -> None:
        scorecard = self.write(record())
        self.assertEqual(scorecard.mtl_flags["chapters"], 3)
        self.assertFalse(scorecard.mtl_flags["flagged"])
        self.assertIn("flagged=no", self.check(scorecard, "mtl_flags").detail)


class GateConstantTests(VerifyFixtureTests):
    """`GATE_CHECKS` is the one source of truth for pass/fail; it cannot drift."""

    def test_every_check_is_exactly_one_of_gate_or_informational(self) -> None:
        self.assertTrue(set(GATE_CHECKS) <= set(CHECK_NAMES))
        self.assertTrue(set(INFO_CHECKS) <= set(CHECK_NAMES))
        self.assertEqual(set(GATE_CHECKS) | set(INFO_CHECKS), set(CHECK_NAMES))
        self.assertFalse(set(GATE_CHECKS) & set(INFO_CHECKS))

    def test_passes_is_derived_from_the_gate_set_alone(self) -> None:
        # One failing check at a time, for every name: the run fails exactly when the
        # name is in GATE_CHECKS — the expected verdicts are derived from the constant,
        # so a check moved across the gate without updating `Scorecard` breaks here.
        for name in CHECK_NAMES:
            with self.subTest(check=name):
                scorecard = Scorecard(
                    source="example.test",
                    mode="offline",
                    checks=[Check(name=name, verdict=FAIL, detail="below threshold")],
                )
                is_gate = name in GATE_CHECKS
                self.assertEqual(scorecard.passes, not is_gate)
                self.assertEqual(
                    [item.name for item in scorecard.failures],
                    [name] if is_gate else [],
                )
        # And a gate `n/a` (nothing to measure) never fails a run on its own.
        for name in GATE_CHECKS:
            with self.subTest(check=name):
                scorecard = Scorecard(
                    source="example.test",
                    mode="offline",
                    checks=[Check(name=name, verdict=NA, detail="nothing to measure")],
                )
                self.assertTrue(scorecard.passes)

    def test_a_healthy_records_verdicts_follow_the_gate_set(self) -> None:
        scorecard = self.write(record())
        for item in scorecard.checks:
            with self.subTest(check=item.name):
                if item.name in ("search", "browse", "cover", "locked"):
                    expected = NA  # live-only offline, and no locked chapter here
                elif item.name in GATE_CHECKS:
                    expected = PASS
                else:
                    expected = INFO
                self.assertEqual(item.verdict, expected)


class CommandTests(VerifyFixtureTests):
    def run_command(self, *arguments: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with self.assertRaises(SystemExit) as raised:
            call_command("verify", *arguments, stdout=out, stderr=err)
        return cast(int, raised.exception.code), out.getvalue() + err.getvalue()

    def test_a_passing_source_exits_zero_and_prints_the_scorecard(self) -> None:
        self.write(record())
        code, output = self.run_command(str(self.folder / "meta.json"))
        self.assertEqual(code, 0)
        self.assertIn("PASS  record", output)
        self.assertIn('"checks"', output)

    def test_a_failing_source_exits_one(self) -> None:
        # A gate failure (a short body), not an informational one.
        self.write(record(), bodies={1: "Only two", 2: BODIES[1], 3: BODIES[2]})
        code, output = self.run_command(str(self.folder / "meta.json"))
        self.assertEqual(code, 1)
        self.assertIn("FAIL  short_chapters", output)
        self.assertIn("1 gate failure, 0 notes", output)
        self.assertTrue(output.strip().endswith("}"))

    def test_each_gate_check_fails_the_run_with_exit_one(self) -> None:
        # The six clauses (seven check names: the live clause is `language` +
        # `cover`, and `cover` is exercised live in test_verify_live): one broken
        # fixture per offline gate name, each must fail the run on its own.
        german = {index: GERMAN[index - 1] for index in (1, 2, 3)}
        empty_title = record()
        empty_title["novel"]["title"] = ""
        invalid = record()
        invalid["novel"]["novel_title"] = "a v2 spelling"
        scenarios = [
            ("record", invalid, None),
            ("title", empty_title, None),
            ("title", record(chapters=[]), {}),
            ("short_chapters", record(), {1: BODIES[0], 2: "Only two", 3: BODIES[2]}),
            ("duplicate_bodies", record(), {1: BODIES[0], 2: BODIES[0], 3: BODIES[1]}),
            ("language", record(), german),
        ]
        footer_payload = record()
        footer_payload["novel"]["language"] = "de"
        scenarios.append(
            (
                "footer_line",
                footer_payload,
                {index: german[index] + FOOTER for index in (1, 2, 3)},
            )
        )
        for name, payload, bodies in scenarios:
            with self.subTest(check=name):
                if bodies is None:
                    self.write(payload)
                else:
                    self.write(payload, bodies=bodies)
                code, output = self.run_command(str(self.folder / "meta.json"))
                self.assertEqual(code, 1, output)
                self.assertIn(f"FAIL  {name}", output)
                self.assertIn("1 gate failure", output)

    def test_only_informational_findings_exit_zero(self) -> None:
        # No volumes, genres, groups or volume covers, bad ordering and gaps — every
        # finding is informational, so the run passes with notes, exit 0.
        payload = record(
            chapters=[
                chapter(1, number="2"),
                chapter(2, number="9"),
                chapter(3, number="8"),
            ],
            volumes=[],
        )
        payload["novel"]["genres"] = []
        payload["novel"]["groups"] = []
        scorecard = self.write(payload)
        self.assertTrue(scorecard.passes, [item.detail for item in scorecard.failures])
        self.assertEqual(scorecard.failures, [])
        for name in ("volumes", "volume_covers", "genres", "groups", "order", "gaps"):
            with self.subTest(check=name):
                item = self.check(scorecard, name)
                self.assertEqual(item.verdict, INFO)
                self.assertEqual(item.threshold, FAIL)
        self.assertEqual(
            [item.name for item in scorecard.notes],
            ["volumes", "genres", "groups", "volume_covers", "order", "gaps"],
        )
        code, output = self.run_command(str(self.folder / "meta.json"))
        self.assertEqual(code, 0, output)
        self.assertIn("INFO  volumes", output)
        self.assertIn("0 gate failures, 6 notes", output)
        self.assertIn("— PASS", output)

    def test_an_unreadable_source_exits_two(self) -> None:
        code, output = self.run_command(str(self.folder / "nowhere" / "meta.json"))
        self.assertEqual(code, 2)
        self.assertIn("verify:", output)

    def test_a_corrupt_archive_exits_zero_not_two(self) -> None:
        # A corrupt archive discards its bodies (every body check n/a) but the run was
        # still made — a scorecard exists and no check failed — so exit 0, not 2.
        # Exit 2 is reserved for "could not be made" (no record, live crash, no report).
        self.write(record())

        def corrupt_stream(
            _path: Any, wanted_names: Sequence[str] | None = None
        ) -> Iterator[tuple[str, dict[str, str]]]:
            assert wanted_names is not None
            yield wanted_names[0], {"body": BODIES[0]}
            raise chapter_utils.ChapterReadError("archive is corrupt")

        with mock.patch.object(chapter_utils, "iter_source_chapters", corrupt_stream):
            code, output = self.run_command(str(self.folder / "meta.json"))
        self.assertEqual(code, 0)
        self.assertIn("N/A   duplicate_bodies", output)
        self.assertIn("archive is corrupt", output)

    def test_a_failed_json_write_exits_two(self) -> None:
        self.write(record())
        report = Path(self.temporary.name) / "reports" / "example.test.json"
        with mock.patch(
            "lncrawl.utils.atomic.atomic_write", side_effect=OSError("disk full")
        ):
            code, output = self.run_command(
                str(self.folder / "meta.json"), "--json", str(report)
            )
        self.assertEqual(code, 2)
        self.assertIn("cannot write", output)
        self.assertIn("disk full", output)

    def test_json_path_writes_the_scorecard_and_keeps_stdout_text_only(self) -> None:
        self.write(record())
        report = Path(self.temporary.name) / "reports" / "example.test.json"
        report.parent.mkdir()
        code, output = self.run_command(
            str(self.folder / "meta.json"), "--json", str(report)
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(report.read_text(encoding="utf-8"))["source"], "example.test"
        )
        self.assertIn(f"JSON: {report}", output)
        self.assertNotIn('"checks"', output)
