"""Helpers shared by the novel, tag and author merge code.

Pair signatures and ordering, shared by the novel, tag and author merge code.
None of them import models, so the model modules can use them without a circular
import. Row locks live in ``db_locks``.
"""

import hashlib
from collections.abc import Callable, Iterable
from typing import Any


def sorted_pk_signature(pks: Iterable[Any]) -> str:
    """Stable hash of a set of pks, the same whatever their order."""
    return hashlib.sha1(  # noqa: S324 -- dedup signature, not a security hash
        ",".join(str(pk) for pk in sorted(pks)).encode()
    ).hexdigest()


def ordered_pair[T](
    a: T, b: T, key: Callable[[T], Any] = lambda value: value
) -> tuple[T, T]:
    """Return ``(a, b)`` or ``(b, a)``, whichever sorts first by ``key`` (the value itself by default).

    With the default key the values are compared directly (UUIDs order like their hex string; ints numerically).
    """
    return (a, b) if key(a) <= key(b) else (b, a)
