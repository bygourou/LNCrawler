"""A site's own status word as a ``NovelStatus``.

62 sources carried a private ``_STATUSES`` dict. Two thirds of them only translate the words
the whole catalogue shares ("ongoing", "completed", "hiatus", …), which is what this module
is for. The rest keep their own map, on purpose:

- a site whose word means something else here: ``dropped``/``cancelled``/``canceled`` is
  ``NovelStatus.hiatus`` on 30 sites and ``NovelStatus.cancelled`` on the others, so it is
  **not** a shared key (mapping it one way would silently change a source's status);
- a site whose labels are in its own language (``連載中``, ``tamamlandı``, ``продолжается``)
  or its own vocabulary (``b. eksik``, ``in_progress``).

Only the keys whose value is the same on every site that has them are listed, and the parser
is case-insensitive so a site that passes ``"Ongoing"`` is read like the 51
that pass ``"ongoing"``. Whitespace is the caller's business: every converted call site keeps
the ``.lower()``/``.strip()`` it had, so the values stay exactly what they were.
"""

from lncrawl.models import NovelStatus

# The keys the shared parser knows. A local map stays for anything outside this table.
COMMON_STATUSES = {
    "ongoing": NovelStatus.ongoing,
    "on going": NovelStatus.ongoing,
    "releasing": NovelStatus.ongoing,
    "translating": NovelStatus.ongoing,
    "in_progress": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "finished": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "on hold": NovelStatus.hiatus,
    "paused": NovelStatus.hiatus,
    "inactive": NovelStatus.hiatus,
    "stub": NovelStatus.unknown,
    "unknown": NovelStatus.unknown,
}


def parse_status(text: str | None) -> NovelStatus | None:
    """The ``NovelStatus`` of a status word, or None when the word is not a known one.

    ``None`` rather than ``NovelStatus.unknown`` so the caller can keep its own default
    (``parse_status(value) or NovelStatus.unknown``) and its own membership test.
    """
    return COMMON_STATUSES.get(str(text or "").lower())
