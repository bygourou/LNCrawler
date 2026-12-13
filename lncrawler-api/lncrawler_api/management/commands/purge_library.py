"""Purge v2: evaluate the library, then carry the decisions out.

Without ``--apply`` it only evaluates: it writes the decision table to
``<LNCRAWL_OUTPUT_PATH>/.prune_trash/purge_decisions.json`` and **deletes nothing**, moves no
folder and writes no status. With ``--apply`` it then applies every ``delete`` decision of the
run it just evaluated (``services/prune/purge_apply.py``), in one locked transaction per novel,
and writes what it did to ``.../purge_applied.json`` next to the table.

The two files are separate on purpose: an unchanged library must produce the same bytes in
``purge_decisions.json``, which the owner's spot-check diffs between two runs, while the applied
report is about one run and carries its start time.

The scheduler calls this command, with ``--apply`` only when ``LNCRAWL_PRUNE_APPLY`` is on
(``scheduler.py``, the single prune task): the decisions file is written either way, so the
report exists during a report week with the kill-switch off.
"""

import os
from typing import Any, cast

from django.conf import settings
from django.core.management.base import BaseCommand, CommandParser

from lncrawler_api.services.prune import purge_apply, purge_v2
from lncrawler_api.services.prune.common import PruneCommand
from lncrawler_api.services.prune.deletion import DeletionMixin
from lncrawler_api.services.prune.purge_apply import PurgeApplyMixin
from lncrawler_api.services.prune.trash import TrashMixin

# The "nothing" reasons, so the summary line does not print the delete ones twice.
_NOTHING_REASONS = (
    "no_live_sibling",
    "not_enough_fingerprints",
    "sibling_has_no_fingerprints",
    "not_covered",
)


class Command(PurgeApplyMixin, DeletionMixin, TrashMixin, BaseCommand):
    """One pass: evaluate, write the table, then apply the ``delete`` decisions when asked."""

    help = (
        "Evaluate Purge v2's decision table and write purge_decisions.json; with --apply, "
        "also delete the sources it decided to delete and write purge_applied.json."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--apply",
            action="store_true",
            help=(
                "Carry the delete decisions out. Without it the command only reports (dry run). "
                "The scheduled task passes it when LNCRAWL_PRUNE_APPLY is on."
            ),
        )
        parser.add_argument(
            "--output",
            default=None,
            help=(
                "Where to write the table. Default: "
                "<LNCRAWL_OUTPUT_PATH>/.prune_trash/purge_decisions.json. The applied report "
                "is always written next to it."
            ),
        )
        parser.add_argument(
            "--sleep",
            type=float,
            default=0.2,
            help="Seconds to sleep between deletions.",
        )

    def handle(self, *args: str, **options: Any) -> None:
        self.apply: bool = options["apply"]
        self.sleep: float = options["sleep"]
        self.deleted: int = 0
        self.root: str = settings.LNCRAWL_OUTPUT_PATH
        self.trash_root = os.path.join(self.root, purge_v2.TRASH_DIRNAME)

        report = purge_v2.evaluate()
        path = purge_v2.write_decisions(report, options["output"])

        mode = "APPLY" if self.apply else "report only"
        self.stdout.write(self.style.WARNING(f"purge_library ({mode})"))
        if report["status"] != "evaluated":
            self.stdout.write(self.style.ERROR(f"  skipped: {report['reason']}"))
            self.stdout.write(f"  table: {path}")
            return

        summary = report["summary"]
        by_case = ", ".join(
            f"{case} {counts['delete']}" for case, counts in summary["by_case"].items()
        )
        by_nothing = ", ".join(
            f"{reason} {summary['by_reason'][reason]}"
            for reason in _NOTHING_REASONS
            if reason in summary["by_reason"]
        )
        self.stdout.write(
            f"  {summary['novels_scanned']} novel(s), {summary['sources_scanned']} source(s) "
            f"scanned; {summary['candidate_sources']} candidate(s) in "
            f"{summary['candidate_novels']} novel(s)"
        )
        self.stdout.write(
            f"  fingerprints read: {summary['fingerprints_read']} row(s), over the candidate "
            f"novels only"
        )
        self.stdout.write(f"  delete: {summary['decisions']['delete']} ({by_case})")
        self.stdout.write(
            f"  nothing: {summary['decisions']['nothing']} ({by_nothing or '-'})"
        )
        if not self.apply:
            self.stdout.write(
                f"  comments that would be lost: {summary['comments_lost']}; reading-history "
                f"entries moved: {summary['reading_history_moved']}; novels deleted with their "
                f"last source: {summary['novels_deleted']}"
            )
            self.stdout.write(self.style.SUCCESS(f"  table: {path}"))
            return

        # The purge mixins are written against this protocol (see services/prune/common.py).
        applied = cast(PruneCommand, self).apply_decisions(report)
        applied_path = purge_apply.write_applied(
            applied,
            os.path.join(os.path.dirname(path), purge_apply.APPLIED_FILENAME),
        )
        totals = applied["summary"]
        self.stdout.write(
            f"  comments moved: {totals['comments_moved']}, lost: {totals['comments_lost']}; "
            f"reading-history rows moved: {totals['reading_history_moved']} "
            f"({totals['reading_history_without_chapter']} without a chapter), "
            f"lost: {totals['reading_history_lost']}; "
            f"votes moved: {totals['votes_moved']}, dropped: {totals['votes_dropped']}, "
            f"lost: {totals.get('votes_lost', 0)}; "
            f"novels deleted with their last source: {totals['novels_deleted']}"
        )
        self.stdout.write(self.style.SUCCESS(f"  table: {path}"))
        self.stdout.write(self.style.SUCCESS(f"  applied: {applied_path}"))
