"""The one way to a chapter's body and to the number readers see.

Every reader of a body calls ``body_path`` and hands the name to
``chapter_utils.get_chapter``, and every payload that shows a chapter (API, epub, SEO,
admin) calls ``display_number``. Its two fallbacks are permanent: a row with no
``body_ref`` owns its position-named file, and a chapter whose title the parser could
not number shows its position.
"""

from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lncrawler_api.models.chapter_models import Chapter


def body_path(chapter: Chapter) -> str:
    """The file (or ``json.7z`` member) holding ``chapter``'s body, relative to the source
    folder: ``<chapter's body_ref>``, or the legacy position-named file.

    Reads go through ``chapter_utils.get_chapter(path, body_path=...)``, which reads a loose
    ``json/`` file first and falls back to the archive member.
    """
    if chapter.body_ref:
        return chapter.body_ref
    return position_body_path(chapter.chapter_id)


def position_body_path(position: int) -> str:
    """The legacy name of a chapter's body: ``json/<position:05>.json``, folder-relative.

    Permanent, not transitional: a position-named file outlives the v2 rows, and a
    caller that only knows a position (the v2 importer) has no row to read ``body_ref``
    from. One loose ``json/`` file is also one
    ``json.7z`` member, so the same name serves both.
    """
    return f"json/{position:05}.json"


def display_number(chapter: Chapter) -> int | float:
    """The number readers see: ``chapter.number`` when set, otherwise the position.

    A number is returned JSON-ready: ``NUMERIC(8,2)`` comes back as ``Decimal('12.00')``,
    which is shown (and serialized) as ``12``, and ``Decimal('5.50')`` as ``5.5``.
    """
    if chapter.number is not None:
        return _readable(chapter.number)
    return _readable(chapter.chapter_id)


def _readable(value: Decimal | int) -> int | float:
    """A stored number as people write it: no trailing ``.00`` and no exponent."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value
