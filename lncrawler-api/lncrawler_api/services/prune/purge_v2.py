"""Purge v2's decision table: an evaluator that deletes nothing.

One pass over every source, one record per source there is a decision about, written
to ``<output>/.prune_trash/purge_decisions.json`` with ``atomic_write`` and **overwritten on
each run**. This file is the report the admin page reads and the owner spot-checks; the apply
step (``purge_apply.py``) carries these decisions out. Nothing here writes to
the database, moves a folder or touches a status.

The four definitions, read once, in one place:

* **dead**: no enabled crawler handles the source (the rule of ``prune/dead.py``, resolved
  through ``services.source_registry`` — the same view ``sync_source_registry`` writes
  ``status`` from), or ``ExternalSource.status == 'dead'``;
* **disabled**: ``ExternalSource.status == 'disabled'`` (set by ``sync_source_registry``);
* **live sibling**: another source of the same novel that is neither dead, disabled, nor MTL;
* **MTL**: the source's crawler is disabled with ``disable_kind = 'mtl'``, or the source has
  ``translation_type = 'mtl'``.

A dead source is also, by definition, one whose crawler is disabled, so a row can satisfy both
the dead and the disabled definition. The two have the same action, so the record carries both
flags and one ``case`` label for its primary reason (MTL > disabled > dead) — the MTL row wins
because it changes the **mapping**, not just the decision: fingerprints never match across a
translation, so only reading history moves and every comment goes.

Scope of the fingerprint read: coverage is only ever needed *inside* a novel, between a
dead/disabled source and its live siblings, so ``ChapterFingerprint`` is read for the novels
that hold a purge candidate and no others. The report's ``fingerprints_read`` says how many
rows that actually was.

Idempotency: two runs over unchanged data produce the same bytes. Nothing time-dependent is
written — no timestamp in the file (the command prints when it ran) — and every list is sorted
deterministically: decisions by (novel id, source id), the sibling candidates in pk order (the
``sibling`` field names the winner), chapter and reading-history ids ascending.

The 1:1 rule is implemented here (``_matched_chapters``): purge needs the *matched
chapter set* — a comment survives only on a chapter with a match — not just the coverage
ratio. The narrowing by ``(Volume.number, number)`` is deliberately **not** applied: it
only ever *adds* matches, so leaving it out can only lower coverage, i.e. keep a source
the narrowing would have deleted — the coverage ratio guards against that narrowing
deleting a kept source.
"""

import bisect
import json
import os
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from django.conf import settings
from django.db.models import Count

from lncrawler_api.models import (
    Chapter,
    ChapterFingerprint,
    Comment,
    Novel,
    NovelFromSource,
    ReadingHistory,
)
from lncrawler_api.services.source_registry import (
    RegistryEntry,
    entry_for,
    load_registry,
)

TRASH_DIRNAME = ".prune_trash"
DECISION_FILENAME = "purge_decisions.json"

# The delete threshold on coverage(x⊆y).
MIN_COVERAGE = 0.95
# The minimum sample: the coverage denominator is at least this many chapters, and that
# many are at least this share of the source's chapters with content.
MIN_SAMPLE = 10
MIN_FINGERPRINTED_SHARE = 0.80

# Integer comparisons, so a threshold is never decided by a float's last bit.
_SCALE = 10_000
_COVERAGE_LIMIT = round(MIN_COVERAGE * _SCALE)
_SHARE_LIMIT = round(MIN_FINGERPRINTED_SHARE * _SCALE)

# Ids per query: prod holds tens of thousands of sources and a single IN list of that size is
# a worse plan than a handful of bounded ones.
_QUERY_CHUNK = 2000


@dataclass(frozen=True)
class _Source:
    """One ``NovelFromSource`` row as the purge definitions read it."""

    id: int
    novel_id: UUID
    title: str
    source_url: str
    external_id: int
    source_name: str
    status: str  # ExternalSource.status
    translation_type: str
    key: str | None  # ExternalSource.key (the identity once filled), or None
    entry: RegistryEntry | None  # the registry's entry for this row, or None

    @property
    def mtl_from(self) -> str | None:
        """Which of the two labels makes this source MTL, or None."""
        if self.translation_type == "mtl":
            return "translation_type"
        if self.entry is not None and self.entry.disable_kind == "mtl":
            return "disable_kind"
        return None

    @property
    def dead(self) -> bool:
        return self.status == "dead" or self.entry is None or not self.entry.enabled

    @property
    def disabled(self) -> bool:
        return self.status == "disabled"

    @property
    def live(self) -> bool:
        """A live sibling: neither dead, disabled, nor MTL."""
        return not (self.dead or self.disabled or self.mtl_from)

    @property
    def case(self) -> str:
        if self.mtl_from:
            return "mtl"
        return "disabled" if self.disabled else "dead"


# -- what the evaluator reads -------------------------------------------------


def _chunks[T](ids: Iterable[T], size: int = _QUERY_CHUNK) -> Iterator[list[T]]:
    """Bounded slices of an id set, in a deterministic order."""
    ordered = sorted(ids, key=str)
    for start in range(0, len(ordered), size):
        yield ordered[start : start + size]


def _sources(registry: dict[str, RegistryEntry]) -> list[_Source]:
    """Every ``NovelFromSource`` row, classified, in pk order."""
    rows = NovelFromSource.objects.values(
        "pk",
        "novel_id",
        "title",
        "source_url",
        "translation_type",
        "external_source_id",
        "external_source__source_name",
        "external_source__status",
        "external_source__key",
    ).order_by("pk")
    sources: list[_Source] = []
    for row in rows.iterator():
        source_name = row["external_source__source_name"]
        sources.append(
            _Source(
                id=row["pk"],
                novel_id=row["novel_id"],
                title=row["title"],
                source_url=row["source_url"],
                external_id=row["external_source_id"],
                source_name=source_name,
                status=row["external_source__status"],
                translation_type=row["translation_type"],
                key=row["external_source__key"],
                entry=entry_for(registry, source_name, row["external_source__key"]),
            )
        )
    return sources


def _novels(novel_ids: Iterable[UUID]) -> dict[UUID, dict[str, str]]:
    """{novel id: the identity the report shows}, for the candidate novels only."""
    novels: dict[UUID, dict[str, str]] = {}
    for chunk in _chunks(novel_ids):
        rows = (
            Novel.objects.filter(pk__in=chunk)
            .values("pk", "slug", "canonical_source__title")
            .order_by("pk")
        )
        for row in rows:
            novels[row["pk"]] = {
                "id": str(row["pk"]),
                "slug": row["slug"],
                "title": row["canonical_source__title"] or row["slug"],
            }
    return novels


def _content_counts(novel_ids: Iterable[UUID]) -> dict[int, int]:
    """{source id: chapters with content} over the candidate novels only."""
    counts: dict[int, int] = {}
    for chunk in _chunks(novel_ids):
        rows = (
            Chapter.objects.filter(
                has_content=True, novel_from_source__novel_id__in=chunk
            )
            .values("novel_from_source_id")
            .annotate(n=Count("id"))
        )
        for row in rows:
            counts[row["novel_from_source_id"]] = row["n"]
    return counts


def _fingerprints(
    novel_ids: Iterable[UUID],
) -> dict[int, list[tuple[int, int, int]]]:
    """{source id: [(chapter pk, unsigned fingerprint, norm_length)]}, for candidate novels.

    Filtered by **novel**, not by a list of sources: coverage only ever runs inside a novel,
    and a novel with a purge candidate is exactly the set "computed on demand" means.
    A chapter whose row says ``has_content = False`` has no fingerprint to count here: the
    denominator is "chapters with content and a fingerprint" on both sides, which only makes
    coverage lower (missing fingerprints keep rather than delete).
    """
    from lncrawl.core.fingerprint import from_signed

    values: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
    for chunk in _chunks(novel_ids):
        rows = (
            ChapterFingerprint.objects.filter(
                chapter__novel_from_source__novel_id__in=chunk,
                chapter__has_content=True,
            )
            .order_by("chapter__novel_from_source_id", "chapter_id")
            .values_list(
                "chapter__novel_from_source_id",
                "chapter_id",
                "fingerprint",
                "norm_length",
            )
            .iterator()
        )
        for source_id, chapter_pk, value, length in rows:
            values[source_id].append(
                (
                    chapter_pk,
                    from_signed(value),
                    length,
                )
            )
    return values


# -- coverage ----------------------------------------------------------


def _meets_coverage(matched: int, compared: int) -> bool:
    """Whether coverage(x⊆y) reaches 0.95, decided on integers."""
    return compared > 0 and matched * _SCALE >= _COVERAGE_LIMIT * compared


def _enough_sample(fingerprinted: int, with_content: int) -> bool:
    """The minimum sample: ≥ 10 compared chapters, ≥ 80 % of x fingerprinted."""
    if fingerprinted < MIN_SAMPLE or not with_content:
        return False
    return fingerprinted * _SCALE >= _SHARE_LIMIT * with_content


def _matched_chapters(
    x_values: list[tuple[int, int, int]], y_values: list[tuple[int, int, int]]
) -> list[int]:
    """x's chapter pks with a 1:1 fingerprint match in y."""
    return [x_pk for x_pk, _ in match_pairs(x_values, y_values)]


def match_pairs(
    x_values: list[tuple[int, int, int]], y_values: list[tuple[int, int, int]]
) -> list[tuple[int, int]]:
    """The 1:1 fingerprint matches as ``(x chapter pk, y chapter pk)``, in x order.

    Both sides are ``(chapter pk, fingerprint, norm_length)``. A pair matches when
    ``near_duplicate`` says so; the pair *counts* only when each side has exactly one candidate
    (1:1 both ways), which is what keeps a short repeated notice from matching every
    chapter of the sibling.

    The length rule bounds the search: ``abs(la - lb) <= 0.20 max(la, lb)`` admits only
    lengths in ``[0.8·la, 1.25·la]``, so y is sorted by length once and each x chapter looks at
    a window of it. The window is widened by one on each side and ``near_duplicate`` stays the
    judge, so this can only save comparisons, never change an answer.

    The evaluator only needs the x side (it counts them); the apply step (``purge_apply``) needs
    the pair, to know *which* chapter of y receives a comment.
    """
    from lncrawl.core.fingerprint import near_duplicate

    order = sorted(range(len(y_values)), key=lambda j: y_values[j][2])
    lengths = [y_values[j][2] for j in order]
    reverse = [0] * len(y_values)
    candidates: list[list[int]] = []
    for _, value, length in x_values:
        low = bisect.bisect_left(lengths, length * 0.8 - 1)
        high = bisect.bisect_right(lengths, length * 1.25 + 1)
        found = []
        for slot in range(low, high):
            j = order[slot]
            _, other_value, other_length = y_values[j]
            if near_duplicate(value, length, other_value, other_length):
                found.append(j)
        candidates.append(found)
        for j in found:
            reverse[j] += 1
    return [
        (x_values[i][0], y_values[found[0]][0])
        for i, found in enumerate(candidates)
        if len(found) == 1 and reverse[found[0]] == 1
    ]


# -- the selection (tiebreaks) -------------------------------------------


def _pick_sibling(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The winning sibling: highest coverage, then the most chapters compared, then lowest pk.

    ``candidates`` are the dicts of the record's ``siblings`` list; a sibling with no
    fingerprint at all has ``coverage = None`` and cannot win (it could hold the whole text —
    we simply cannot measure it, and deleting on a guess is forbidden).
    """
    return min(
        (c for c in candidates if c["coverage"] is not None),
        key=lambda c: (-c["coverage"], -c["compared"], c["source_id"]),
        default=None,
    )


def _chosen_by(winner: dict[str, Any], candidates: list[dict[str, Any]]) -> str:
    """Why the winner won: a strictly higher coverage, else the second key, else the pk."""
    others = [c for c in candidates if c is not winner and c["coverage"] is not None]
    if not others:
        return "only_sibling"
    best_other = max(others, key=lambda c: (c["coverage"], c["compared"]))
    if winner["coverage"] > best_other["coverage"]:
        return "coverage"
    if winner["compared"] > best_other["compared"]:
        return "chapters_compared"
    return "pk"


def _pick_mtl_sibling(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """The MTL target: the live sibling with the most chapters with content, then lowest pk."""
    return min(candidates, key=lambda c: (-c["content"], c["source_id"]))


# -- user data ----------------------------------------------------------------


def _user_data_bulk(
    requests: dict[int, list[Any] | None],
) -> dict[int, tuple[dict[str, Any], dict[str, Any]]]:
    """The comments the apply step would lose and the reading-history rows it would move, per source.

    A comment survives only through step 1 of the mapping (the fingerprint match): steps 2
    and 3 move reading history, whose progress is approximate by nature, but never comments,
    so an unmapped comment is a lost comment.
    ``requests`` maps a source id to its matched chapter pks, or None when nothing can
    match (an MTL source: the texts differ); those chapters' comments are not lost.

    Read for every requested source in chunked grouped queries (like
    ``_fingerprints``): comments grouped by (source, chapter) with their count, so
    the grouped rows stay bounded by distinct chapters and ``count`` remains the
    number of comment rows, matched chapters excluded here in Python because the
    matched set differs per source.
    """
    if not requests:
        return {}
    grouped: dict[int, list[tuple[int, Any, int]]] = defaultdict(list)
    for chunk in _chunks(requests):
        rows = (
            Comment.objects.filter(chapter__novel_from_source_id__in=chunk)
            .values(
                "chapter__novel_from_source_id", "chapter_id", "chapter__chapter_id"
            )
            .annotate(n=Count("id"))
        )
        for row in rows:
            grouped[row["chapter__novel_from_source_id"]].append(
                (row["chapter_id"], row["chapter__chapter_id"], row["n"])
            )
    history_by_source: dict[int, list[Any]] = defaultdict(list)
    for chunk in _chunks(requests):
        for source_id, pk in ReadingHistory.objects.filter(
            source_id__in=chunk
        ).values_list("source_id", "pk"):
            history_by_source[source_id].append(pk)
    result: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}
    for source_id, matched in requests.items():
        excluded = set(matched) if matched is not None else set()
        kept_rows = [
            (chapter, position, n)
            for chapter, position, n in grouped.get(source_id, [])
            if chapter not in excluded
        ]
        history = sorted(str(pk) for pk in history_by_source.get(source_id, []))
        result[source_id] = (
            {
                "count": sum(n for _, _, n in kept_rows),
                "chapter_ids": sorted({chapter for chapter, _, _ in kept_rows}),
                "positions": sorted({position for _, position, _ in kept_rows}),
            },
            {"count": len(history), "ids": history},
        )
    return result


# -- one record per candidate -------------------------------------------------


def _mtl_entry(source: _Source, content: int) -> dict[str, Any]:
    """One row of an MTL record's ``siblings`` list: no coverage is measurable there."""
    return {
        "source_id": source.id,
        "source_name": source.source_name,
        "title": source.title,
        "content": content,
        "fingerprinted": None,
        "compared": None,
        "matched": None,
        "coverage": None,
    }


def _record(
    source: _Source,
    novel: dict[str, Any],
    action: str,
    reason: str,
    detail: str,
    siblings: list[dict[str, Any]],
    **extra: Any,
) -> dict[str, Any]:
    """The record of one decision, with its fields in a fixed order."""
    record = {
        "novel": novel,
        "source": {
            "id": source.id,
            "title": source.title,
            "source_name": source.source_name,
            "source_url": source.source_url,
            "external_source_id": source.external_id,
            "status": source.status,
        },
        "case": source.case,
        "flags": {
            "dead": source.dead,
            "disabled": source.disabled,
            "mtl": source.mtl_from is not None,
        },
        "mtl_from": source.mtl_from,
        "action": action,
        "reason": reason,
        "detail": detail,
        "sibling": None,
        "chosen_by": None,
        "coverage": None,
        "sample": None,
        "siblings": siblings,
        "novel_deleted": False,
        "comments_lost": {"count": 0, "chapter_ids": [], "positions": []},
        "reading_history": {"count": 0, "ids": []},
    }
    record.update(extra)
    return record


def _sample_block(fingerprinted: int, with_content: int) -> dict[str, Any]:
    return {
        "chapters_with_content": with_content,
        "fingerprinted": fingerprinted,
        "enough": _enough_sample(fingerprinted, with_content),
    }


def _coverage_decision(
    source: _Source,
    siblings: list[_Source],
    novel: dict[str, Any],
    content: dict[int, int],
    fingerprints: dict[int, list[tuple[int, int, int]]],
) -> tuple[dict[str, Any], tuple[int, list[Any] | None] | None]:
    """The dead/disabled decision: delete only on ≥ 0.95 coverage by a live sibling.

    Returns the record and, for a delete, the ``_user_data_bulk`` request for
    its source (matched chapter pks); ``evaluate`` fills the record's
    user-data fields from the bulk read once every decision is known.
    """
    x_values = fingerprints.get(source.id, [])
    compared = len(x_values)
    with_content = content.get(source.id, 0)
    sample = _sample_block(compared, with_content)

    if not siblings:
        return _record(
            source,
            novel,
            "nothing",
            "no_live_sibling",
            "no live sibling: nothing could receive its user data, so it is kept",
            [],
            sample=sample,
        ), None

    # The siblings are listed even when coverage is not computed: the spot-check reads why a
    # source was left alone next to what the alternatives were.
    entries: list[dict[str, Any]] = []
    matched_by_sibling: dict[int, list[int]] = {}
    for sibling in siblings:
        y_values = fingerprints.get(sibling.id, [])
        matched = None
        if sample["enough"] and y_values:
            matched = _matched_chapters(x_values, y_values)
            matched_by_sibling[sibling.id] = matched
        entries.append(
            {
                "source_id": sibling.id,
                "source_name": sibling.source_name,
                "title": sibling.title,
                "content": content.get(sibling.id, 0),
                "fingerprinted": len(y_values),
                "compared": compared,
                "matched": None if matched is None else len(matched),
                "coverage": (
                    None
                    if matched is None or not compared
                    else round(len(matched) / compared, 4)
                ),
            }
        )

    if not sample["enough"]:
        return _record(
            source,
            novel,
            "nothing",
            "not_enough_fingerprints",
            (
                f"{compared} of its {with_content} chapter(s) with content are fingerprinted: "
                f"needs {MIN_SAMPLE} and {MIN_FINGERPRINTED_SHARE:.0%}, so coverage is not "
                f"computed"
            ),
            entries,
            sample=sample,
        ), None

    candidates = [entry for entry in entries if entry["fingerprinted"]]
    if not candidates:
        return _record(
            source,
            novel,
            "nothing",
            "sibling_has_no_fingerprints",
            (
                "no live sibling has a single fingerprint, so coverage cannot be measured "
                "there (the fingerprint pass has not reached it)"
            ),
            entries,
            sample=sample,
        ), None

    best = _pick_sibling(candidates)
    assert best is not None  # noqa: S101 -- candidates are non-empty and coverage was computed above
    coverage = {
        "compared": best["compared"],
        "matched": best["matched"],
        "ratio": best["coverage"],
    }
    if not _meets_coverage(best["matched"], best["compared"]):
        return _record(
            source,
            novel,
            "nothing",
            "not_covered",
            (
                f"no live sibling covers it: the best is {best['source_name']} at "
                f"{best['matched']} of {best['compared']} chapter(s) "
                f"({best['coverage']:.2%}), {MIN_COVERAGE:.0%} needed"
            ),
            entries,
            sample=sample,
            coverage=coverage,
        ), None

    record = _record(
        source,
        novel,
        "delete",
        "covered",
        (
            f"coverage(x⊆{best['source_name']}) = {best['coverage']:.2%} "
            f"({best['matched']} of {best['compared']} chapter(s)), at or above "
            f"{MIN_COVERAGE:.0%}: delete it and move its user data to {best['source_name']}"
        ),
        entries,
        sample=sample,
        coverage=coverage,
        chosen_by=_chosen_by(best, candidates),
        comments_lost={"count": 0, "chapter_ids": [], "positions": []},
        reading_history={"count": 0, "ids": []},
    )
    record["sibling"] = {
        key: best[key]
        for key in (
            "source_id",
            "source_name",
            "title",
            "content",
            "fingerprinted",
            "matched",
            "coverage",
        )
    }
    return record, (source.id, matched_by_sibling[best["source_id"]])


def _mtl_decision(
    source: _Source,
    siblings: list[_Source],
    novel: dict[str, Any],
    content: dict[int, int],
) -> tuple[dict[str, Any], tuple[int, list[Any] | None] | None]:
    """The MTL decision: always deleted; the novel with it when no source is left.

    Returns the record and its ``_user_data_bulk`` request ``(source id, None)``
    (nothing can match); ``evaluate`` fills the user-data fields in bulk.
    """
    entries = [_mtl_entry(sibling, content.get(sibling.id, 0)) for sibling in siblings]
    label = (
        "translation_type = 'mtl'"
        if source.mtl_from == "translation_type"
        else ("its crawler is disabled as mtl")
    )
    if not entries:
        # The novel is deleted with its last source by the apply step; here the decision
        # is the same one, and every comment is lost either way.
        return _record(
            source,
            novel,
            "delete",
            "mtl_last_source",
            f"MTL ({label}) and no live sibling is left: the source goes, then the novel",
            entries,
            comments_lost={"count": 0, "chapter_ids": [], "positions": []},
            reading_history={"count": 0, "ids": []},
            novel_deleted=True,
        ), (source.id, None)

    winner = _pick_mtl_sibling(entries)
    record = _record(
        source,
        novel,
        "delete",
        "mtl",
        (
            f"MTL ({label}): delete it and move its reading history to {winner['source_name']} "
            f"({winner['content']} chapter(s) with content, the most among the live siblings); "
            f"every comment is lost, the texts do not match"
        ),
        entries,
        chosen_by=_mtl_chosen_by(winner, entries),
        comments_lost={"count": 0, "chapter_ids": [], "positions": []},
        reading_history={"count": 0, "ids": []},
    )
    record["sibling"] = {
        key: winner[key] for key in ("source_id", "source_name", "title", "content")
    }
    return record, (source.id, None)


def _mtl_chosen_by(winner: dict[str, Any], entries: list[dict[str, Any]]) -> str:
    """Why the MTL target won: strictly more content than every other, else the lowest pk."""
    others = [entry for entry in entries if entry["source_id"] != winner["source_id"]]
    if not others:
        return "only_sibling"
    return (
        "chapters"
        if all(winner["content"] > other["content"] for other in others)
        else "pk"
    )


# -- the entry points ---------------------------------------------------------


def evaluate(
    registry: dict[str, RegistryEntry] | None = None,
) -> dict[str, Any]:
    """The decision table as a dict, nothing written and nothing changed.

    ``registry`` is ``services.source_registry``'s view; it is loaded here when omitted (the
    command passes nothing). A registry that cannot be read means no source can
    be called dead, so the run reports itself as skipped rather than proposing the whole
    library for deletion.
    """
    registry = load_registry() if registry is None else registry
    if registry is None:
        return _skipped(
            "the crawler registry could not be loaded, so no source can be called dead"
        )

    sources = _sources(registry)
    by_novel: dict[UUID, list[_Source]] = defaultdict(list)
    for source in sources:
        by_novel[source.novel_id].append(source)

    candidates = [source for source in sources if not source.live]
    candidate_novels = {source.novel_id for source in candidates}
    novels = _novels(candidate_novels)
    content = _content_counts(candidate_novels)
    fingerprints = _fingerprints(candidate_novels)
    fingerprints_read = sum(len(values) for values in fingerprints.values())

    decisions: list[dict[str, Any]] = []
    user_data_requests: dict[int, list[Any] | None] = {}
    for source in sorted(candidates, key=lambda s: (str(s.novel_id), s.id)):
        siblings = [
            other
            for other in by_novel[source.novel_id]
            if other.id != source.id and other.live
        ]
        novel = novels.get(
            source.novel_id, {"id": str(source.novel_id), "slug": "", "title": ""}
        )
        if source.case == "mtl":
            record, request = _mtl_decision(source, siblings, novel, content)
        else:
            record, request = _coverage_decision(
                source, siblings, novel, content, fingerprints
            )
        if request is not None:
            user_data_requests[request[0]] = request[1]
        decisions.append(record)
    by_source = {record["source"]["id"]: record for record in decisions}
    for source_id, (comments, history) in _user_data_bulk(user_data_requests).items():
        record = by_source[source_id]
        record["comments_lost"] = comments
        record["reading_history"] = history

    return {
        "status": "evaluated",
        "reason": None,
        "summary": _summary(
            sources, candidates, candidate_novels, fingerprints_read, decisions
        ),
        "decisions": decisions,
    }


def _skipped(reason: str) -> dict[str, Any]:
    return {
        "status": "skipped",
        "reason": reason,
        "summary": _summary([], [], set(), 0, []),
        "decisions": [],
    }


def _summary(
    sources: list[_Source],
    candidates: list[_Source],
    candidate_novels: set[UUID],
    fingerprints_read: int,
    decisions: list[dict[str, Any]],
) -> dict[str, Any]:
    """The counts the report opens with; every one of them is derived from the decisions."""
    by_case = {
        case: {"delete": 0, "nothing": 0} for case in ("dead", "disabled", "mtl")
    }
    by_reason: dict[str, int] = {}
    comments = history = novels_deleted = 0
    for decision in decisions:
        by_case[decision["case"]][decision["action"]] += 1
        by_reason[decision["reason"]] = by_reason.get(decision["reason"], 0) + 1
        comments += decision["comments_lost"]["count"]
        history += decision["reading_history"]["count"]
        novels_deleted += 1 if decision["novel_deleted"] else 0
    return {
        "novels_scanned": len({str(source.novel_id) for source in sources}),
        "sources_scanned": len(sources),
        "candidate_novels": len(candidate_novels),
        "candidate_sources": len(candidates),
        "fingerprints_read": fingerprints_read,
        "decisions": {
            "delete": sum(
                1 for decision in decisions if decision["action"] == "delete"
            ),
            "nothing": sum(
                1 for decision in decisions if decision["action"] == "nothing"
            ),
        },
        "by_case": by_case,
        "by_reason": by_reason,
        "comments_lost": comments,
        "reading_history_moved": history,
        "novels_deleted": novels_deleted,
    }


def decision_path() -> str:
    """Where the report lives: the trash root of the prune."""
    return os.path.join(settings.LNCRAWL_OUTPUT_PATH, TRASH_DIRNAME, DECISION_FILENAME)


def write_decisions(report: dict[str, Any], path: str | None = None) -> str:
    """Write the table over the previous one, atomically; returns the path.

    ``sort_keys`` and the sorted lists inside are what make two runs over unchanged data
    byte-identical, so the file's mtime is the only thing a re-run changes.
    """
    path = path or decision_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    from lncrawl.utils.atomic import atomic_write

    atomic_write(path, json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return path
