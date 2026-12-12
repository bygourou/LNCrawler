"""Atomic file writes: write ``<name>.tmp``, ``fsync``, then rename over the target.

A crash, a watchdog kill or a reboot in the middle of a write then leaves the
old version in place instead of a truncated file: the target only ever holds a
complete, synced write.
"""

import contextlib
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Union

TMP_SUFFIX = ".tmp"

PathLike = Union[str, Path]


@contextlib.contextmanager
def atomic_temp(path: PathLike) -> Iterator[Path]:
    """Yield ``<name>.tmp`` to write into; it replaces ``path`` only once written.

    The file is fsynced before the rename, so the rename cannot expose a write
    that is still in the page cache. An exception from the writer (or from the
    rename) removes the temp file and leaves the target untouched.

    The caller creates the file: every call site writes it whole. The temp name
    is derived from the target, so there must be at most one writer per target
    (true today: one job owns a source folder, and duplicate download requests
    for the same URL are not deduplicated).
    """
    target = Path(path)
    # Named here rather than left to the failing write: this message reaches the
    # job's error and the issue fingerprint, where a temp path would be noise.
    if not target.parent.is_dir():
        raise FileNotFoundError(f"Source folder is missing: {target.parent}")
    tmp = target.with_name(target.name + TMP_SUFFIX)
    try:
        yield tmp
        # Reopened rather than asked of the writer: the writer may be opaque
        # (PIL), and only the bytes on disk matter here.
        with open(tmp, "rb") as fp:
            os.fsync(fp.fileno())
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def atomic_write(path: PathLike, data: str | bytes) -> None:
    """Write ``data`` to ``path`` atomically (``str`` as UTF-8, ``bytes`` as-is)."""
    with atomic_temp(path) as tmp:
        if isinstance(data, bytes):
            tmp.write_bytes(data)
        else:
            tmp.write_text(data, encoding="utf-8")
