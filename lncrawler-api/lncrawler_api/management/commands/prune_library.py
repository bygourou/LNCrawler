"""Progressively clean the library.

Phases, run in order, each bounded by ``--limit`` candidates *examined* per run
so the first pass over a large catalogue is spread over many invocations instead
of scanning the whole DB (and running for hours) at once:

0. unregistered library folders (a folder no ``Novel``/``NovelFromSource``/
   ``NovelAlias`` refers to) moved back to the import folder (filesystem sweep)
1. orphan novels (no NovelFromSource left)
2. empty sources (no chapter, or no chapter with content)

Purge v2 handles dead sources superseded by a live sibling; the scheduler runs it right
after this command (one task, ``prune_library``: phases 0-2 here, then ``purge_library``).

Each phase walks its candidates in primary-key order and remembers where it
stopped in ``<output>/.prune_trash/prune_cursor.json``, so repeated (or
scheduled) runs continue through the DB and wrap around once a pass is done.
Deletions are naturally capped by the same limit: at most one per candidate.
``--source-ids 1,2`` runs only phase 2, on those sources alone, with no
age cutoff and no cursor.

Deleting is destructive, so ``--apply`` is required; the default is a dry run.
Source folders are moved to ``<LNCRAWL_OUTPUT_PATH>/.prune_trash`` instead of
being removed in place, and every real deletion is appended to
``audit.jsonl`` there. A dry run never modifies the DB or moves/deletes files.
Reads may create the usual ``.lncrawler.lock`` file in a source folder, as any
chapter read does.
"""

import os
from datetime import datetime
from typing import Any, cast

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from lncrawler_api.services.prune.common import MIN_NOVEL_AGE, PruneCommand
from lncrawler_api.services.prune.cursor import CursorMixin
from lncrawler_api.services.prune.dead import HandledSourcesMixin
from lncrawler_api.services.prune.deletion import DeletionMixin
from lncrawler_api.services.prune.empty import EmptySourcesMixin
from lncrawler_api.services.prune.orphans import OrphanNovelsMixin
from lncrawler_api.services.prune.trash import TrashMixin
from lncrawler_api.services.prune.unregistered import UnregisteredFoldersMixin


def _parse_source_ids(text: str | None) -> list[int] | None:
    """The ids of ``--source-ids`` ("1,2,3"), or None when the option is not given."""
    if text is None:
        return None
    try:
        return [int(part) for part in text.split(",") if part.strip()]
    except ValueError:
        raise CommandError(
            f"--source-ids must be comma-separated integers, got {text!r}"
        ) from None


class Command(
    UnregisteredFoldersMixin,
    OrphanNovelsMixin,
    EmptySourcesMixin,
    HandledSourcesMixin,
    DeletionMixin,
    TrashMixin,
    CursorMixin,
    BaseCommand,
):
    help = "Progressively prune orphan novels and empty sources."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Actually delete. Without it the command only reports (dry run).",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=200,
            help=(
                "Max candidates each phase examines per run (0 = unlimited). "
                "Runs resume from a saved cursor, so the DB is walked in batches."
            ),
        )
        parser.add_argument(
            "--sleep",
            type=float,
            default=0.2,
            help="Seconds to sleep between deletions.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Delete even when attached user data exists.",
        )
        parser.add_argument(
            "--percent",
            type=float,
            default=100.0,
            help=(
                "Only examine this share of novels (0-100) for a quick preview. "
                "Stable id-hash sample, so repeat runs check the same subset."
            ),
        )
        parser.add_argument(
            "--source-ids",
            type=str,
            default=None,
            help=(
                "Comma-separated NovelFromSource ids: run only phase 2 on these "
                "sources, ignoring the age cutoff and the saved cursor."
            ),
        )
        parser.add_argument(
            "--sweep-unregistered",
            action="store_true",
            help=(
                "Also move library folders no DB row points at back to the import "
                "folder. Off by default: a folder can belong to a download that is "
                "still in progress (the folder is created before the DB row), so "
                "this must never run on the scheduler."
            ),
        )

    def handle(self, *args: str, **options: Any) -> None:
        self.apply: bool = options["apply"]
        self.limit: int = options["limit"]
        self.sleep: float = options["sleep"]
        self.force: bool = options["force"]
        self.percent: float = options["percent"]
        self.sweep_unregistered: bool = options["sweep_unregistered"]
        self.source_ids = _parse_source_ids(options["source_ids"])
        if self.source_ids is not None:
            if not self.source_ids:
                raise CommandError("--source-ids lists no ids")
            if self.sweep_unregistered:
                raise CommandError(
                    "--source-ids cannot be combined with --sweep-unregistered"
                )
            # A --source-ids run is one-off: no limit, so it never reads or writes the cursor.
            self.limit = 0
        if not 0 < self.percent <= 100:
            self.stdout.write(self.style.ERROR("--percent must be between 1 and 100"))
            return

        self.root: str = settings.LNCRAWL_OUTPUT_PATH
        self.trash_root: str = os.path.join(self.root, ".prune_trash")
        self.age_cutoff: datetime = timezone.now() - MIN_NOVEL_AGE
        self.deleted: int = 0
        self.examined: int = 0
        # Cursors are scoped by the filters that change the candidate set, so a
        # manual --percent run cannot resume the scheduler's position.
        self.cursor_scope: str = f"-|{self.percent:g}"
        # The phase mixins are written against this protocol (see services/prune/common.py).
        prune = cast(PruneCommand, self)
        self.cursor: dict[str, Any] = (
            {} if self.source_ids is not None else prune._load_cursor()
        )

        mode = "APPLY" if self.apply else "DRY-RUN"
        self.stdout.write(
            self.style.WARNING(
                f"prune_library ({mode}) limit={self.limit or 'unlimited'} "
                f"percent={self.percent:g}"
            )
        )

        if self.source_ids is None:
            if self.sweep_unregistered:
                prune._phase_unregistered_folders()
            prune._phase_orphan_novels()
        prune._phase_empty_sources()

        self.stdout.write(
            self.style.SUCCESS(
                f"prune_library: {self.examined} candidate(s) examined, "
                f"{self.deleted} deletion(s) "
                f"({'applied' if self.apply else 'would happen'})"
            )
        )
        if self.limit:
            self.stdout.write(
                "  cursor saved; the next run resumes where this one stopped."
            )
