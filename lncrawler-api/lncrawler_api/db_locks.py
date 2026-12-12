"""Row locks shared by the merge, import and model code.

This module imports nothing from the app: the model modules use it, and
``services`` and ``utils`` both import heavy modules that import the models.
"""

from collections.abc import Iterable
from typing import Any, ClassVar, Protocol

from django.db.models import Manager


class _LockableModel(Protocol):
    objects: ClassVar[Manager[Any]]


def lock_pks(
    model: type[_LockableModel], pks: Iterable[Any], nowait: bool = False
) -> set[Any]:
    """Row-lock ``model`` rows in one statement, ordered by pk, and return the pks still present.

    Callers must be inside a transaction. Taking every lock a unit of work needs
    in one sorted call keeps two concurrent units from waiting on each other.
    With ``nowait`` a row held by another transaction raises ``OperationalError``
    at once instead of waiting.
    """
    pks = sorted(set(pks))
    if not pks:
        return set()
    return set(
        model.objects.select_for_update(nowait=nowait)
        .filter(pk__in=pks)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
