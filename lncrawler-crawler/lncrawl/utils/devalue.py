# -*- coding: utf-8 -*-
"""devalue helpers shared by the sources (SvelteKit ``__data.json``, Nuxt ``__NUXT_DATA__``).

devalue flattens a value into an array. Each object or list holds indexes into that
array, and the root is element 0. ``devalue_loads`` rebuilds the root value:

* a negative index (devalue's undefined/hole/NaN/±Infinity/-0 markers) is None;
* an index past the end means a corrupt or truncated payload: it is None and logged once;
* a list headed by ``Reactive``, ``ShallowReactive``, ``Ref`` or ``ShallowRef``
  unwraps to its inner value;
* any other list headed by a tag in ``_DEVALUE_TAGS`` (Date, Set, Map, BigInt...)
  is None, since the sources do not use those types;
* shared references and cycles are decoded once, through a memo keyed by index.
"""

import logging
from typing import Any, Dict, List

__all__ = ["devalue_loads"]

logger = logging.getLogger(__name__)

_REACTIVE = {"Reactive", "ShallowReactive", "Ref", "ShallowRef"}
_DEVALUE_TAGS = {
    "Reactive",
    "ShallowReactive",
    "Ref",
    "EmptyRef",
    "Date",
    "Set",
    "Map",
    "BigInt",
}


def devalue_loads(flat: List[Any]) -> Any:
    """Decode a devalue flat array into its root value. None for an empty array."""
    if not flat:
        return None
    memo: Dict[int, Any] = {}
    bad: set = set()

    def revive(value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, int):
            return value
        if value < 0:
            return None
        if value >= len(flat):
            bad.add(value)
            return None
        if value in memo:
            return memo[value]
        item = flat[value]
        if isinstance(item, dict):
            out: Dict[str, Any] = {}
            memo[value] = out
            for key, child in item.items():
                out[key] = revive(child)
            return out
        if isinstance(item, list):
            head = item[0] if item else None
            if isinstance(head, str) and head in _REACTIVE:
                memo[value] = None  # guards a cycle through the wrapper
                inner = revive(item[1]) if len(item) == 2 else None
                memo[value] = inner
                return inner
            if isinstance(head, str) and head in _DEVALUE_TAGS:
                memo[value] = None
                return None
            out_list: List[Any] = []
            memo[value] = out_list
            for child in item:
                out_list.append(revive(child))
            return out_list
        memo[value] = item
        return item

    result = revive(0)
    if bad:
        logger.warning(
            "devalue: %d distinct index(es) past the end of a %d-item array (max %d)",
            len(bad),
            len(flat),
            max(bad),
        )
    return result
