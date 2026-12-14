"""Purge v2's apply step: carry out the decisions the evaluator made.

``purge_v2`` reads the library and writes the decision table; this module executes the rows
whose ``action`` is ``delete``, and writes *what it did* to a second file
(``purge_applied.json``) so the decisions file stays byte-identical between two runs over
unchanged data (which the owner's spot-check diffs).

Why a sibling module and not a second half of ``purge_v2``: that module's whole promise is
"deletes nothing, moves nothing", its tests assert it, and its docstrings reason about a
read-only pass. Mixing the destructive half into it would make that promise a matter of which
function you called. The two share exactly one thing — the 1:1 fingerprint rule, which comes
from ``purge_v2.match_pairs`` — and nothing else.

Safety:
* **a novel with an active crawl is skipped**, so it is retried on the next run: the deletion
  goes through ``locked_move`` (``prune/deletion.py``), which refuses while ``Job.novel`` is in
  ``ACTIVE_CRAWL_STATUSES`` or a leased crawl targets one of the novel's sources;
* **one transaction per novel**: the user-data moves run inside the deletion's transaction
  (``DeletionMixin._delete_source_named``'s ``prepare`` hook), so a move and the source deletion
  commit together, and a failure leaves the source readable with every row in place;
* **nothing is decided here**: what is applied is the decision table of the run that just
  evaluated the library, so a re-run recomputes the decisions and finds nothing left to delete.

What moves and what is lost, for one deleted source x onto its sibling y:

* **comments** move only through step 1 (the fingerprint match). Every other comment of x is
  lost: it is deleted with the source (explicitly, before the chapters cascade, so the novel's
  comment count can be recounted from rows that are already right);
* **reading history** moves through steps 1 to 3. A row whose chapter maps to nothing is still
  moved — it keeps the reader's "read this novel" — with ``current_chapter`` cleared;
* **votes**: the votes whose IP has
  not voted on y move, the rest are dropped (``SourceVote`` is unique per ``(source, ip)``, so
  the second vote cannot exist on y), and y's counters are recounted;
* the novel's denormalized ``comment_count`` is recounted once the lost comments are gone;
* ``refresh_chapter_stats`` recomputes y's stats after the move;
* x's **views** (``WeeklySourceView``, ``total_views``) are its own and cascade with it: what a
  reader attached to the source is user data, and a view count is not that. (``dedupe_source``, which
  folds a duplicate *into* a copy, does carry them, because there the same chapters stay up.);
* a deletion that leaves the novel without a source takes the novel too
  (``after_source_deleted``).

``merge_service.move_user_data`` cannot be reused here: it moves novel-to-novel bookmarks,
ratings, reviews and lists, and a source deletion stays inside one novel, so it is only the
per-source rows — comments, reading history, votes — that move.
"""

import json
import os
from collections import Counter, defaultdict
from collections.abc import Iterable
from decimal import Decimal
from typing import Any, NamedTuple
from uuid import UUID

from django.conf import settings
from django.utils import timezone

from lncrawler_api.models import (
    Chapter,
    ChapterFingerprint,
    Comment,
    Job,
    Novel,
    NovelFromSource,
    ReadingHistory,
    SourceVote,
    Volume,
)
from lncrawler_api.services.chapter_stats import refresh_chapter_stats
from lncrawler_api.services.folder_guard import ACTIVE_CRAWL_STATUSES
from lncrawler_api.services.novel_operations import (
    FileJournal,
    recount_comment_count,
    recount_source_votes,
)
from lncrawler_api.services.prune import purge_v2
from lncrawler_api.services.prune.common import PruneCommand, logger
from lncrawler_api.services.prune.deletion import StaleNovel

APPLIED_FILENAME = "purge_applied.json"


# One chapter of a source, as the mapping's three steps read it. ``position`` is the chapter's
# ``chapter_id`` (the position is that column), ``volume_number`` the ``Volume.number`` of
# the volume it belongs to, or None when the source has no volume row for it.
class _Chapter(NamedTuple):
    pk: int
    position: Any
    number: Any
    volume_number: Decimal | None


class Mapping:
    """One source's chapters mapped onto another's, by the mapping's three steps.

    ``step_one`` is the fingerprint match (1:1 both ways) and is the only step comments may
    use; ``by_chapter`` is what reading history uses (steps 1, 2 then 3), with None for a
    chapter that maps nowhere. ``offset`` and ``agreeing`` are step 3's own numbers, kept for
    the report: how far y's positions sit from x's, and how many fingerprint matches said so.
    """

    __slots__ = ("agreeing", "by_chapter", "matched", "offset", "step_one")

    def __init__(
        self,
        step_one: dict[int, int],
        by_chapter: dict[int, int | None],
        offset: int,
        agreeing: int,
        matched: int,
    ) -> None:
        self.step_one = step_one
        self.by_chapter = by_chapter
        self.offset = offset
        self.agreeing = agreeing
        self.matched = matched

    def as_report(self) -> dict[str, Any]:
        return {
            "fingerprint_matches": self.matched,
            "offset": self.offset,
            "offset_matches": self.agreeing,
            "chapters_mapped": sum(
                1 for pk in self.by_chapter.values() if pk is not None
            ),
            "chapters_unmapped": sum(
                1 for pk in self.by_chapter.values() if pk is None
            ),
        }


# -- the chapter mapping -----------------------------------------------------


def _chapters(source: NovelFromSource) -> list[_Chapter]:
    """The source's chapters in position order, with their volume's number."""
    volume_numbers = dict(
        Volume.objects.filter(novel_from_source_id=source.pk).values_list(
            "volume_id", "number"
        )
    )
    rows = (
        Chapter.objects.filter(novel_from_source_id=source.pk)
        .order_by("chapter_id")
        .values_list("pk", "chapter_id", "number", "volume")
    )
    return [
        _Chapter(
            pk=pk,
            position=position,
            number=number,
            volume_number=volume_numbers.get(volume),
        )
        for pk, position, number, volume in rows
    ]


def _fingerprints_by_pk(pks: list[int]) -> dict[int, tuple[int, int]]:
    """The fingerprints of ``pks`` in one query: ``{chapter pk: (unsigned fingerprint, norm_length)}``.

    Same rule as the evaluator: only chapters with content count, and a chapter without
    a fingerprint simply never matches.
    """
    from lncrawl.core.fingerprint import from_signed

    if not pks:
        return {}
    return {
        chapter_pk: (from_signed(value), length)
        for chapter_pk, value, length in ChapterFingerprint.objects.filter(
            chapter_id__in=pks,
            chapter__has_content=True,
        ).values_list("chapter_id", "fingerprint", "norm_length")
    }


def _fingerprinted(
    chapters: list[_Chapter], values: dict[int, tuple[int, int]]
) -> list[tuple[int, int, int]]:
    """``[(chapter pk, unsigned fingerprint, norm_length)]`` for the chapters that have one, from ``values``."""
    return [
        (chapter.pk, *values[chapter.pk])
        for chapter in chapters
        if chapter.pk in values
    ]


def _by_number(chapters: list[_Chapter]) -> dict[tuple[Any, Any], list[int]]:
    """``{(Volume.number, number): [chapter pks]}``, for step 2's index."""
    index: dict[tuple[Any, Any], list[int]] = defaultdict(list)
    for chapter in chapters:
        if chapter.number is not None and chapter.volume_number is not None:
            index[(chapter.volume_number, chapter.number)].append(chapter.pk)
    return index


def _step_two(chapter: _Chapter, index: dict[tuple[Any, Any], list[int]]) -> int | None:
    """The one chapter of y with the same ``(Volume.number, number)``, or None (step 2).

    Both chapters must have both numbers: many sources have no volume rows at all, which is
    why this step is mostly skipped. Several candidates is not a mapping (still not exactly
    one → no match), and the chapter then falls through to step 3.
    """
    if chapter.number is None or chapter.volume_number is None:
        return None
    found = index.get((chapter.volume_number, chapter.number)) or ()
    return found[0] if len(found) == 1 else None


def _offset(
    step_one: dict[int, int], x_chapters: list[_Chapter], y_chapters: list[_Chapter]
) -> tuple[int, int]:
    """Step 3's offset: the most common ``y position - x position`` over the matches.

    Adopted only when it covers **more than half** of the fingerprint matches: a dead
    source that prepended an intro chapter shifts every chapter by one, and a handful of
    coincidental matches must not shift the rest. Ties go to the smallest offset, and a rejected
    rule is 0 — the identity, which is also what a pair with no match at all gets.
    """
    if not step_one:
        return 0, 0
    x_position = {chapter.pk: chapter.position for chapter in x_chapters}
    y_position = {chapter.pk: chapter.position for chapter in y_chapters}
    deltas = Counter(
        y_position[y_pk] - x_position[x_pk] for x_pk, y_pk in step_one.items()
    )
    offset, count = min(deltas.items(), key=lambda item: (-item[1], item[0]))
    if count * 2 > len(step_one):
        return offset, count
    return 0, deltas.get(0, 0)


def chapter_mapping(
    source: NovelFromSource, target: NovelFromSource, fingerprints: bool = True
) -> Mapping:
    """Map the chapters of ``source`` onto ``target`` by the three steps.

    ``fingerprints=False`` is the MTL case: the two texts are different translations, so a
    fingerprint match there is a coincidence, and step 1 is skipped outright (which also means
    no comment moves). The offset rule then has no match and stays 0.
    """
    x_chapters = _chapters(source)
    y_chapters = _chapters(target)
    step_one: dict[int, int] = {}
    if fingerprints:
        values = _fingerprints_by_pk(
            list(dict.fromkeys(chapter.pk for chapter in (*x_chapters, *y_chapters)))
        )
        step_one = dict(
            purge_v2.match_pairs(
                _fingerprinted(x_chapters, values),
                _fingerprinted(y_chapters, values),
            )
        )
    offset, agreeing = _offset(step_one, x_chapters, y_chapters)
    by_number = _by_number(y_chapters)
    by_position = {chapter.position: chapter.pk for chapter in y_chapters}
    by_chapter: dict[int, int | None] = {}
    for chapter in x_chapters:
        match = step_one.get(chapter.pk)
        if match is None:
            match = _step_two(chapter, by_number)
        if match is None:
            match = by_position.get(chapter.position + offset)
        by_chapter[chapter.pk] = match
    return Mapping(
        step_one=step_one,
        by_chapter=by_chapter,
        offset=offset,
        agreeing=agreeing,
        matched=len(step_one),
    )


# -- user-data moves -----------------------------------------------------


def _move_comments(
    source: NovelFromSource, mapping: Mapping, novel: Novel
) -> tuple[int, int]:
    """Move the comments of x's step-1 chapters onto y's, drop the rest; return (moved, lost).

    The unmapped ones are deleted here rather than left to the chapters' CASCADE, so the
    novel's denormalized comment count (``Novel.comment_count``) can be recounted once, at a
    moment when x's chapters no longer hold any, through ``recount_comment_count``.
    """
    stale = Comment.objects.filter(chapter__novel_from_source_id=source.pk).exclude(
        chapter_id__in=list(mapping.step_one)
    )
    lost = stale.count()
    stale.delete()
    moved = 0
    for x_pk, y_pk in sorted(mapping.step_one.items()):
        moved += Comment.objects.filter(chapter_id=x_pk).update(chapter_id=y_pk)
    recount_comment_count(novel)
    return moved, lost


def _move_history(
    source: NovelFromSource, target: NovelFromSource, mapping: Mapping
) -> tuple[int, int]:
    """Move x's reading-history rows onto y (steps 1-3); return (moved, without a chapter)."""
    by_target: dict[Any, list[Any]] = defaultdict(list)
    without_chapter = 0
    for pk, chapter_pk in ReadingHistory.objects.filter(
        source_id=source.pk
    ).values_list("pk", "current_chapter_id"):
        if chapter_pk is None or chapter_pk not in mapping.by_chapter:
            # Nothing to map, or a chapter of another source (which a move keeps as it is).
            target_chapter: int | None = chapter_pk
        else:
            target_chapter = mapping.by_chapter[chapter_pk]
            if target_chapter is None:
                without_chapter += 1
        by_target[target_chapter].append(pk)
    moved = 0
    for target_chapter, pks in by_target.items():
        # update(), not save(): ``last_read_at`` is auto_now and must not be bumped by a move.
        moved += ReadingHistory.objects.filter(pk__in=pks).update(
            source_id=target.pk,
            current_chapter_id=target_chapter,
        )
    return moved, without_chapter


def _move_votes(source: NovelFromSource, target: NovelFromSource) -> tuple[int, int]:
    """Move the votes of IPs that have not voted on y, drop the rest; return (moved, dropped).

    A vote whose IP already voted on y would collide on ``(source, ip_address)``, so it is
    dropped (the same rule ``novel_operations.dedupe_source`` keeps).
    ``update()`` replaces ``SourceVote.save``, which is what keeps y's counters, hence the
    recount.
    """
    taken: set[str] = set(
        SourceVote.objects.filter(source_id=target.pk).values_list(
            "ip_address", flat=True
        )
    )
    votes = SourceVote.objects.filter(source_id=source.pk)
    moving = votes.exclude(ip_address__in=taken)
    moved = moving.count()
    dropped = votes.count() - moved
    moving.update(source_id=target.pk)
    votes.delete()
    recount_source_votes(target)
    return moved, dropped


def move_user_data(
    source: NovelFromSource, target: NovelFromSource, mapping: Mapping
) -> dict[str, int]:
    """Move the user data of ``source`` onto ``target``; return the counts the report shows."""
    comments_moved, comments_lost = _move_comments(source, mapping, source.novel)
    history_moved, history_without_chapter = _move_history(source, target, mapping)
    votes_moved, votes_dropped = _move_votes(source, target)
    logger.info(
        "purge_library: source %s -> %s: comments %s moved, %s lost; history %s moved "
        "(%s without a chapter); votes %s moved, %s dropped",
        source.pk,
        target.pk,
        comments_moved,
        comments_lost,
        history_moved,
        history_without_chapter,
        votes_moved,
        votes_dropped,
    )
    return {
        "comments_moved": comments_moved,
        "comments_lost": comments_lost,
        "reading_history_moved": history_moved,
        "reading_history_without_chapter": history_without_chapter,
        "votes_moved": votes_moved,
        "votes_dropped": votes_dropped,
    }


# -- the apply step -----------------------------------------------------------


def _check_sources_on_locked_novel(
    source: NovelFromSource,
    target: NovelFromSource | None,
    locked_novel_id: UUID,
    pending_delete_ids: Iterable[int] = (),
) -> None:
    """Re-read, under the lock, the novels ``source`` (and ``target``) live on; raise if stale.

    ``_apply_target`` verified the pairing before ``locked_move`` took the novel's lock, but an
    import merge can re-parent either source in between. ``prepare`` runs inside that lock, so
    this fresh re-read is the check that counts: a source found on any other novel (or gone)
    raises :class:`StaleNovel`, and the moves never run onto a chapter of a different novel
    while ``ReadingHistory.novel`` still names the old one.

    Taxonomy (see ``StaleNovel``): a gone *source* raises with ``gone=True, side="source"``
    (the caller records ``gone``); a gone or re-parented *target* raises with ``side="target"``
    and ``gone=False`` — in-lock target-gone is a retryable ``failed``, because the pre-lock
    check already refused a gone target and the next run recomputes the decision.

    With no ``target`` (the last-source path) the novel must still be last-source: no source
    outside this run's pending-delete set may sit on it. That is the "count == 1" check
    re-asserted over sources that will survive this run — the pending-delete siblings are
    already excluded by the caller, and a sibling attached during the window is not pending,
    so it still aborts. ``pending_delete_ids`` includes ``source`` itself; it is excluded
    explicitly either way.
    """
    fresh_source_novel = (
        NovelFromSource.objects.filter(pk=source.pk)
        .values_list("novel_id", flat=True)
        .first()
    )
    if fresh_source_novel is None:
        raise StaleNovel(
            f"source {source.pk} no longer exists on the locked novel {locked_novel_id}",
            gone=True,
            side="source",
        )
    if fresh_source_novel != locked_novel_id:
        raise StaleNovel(
            f"source {source.pk} is on novel {fresh_source_novel}, not the locked "
            f"novel {locked_novel_id}",
            side="source",
        )
    if target is not None:
        fresh_target_novel = (
            NovelFromSource.objects.filter(pk=target.pk)
            .values_list("novel_id", flat=True)
            .first()
        )
        if fresh_target_novel is None:
            raise StaleNovel(
                f"target {target.pk} no longer exists on the locked novel {locked_novel_id}",
                side="target",
            )
        if fresh_target_novel != locked_novel_id:
            raise StaleNovel(
                f"target {target.pk} is on novel {fresh_target_novel}, not the locked "
                f"novel {locked_novel_id}",
                side="target",
            )
    else:
        survivors = (
            NovelFromSource.objects.filter(novel_id=locked_novel_id)
            .exclude(pk=source.pk)
            .exclude(pk__in=list(pending_delete_ids))
        )
        if survivors.exists():
            raise StaleNovel(
                f"novel {locked_novel_id} is no longer last-source: source(s) "
                f"{sorted(survivors.values_list('pk', flat=True))} sit on it besides "
                f"source {source.pk}",
                side="novel",
            )


def _lowest_pk_sibling(
    source: NovelFromSource, exclude_ids: Iterable[int] = ()
) -> NovelFromSource | None:
    """The lowest-pk other source of the novel, or None when there is none.

    ``exclude_ids`` are the siblings with a ``delete`` decision later in this same run:
    data must not be "moved" onto a dying source, only to be cascade-lost with it while
    the report claims a move.
    """
    return (
        NovelFromSource.objects.filter(novel_id=source.novel_id)
        .exclude(pk=source.pk)
        .exclude(pk__in=list(exclude_ids))
        .order_by("pk")
        .first()
    )


def _has_active_crawl(novel_id: UUID) -> bool:
    """Whether a crawl of this novel is running now: skip it, retry next run."""
    return Job.objects.filter(
        novel_id=novel_id,
        status__in=ACTIVE_CRAWL_STATUSES,
    ).exists()


def _outcome(outcome: dict[str, Any], name: str, note: str | None) -> dict[str, Any]:
    """Finish one record: what happened, and why (``note`` is None for a clean deletion)."""
    outcome.update({"outcome": name, "note": note})
    return outcome


class PurgeApplyMixin:
    """Applies Purge v2's ``delete`` decisions, one locked transaction per novel.

    Mixed into the ``purge_library`` command next to ``DeletionMixin`` (the deletion itself)
    and ``TrashMixin`` (the folder move and ``audit.jsonl``), which supply ``self.apply``,
    ``self.stdout``, ``self.style``, ``self.deleted``, ``self._move_to_trash`` and
    ``self._audit``.
    """

    def apply_decisions(self: PruneCommand, report: dict[str, Any]) -> dict[str, Any]:
        """Apply every ``delete`` decision of ``report``; return the applied report (a dict)."""
        # In a dry run prepare never runs, so no moves happen — yet the outcomes
        # below would claim losses that never occurred. Refuse outright instead
        # of writing a lying applied report.
        assert self.apply, (  # noqa: S101 -- invariant guard: refuse to write a lying applied report
            "apply_decisions requires --apply: in a dry run prepare never runs, "
            "so its outcomes would claim losses that never happened"
        )
        # Every source this run will delete, known up front: the fallback receiver of a
        # stale last-source decision must never be one of them (see _lowest_pk_sibling).
        pending_delete_ids: set[int] = {
            decision["source"]["id"]
            for decision in (report.get("decisions") or ())
            if decision["action"] == "delete"
        }
        outcomes: list[dict[str, Any]] = []
        for decision in report.get("decisions") or ():
            if decision["action"] == "delete":
                outcomes.append(self._apply_decision(decision, pending_delete_ids))
        applied: dict[str, Any] = {
            "status": "applied",
            # Not part of the decisions file: that one must stay byte-identical between runs.
            "applied_at": timezone.localtime().isoformat(timespec="seconds"),
            "decided": dict((report.get("summary") or {}).get("decisions") or {}),
            "summary": _summary(outcomes),
            "outcomes": outcomes,
        }
        self.stdout.write(
            f"  applied: {applied['summary']['deleted']} deleted, "
            f"{applied['summary']['skipped']} skipped, "
            f"{applied['summary']['refused']} refused, "
            f"{applied['summary']['failed']} failed, "
            f"{applied['summary']['gone']} gone"
        )
        return applied

    def _apply_target(
        self: PruneCommand,
        decision: dict[str, Any],
        source: NovelFromSource,
        pending_delete_ids: Iterable[int] = (),
    ) -> NovelFromSource | None:
        """The sibling y the decision names, re-read; None when it is gone (refuse the deletion).

        A named receiver that is itself pending deletion in this run is refused too:
        the evaluator never names one today, but that invariant lives in another
        module, so the apply step enforces it locally rather than trusting it.
        """
        sibling = decision.get("sibling") or {}
        if sibling.get("source_id") is None:
            return None
        target = NovelFromSource.objects.filter(pk=sibling["source_id"]).first()
        if (
            target is None
            or target.novel_id != source.novel_id
            or target.pk in pending_delete_ids
        ):
            return None
        return target

    def _apply_decision(
        self: PruneCommand,
        decision: dict[str, Any],
        pending_delete_ids: Iterable[int] = (),
    ) -> dict[str, Any]:
        """One decision: re-read, move the user data, delete, and say what happened."""
        outcome: dict[str, Any] = {
            "novel": decision["novel"],
            "source": decision["source"],
            "case": decision["case"],
            "reason": decision["reason"],
            "detail": decision["detail"],
            "sibling": decision["sibling"],
            "outcome": None,
            "note": None,
            "mapping": None,
            "moved": None,
            # What the decision expected to lose, and what was actually lost (deleted only):
            # a skipped or refused decision loses nothing, since its source is still there.
            "decided_comments_lost": decision["comments_lost"]["count"],
            "comments_lost": None,
            "decided_reading_history": decision["reading_history"]["count"],
            "reading_history_lost": None,
            # Votes that cascade with a truly-last source (counted in prepare); on a move
            # they are votes_moved/votes_dropped instead, so this is 0 there.
            "votes_lost": None,
            "novel_deleted": False,
        }
        source = (
            NovelFromSource.objects.select_related("novel", "external_source")
            .filter(pk=decision["source"]["id"])
            .first()
        )
        if source is None:
            # Deleted by an earlier decision of the same run, or by an admin since the scan.
            return _outcome(
                outcome, "gone", "the source no longer exists: nothing to delete"
            )

        # The last-source row: the source is the novel's last one, so nothing receives its user data.
        # The flag is not trusted for that: the evaluator derives it from the *live* siblings
        # only, so an MTL source beside a dead one is decided last-source while the novel (and
        # the dead source) survive its deletion — and its reading history and votes would
        # cascade away with it. Re-read the real count: actually-last keeps the flag's path,
        # anything else falls back to moving the user data onto the lowest-pk remaining source
        # (comments still lost for MTL, as the decision counted). The reverse staleness — a
        # named sibling gone since the scan — still refuses, exactly as before.
        actually_last = (
            NovelFromSource.objects.filter(novel_id=source.novel_id).count() == 1
        )
        target = None
        fallback = False
        pending_only = False
        if decision["novel_deleted"]:
            if not actually_last:
                # Siblings with their own delete later in this run are excluded: moving
                # onto a dying source would cascade the data away with it while the
                # report claimed a move. Deliberately conservative: if that sibling's
                # deletion is later skipped (active job), this data was counted lost
                # rather than moved — honest beats wrong-moved.
                target = _lowest_pk_sibling(source, exclude_ids=pending_delete_ids)
                if target is None:
                    # Only pending-delete siblings remain: take the truly-last path (no
                    # move, history counted lost from the decision). The novel's fate is
                    # derived from the actual count after the delete, below.
                    pending_only = True
                else:
                    fallback = True
                    outcome["sibling"] = {
                        "source_id": target.pk,
                        "source_name": target.external_source.source_name,
                        "title": target.title,
                    }
        else:
            target = self._apply_target(decision, source, pending_delete_ids)
            if target is None:
                return _outcome(
                    outcome,
                    "refused",
                    "the sibling that would receive the user data is gone: "
                    "retried on the next run",
                )
        if _has_active_crawl(source.novel_id):
            return _outcome(
                outcome,
                "skipped",
                "a crawl of this novel is active: retried on the next run",
            )

        moved: dict[str, int] = {}
        mapping: Mapping | None = None
        votes_lost: int | None = None

        locked_novel_id = source.novel_id

        def prepare(files: FileJournal) -> None:
            nonlocal mapping, votes_lost
            # Under locked_move, ALWAYS (also on the target-None last-source path): the
            # pairing was verified before the lock, and an import merge may have
            # re-parented either source since, or a sibling may have been attached to a
            # supposedly last source. A stale novel aborts the deletion (rolled back
            # with the moves) and is recorded below. The last-source re-assert allows
            # only this run's pending deletes beside the source (see the guard).
            _check_sources_on_locked_novel(
                source,
                target,
                locked_novel_id,
                pending_delete_ids=pending_delete_ids,
            )
            if target is None:
                # Truly-last path: count the votes the cascade is about to take, inside
                # the lock and before the delete, so the loss is surfaced like history.
                votes_lost = SourceVote.objects.filter(source_id=source.pk).count()
                return
            mapping = chapter_mapping(
                source,
                target,
                fingerprints=decision["case"] != "mtl",
            )
            moved.update(move_user_data(source, target, mapping))
            refresh_chapter_stats([target.pk])

        try:
            deleted = self._delete_source_named(
                source,
                _audit_reason(decision, sibling=outcome["sibling"]),
                prepare=prepare,
            )
        except StaleNovel as exc:
            logger.warning(
                "purge_library: stale novel applying source %s (target %s): %s",
                source.pk,
                target.pk if target is not None else None,
                exc,
            )
            if exc.gone:
                # Gone on any side (source row, or novel+source by cascade) is a
                # benign event, not a failure to retry.
                if exc.side == "novel":
                    note: str | None = (
                        "the novel no longer exists under the lock: nothing to delete"
                    )
                else:
                    note = (
                        "the source no longer exists under the lock: nothing to delete"
                    )
                return _outcome(outcome, "gone", note)
            side = exc.side or "source"
            if side == "novel":
                note = (
                    "the novel gained a source that is not deleted in this run while it "
                    "was being locked (stale novel, novel): retried on the next run"
                )
            else:
                note = (
                    f"the {side} moved to another novel while its novel was being locked "
                    f"(stale novel, {side}): retried on the next run"
                )
            return _outcome(outcome, "failed", note)
        if not deleted:
            if _has_active_crawl(source.novel_id):
                return _outcome(
                    outcome,
                    "skipped",
                    "a crawl of this novel is active: retried on the next run",
                )
            return _outcome(
                outcome,
                "failed",
                "the deletion raised or the novel was locked by another move: logged, "
                "retried on the next run",
            )
        outcome["moved"] = moved or None
        if mapping is not None:
            outcome["mapping"] = mapping.as_report()
            outcome["comments_lost"] = moved.get("comments_lost", 0)
            outcome["reading_history_lost"] = 0
            outcome["votes_lost"] = 0
        else:
            # Nothing received them: every comment, reading-history row and vote goes
            # with the source (and the novel, once the pending siblings are gone).
            # Record the losses from the decision's history count and the votes counted
            # in prepare, so the applied report does not stay silent about the cascade.
            outcome["comments_lost"] = decision["comments_lost"]["count"]
            outcome["reading_history_lost"] = outcome["decided_reading_history"]
            outcome["votes_lost"] = votes_lost if votes_lost is not None else 0
        outcome["novel_deleted"] = not Novel.objects.filter(pk=source.novel_id).exists()
        if outcome["novel_deleted"]:
            note = "the novel was deleted with its last source"
        elif fallback:
            receiver = (outcome["sibling"] or {}).get("source_name") or (
                target.external_source.source_name if target is not None else "?"
            )
            note = (
                "the novel survived: the decision's last-source flag was stale, so the "
                f"user data moved onto {receiver} instead"
            )
        elif pending_only:
            note = (
                "the novel survived: every remaining sibling is also deleted in this "
                "run, so no source received the user data and it was counted lost"
            )
        elif decision["novel_deleted"]:
            # The decision claimed the novel would go with this source and the
            # other branches above did not fire (the source looked truly last
            # before the lock), yet the novel is still here: a sibling that is
            # also deleted in this run was attached during the window, so no
            # source received the user data and it was counted lost.
            note = (
                "the novel survived: another source of this novel is deleted in "
                "this run, so no source received the user data and it was counted lost"
            )
        else:
            note = None
        return _outcome(outcome, "deleted", note)


def _audit_reason(
    decision: dict[str, Any], sibling: dict[str, Any] | None = None
) -> str:
    """The short reason ``audit.jsonl`` records: the case, and the sibling that received it.

    ``sibling`` is the outcome's receiver when the caller has re-read one (the fallback
    receiver of a stale last-source decision), so the audit names who actually received
    the data — not the decision's flag, which in that case claims the novel went too.
    """
    reason = f"purge v2 ({decision['case']}): {decision['reason']}"
    if sibling is None:
        sibling = decision.get("sibling") or {}
    if sibling.get("source_name"):
        reason += f" -> {sibling['source_name']}"
    return reason


def _summary(outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    """The counts the applied report opens with, all derived from the outcomes."""
    totals: dict[str, int] = {
        "deleted": 0,
        "skipped": 0,
        "refused": 0,
        "failed": 0,
        "gone": 0,
        "novels_deleted": 0,
        "comments_moved": 0,
        "comments_lost": 0,
        "reading_history_moved": 0,
        "reading_history_without_chapter": 0,
        "reading_history_lost": 0,
        "votes_moved": 0,
        "votes_dropped": 0,
        "votes_lost": 0,
    }
    for outcome in outcomes:
        totals[outcome["outcome"]] = totals.get(outcome["outcome"], 0) + 1
        totals["novels_deleted"] += 1 if outcome["novel_deleted"] else 0
        totals["comments_lost"] += outcome["comments_lost"] or 0
        totals["reading_history_lost"] += outcome.get("reading_history_lost") or 0
        totals["votes_lost"] += outcome.get("votes_lost") or 0
        for key, value in (outcome["moved"] or {}).items():
            # ``comments_lost`` is in both places (the record keeps the move's own count next to
            # the others); the outcome's is the one that is counted.
            if key == "comments_lost":
                continue
            totals[key] = totals.get(key, 0) + value
    return totals


def applied_path() -> str:
    """Where the applied report lives: next to the decisions, in the trash root."""
    return os.path.join(
        settings.LNCRAWL_OUTPUT_PATH, purge_v2.TRASH_DIRNAME, APPLIED_FILENAME
    )


def write_applied(applied: dict[str, Any], path: str | None = None) -> str:
    """Write the applied report atomically; returns the path.

    A separate file, overwritten on every apply run: the decisions file must keep producing the
    same bytes on an unchanged library, and ``applied_at`` would break that. The per-deletion
    history (with timestamps and trash paths) stays in ``audit.jsonl`` next to it.
    """
    path = path or applied_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    from lncrawl.utils.atomic import atomic_write

    atomic_write(
        path, json.dumps(applied, ensure_ascii=False, indent=2, sort_keys=True)
    )
    return path
