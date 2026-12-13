"""The checks: pure functions over one record and the bodies read for it.

Nothing here touches the network or the database. The caller decides what a check is given
(a record from disk, a record from a live crawl, the bodies it managed to read, the results
of `search_novel`/`browse_novels`), and this module turns that into one `Check` per line of
the scorecard.

Three rules that hold for every check:

- **Everything is reported, always.** No check is skipped, so two runs of two sources are
  comparable line by line (scorecards are diffed that way).
- **An empty denominator is `n/a`**, never a pass and never a fail: a record with no
  `kind = main` chapter has nothing to say about number parsing, a source with no locked
  chapter has nothing to say about locked bodies.
- **Only the gate checks decide pass/fail.** `GATE_CHECKS` below is the single source
  of truth: a gate check reports `pass`/`fail`, every other answerable check reports `info`
  (its threshold outcome is kept on the check as `threshold` for the JSON scorecard), and an
  empty denominator or a check an adapter-produced live record cannot represent still
  reports `n/a`, distinct from `info`.
  The MTL flags are `info` like the other non-gate checks.

Thresholds are stated here; where a wording needed a decision (the gap runs, the line
length, the `n/a` cases) the comment in front of the check says what was decided and why.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from itertools import pairwise
from typing import Any

from lncrawl.core import fingerprint as fp
from lncrawl.core.mtl_flags import flagged, flags_report
from lncrawl.core.record import ChapterRecord, Record

from ..languages import SUPPORTED_LANGUAGES
from . import language as language_reader
from .bodies import Bodies

PASS = "pass"  # noqa: S105 -- verdict label, not a credential
FAIL = "fail"
NA = "n/a"
INFO = "info"

# Thresholds, in the order the checks are listed.
MIN_VOLUMES = 1
MIN_GENRES = 1
MIN_GROUPS = 1
MIN_VOLUME_COVERS = 1
MIN_SITE_NUMBER_SHARE = 0.90
MIN_LISTING_RESULTS = 1
MIN_ORDER_SHARE = 0.95
MIN_NUMBER_SHARE = 0.80
MAX_MISSING_GAP_SHARE = 0.05
MAX_DUPLICATE_SHARE = 0.02
FOOTER_LINE_SHARE = 0.80
MIN_WORDS = 50
MIN_LANGUAGE_MATCHES = 2
MIN_LANGUAGE_SAMPLES = 2
MIN_COVER_SIDE = 100
MIN_FOOTER_BODIES = 2

# Every check, in the order listed: the scorecard reports all of them,
# on every run, whether or not there is anything to measure.
CHECK_NAMES = (
    "record",
    "title",
    "volumes",
    "genres",
    "groups",
    "volume_covers",
    "chapter_numbers",
    "search",
    "browse",
    "order",
    "number_parse",
    "gaps",
    "duplicate_bodies",
    "footer_line",
    "short_chapters",
    "language",
    "cover",
    "locked",
    "mtl_flags",
)

# The gate, in `CHECK_NAMES` order: the six clauses (schema; title and ≥ 1
# chapter; sample bodies ≥ 50 words; no near-duplicates among the samples; no line in
# ≥ 80 % of bodies; live, language and cover) as check names — the live clause carries
# two names, `language` and `cover`. Every name not here is informational: it is still
# measured and reported on every run, but its verdict is `info` and it never fails a run.
# `Scorecard.passes` is derived from this tuple alone (see `verify/__init__.py`).
GATE_CHECKS = (
    "record",
    "title",
    "duplicate_bodies",
    "footer_line",
    "short_chapters",
    "language",
    "cover",
)

GATE_SET: frozenset[str] = frozenset(GATE_CHECKS)

# The informational checks, derived from the two tuples above so the split cannot drift:
# every check is exactly one of gate or informational.
INFO_CHECKS = tuple(name for name in CHECK_NAMES if name not in GATE_SET)


@dataclass(frozen=True)
class Check:
    """One scorecard line: what was measured, and what the check makes of it.

    `verdict` is the reported verdict (`pass`/`fail` for a gate check, `info` for an
    informational one, `n/a` when there was nothing to measure). `threshold` keeps the
    outcome the check's own threshold produced (`pass`/`fail`/`n/a`/`info`) before the
    gate mapping, so a JSON reader that needs the old pass/fail outcome of an
    informational check still has it, under a new key.
    """

    name: str
    verdict: str
    detail: str
    value: float | None = None
    threshold: str = ""

    def __post_init__(self) -> None:
        if not self.threshold:
            object.__setattr__(self, "threshold", self.verdict)


@dataclass(frozen=True)
class Cover:
    """What a live mode cover download produced (the `cover` check's evidence)."""

    url: str
    width: int = 0
    height: int = 0
    image_format: str = ""
    error: str = ""


def _check(name: str, verdict: str, detail: str, value: float | None = None) -> Check:
    # The one place the gate mapping happens: each check function reports whether its
    # threshold was met (`pass`/`fail`), and a non-gate check's reported verdict becomes
    # `info` here — never in a per-check branch. `n/a` is made by `_n_a`, untouched.
    reported = verdict
    if name not in GATE_SET and verdict in (PASS, FAIL):
        reported = INFO
    return Check(
        name=name, verdict=reported, detail=detail, value=value, threshold=verdict
    )


def _n_a(name: str, detail: str) -> Check:
    return Check(name=name, verdict=NA, detail=detail, threshold=NA)


def _share(passed: int, total: int) -> float:
    return passed / total if total else 0.0


def _percent(share: float) -> str:
    return f"{share:.1%}"


def main_chapters(record: Record) -> list[ChapterRecord]:
    """The chapters the `kind = main` thresholds measure over."""
    return [chapter for chapter in record.chapters if chapter.kind == "main"]


def _no_bodies(bodies: Bodies, reason: str) -> str:
    """The `n/a` detail of a body check: why there was nothing to measure."""
    if bodies.error:
        return f"{reason}: {bodies.error}"
    return f"{reason} ({bodies.read} of {bodies.chapters} bodies read)"


# -- the record itself --------------------------------------------------------


def record_check(adapted: bool) -> Check:
    """The record validated. ``adapted`` is live-only: the crawler adapter produced
    the record from a source still on the v2 interface (``lncrawl/legacy_v2``)."""
    if adapted:
        return _check(
            "record",
            PASS,
            "a live record from the crawler adapter, mapped to a valid v3 record",
        )
    return _check("record", PASS, "a valid v3 record")


def title(record: Record) -> Check:
    """The record names the novel and lists at least one chapter."""
    name = (record.novel.title or "").strip()
    count = len(record.chapters)
    if not name:
        verdict = FAIL
        detail = f"no title, {count} chapter(s)"
    elif not count:
        verdict = FAIL
        detail = f"{name!r}, 0 chapters, need ≥ 1 chapter"
    else:
        verdict = PASS
        detail = f"{name!r}, {count} chapter(s)"
    return _check("title", verdict, detail, count)


def volumes(record: Record) -> Check:
    count = len(record.volumes)
    verdict = PASS if count >= MIN_VOLUMES else FAIL
    return _check("volumes", verdict, f"{count} volume(s), need {MIN_VOLUMES}", count)


# Live records come through the crawler adapter, which cannot represent these fields
# of the v2 interface a source still uses: `n/a`, never a failure by construction.
ADAPTED_NOT_REPRESENTABLE = "v2 record — not representable"


def genres(record: Record, adapted: bool = False) -> Check:
    if adapted:
        return _n_a("genres", ADAPTED_NOT_REPRESENTABLE)
    count = len(record.novel.genres)
    verdict = PASS if count >= MIN_GENRES else FAIL
    return _check("genres", verdict, f"{count} genre(s), need {MIN_GENRES}", count)


def groups(record: Record, adapted: bool = False) -> Check:
    if adapted:
        return _n_a("groups", ADAPTED_NOT_REPRESENTABLE)
    count = len(record.novel.groups)
    verdict = PASS if count >= MIN_GROUPS else FAIL
    return _check("groups", verdict, f"{count} group(s), need {MIN_GROUPS}", count)


def volume_covers(record: Record, adapted: bool = False) -> Check:
    if adapted:
        return _n_a("volume_covers", ADAPTED_NOT_REPRESENTABLE)
    count = sum(1 for volume in record.volumes if volume.cover_url)
    verdict = PASS if count >= MIN_VOLUME_COVERS else FAIL
    return _check(
        "volume_covers",
        verdict,
        f"{count} of {len(record.volumes)} volume(s) have a cover_url, need {MIN_VOLUME_COVERS}",
        count,
    )


def chapter_numbers(record: Record, adapted: bool = False) -> Check:
    """`number_source = site` on the main chapters: the site gave the number itself."""
    if adapted:
        return _n_a("chapter_numbers", ADAPTED_NOT_REPRESENTABLE)
    chapters = main_chapters(record)
    if not chapters:
        return _n_a("chapter_numbers", "no kind = main chapter")
    site = sum(1 for chapter in chapters if chapter.number_source == "site")
    share = _share(site, len(chapters))
    verdict = PASS if share >= MIN_SITE_NUMBER_SHARE else FAIL
    return _check(
        "chapter_numbers",
        verdict,
        f"{_percent(share)} of {len(chapters)} main chapters have a site number, "
        f"need {MIN_SITE_NUMBER_SHARE:.0%}",
        share,
    )


def number_parse(record: Record) -> Check:
    """A number on ≥ 80 % of the main chapters; reported per language too."""
    chapters = main_chapters(record)
    if not chapters:
        return _n_a("number_parse", "no kind = main chapter")
    numbered = sum(1 for chapter in chapters if chapter.number is not None)
    share = _share(numbered, len(chapters))
    verdict = PASS if share >= MIN_NUMBER_SHARE else FAIL
    language = record.novel.language or "unknown language"
    return _check(
        "number_parse",
        verdict,
        f"{_percent(share)} of {len(chapters)} main chapters have a number ({language}), "
        f"need {MIN_NUMBER_SHARE:.0%}",
        share,
    )


# -- order and gaps -----------------------------------------------------------


def _volume_groups(record: Record) -> dict[int | None, list[ChapterRecord]]:
    """Chapters grouped by the volume they point at: `{volume_id: [chapters in order]}`.

    The record's chapter list is the crawl's order, which is the position order, so
    "adjacent by position" is "adjacent in the list". Chapters with `volume = None` form
    one group: the crawler adapter produces `None` for a chapter whose volume is missing,
    0 or not an int (`lncrawl/legacy_v2/adapter.py:_positive_int`), so real records do reach this
    group; they are consecutive in crawl order and stay in that order here.
    """
    groups: dict[int | None, list[ChapterRecord]] = {}
    for chapter in record.chapters:
        groups.setdefault(chapter.volume, []).append(chapter)
    return groups


def order(record: Record) -> Check:
    """≥ 95 % of adjacent numbered main pairs in a volume are non-decreasing.

    Only `kind = main` chapters that have a number take part: appended "Extra 1..30" side
    chapters would otherwise fail a healthy source.
    """
    pairs = decreasing = 0
    worst_volume: int | None = None
    for volume, chapters in _volume_groups(record).items():
        numbers = [
            chapter.number
            for chapter in chapters
            if chapter.kind == "main" and chapter.number is not None
        ]
        for previous, current in pairwise(numbers):
            pairs += 1
            if current < previous:
                decreasing += 1
                if worst_volume is None:
                    worst_volume = volume
    if not pairs:
        return _n_a("order", "no adjacent numbered main chapters in one volume")
    share = _share(pairs - decreasing, pairs)
    verdict = PASS if share >= MIN_ORDER_SHARE else FAIL
    detail = (
        f"{_percent(share)} of {pairs} adjacent main pairs are non-decreasing, "
        f"need {MIN_ORDER_SHARE:.0%} ({decreasing} decreasing"
    )
    if worst_volume is not None:
        detail += f", first in volume {worst_volume}"
    return _check("order", verdict, detail + ")", share)


def _number_runs(numbers: Iterable[int]) -> list[list[int]]:
    """Split one volume's numbers where they restart ("dropped where numbers restart").

    A volume that carries two runs ("Chapter 1..50" then "Extra 1..30") has a restart, and
    without the split the lower run would read as a 19-number gap in the upper one. A run
    restarts whenever a number is below the highest of the run so far.
    """
    runs: list[list[int]] = []
    run: list[int] = []
    top: int | None = None
    for number in numbers:
        if top is not None and number < top:
            runs.append(run)
            run = []
            top = None
        run.append(number)
        top = number if top is None else max(top, number)
    if run:
        runs.append(run)
    return runs


def gaps(record: Record) -> Check:
    """< 5 % of the integers between a volume's lowest and highest number are missing.

    Computed **per `Volume.number`**: a 10-volume novel numbered 1..50 per volume
    would otherwise pass trivially on a range of 1..50. A chapter's `volume` is the volume's
    id, so each group is keyed by `(Volume.number, id)` — the number groups the volume,
    the id keeps two numbered volumes apart, and a chapter that points at no volume (or at
    one the record does not list) lands in the `(None, None)` group.

    Only `kind = main` chapters count, like the neighbouring checks (`chapter_numbers`, `order`,
    `number_parse`): side/prologue/notice chapters are numbered in their own sequences
    ("Extra 1..30") and would otherwise sink a healthy source. Only integer-valued numbers
    fill integer slots: chapter 2.5 is a supplement between 2 and 3, not chapter 2, so it
    neither fills an integer nor extends the integer range (no `int()` truncation).
    """
    volume_numbers = {volume.id: volume.number for volume in record.volumes}
    groups: dict[tuple[Decimal | None, int | None], list[int]] = {}
    for chapter in record.chapters:
        if chapter.kind != "main" or chapter.number is None:
            continue
        if chapter.number != int(chapter.number):
            continue
        key = (volume_numbers.get(chapter.volume), chapter.volume)
        groups.setdefault(key, []).append(int(chapter.number))
    expected = missing = 0
    for numbers in groups.values():
        for run in _number_runs(numbers):
            integers = sorted(set(run))
            if not integers:
                continue
            span = integers[-1] - integers[0] + 1
            expected += span
            missing += span - len(integers)
    if not expected:
        return _n_a("gaps", "no numbered main chapter")
    share = _share(missing, expected)
    verdict = PASS if share < MAX_MISSING_GAP_SHARE else FAIL
    return _check(
        "gaps",
        verdict,
        f"{missing} of {expected} integers missing across {len(groups)} volume(s), "
        f"need <{MAX_MISSING_GAP_SHARE:.0%}",
        share,
    )


# -- bodies -------------------------------------------------------------------


def _body_error(name: str, bodies: Bodies) -> Check | None:
    """The `n/a` for a body check when the whole-source read was discarded."""
    if bodies.error:
        return _n_a(name, f"bodies discarded: {bodies.error}")
    return None


def duplicate_bodies(bodies: Bodies) -> Check:
    """< 2 % of the bodies read are near-duplicates of another (the two near-duplicate rules).

    `fp.near_duplicate` (hamming ≤ 8, lengths within 20 %). Fingerprints
    are computed from the text read here (`bodies.attempt`), never taken from the record:
    a record whose fingerprints disagree with its bodies is exactly what this check exists
    to catch. A body under 200 tokens has no fingerprint and takes no part.
    """
    if (error := _body_error("duplicate_bodies", bodies)) is not None:
        return error
    entries = bodies.fingerprints
    if not entries:
        return _n_a(
            "duplicate_bodies", _no_bodies(bodies, "no body long enough to fingerprint")
        )
    duplicates = 0
    seen: list[tuple[int, int]] = []
    for _, value, length in entries:
        if any(
            fp.near_duplicate(value, length, other, other_length)  # type: ignore[no-untyped-call]  # near_duplicate is untyped in lncrawl.core.fingerprint (cross-group)
            for other, other_length in seen
        ):
            duplicates += 1
        seen.append((value, length))
    share = _share(duplicates, len(entries))
    verdict = PASS if share < MAX_DUPLICATE_SHARE else FAIL
    return _check(
        "duplicate_bodies",
        verdict,
        f"{duplicates} of {len(entries)} fingerprinted bodies are near-duplicates, "
        f"need <{MAX_DUPLICATE_SHARE:.0%}",
        share,
    )


def footer_line(bodies: Bodies) -> Check:
    """No line of text appears in ≥ 80 % of the bodies (a leaked menu, ad or footer).

    A line is a normalized body line of at least `MIN_LINE_CHARS` characters
    (``bodies.text_lines``); shorter ones are common words, not boilerplate. Fewer than two
    bodies say nothing: with one body every line is in 100 % of them.
    """
    if (error := _body_error("footer_line", bodies)) is not None:
        return error
    if bodies.read < MIN_FOOTER_BODIES:
        return _n_a("footer_line", _no_bodies(bodies, "fewer than 2 bodies"))
    worst = [
        (count, line)
        for line, count in bodies.line_counts.items()
        if count * 5 >= bodies.read * 4
    ]
    if not worst:
        return _check(
            "footer_line",
            PASS,
            f"no line in ≥{FOOTER_LINE_SHARE:.0%} of {bodies.read} bodies",
            0.0,
        )
    worst.sort(reverse=True)
    count, line = worst[0]
    return _check(
        "footer_line",
        FAIL,
        f"{len(worst)} line(s) in ≥{FOOTER_LINE_SHARE:.0%} of {bodies.read} bodies, "
        f"e.g. {line[:70]!r} ({count}/{bodies.read})",
        count / bodies.read,
    )


def short_chapters(record: Record, bodies: Bodies) -> Check:
    """No `kind = main` chapter under 50 words.

    The word count is measured from the body read here (`count_words` of the text), never
    the record's `word_count`: a broken record that claims 1000 words for a 5-word body is
    what this check exists to catch. An attempted main chapter whose body is missing (the
    offline pass attempts every chapter; `iter_source_chapters` silently skips absent
    files) counts as 0 words. A missing locked chapter is exempt. Chapters never attempted
    (live mode reads only its samples) take no part: their absence says nothing here.
    """
    if (error := _body_error("short_chapters", bodies)) is not None:
        return error
    counts: list[tuple[ChapterRecord, int]] = []
    for index, chapter in enumerate(record.chapters):
        if chapter.kind != "main":
            continue
        if index in bodies.word_counts:
            counts.append((chapter, bodies.word_counts[index]))
        elif index in bodies.attempted and not chapter.locked:
            counts.append((chapter, 0))
    if not counts:
        return _n_a(
            "short_chapters", _no_bodies(bodies, "no main chapter body counted")
        )
    short = [(chapter, count) for chapter, count in counts if count < MIN_WORDS]
    if not short:
        return _check(
            "short_chapters",
            PASS,
            f"{len(counts)} main bodies, none under {MIN_WORDS} words",
            0,
        )
    chapter, count = short[0]
    return _check(
        "short_chapters",
        FAIL,
        f"{len(short)} of {len(counts)} main bodies under {MIN_WORDS} words, "
        f"e.g. {chapter.key!r} ({count} words)",
        len(short),
    )


def language(bodies: Bodies, record: Record) -> Check:
    """The declared language matches the detection in ≥ 2 of the 3 samples."""
    if (error := _body_error("language", bodies)) is not None:
        return error
    declared = (record.novel.language or "").strip().lower()
    samples = [text for _, text in bodies.samples]
    if not declared:
        return _n_a("language", "the record declares no language")
    if declared not in SUPPORTED_LANGUAGES:
        return _n_a(
            "language",
            f"{declared!r} is not one of shared_constants.json's languages",
        )
    if len(samples) < MIN_LANGUAGE_SAMPLES:
        return _n_a("language", _no_bodies(bodies, f"{len(samples)} sample(s)"))
    reason = language_reader.unavailable()
    if reason:
        return _n_a("language", reason)
    detected = [language_reader.detect(text) for text in samples]
    matches = sum(1 for found in detected if found == declared)
    needed = min(MIN_LANGUAGE_MATCHES, len(detected))
    verdict = PASS if matches >= needed else FAIL
    found = ", ".join(found or "?" for found in detected)
    # `needed = min(2, len)` shrinks the requirement when fewer than 3 samples were read
    # (e.g. 2 samples need both to match is false — 1 of 2 passes): say so in the line.
    need_note = f"need {needed}"
    if len(detected) < MIN_LANGUAGE_MATCHES + 1:
        need_note += (
            f" (only {len(detected)} of {MIN_LANGUAGE_MATCHES + 1} samples available)"
        )
    return _check(
        "language",
        verdict,
        f"{matches}/{len(detected)} samples read {declared} ({need_note}), detected: {found}",
        _share(matches, len(detected)),
    )


def locked(record: Record, bodies: Bodies) -> Check:
    """Every chapter with `locked = true` has no body, the count reported."""
    if (error := _body_error("locked", bodies)) is not None:
        return error
    chapters = [
        (index, chapter)
        for index, chapter in enumerate(record.chapters)
        if chapter.locked
    ]
    if not chapters:
        return _n_a("locked", "no locked chapter")
    read = [
        (index, chapter) for index, chapter in chapters if index in bodies.attempted
    ]
    if not read:
        return _n_a("locked", f"{len(chapters)} locked chapter(s), none of them read")
    leaked = [
        (index, chapter) for index, chapter in read if index in bodies.body_indexes
    ]
    verdict = PASS if not leaked else FAIL
    detail = f"{len(chapters)} locked chapter(s), {len(leaked)} with a body"
    if leaked:
        detail += f", e.g. {leaked[0][1].key!r}"
    return _check("locked", verdict, detail, len(leaked))


# -- live only ----------------------------------------------------------------


def search(results: Sequence[Any] | None, live: bool = False) -> Check:
    """`search_novel` gives ≥ 1 result (live only)."""
    if not live:
        return _n_a("search", "live only")
    if results is None:
        return _n_a(
            "search", "no --query was given (or the source implements no search)"
        )
    count = len(results)
    verdict = PASS if count >= MIN_LISTING_RESULTS else FAIL
    return _check(
        "search",
        verdict,
        f"{count} search result(s), need {MIN_LISTING_RESULTS}",
        count,
    )


def browse(results: Sequence[Any] | None, live: bool = False) -> Check:
    """`browse_novels` gives ≥ 1 result (live only)."""
    if not live:
        return _n_a("browse", "live only")
    if results is None:
        return _n_a("browse", "the source implements no browsing")
    count = len(results)
    verdict = PASS if count >= MIN_LISTING_RESULTS else FAIL
    return _check(
        "browse",
        verdict,
        f"{count} browse result(s), need {MIN_LISTING_RESULTS}",
        count,
    )


def cover(cover: Cover | None, live: bool = False) -> Check:
    """The cover downloads, Pillow opens it, and it is at least 100 × 100 (live only)."""
    if not live:
        return _n_a("cover", "live only")
    if cover is None or not cover.url:
        return _n_a("cover", "the record has no cover_url")
    if cover.error:
        return _check("cover", FAIL, f"{cover.url}: {cover.error}", 0)
    small = cover.width < MIN_COVER_SIDE or cover.height < MIN_COVER_SIDE
    verdict = FAIL if small else PASS
    return _check(
        "cover",
        verdict,
        f"{cover.width}x{cover.height} {cover.image_format} "
        f"(need ≥{MIN_COVER_SIDE}x{MIN_COVER_SIDE})",
        min(cover.width, cover.height),
    )


# -- the whole scorecard ------------------------------------------------------


def rejected(reason: str) -> list[Check]:
    """The scorecard of a record that does not validate: the one fail, everything else n/a.

    Nothing else can be measured from a record the schema refuses, and reporting the rest as
    `n/a` (rather than dropping the lines) keeps the scorecard's shape the same.
    """
    checks = [_check("record", FAIL, reason)]
    checks.extend(
        _n_a(name, "the record does not validate")
        for name in CHECK_NAMES
        if name != "record"
    )
    return checks


def run_checks(
    record: Record,
    bodies: Bodies,
    *,
    live: bool = False,
    search_results: Sequence[Any] | None = None,
    browse_results: Sequence[Any] | None = None,
    cover_result: Cover | None = None,
    adapted: bool = False,
) -> tuple[list[Check], dict[str, Any]]:
    """Every check for one record, in scorecard order, plus the MTL flag report.

    ``adapted`` is live-only: offline records are v3-only, so it is the
    live crawler adapter that leaves the four `ADAPTED_NOT_REPRESENTABLE` checks `n/a`.
    """
    checks: list[Check] = [
        record_check(adapted),
        title(record),
        volumes(record),
        genres(record, adapted),
        groups(record, adapted),
        volume_covers(record, adapted),
        chapter_numbers(record, adapted),
        search(search_results, live),
        browse(browse_results, live),
        order(record),
        number_parse(record),
        gaps(record),
        duplicate_bodies(bodies),
        footer_line(bodies),
        short_chapters(record, bodies),
        language(bodies, record),
        cover(cover_result, live),
        locked(record, bodies),
    ]
    flags, report = mtl_flags(record, bodies)
    checks.append(flags)
    return checks, report


def mtl_flags(record: Record, bodies: Bodies) -> tuple[Check, dict[str, Any]]:
    """The MTL flags, shown for the per-site decision: `info`, never pass or fail.

    Computed on the same three sample bodies the language check reads — the chapters
    `verify` already has in hand (no extra IO, no full pass).
    """
    if bodies.error:
        report = flags_report([], record.novel.language)  # type: ignore[no-untyped-call]  # flags_report is untyped in lncrawl.core.mtl_flags (cross-group)
        report["flagged"] = flagged(report)  # type: ignore[no-untyped-call]  # flagged is untyped in lncrawl.core.mtl_flags (cross-group)
        return _n_a("mtl_flags", f"bodies discarded: {bodies.error}"), report
    report = flags_report([text for _, text in bodies.samples], record.novel.language)  # type: ignore[no-untyped-call]  # flags_report is untyped in lncrawl.core.mtl_flags (cross-group)
    report["flagged"] = flagged(report)  # type: ignore[no-untyped-call]  # flagged is untyped in lncrawl.core.mtl_flags (cross-group)
    detail = (
        f"chapters={report['chapters']} disclosure={report['disclosure']} "
        f"cjk_residue={report['cjk_residue']} llm_leftover={report['llm_leftover']} "
        f"flagged={'yes' if report['flagged'] else 'no'}"
    )
    return _check("mtl_flags", INFO, detail), report
