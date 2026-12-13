"""Chapter body/image downloading and the JSON on-disk contract.

Writes:
- <output>/json/<sha1(key)[:16]>.json  one JSON file per chapter, named by its key
- <output>/json/<id:05d>.json          a body a previous crawl wrote keeps its name
- <output>/images/<md5>.jpg      inline images referenced by chapters
- <output>/cover.jpg             downloaded cover (absent when unavailable)
- <output>/cover.url             source URL the cover was downloaded from
"""

import contextlib
import copy
import fcntl
import gc
import hashlib
import html
import itertools
import json
import logging
import math
import os
import re
import select
import shutil
import subprocess
import tempfile
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Generator, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from PIL import Image

from lncrawl.constants import META_FILE_NAME
from lncrawl.core.fingerprint import FAIL_MESSAGE, fingerprint
from lncrawl.core.keys import chapter_key as default_chapter_key
from lncrawl.core.record import RECORD_VERSION
from lncrawl.models.chapter import Chapter
from lncrawl.utils.atomic import atomic_temp, atomic_write
from lncrawl.utils.words import count_words

if TYPE_CHECKING:
    from lncrawl.core.app import App
    from lncrawl.core.crawler import Crawler

logger = logging.getLogger(__name__)


def _env_seconds(name: str, default: float) -> float:
    """A seconds budget from the environment; a value that is not a number keeps the default.

    A float, so a test or an operator can set a fraction of a second (``0.2``):
    parsed as an int it would silently become the default.
    """
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = None
    if value is None or math.isnan(value) or value < 0:
        logger.warning("Invalid %s=%r; using %s", name, raw, default)
        return default
    return value


# Images above this are downscaled to fit. Decoding costs roughly 7 bytes per
# pixel, so this bounds the per-image memory peak.
MAX_IMAGE_PIXELS = 16_000_000

# Refuse anything above this before decoding (decompression-bomb guard). PIL
# exposes the size from the header, so nothing is decoded first.
MAX_DECODE_PIXELS = 64_000_000

# Oversized images are decoded one at a time: a 64M-pixel bitmap needs ~0.5 GB,
# and several in parallel could exhaust the crawler container.
_LARGE_DECODE_GATE = threading.Semaphore(1)

# Tag of the volume cover inserted at the start of a volume's first chapter;
# matched to recognise that inserted cover when cleaning chapter HTML.
VOLUME_COVER_RE = re.compile(r'<img\b[^>]*\bclass="volume-cover"[^>]*>')
LEADING_H1_RE = re.compile(r"<h1>.*?</h1>", re.DOTALL)
# First block of a chapter body, for spotting a title line the <h1> would repeat.
FIRST_BLOCK_RE = re.compile(
    r"\s*<(?P<tag>p|h[1-6]|div|strong|b|em|i|span|center)(?:\s[^>]*)?>(?P<inner>.*?)</(?P=tag)\s*>",
    re.DOTALL | re.IGNORECASE,
)
IMG_TAG_RE = re.compile(r"<img\b", re.IGNORECASE)

# Must match chapter_utils.SOURCE_LOCK_FILE on the API side: both lock the same
# file so a chapter write never races the API's compress/extract.
SOURCE_LOCK_FILE = ".lncrawl.lock"
# The folder and the archive that hold chapter bodies.
BODY_FOLDER = "json"
ARCHIVE_FILE_NAME = "json.7z"
# Upper bound on one 7z call. For a streamed read it is an *inactivity* timeout: the
# child is killed only once its stdout has been silent this long, so a multi-GB archive on a
# slow disk is not cut off.
ARCHIVE_READ_TIMEOUT = 300
# Deadline for taking the source lock (bounded acquire, as the API's
# `LNCRAWL_LOCK_TIMEOUT`). A crawl must not sit in `flock` behind a compression.
SOURCE_LOCK_TIMEOUT = _env_seconds("LNCRAWL_LOCK_TIMEOUT", 120)


class SourceLockTimeout(RuntimeError):
    """The source lock could not be taken before its deadline."""


def _make_subfolder(folder: Path) -> None:
    """Create one subfolder (``json``, ``images``) of an existing source folder.

    The source folder itself is never created here: a missing one means the path
    is stale (the novel was moved or the source deleted), and the write must fail
    instead of recreating it. ``FileNotFoundError`` is raised in that case.
    """
    try:
        os.mkdir(folder)
    except FileExistsError:
        pass


def _lock_timeout() -> float:
    """The deadline of one hold, read per hold so the environment stays the knob."""
    return _env_seconds("LNCRAWL_LOCK_TIMEOUT", SOURCE_LOCK_TIMEOUT)


def _acquire_flock(lock_fd: int, mode: int, lock_path: Path, timeout: float) -> None:
    """Take ``flock`` ``mode`` without blocking, retrying until ``timeout`` seconds pass."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(lock_fd, mode | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise SourceLockTimeout(
                    f"no lock on {lock_path} after {timeout}s"
                ) from None
            time.sleep(0.05)


@contextlib.contextmanager
def _source_lock(source_dir: str | Path, shared: bool = False) -> Generator[None]:
    """Hold the per-source lock the API also takes: exclusive write, shared read.

    The acquire is bounded: the API's compress/extract may hold the lock for minutes,
    and a crawl waiting on it forever is one hung job. ``SourceLockTimeout`` fails the job
    (which the supervisor retries) instead. Unlocked when the lock file cannot be opened:
    refusing the write (or the read) then is worse, and the API's ``source_lock`` degrades the
    same way.
    """
    lock_path = Path(source_dir) / SOURCE_LOCK_FILE
    try:
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    except OSError:
        yield
        return
    try:
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        _acquire_flock(lock_fd, mode, lock_path, _lock_timeout())
        yield
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def _write_chapter_json(
    output_path: str | Path, file_name: Path, data: dict[str, Any]
) -> None:
    """Write a chapter JSON, invalidating any stale solid archive.

    The source folder may be locked by the API for compression/extraction, so
    serialize on the shared lock. If an archive exists it is stale after this
    write: restore it into ``json/`` first (a concurrent compression pass may
    have just reclaimed the uncompressed copy) and then delete it. Keeping the
    stale archive would make the compressor skip the source forever (permanent
    2x storage).
    """
    source_dir = Path(output_path)
    with _source_lock(source_dir):
        archive = source_dir / ARCHIVE_FILE_NAME
        if archive.exists():
            json_dir = source_dir / BODY_FOLDER
            if json_dir.exists() or _restore_archive(source_dir, archive):
                archive.unlink()
        _make_subfolder(file_name.parent)
        with (
            atomic_temp(file_name) as tmp_file,
            tmp_file.open("w", encoding="utf-8") as fp,
        ):
            json.dump(data, fp, ensure_ascii=False)


def _is_unsafe_member(name: str) -> bool:
    """Reject absolute paths and any ``..`` component (zip-slip)."""
    if not name:
        return True
    if name.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", name):
        return True
    return ".." in re.split(r"[\\/]+", name)


def _restore_archive(source_dir: Path, archive: Path) -> bool:
    """Merge a solid archive back into ``json/`` without deleting it.

    Extracts into a temp dir first (and rejects unsafe member paths), then
    merges. Returns False on failure so the caller keeps the archive.
    """
    temp_dir = tempfile.mkdtemp(prefix="lncrawl_restore_", dir=str(source_dir))
    try:
        listing = subprocess.run(  # noqa: S603 -- fixed argv (no shell) invoking system 7z on the validated source archive
            ["7z", "l", "-slt", str(archive), "-bso0"],  # noqa: S607 -- fixed argv (no shell) invoking system 7z on the validated source archive
            capture_output=True,
            text=True,
            check=False,
        )
        if listing.returncode != 0:
            return False
        in_files = False
        for line in listing.stdout.splitlines():
            if line.startswith("----------"):
                in_files = True
                continue
            if (
                in_files
                and line.startswith("Path = ")
                and _is_unsafe_member(line[len("Path = ") :])
            ):
                logger.debug("Unsafe member in archive %s", archive)
                return False

        result = subprocess.run(  # noqa: S603 -- fixed argv (no shell) invoking system 7z on the validated source archive
            ["7z", "x", str(archive), f"-o{temp_dir}", "-bso0"],  # noqa: S607 -- fixed argv (no shell) invoking system 7z on the validated source archive
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            return False
        for child in os.listdir(temp_dir):
            src = os.path.join(temp_dir, child)
            dst = os.path.join(str(source_dir), child)
            if os.path.isdir(src) and os.path.isdir(dst):
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                if os.path.isdir(dst):
                    shutil.rmtree(dst)
                elif os.path.exists(dst):
                    os.remove(dst)
                shutil.move(src, dst)
        return True
    except Exception:  # noqa: BLE001 -- best-effort rewrite/restore: a failure here leaves the stored chapter as-is
        logger.debug("Failed to restore archive %s", archive)
        return False
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _legacy_body_file(chapter_id: int) -> str:
    """The position-named body of a v2 folder: ``json/<id:05>.json``."""
    return f"{BODY_FOLDER}/{str(chapter_id).rjust(5, '0')}.json"


def _key_body_file(key: str, chapter_id: int) -> str:
    """The body file of a new chapter: ``json/<sha1(key)[:16]>.json``.

    The name never depends on the position, so a chapter the site inserts mid-list renames
    nothing. A chapter with no URL has no key: the position stays the last resort, or every
    such chapter would share one file (the record rejects a key-less chapter anyway).
    """
    if not key:
        return _legacy_body_file(chapter_id)
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]  # noqa: S324 -- non-cryptographic hash used only for file names/fingerprints
    return f"{BODY_FOLDER}/{digest}.json"


def _is_safe_body_name(name: str | None) -> bool:
    """Whether a body name may be joined to the source folder and handed to ``7z``.

    The API's read side refuses the same names (``chapter_utils._is_safe_body_name``): a
    ``body_file`` comes from a record, and a hand-edited or transplanted ``meta.json`` must
    not let the writer clobber a path outside the source folder.
    """
    return (
        bool(name)
        and not (name or "").startswith("-")
        and not _is_unsafe_member(name or "")
    )


def _chapter_key(crawler: Crawler | None, url: str | None) -> str:
    """The chapter's key: the source's own override, else the default builder."""
    builder = getattr(crawler, "chapter_key", None) or default_chapter_key
    return cast(Callable[[str], str], builder)(str(url or ""))


def _chapter_file(chapter: Chapter, output_path: str) -> Path:
    """Where a chapter's body lives: the name this crawl resolved for it."""
    name = getattr(chapter, "body_file", None) or _legacy_body_file(chapter.id)
    return Path(output_path) / name


class PreviousRecord:
    """The source's previous ``meta.json``: which file holds each chapter's body.

    ``meta.json`` is overwritten at the start of a crawl (``save_metadata`` runs before
    ``fetch_chapter_body``), so the key -> file map only exists if it is read first and kept
    in memory. A v3 record states each chapter's ``key`` and ``body_file``; a v2 file states
    neither, so its entries are matched by URL and their body is the position-named
    ``json/<id:05>.json`` that entry's ``id`` names today.
    """

    def __init__(self, meta: dict[str, Any] | None = None) -> None:
        meta = meta if isinstance(meta, dict) else {}
        # Only a record this crawler wrote carries word counts and fingerprints of a body.
        self.is_current = meta.get("record_version") == RECORD_VERSION
        keys: dict[str, list[dict[str, Any]]] = {}
        urls: dict[str, list[dict[str, Any]]] = {}
        for entry in _chapter_entries(meta):
            key = entry.get("key")
            if isinstance(key, str) and key:
                keys.setdefault(key, []).append(entry)
            url = _url_key(entry.get("url"))
            if url:
                urls.setdefault(url, []).append(entry)
        # Only an unambiguous key or URL is an identity. A source that lists one URL twice
        # gives two entries one key, and the record's own `body_file` says which is which.
        self._by_key = {key: found[0] for key, found in keys.items() if len(found) == 1}
        self._by_url = {url: found[0] for url, found in urls.items() if len(found) == 1}
        self._keys = set(keys)
        self._urls = set(urls)
        # Bodies read while the names were resolved, by the chapter's position (the
        # probe that adopts a position-named file has already read it). The body pass pops each
        # entry as it uses it, so one body is resident at a time.
        self.adopted: dict[int, dict[str, Any]] = {}

    def knows(self, chapter: Chapter, key: str) -> bool:
        """Whether the record lists this chapter at all, ambiguous key or URL included.

        A source that lists one URL twice has no identity to match on, but a previous crawl
        of this code may still have written the body: its file is worth looking for in the
        archive rather than fetching the page again.
        """
        if key and key in self._keys:
            return True
        return _url_key(chapter.get("url")) in self._urls

    def match(self, chapter: Chapter, key: str) -> tuple[dict[str, Any] | None, bool]:
        """The previous entry of this chapter, and whether its key is what matched it.

        A v3 entry's key names the file the body was written to, so a key match is an
        identity. A URL match is not (the key changed, or the record is a v2 one) and the
        caller still has to check that the stored body is this chapter's.
        """
        entry = self._by_key.get(key) if key else None
        if entry is not None:
            return entry, True
        return self._by_url.get(_url_key(chapter.get("url"))), False

    def body_file_of(self, entry: dict[str, Any]) -> str | None:
        """The body file a previous entry names, or None when it names none.

        A v3 entry without a ``body_file`` never had a body (a locked or a failed chapter).
        """
        if self.is_current:
            name = entry.get("body_file")
            return name if isinstance(name, str) and name else None
        chapter_id = entry.get("id")
        if isinstance(chapter_id, int) and not isinstance(chapter_id, bool):
            return _legacy_body_file(chapter_id)
        return None


def _chapter_entries(meta: dict[str, Any]) -> list[dict[str, Any]]:
    """The chapter entries of a meta.json, v3 or v2 (where they sit under ``novel``)."""
    chapters = meta.get("chapters")
    if chapters is None:
        novel = meta.get("novel")
        chapters = novel.get("chapters") if isinstance(novel, dict) else None
    return [entry for entry in chapters or () if isinstance(entry, dict)]


def _url_key(url: object) -> str:
    """A URL as the previous record compares it, the way the cached-file guard does."""
    return str(url or "").strip().rstrip("/")


def read_previous_record(output_path: str | Path) -> PreviousRecord:
    """The record the previous crawl left in the source folder, read once."""
    try:
        with (Path(output_path) / META_FILE_NAME).open("r", encoding="utf-8") as fp:
            return PreviousRecord(json.load(fp))
    except FileNotFoundError:
        return PreviousRecord(None)
    except OSError, ValueError:
        logger.debug("Unreadable meta.json in %s", output_path)
        return PreviousRecord(None)


def _resolve_body_file(
    app: App, chapter: Chapter, previous: PreviousRecord, key: str, claimed: set[str]
) -> str:
    """The body file of a chapter, decided once and before the record is written.

    ``claimed`` holds the keys the chapters before this one already took: two chapters of a
    source that share a key (a site listing one URL twice, `wtr-lab.com` gives 73 chapters the
    same one) must not share a body file, or the last write wins and both rows read it. The
    second one takes the position-named file and a warning says so.
    """
    entry, _matched_by_key = previous.match(chapter, key)
    if entry is not None:
        name = previous.body_file_of(entry)
        if name and _is_safe_body_name(name):
            # Reused where it is: a body is never renamed to follow the model.
            return name
        if name:
            logger.warning(
                "Meta.json names the body file %r of chapter %s, which leaves the source folder",
                name,
                chapter.id,
            )
    legacy = _adopt_legacy_file(app, chapter, previous)
    if legacy:
        return legacy
    if key and key in claimed:
        logger.warning(
            "Chapters of this source share the key %r (chapter %s): its body goes to %s",
            key,
            chapter.id,
            _legacy_body_file(chapter.id),
        )
        return _legacy_body_file(chapter.id)
    return _key_body_file(key, chapter.id)


def _adopt_legacy_file(
    app: App, chapter: Chapter, previous: PreviousRecord
) -> str | None:
    """The loose body a folder with no record for this chapter keeps at its old position.

    The stored URL has to match: after a chapter was inserted every later position holds
    another chapter's body, so an unmatched one is downloaded again instead of read. Only a
    loose file is looked at: a folder with neither a record nor ``json/`` has nothing to
    reuse (every crawl writes a record), and a new chapter must not cost a ``7z`` call.

    The probe runs while the names are resolved, so the name is final before the first record
    is written: a crawl killed half-way must not name a body it never wrote. The body it read
    is kept on the record (``previous.adopted``), so the body pass does not read it again; the
    body pass drops it as it consumes it, so one body is resident at a time and not one per
    chapter of the folder.
    """
    legacy = _legacy_body_file(chapter.id)
    old_chapter = _read_json_file(Path(app.output_path) / legacy)
    if old_chapter is None or not old_chapter.get("success"):
        return None
    if not _same_chapter(old_chapter, chapter):
        return None
    previous.adopted[chapter.id] = old_chapter
    return legacy


def prepare_chapter_bodies(app: App) -> PreviousRecord:
    """Name every chapter's body file, and return the previous record read once.

    Runs before the crawl's first ``save_metadata``, so the record it writes already names the
    body of every chapter: the reused one for a chapter on disk, the key-named one otherwise.
    The names are final here, including the position-named file of a chapter the record does
    not know (``_adopt_legacy_file``), so an interrupted crawl never names a file it did not
    write.
    """
    previous = read_previous_record(app.output_path)
    claimed: set[str] = set()
    for chapter in app.chapters:
        key = _chapter_key(app.crawler, chapter.get("url"))
        chapter.body_file = _resolve_body_file(app, chapter, previous, key, claimed)
        if key:
            claimed.add(key)
    return previous


def _read_json_file(path: Path) -> dict[str, Any] | None:
    try:
        with path.open("r", encoding="utf-8") as fp:
            data = json.load(fp)
    except FileNotFoundError:
        return None
    except OSError, ValueError:
        logger.debug("Unable to read the chapter file: %s", path)
        return None
    return data if isinstance(data, dict) else None


# A 7z stderr line that means the read failed, even when the exit code is 0: a
# member's bytes reach stdout before its block CRC is verified.
_ARCHIVE_ERROR_RE = re.compile(r"error|data error|crc", re.IGNORECASE)


class ArchiveStreamError(RuntimeError):
    """A streamed read of json.7z failed: none of its bodies may be trusted."""


def _basename(name: str) -> str:
    return name.replace("\\", "/").rsplit("/", 1)[-1]


def _member_name(name: str) -> str:
    """An archive member as the folder-relative body name ``body_file`` gives.

    ``json.7z`` holds the names inside ``json/`` (``7z a json.7z json``), so the prefix is put
    back; a build that stores them bare names the same body.
    """
    return (
        name
        if name.startswith(BODY_FOLDER + "/")
        else f"{BODY_FOLDER}/{_basename(name)}"
    )


def _parse_chapter_bytes(data: bytes) -> dict[str, Any] | None:
    try:
        chapter = json.loads(data.decode("utf-8"))
    except UnicodeDecodeError, ValueError:
        return None
    return chapter if isinstance(chapter, dict) else None


def _list_archive_members(archive: Path) -> list[tuple[str, int, bool]] | None:
    """``[(path, size, is_folder)]`` of a 7z archive, or None when it cannot be listed.

    The stream is cut by these sizes, so one ``Size`` that does not parse makes the whole
    listing unusable. A directory is marked ``Folder = +`` by some builds and by a leading
    ``D`` of ``Attributes`` in others: either one counts.
    """
    try:
        result = subprocess.run(  # noqa: S603 -- fixed argv (no shell) invoking system 7z on the validated source archive
            ["7z", "l", "-slt", str(archive), "-bso0"],  # noqa: S607 -- fixed argv (no shell) invoking system 7z on the validated source archive
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=ARCHIVE_READ_TIMEOUT,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return None
    if result.returncode != 0:
        return None
    blocks: list[dict[str, Any]] = []
    in_files = False
    current: dict[str, Any] | None = None
    for line in result.stdout.splitlines():
        if line.startswith("----------"):
            in_files, current = True, None
            continue
        if not in_files:
            continue
        if not line.strip():
            current = None
            continue
        key, sep, value = line.partition(" = ")
        if not sep:
            continue
        if key == "Path":
            current = {"path": value, "size": 0, "folder": False}
            blocks.append(current)
        elif current is None:
            continue
        elif key == "Size":
            current["size"] = int(value) if value.isdigit() else None
        elif key == "Folder":
            current["folder"] = value.strip() == "+"
        elif key == "Attributes":
            parts = value.split()
            current["folder"] = current["folder"] or (bool(parts) and "D" in parts[0])
    if any(block["size"] is None for block in blocks if not block["folder"]):
        return None
    return [(block["path"], block["size"], block["folder"]) for block in blocks]


def _read_exact(fd: int, size: int, keep: bool, archive: Path) -> bytes:
    """Read exactly ``size`` bytes from the 7z stdout ``fd``; return them when ``keep``.

    Each wait is bounded by ``ARCHIVE_READ_TIMEOUT`` as an inactivity timeout. A stall, an
    early end of the stream or a read error raises ``ArchiveStreamError``: the caller cannot
    tell a cut body from a whole one, and neither can the chapter it is written to.
    """
    parts = []
    remaining = size
    while remaining:
        ready, _, _ = select.select([fd], [], [], ARCHIVE_READ_TIMEOUT)
        if not ready:
            raise ArchiveStreamError(f"{archive} silent for {ARCHIVE_READ_TIMEOUT}s")
        try:
            chunk = os.read(fd, min(remaining, 1 << 16))
        except OSError as e:
            raise ArchiveStreamError(f"cannot read {archive}: {e}") from e
        if not chunk:
            raise ArchiveStreamError(f"{archive} ended {remaining} bytes early")
        remaining -= len(chunk)
        if keep:
            parts.append(chunk)
    return b"".join(parts)


def _stream_archive_members(
    archive: Path, members: list[tuple[str, int, bool]], keep: Callable[[str], bool]
) -> Generator[tuple[str, bytes]]:
    """Yield ``(name, body_bytes)`` for each member ``keep(name)`` accepts.

    ``members`` is the ``_list_archive_members`` listing. ``7z x -so`` writes every member
    back to back in listing order (folders and 0-byte members write nothing), so each member
    is cut out of the stream by its size; the bytes of a member that is not kept are read and
    dropped to keep the rest aligned. The child's exit code and stderr are checked after the
    last member, and the stream must end exactly there: anything else raises
    ``ArchiveStreamError``, and the caller must then discard every body this stream gave it.
    """
    stderr = tempfile.SpooledTemporaryFile(max_size=1 << 16)  # noqa: SIM115 -- the file is closed by the surrounding with/finally block
    proc = None
    try:
        try:
            proc = subprocess.Popen(  # noqa: S603 -- fixed argv (no shell) invoking system 7z on the validated source archive
                ["7z", "x", "-so", "-bd", str(archive)],  # noqa: S607 -- fixed argv (no shell) invoking system 7z on the validated source archive
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=stderr,
            )
        except OSError as e:
            raise ArchiveStreamError(f"cannot run 7z on {archive}: {e}") from e
        assert proc.stdout is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        fd = proc.stdout.fileno()
        for name, size, is_folder in members:
            if is_folder or size <= 0:
                continue
            wanted = keep(name)
            data = _read_exact(fd, size, wanted, archive)
            if wanted:
                yield name, data
        # The listing must account for every byte: 7z exits 0 when its reader goes away, so a
        # listing that under-reports is only caught here. A healthy child is at end-of-file as
        # soon as its last byte has been read.
        ready, _, _ = select.select([fd], [], [], ARCHIVE_READ_TIMEOUT)
        if not ready:
            raise ArchiveStreamError(f"{archive} kept running after its last member")
        try:
            trailing = os.read(fd, 1)
        except OSError as e:
            raise ArchiveStreamError(f"cannot read {archive}: {e}") from e
        proc.stdout.close()
        if trailing:
            raise ArchiveStreamError(f"{archive} has bytes past its last listed member")
        try:
            returncode = proc.wait(timeout=ARCHIVE_READ_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise ArchiveStreamError(
                f"{archive} did not exit after its last member"
            ) from None
        stderr.seek(0)
        text = stderr.read().decode("utf-8", "replace")
        bad = [line for line in text.splitlines() if _ARCHIVE_ERROR_RE.search(line)]
        if returncode != 0 or bad:
            detail = (bad or [text.strip()[:200] or f"exit {returncode}"])[0]
            raise ArchiveStreamError(f"7z failed reading {archive}: {detail}")
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            if proc.stdout is not None and not proc.stdout.closed:
                proc.stdout.close()
            try:
                proc.wait(timeout=ARCHIVE_READ_TIMEOUT)
            except subprocess.TimeoutExpired:
                pass  # an unkillable child (wedged mount) must not hold the reader
        stderr.close()


def _read_archive_chapter(source_dir: Path, body_file: str) -> dict[str, Any] | None:
    """One ``json.7z`` member read to memory: the lone-chapter read of a pass.

    7z exits 0 with no output for a member that is not there, so an empty read means "no
    body", not an error. The caller holds the shared source lock.

    Cost: on a solid archive this decompresses the block from its start. That is why this is
    only for a single chapter: a batch goes through ``_read_archive_chapters``, which
    decompresses the archive once for all of it (``_read_stored_batch`` picks between the two).
    """
    archive = source_dir / ARCHIVE_FILE_NAME
    if not archive.is_file():
        return None
    try:
        result = subprocess.run(  # noqa: S603 -- fixed argv (no shell) invoking system 7z on the validated source archive
            ["7z", "x", "-so", "-bd", str(archive), body_file],  # noqa: S607 -- fixed argv (no shell) invoking system 7z on the validated source archive
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=ARCHIVE_READ_TIMEOUT,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        logger.debug("Cannot read %s from %s", body_file, archive)
        return None
    if result.returncode != 0 or not result.stdout:
        return None
    chapter = _parse_chapter_bytes(result.stdout)
    if chapter is None:
        logger.debug("Unable to decode %s from %s", body_file, archive)
    return chapter


def _read_archive_chapters(
    source_dir: Path, names: Iterable[str]
) -> dict[str, dict[str, Any]]:
    """Every named body of ``json.7z`` in **one** streamed pass, read to memory.

    ``7z x -so`` writes the members back to back in listing order, so the stream is cut by the
    sizes of one ``7z l -slt`` and the bodies come out in the archive's own order, whatever
    the chapter order is. Returns ``{body name: chapter}``; the caller holds the shared lock
    (a listing outside it can race the crawl's own unlink of the archive).

    A name the listing does not hold, or a member that does not parse, is skipped with a
    warning: that one body is fetched again, the others are kept. Anything that makes the
    stream as a whole untrustworthy — an unlistable archive, a nonzero exit, an error line on
    stderr (a CRC failure yields the full byte count of garbage), a stall, or a stream that
    does not divide exactly by the listed sizes (a slip moves every later member) — raises
    ``ArchiveStreamError``, and the caller uses **none** of the bodies of this pass.
    """
    archive = Path(source_dir) / ARCHIVE_FILE_NAME
    if not archive.is_file():
        return {}
    members = _list_archive_members(archive)
    if members is None:
        raise ArchiveStreamError(f"cannot list {archive}")
    wanted = set(names)
    listed = set()
    bodies: dict[str, dict[str, Any]] = {}

    def keep(name: str) -> bool:
        member = _member_name(name)
        if member not in wanted:
            return False
        listed.add(member)
        return True

    for name, data in _stream_archive_members(archive, members, keep):
        chapter = _parse_chapter_bytes(data)
        if chapter is None:
            logger.warning("Unreadable chapter %s in %s", name, archive)
            continue
        bodies[_member_name(name)] = chapter
    for name in sorted(wanted - listed):
        logger.warning("Body %s is not in %s: fetching it again", name, archive)
    return bodies


def _read_stored_batch(
    output_path: str | Path, wanted: Iterable[tuple[int, str] | tuple[int, str, bool]]
) -> dict[int, dict[str, Any]]:
    """The stored bodies of a batch of chapters, each read once.

    ``wanted`` is ``[(chapter_id, body_file)]`` or ``[(chapter_id, body_file, may_be_archived)]``:
    every chapter whose stored body is worth a read. The loose ``json/<name>`` files are read
    one by one, record or no record — an unreadable ``meta.json`` empties the previous record
    but not the folder, and ``_same_chapter`` decides the reuse. The batch is bounded by one
    novel's loose bodies — the one source folder it passes in — now also on the no-record
    path, so that path reads no more (and no less) than the recorded one. The names still missing **and**
    known to the record are served by **one** ``7z x -so`` stream over ``json.7z``, split by
    the sizes of its listing — a lone one by the single-member read instead. A cold source
    of thousands of chapters pays for the archive once, not once per chapter: the archive
    is solid, so every call restarts the same block. The listing and the stream
    hold the same shared source lock the crawl writes under, so an archive never
    disappears mid-read.

    Returns ``{chapter_id: chapter}``. A pass that cannot be trusted yields nothing at all, so
    those chapters are fetched again instead of being handed a cut body.
    """
    source_dir = Path(output_path)
    found: dict[int, dict[str, Any]] = {}
    missing: list[tuple[int, str]] = []
    # Even an empty batch takes the lock: a source locked elsewhere must fail the crawl before
    # the first download. Swallowed here, the timeout would make the crawl read an unreadable
    # source as a fresh one and fetch every chapter over the network.
    with _source_lock(source_dir, shared=True):
        for entry in wanted:
            chapter_id, body_file = entry[0], entry[1]
            # A two-tuple is a chapter known to the record (the historical shape): it may
            # cost an archive pass. The body pass marks the ones it does not know, whose
            # loose file alone is worth the read — a new chapter must not cost a ``7z`` call.
            may_be_archived = entry[2] if len(entry) > 2 else True
            chapter = _read_json_file(source_dir / body_file)
            if chapter is not None:
                found[chapter_id] = chapter
            elif may_be_archived:
                missing.append((chapter_id, body_file))
        if missing:
            names = [body_file for _chapter_id, body_file in missing]
            bodies: dict[str, dict[str, Any] | None]
            try:
                if len(names) == 1:
                    bodies = {names[0]: _read_archive_chapter(source_dir, names[0])}
                else:
                    bodies = cast(
                        dict[str, dict[str, Any] | None],
                        _read_archive_chapters(source_dir, names),
                    )
            except ArchiveStreamError as e:
                # Every body of the pass is dropped: a size slip or a corrupt block hands out
                # one chapter's text cut at another's offset, and nothing downstream can tell.
                logger.error(
                    "Cannot stream %s: %s. Fetching those chapters again", source_dir, e
                )
                bodies = {}
            for chapter_id, body_file in missing:
                chapter = bodies.get(body_file)
                if chapter is not None:
                    found[chapter_id] = chapter
    return found


def _normalise_title(text: str) -> str:
    return re.sub(r"\W", "", html.unescape(text or "").lower())


def _drop_title_line(body: str, title: str) -> str:
    """Drop the first block when it only repeats the chapter title.

    Many sites open the body with the title as a <p>/<h2>/<strong> line, which
    would show up twice once the <h1> is prepended. Only an exact match after
    normalisation is dropped, and never a block holding an image.
    """
    norm_title = _normalise_title(title)
    if not norm_title:
        return body
    match = FIRST_BLOCK_RE.match(body)
    if not match:
        return body
    inner = match.group("inner")
    if IMG_TAG_RE.search(inner) or re.search(
        rf"<{match.group('tag')}\b", inner, re.IGNORECASE
    ):
        return body
    if _normalise_title(re.sub(r"<[^>]+>", "", inner)) != norm_title:
        return body
    rest = body[match.end() :]
    # A body that is only the title line keeps it, or the chapter would be empty.
    return rest if rest.strip() else body


def _save_chapter(file_name: Path, chapter: Chapter, output_path: str) -> None:
    if not chapter.body:
        chapter.body = "<p><i>Failed to download chapter body</i></p>"

    title = html.escape(chapter.title or "")
    title = f"<h1>{title}</h1>"
    if not chapter.body.startswith(title):
        chapter.body = title + _drop_title_line(chapter.body, chapter.title or "")

    _set_chapter_stats(chapter)
    _write_chapter_json(output_path, file_name, chapter.to_dict())


def _carried_stats(
    previous: dict[str, Any] | None,
) -> tuple[int, int | None, int | None] | None:
    """The word count, fingerprint and norm length a previous entry holds, when it holds them.

    A v3 record states all three for a complete body; a body too short to fingerprint has no
    ``fingerprint``/``norm_length`` pair. None means "no values to carry over".
    """
    if not previous:
        return None
    word_count = previous.get("word_count")
    if (
        not isinstance(word_count, int)
        or isinstance(word_count, bool)
        or word_count < 0
    ):
        return None
    fp_value = previous.get("fingerprint")
    nl_value = previous.get("norm_length")
    if (
        not isinstance(fp_value, int)
        or isinstance(fp_value, bool)
        or not isinstance(nl_value, int)
        or isinstance(nl_value, bool)
    ):
        return (word_count, None, None)
    return (word_count, fp_value, nl_value)


def _set_chapter_stats(
    chapter: Chapter, previous: dict[str, Any] | None = None
) -> None:
    """``word_count``, ``fingerprint`` and ``norm_length`` for the body in memory.

    Set only for a complete body, i.e. non-empty without the placeholder line: a placeholder
    chapter carries none. ``previous`` is the chapter's entry in a record this crawler wrote,
    when its title did not change since: the body is the same one, so the values are carried
    over instead of recomputed (``read once, compute everything``).
    """
    carried = _carried_stats(previous)
    if carried is not None:
        chapter.word_count, chapter.fingerprint, chapter.norm_length = carried
        return
    body = chapter.body or ""
    if not body or FAIL_MESSAGE in body:
        chapter.word_count = chapter.fingerprint = chapter.norm_length = None
        return
    chapter.word_count = count_words(body)
    hashed = fingerprint(body)
    chapter.fingerprint, chapter.norm_length = (
        hashed if hashed is not None else (None, None)
    )


def _same_chapter(old_chapter: dict[str, Any], chapter: Chapter) -> bool:
    """Guard for the positional fallback: is the file at this position this chapter's?

    The previous record names each chapter's body by key, so a shift of positions is
    harmless there. Only a folder with no usable record falls back to the position, and then
    the stored URL has to match: an inserted or removed chapter shifts every later id, and
    the file at the new position would belong to another chapter.
    """
    old_url = (old_chapter.get("url") or "").rstrip("/")
    # A file with no url predates the crawler writing one; refetching every such chapter of a
    # source once is the worse trade than trusting its position.
    return not old_url or old_url == (chapter.url or "").rstrip("/")


def _restore_chapter(
    chapter: Chapter,
    old_chapter: dict[str, Any],
    file_name: Path,
    output_path: str,
    previous: dict[str, Any] | None = None,
) -> None:
    """Load a cached chapter without letting it override fresh TOC metadata.

    The cache supplies the body, images and success flag. The title, volume and
    url come from the current TOC, since the source may have renamed or
    renumbered the chapter. An empty fresh value (None or "") keeps the cached
    one. When the metadata differs, the cached file is rewritten so disk and DB
    agree. ``previous`` is this chapter's entry in the previous record, whose word count
    and fingerprint describe the same body; a renamed chapter's do not.
    """
    fields = ("id", "url", "title", "volume", "volume_title", "body_file")
    fresh = {key: getattr(chapter, key, None) for key in fields}
    chapter.update(**old_chapter)
    for key, value in fresh.items():
        if value is not None and value != "":
            setattr(chapter, key, value)

    # The <h1> is part of the body the word count and the fingerprint were taken over.
    title_changed = old_chapter.get("title") != chapter.title
    changed = any(
        old_chapter.get(key) != getattr(chapter, key)
        for key in fields
        if key not in ("id", "body_file")
    )
    if changed:
        old_h1 = f"<h1>{html.escape(old_chapter.get('title') or '')}</h1>"
        new_h1 = f"<h1>{html.escape(chapter.title or '')}</h1>"
        if chapter.body and chapter.body.startswith(old_h1):
            chapter.body = new_h1 + chapter.body[len(old_h1) :]
    _set_chapter_stats(chapter, None if title_changed else previous)
    if not changed:
        return
    try:
        _write_chapter_json(output_path, file_name, chapter.to_dict())
    except Exception:  # noqa: BLE001 -- best-effort rewrite/restore: a failure here leaves the stored chapter as-is
        logger.debug("Failed to rewrite chapter %s", chapter.id)


def _apply_volume_cover(
    app: App, chapter: Chapter, current: str | None, target: str | None, url: str | None
) -> None:
    """Rewrite a saved chapter so it carries the wanted volume cover (or none)."""
    file_name = _chapter_file(chapter, app.output_path)
    with file_name.open("r", encoding="utf-8") as fp:
        data = json.load(fp)
    body = VOLUME_COVER_RE.sub("", data.get("body") or "")
    images = dict(data.get("images") or {})
    if current and current != target and current not in body:
        images.pop(current, None)
    # A cover the chapter already shows inline (same url) is not repeated.
    if target and target not in images:
        # Matched as a tag: a body rewritten by BeautifulSoup escapes the title differently.
        title = LEADING_H1_RE.match(body)
        end = title.end() if title else 0
        img = f'<img class="volume-cover" src="images/{target}" alt="{target}"/>'
        body = body[:end] + img + body[end:]
        images[target] = url
    data.update(body=body, images=images, volume_cover=target)
    _write_chapter_json(app.output_path, file_name, data)
    chapter.images = images
    chapter.volume_cover = target


def _insert_volume_covers(app: App) -> None:
    """Put each volume's cover at the start of its first chapter.

    Runs on every crawl, so chapters restored from disk get covers too, without
    re-downloading them. A novel with one volume needs none: its cover is the
    novel cover. A url shared by several volumes is a site placeholder.
    """
    assert app.crawler is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
    volumes = [vol for vol in app.crawler.volumes if vol.chapter_count]
    if len(volumes) < 2:
        volumes = []
    covers = {
        vol.start_chapter: vol.get("cover_url")
        for vol in volumes
        if vol.get("cover_url") and isinstance(vol.get("cover_url"), str)
    }
    usage = Counter(covers.values())
    wanted = {start: url for start, url in covers.items() if usage[url] == 1}
    starts = {vol.start_chapter for vol in volumes}
    for chapter in app.chapters:
        if not chapter.success:
            continue
        current = chapter.get("volume_cover")
        url = wanted.get(chapter.id)
        target: str | None
        if url:
            target = hashlib.md5(url.encode()).hexdigest() + ".jpg"  # noqa: S324 -- non-cryptographic hash used only for file names/fingerprints
        else:
            # Not every crawl knows the covers (a reused EPUB volume is not
            # reopened), so only a chapter that stopped being first loses its own.
            target = current if chapter.id in starts else None
        if target == current:
            continue
        try:
            _apply_volume_cover(app, chapter, current, target, url)
        except Exception:  # noqa: BLE001 -- best-effort rewrite/restore: a failure here leaves the stored chapter as-is
            logger.debug("Failed to set the volume cover of chapter %s", chapter.id)


def _migrate_chapter(
    crawler: Crawler,
    chapter: Chapter,
    old_chapter: dict[str, Any],
    file_name: Path,
    output_path: str,
) -> bool:
    """Upgrade a stale stored chapter with the source's body migrations.

    The leading <h1> and volume cover are kept aside, so a migration only sees
    what download_chapter_body returned. Returns False when the chapter must be
    refetched instead.
    """
    body = old_chapter.get("body") or ""
    head = LEADING_H1_RE.match(body)
    end = head.end() if head else 0
    cover = VOLUME_COVER_RE.match(body, end)
    if cover:
        end = cover.end()
    try:
        migrated = crawler.migrate_body(
            body[end:], copy.deepcopy(old_chapter), old_chapter.get("source_version", 1)
        )
        # An emptied body is a failed download on the fresh path too: refetch it.
        if migrated is None or not re.sub(r"<[^>]+>", "", migrated).strip():
            return False
        # Same title as _save_chapter uses: the current TOC one.
        migrated = _drop_title_line(
            migrated, str(chapter.title or old_chapter.get("title") or "")
        )
    except Exception:
        logger.warning(
            f"Migration of chapter {chapter.id} failed, refetching it", exc_info=True
        )
        return False
    data = dict(old_chapter, body=body[:end] + migrated, source_version=crawler.version)
    # The body changed, so the word count and the fingerprint are taken again.
    _restore_chapter(chapter, data, file_name, output_path)
    _write_chapter_json(output_path, file_name, chapter.to_dict())
    return True


def fetch_chapter_body(app: App, previous: PreviousRecord | None = None) -> None:
    """Download the bodies this crawl does not have yet, and reuse those it does.

    ``previous`` is the record the previous crawl left, read before ``save_metadata``
    overwrites it (``prepare_chapter_bodies``): it is what says which file holds the body of
    a chapter the site has renumbered. Without it the pass reads the record itself,
    which is only right when nothing has overwritten it yet.

    Every stored body is read **before the first write**: the loose files one by one, and
    whatever is left in ``json.7z`` in one streamed pass (``_read_stored_batch``). A write
    restores the archive into ``json/`` and deletes it, and a solid archive restarts
    its block on every ``7z`` call, so reading the archive chapter by chapter would decompress
    it thousands of times for a cold source.
    """
    from lncrawl.core.app import App
    from lncrawl.core.crawler import Crawler

    assert isinstance(app, App)  # noqa: S101 -- invariant guard narrowing an Optional for the checker
    assert isinstance(app.crawler, Crawler)  # noqa: S101 -- invariant guard narrowing an Optional for the checker

    if previous is None:
        previous = read_previous_record(app.output_path)
    version = app.crawler.version
    matches: dict[int, tuple[dict[str, Any] | None, bool]] = {}
    adopted: dict[int, dict[str, Any]] = {}
    wanted: list[tuple[int, str, bool]] = []
    claimed: set[str] = set()
    for chapter in app.chapters:
        key = _chapter_key(app.crawler, chapter.get("url"))
        if not getattr(chapter, "body_file", None):
            chapter.body_file = _resolve_body_file(app, chapter, previous, key, claimed)
        if key:
            claimed.add(key)
        matches[chapter.id] = previous.match(chapter, key)
        # Popped, not read: the cache must not hold every adopted body for the whole crawl.
        old_chapter = previous.adopted.pop(chapter.id, None)
        if old_chapter is not None:
            adopted[chapter.id] = old_chapter
        else:
            # Every chapter's resolved file is read, known to the record or not: with no
            # readable meta.json the record knows nothing, yet the loose bodies are still
            # on disk, and a refetch that fails would overwrite them with the placeholder.
            # ``_same_chapter`` below is the proof that decides the reuse; the third flag
            # only gates the archive pass, which a new chapter cannot benefit from.
            assert chapter.body_file is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
            wanted.append((chapter.id, chapter.body_file, previous.knows(chapter, key)))
    stored = _read_stored_batch(app.output_path, wanted)
    stored.update(adopted)

    stale_chapters: set[int] = set()
    file_names: dict[int, Path] = {}
    for chapter in app.chapters:
        entry, matched_by_key = matches[chapter.id]
        # Popped as it is used, so the bodies of the batch are not all resident for the crawl.
        old_chapter = stored.pop(chapter.id, None)
        file_name = _chapter_file(chapter, app.output_path)
        file_names[chapter.id] = file_name
        if old_chapter is None or not old_chapter.get("success"):
            continue
        # Only a key match whose own ``body_file`` is the file just read identifies the body:
        # the entry named that file as this chapter's. Everything else still has to prove it —
        # a URL match after a key change, an entry naming no ``body_file`` (resolution fell
        # back to the position), and a v2 record, whose entries match by position, so a crawl
        # killed in its body phase leaves the record at the new positions and the files at the
        # old ones.
        by_key_in_place = (
            matched_by_key
            and entry is not None
            and chapter.body_file == previous.body_file_of(entry)
        )
        if not by_key_in_place and not _same_chapter(old_chapter, chapter):
            continue
        # Only a record this crawler wrote carries values for the very body on disk.
        stats = entry if previous.is_current else None
        if old_chapter.get("source_version", 1) != version:
            if _migrate_chapter(
                app.crawler, chapter, old_chapter, file_name, app.output_path
            ):
                logger.info(f"Migrated chapter {chapter.id} to version {version}")
                chapter.body = None
            else:
                stale_chapters.add(chapter.id)
        else:
            _restore_chapter(
                chapter, old_chapter, file_name, app.output_path, previous=stats
            )
            logger.info(f"Restored chapter {chapter.id} from {file_name}")
            # Already on disk: keep the buffer off-heap for the image phase.
            chapter.body = None

    pending_chapters = [chapter for chapter in app.chapters if not chapter.success]
    app.progress_total = len(app.chapters)
    app.progress_unit = "chapters"
    app.progress = len(app.chapters) - len(pending_chapters)
    collect_every = max(app.crawler.workers, 1)
    for done, chapter in enumerate(app.crawler.download_chapters(pending_chapters), 1):
        app.progress += 1
        resolved_file = file_names.get(chapter.id)
        assert resolved_file is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        file_name = resolved_file
        if getattr(chapter, "locked", False):
            # Paywalled: nothing is written, and the chapter is dropped from the book below.
            chapter.body = None
            continue
        if chapter.id in stale_chapters and not chapter.success:
            # The refetch failed: keep the previous text on disk, still on the old
            # version, so the next update retries this chapter.
            try:
                with file_name.open("r", encoding="utf-8") as fp:
                    old_chapter = cast(dict[str, Any], json.load(fp))
                _restore_chapter(chapter, old_chapter, file_name, app.output_path)
                logger.warning(
                    f"Keeping previous text of chapter {chapter.id}: refetch failed"
                )
            except (OSError, ValueError) as e:
                # Compression may have moved the file meanwhile. One chapter must not fail the job.
                logger.warning(f"Unable to reload chapter {chapter.id}: {e}")
        else:
            if chapter.success:
                chapter.source_version = version
            _save_chapter(file_name, chapter, app.output_path)
        # Written to disk; drop the body so a 3000-chapter novel does not
        # accumulate hundreds of MB in the long-lived worker process.
        chapter.body = None
        # Parsed soups are reference cycles that only the cyclic GC frees, so
        # without this dead pages pile up between automatic collections.
        if done % collect_every == 0:
            gc.collect()
    locked = [chapter for chapter in app.chapters if getattr(chapter, "locked", False)]
    if locked:
        logger.info(
            "Skipped %d locked chapter(s) of %s", len(locked), app.crawler.novel_url
        )
        app.chapters[:] = [
            chapter for chapter in app.chapters if not getattr(chapter, "locked", False)
        ]
    if not app.cancelled.is_set():
        _insert_volume_covers(app)


def _fit_to_budget(img: Image.Image) -> Image.Image:
    """Return an RGB-or-grayscale image of at most MAX_IMAGE_PIXELS pixels.

    A JPEG is shrunk by the decoder itself (``draft``), so the full-size bitmap
    is never built. Intermediate images are closed here; the caller owns the
    returned one.
    """
    pixels = img.width * img.height
    if pixels > MAX_IMAGE_PIXELS and img.format == "JPEG":
        size = _target_size(img.width, img.height)
        img.draft("RGB", size)  # decodes at 1/2, 1/4 or 1/8 scale, then resizes below

    if img.mode not in ("L", "RGB", "YCbCr", "RGBX"):
        converted = (
            img.convert("RGBA").convert("RGB")
            if img.mode == "RGBa"
            else img.convert("RGB")
        )
        img.close()
        img = converted

    if img.width * img.height > MAX_IMAGE_PIXELS:
        resized = img.resize(
            _target_size(img.width, img.height), Image.Resampling.LANCZOS
        )
        img.close()
        img = resized
    return img


def _target_size(width: int, height: int) -> tuple[int, int]:
    scale = (MAX_IMAGE_PIXELS / (width * height)) ** 0.5
    return (max(1, int(width * scale)), max(1, int(height * scale)))


def _fetch_content_image(
    app: App, url: str, image_file: Path, force: bool = False
) -> None:
    if url and (force or not (image_file.exists() and image_file.is_file())):
        assert app.crawler is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        img: Image.Image | None = None
        # Encoded into a temp file and renamed on success, so a failed save
        # never truncates an existing file (e.g. the old cover.jpg).
        try:
            img = app.crawler.download_image(url)
            if img.width * img.height > MAX_DECODE_PIXELS:
                raise ValueError(f"Image too large: {img.width}x{img.height} ({url})")
            oversized = img.width * img.height > MAX_IMAGE_PIXELS
            gate = _LARGE_DECODE_GATE if oversized else contextlib.nullcontext()
            with gate:
                img = _fit_to_budget(img)
                with atomic_temp(image_file) as tmp_file:
                    img.save(tmp_file.as_posix(), "JPEG", optimized=True)
        finally:
            if img is not None:
                try:
                    img.close()
                except Exception:  # noqa: BLE001, S110 -- best-effort rewrite/restore: a failure here leaves the stored chapter as-is
                    pass


def _fetch_cover_image(app: App) -> None:
    assert app.crawler is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker

    cover_url = (app.crawler.novel_cover or "").strip()
    if not cover_url:
        return

    cover_file = Path(app.output_path) / "cover.jpg"
    # Sidecar holding the URL cover.jpg was downloaded from, so a changed
    # cover_url forces a refresh (existing images are otherwise skipped).
    source_file = Path(app.output_path) / "cover.url"
    try:
        cached_url = source_file.read_text(encoding="utf-8").strip()
    except OSError, UnicodeDecodeError:
        cached_url = ""
    try:
        _fetch_content_image(
            app,
            cover_url,
            cover_file,
            force=cover_file.exists() and cached_url != cover_url,
        )
    except Exception as e:  # noqa: BLE001 -- best-effort rewrite/restore: a failure here leaves the stored chapter as-is
        logger.debug("Failed to download cover: %s", e)
        return
    if cached_url != cover_url:
        try:
            atomic_write(source_file, cover_url)
        except OSError as e:
            logger.debug("Failed to save cover source url: %s", e)


def _discard_failed_images(app: App, chapter: Chapter, failed: set[str]) -> None:
    assert app.crawler is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker

    images = chapter.get("images") or {}
    current_failed = [filename for filename in images if filename in failed]
    if not current_failed:
        return

    # The chapter body was dropped from memory after being saved; reload it.
    file_name = _chapter_file(chapter, app.output_path)
    try:
        with file_name.open("r", encoding="utf-8") as fp:
            data = json.load(fp)
    except Exception:  # noqa: BLE001 -- best-effort rewrite/restore: a failure here leaves the stored chapter as-is
        return

    for filename in current_failed:
        images.pop(filename, None)
    # Dropping the marker lets the next crawl insert the cover again.
    if data.get("volume_cover") in current_failed:
        data.pop("volume_cover")
        chapter.volume_cover = None

    body = data.get("body") or ""
    if body:
        soup = app.crawler.make_soup(body)
        for filename in current_failed:
            for img in soup.select(f'img[alt="{filename}"]'):
                img.extract()
        soup_body = soup.select_one("body")
        if soup_body is not None:
            body = "".join(str(x) for x in soup_body.contents)

    data["body"] = body
    data["images"] = dict(images)
    try:
        _write_chapter_json(app.output_path, file_name, data)
    except Exception:  # noqa: BLE001 -- best-effort rewrite/restore: a failure here leaves the stored chapter as-is
        logger.debug("Failed to rewrite chapter %s", chapter.id)


def _windowed_submit(
    executor: ThreadPoolExecutor, window: int, calls: Iterable[tuple[Any, ...]]
) -> Generator[Future[Any]]:
    """Submit at most ``window`` calls ahead, yielding futures lazily.

    Images are as numerous as chapters; submitting all of them up front would
    queue thousands of decoded bodies in memory at once.
    """
    queue: deque[Future[Any]] = deque()
    for call in calls:
        queue.append(executor.submit(*call))
        if len(queue) >= window:
            yield queue.popleft()
    while queue:
        yield queue.popleft()


def fetch_chapter_images(app: App) -> None:
    assert app.crawler is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker

    image_folder = Path(app.output_path) / "images"
    images_to_download = {
        (filename, url)
        for chapter in app.chapters
        for filename, url in chapter.get("images", {}).items()
    }
    if images_to_download:
        _make_subfolder(image_folder)
    app.progress = 0
    app.progress_unit = "images"
    # One tick per resolved future (cover + each image), whether it was
    # downloaded, skipped because it already exists, or failed.
    app.progress_total = len(images_to_download) + 1

    window = max(app.crawler.workers, 1) * 2
    image_calls = (
        (_fetch_content_image, app, url, image_folder / filename)
        for filename, url in images_to_download
    )
    # Keep the submission lazy: resolve_as_generator blocks on each result, so
    # the window advances only as images finish.
    futures = itertools.chain(
        [app.crawler.executor.submit(_fetch_cover_image, app)],
        _windowed_submit(app.crawler.executor, window, image_calls),
    )

    failed = []
    try:
        for _ in app.crawler.resolve_as_generator(futures):
            app.progress += 1
            if app.crawler.cancelled.is_set():
                return
        failed = [
            filename
            for filename, url in images_to_download
            if not (image_folder / filename).is_file()
        ]
    finally:
        logger.info("Processed %d images [%d failed]", app.progress, len(failed))

    failed_set = set(failed)
    for chapter in app.chapters:
        _discard_failed_images(app, chapter, failed_set)
