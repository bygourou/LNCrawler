"""Source-page helpers shared by the Ninja sources router.

Chapter navigation counts, the gallery's lazy flattened list and the
source vote transaction. The chapter payloads live in ``payloads.chapters``;
the DRF ``NovelSourceSerializer`` payload itself stays in the serializers
package: the novels, profile and reading-list domains still render
through it.
"""

from collections.abc import Callable, Sequence
from typing import Any, overload

from django.db import IntegrityError, transaction
from django.db.models import Count, Func, IntegerField, Max, Min, Q

from lncrawler_api.errors import NotFoundError
from lncrawler_api.models import NovelFromSource, SourceVote


class ChapterUnavailable(NotFoundError):
    """A chapter exists but has no content; context is the unavailable-chapter payload."""

    code = "chapter_unavailable"


class ArrayLength(Func):
    """Postgres array length (Django has no built-in array Length)."""

    function = "CARDINALITY"
    arity = 1
    output_field = IntegerField()  # ty: ignore[incompatible-mutable-override] -- Django Func subclasses declare output_field as a class attribute (same pattern as db_functions)


class VirtualList(Sequence[dict[str, Any]]):
    """A flattened list generated slice by slice, for the gallery.

    ``produce(start, stop)`` builds the items of one slice (scanning only as
    far as ``stop``), so a page never materializes the whole list. The
    paginator only ever slices; single-index access is provided for the
    ``Sequence`` contract.
    """

    def __init__(
        self, total: int, produce: Callable[[int, int], list[dict[str, Any]]]
    ) -> None:
        self._total = total
        self._produce = produce

    def __len__(self) -> int:
        return self._total

    @overload
    def __getitem__(self, index: int) -> dict[str, Any]: ...

    @overload
    def __getitem__(self, index: slice) -> list[dict[str, Any]]: ...

    def __getitem__(self, index: int | slice) -> dict[str, Any] | list[dict[str, Any]]:
        if isinstance(index, slice):
            start, stop, step = index.indices(self._total)
            if step == 1:
                return self._produce(start, stop)
            items: list[dict[str, Any]] = []
            for position in range(start, stop, step):
                items.extend(self._produce(position, position + 1))
            return items
        if index < 0:
            index += self._total
        if not 0 <= index < self._total:
            raise IndexError(index)
        produced = self._produce(index, index + 1)
        if not produced:
            raise IndexError(index)
        return produced[0]


def has_volumes(source: NovelFromSource) -> bool:
    """Whether the chapters span more than one volume or name one: the volume headings of the chapter list."""
    # Two volumes differ exactly when the lowest and the highest volume differ. One query for both checks.
    counts = source.chapters.aggregate(  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        first_volume=Min("volume"),
        last_volume=Max("volume"),
        named=Count("pk", filter=Q(volume_title__isnull=False) & ~Q(volume_title="")),
    )
    return bool(counts["first_volume"] != counts["last_volume"] or counts["named"] > 0)


def cast_source_vote(
    source: NovelFromSource, client_ip: str, vote_type: str
) -> tuple[int, int, int]:
    """Cast (or switch) the IP-keyed vote on ``source``; returns the counts.

    Two concurrent first votes from one IP race the unique
    (source, ip_address) constraint: the loser re-reads the winning row
    under ``select_for_update()`` and switches it instead of surfacing an
    IntegrityError. Holding the row lock across the re-read and the
    switch serializes rival switches, so ``save()`` adjusts the counters
    from the vote type it actually replaced -- never twice. If the
    winning row vanishes before the retry (DoesNotExist), the whole cast
    retries (bounded) instead of surfacing a 500. The atomic blocks keep
    a lost race from poisoning the transaction.
    """
    for attempt in range(3):
        try:
            try:
                with transaction.atomic():
                    SourceVote.objects.update_or_create(
                        source=source,
                        ip_address=client_ip,
                        defaults={"vote_type": vote_type},
                    )
            except IntegrityError:
                with transaction.atomic():
                    vote = SourceVote.objects.select_for_update().get(
                        source=source, ip_address=client_ip
                    )
                    vote.vote_type = vote_type
                    vote.save()
        except IntegrityError, SourceVote.DoesNotExist:
            if attempt == 2:
                raise
            continue
        break
    source.refresh_from_db()
    return source.upvotes, source.downvotes, source.vote_score
