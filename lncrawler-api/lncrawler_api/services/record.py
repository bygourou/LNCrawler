"""The one way the API reads a crawl record.

A ``meta.json`` is a v3 record (``record_version = 3``, validated by the pydantic schema in
``lncrawl/core/record.py``). A file with no ``record_version`` — or any other version —
is refused here with a clear error instead of being mapped.
"""

from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()

from lncrawl.core.record import RECORD_VERSION, Record

# ``RECORD_VERSION`` and ``Record`` are re-exported: callers read a record through this module.
__all__ = ["RECORD_VERSION", "Record", "UnsupportedRecordVersion", "read_record"]


class UnsupportedRecordVersion(ValueError):
    """A ``meta.json`` this module cannot turn into a v3 record."""


def read_record(meta: object) -> Record:
    """The v3 ``Record`` of a parsed ``meta.json``.

    A v3 file is validated here, so a broken record fails the import instead of half-filling
    the database. Anything else — a v2 file (no ``record_version``) or a version this
    import does not read — raises ``UnsupportedRecordVersion``.
    """
    if not isinstance(meta, dict):
        raise UnsupportedRecordVersion(
            f"a meta.json must be an object, not {type(meta).__name__}"
        )
    version = meta.get("record_version")
    if version == RECORD_VERSION:
        return Record.model_validate(meta)
    raise UnsupportedRecordVersion(
        f"record_version {version!r}: only a v3 record (record_version {RECORD_VERSION}) "
        "can be read; a v2 meta.json (no record_version) is no longer supported — "
        "re-crawl the source so it writes a v3 record"
    )
