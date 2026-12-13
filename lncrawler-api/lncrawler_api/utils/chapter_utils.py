import fcntl
import json
import logging
import os
import re
import select
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Generator, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from lncrawler_api.utils.chapter_access import position_body_path

logger = logging.getLogger(__name__)


def _env_int(name: str, default: str) -> int:
    try:
        return int(os.environ.get(name, default))
    except TypeError, ValueError:
        logger.warning("Invalid %s=%r; using %s", name, os.environ.get(name), default)
        return int(default)


COMPRESSION_LEVEL = _env_int("LNCRAWL_7Z_LEVEL", "3")
COMPRESSION_THREADS = max(_env_int("LNCRAWL_7Z_THREADS", "1"), 1)
COMPRESSION_ALGORITHM = "LZMA2"
FAIL_MESSAGE = "Failed to download chapter body"

# Lock file inside each source folder, shared with the crawler's chapter writer
# (lncrawl/core/downloader.py). The name MUST stay in sync on both sides so a
# write and a compress/extract never race on the same solid archive.
SOURCE_LOCK_FILE = ".lncrawl.lock"


# Seconds a source lock may wait for the other side before SourceLockTimeout.
SOURCE_LOCK_TIMEOUT = _env_int("LNCRAWL_LOCK_TIMEOUT", "120")


class SourceLockTimeout(RuntimeError):
    """A source lock could not be taken before its deadline."""


def _acquire_flock(fd: int, mode: int, lock_path: Path, timeout: float) -> None:
    """Take ``flock`` ``mode`` without blocking, retrying until ``timeout`` seconds pass."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise SourceLockTimeout(
                    f"no lock on {lock_path} after {timeout}s"
                ) from None
            time.sleep(0.05)


@contextmanager
def source_lock(
    source_absolute_path: str | Path, shared: bool = False, timeout: float | None = None
) -> Generator[None]:
    """Per-source lock: exclusive for compress/extract/write, shared for archive reads.

    Writers keep the default ``LOCK_EX``; readers pass ``shared=True`` so several
    reads run at once. The acquire is bounded: it raises ``SourceLockTimeout``
    after ``timeout`` seconds (default ``SOURCE_LOCK_TIMEOUT``).

    The crawler runs in its own process/container but shares the library
    volume, so a plain ``flock`` on a file next to the chapters serializes both
    sides. If the lock file cannot be opened we log and proceed unlocked rather
    than fail a read/write.
    """
    lock_path = Path(source_absolute_path) / SOURCE_LOCK_FILE
    # The source folder must already exist (folder guard, rule 1): a stale path raises
    # FileNotFoundError here instead of recreating the folder, so it is not caught below.
    if not lock_path.parent.is_dir():
        raise FileNotFoundError(f"Source folder is missing: {lock_path.parent}")
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    except OSError as e:
        logger.warning("Could not open source lock %s: %s", lock_path, e)
        yield
        return
    mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
    try:
        _acquire_flock(
            fd, mode, lock_path, SOURCE_LOCK_TIMEOUT if timeout is None else timeout
        )
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def compress_folder_to_tar_7zip(
    source_absolute_path: Path,
    json_folder: str,
    tarfile_path: Path,
    nice_level: int = 19,
) -> bool | None:
    """Compress ``<source>/<json_folder>`` into ``json.7z`` and delete the folder.

    The caller MUST hold ``source_lock(source_absolute_path)`` for the whole
    check-and-compress sequence, so a concurrent chapter write cannot interleave.
    """
    source_absolute_path = Path(source_absolute_path)
    tarfile_path = Path(tarfile_path)
    # Write to a temp name and rename atomically, so a crash or failure never
    # leaves a partial json.7z that later looks authoritative.
    tmp_path = tarfile_path.with_name(tarfile_path.name + ".tmp")

    try:
        if tmp_path.exists():
            tmp_path.unlink()
        command = [
            "7z",
            "a",
            str(tmp_path),
            json_folder,
            f"-mx={COMPRESSION_LEVEL}",
            f"-m0={COMPRESSION_ALGORITHM}",
            f"-mmt={COMPRESSION_THREADS}",
            "-bso0",
        ]
        # Run at low CPU priority so compression never starves web/crawler work.
        if nice_level and shutil.which("nice"):
            command = ["nice", "-n", str(nice_level)] + command
        result = subprocess.run(command, cwd=source_absolute_path, check=False)  # noqa: S603 -- fixed argv built above, no shell
        if result.returncode != 0:
            logger.error("Compression failed. Folder not deleted.")
            return False
        os.replace(tmp_path, tarfile_path)
        logger.info(
            f"Compression successful. Deleting {source_absolute_path}/{json_folder}"
        )
        shutil.rmtree(source_absolute_path / json_folder)
        return True
    except Exception as e:  # noqa: BLE001 -- compression is best-effort; report failure, keep the folder
        logger.error(
            f"Error while compressing {source_absolute_path}/{json_folder} to {tarfile_path}: {e}"
        )
        return False
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _list_archive_members(tar_file_path: Path) -> list[tuple[str, int, bool]] | None:
    """Return ``[(path, size, is_folder)]`` for a 7z archive's members, or None if unreadable.

    Read from the ``7z l -slt`` blocks after the ``----------`` line. Some builds mark
    a directory ``Folder = +``, others ``Attributes = D...``: either one counts. A size
    that does not parse makes the whole listing unusable: the stream is cut by sizes.
    """
    try:
        result = subprocess.run(  # noqa: S603 -- fixed argv, no shell
            ["7z", "l", "-slt", str(tar_file_path), "-bso0"],  # noqa: S607 -- 7z resolved via PATH by design
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=ARCHIVE_READ_TIMEOUT,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        # The callers report the failure; logging here would open one issue per call.
        return None
    if result.returncode != 0:
        return None
    blocks: list[dict[str, Any]] = []
    in_files = False
    current: dict[str, Any] | None = None
    for line in result.stdout.splitlines():
        if line.startswith("----------"):
            in_files = True
            current = None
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
    if any(size is None for _path, size, folder in blocks if not folder):
        return None
    return [(block["path"], block["size"], block["folder"]) for block in blocks]


def _is_unsafe_member(name: str) -> bool:
    """Reject absolute paths and any ``..`` component (zip-slip)."""
    if not name:
        return True
    if name.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", name):
        return True
    return ".." in re.split(r"[\\/]+", name)


def _extract_tar_7zip(tar_file_path: Path) -> bool:
    """Unpack a 7z archive into its own folder (caller holds the source lock)."""
    tar_file_path = Path(tar_file_path)
    temp_dir = None
    try:
        members = _list_archive_members(tar_file_path)
        if members is None:
            logger.error(f"Extraction failed: cannot list {tar_file_path}.")
            return False
        if any(_is_unsafe_member(name) for name, _size, _folder in members):
            logger.error(f"Extraction failed: unsafe path in {tar_file_path}.")
            return False

        # Extract into an isolated directory first so nothing lands outside it.
        temp_dir = tempfile.mkdtemp(
            prefix="lncrawler_7z_", dir=str(tar_file_path.parent)
        )
        result = subprocess.run(  # noqa: S603 -- fixed argv, no shell
            ["7z", "x", str(tar_file_path), f"-o{temp_dir}", "-bso0"],  # noqa: S607 -- 7z resolved via PATH by design
            stdin=subprocess.DEVNULL,
            check=False,
        )
        if result.returncode != 0:
            logger.error("Extraction failed. Folder not deleted.")
            return False

        parent = str(tar_file_path.parent)
        for child in os.listdir(temp_dir):
            src = os.path.join(temp_dir, child)
            dst = os.path.join(parent, child)
            if os.path.isdir(src) and os.path.isdir(dst):
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                if os.path.isdir(dst):
                    shutil.rmtree(dst)
                elif os.path.exists(dst):
                    os.remove(dst)
                shutil.move(src, dst)

        logger.info(f"Extraction successful. Keeping {tar_file_path}")
        return True
    except Exception as e:  # noqa: BLE001 -- extraction is best-effort; report failure, keep the archive
        logger.error(
            f"Error while extracting {tar_file_path} to {tar_file_path.parent}: {e}"
        )
        return False
    finally:
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)


def extract_tar_7zip_folder(tar_file_path: Path) -> bool:
    tar_file_path = Path(tar_file_path)
    with source_lock(tar_file_path.parent):
        return _extract_tar_7zip(tar_file_path)


def _read_archive_member(archive: Path | str, member: str) -> dict[str, Any] | None:
    """One member of ``json.7z`` straight to memory (``7z x -so``), under the caller's lock.

    Returns the parsed chapter, or None when the member is absent (7z exits 0 with
    empty output). A failed or timed-out read is logged and gives None.
    """
    proc = subprocess.Popen(  # noqa: S603 -- fixed argv, no shell
        ["7z", "x", "-so", "-bd", str(archive), member],  # noqa: S607 -- 7z resolved via PATH by design
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        out, err = proc.communicate(timeout=ARCHIVE_READ_TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        logger.warning("Timed out reading %s from %s", member, archive)
        return None
    stderr = err.decode("utf-8", "replace")
    bad = [line for line in stderr.splitlines() if _ARCHIVE_ERROR_RE.search(line)]
    if proc.returncode != 0 or bad:
        detail = (bad or [stderr.strip()[:200]])[0]
        logger.warning(
            "Cannot read %s from %s (exit %s): %s",
            member,
            archive,
            proc.returncode,
            detail,
        )
        return None
    if not out:
        return None
    parsed: dict[str, Any] = json.loads(out.decode("utf-8"))
    return parsed


def _is_safe_body_name(name: str) -> bool:
    """Whether a body name may be joined to the source folder and handed to 7z.

    A body is ``json/<name>.json``, folder-relative. ``body_ref`` comes from a crawl
    record, and ``Chapter.body`` feeds a public payload, so a name that leaves the source
    folder (``..``), is absolute, or starts with ``-`` (7z's own option parser) is refused
    rather than read.
    """
    return bool(name) and not name.startswith("-") and not _is_unsafe_member(name)


def get_chapter(
    source_absolute_path: str,
    chapter_number: int | None = None,
    body_path: str | None = None,
) -> dict[str, Any] | None:
    """
    Returns the chapter whose body is ``body_path`` — the folder-relative name
    ``chapter_access.body_path(chapter)`` gives (``json/<name>.json``), which is also its
    ``json.7z`` member. A loose ``json/`` file is read as it is; otherwise the member is
    read from ``json.7z`` straight to memory, so a cold read writes nothing to the
    library. A loose file that does not parse falls back to the member, as the
    whole-source read does. None when the chapter is absent or unreadable.

    A caller that only has a position (the v2 import's ``has_content``
    resolution) passes ``chapter_number`` and gets the legacy position-named file.
    """
    if body_path is None:
        if chapter_number is None:
            return None
        body_path = position_body_path(chapter_number)
    if not source_absolute_path:
        return None
    if not _is_safe_body_name(body_path):
        logger.warning(
            "Refusing to read chapter body %r of %s", body_path, source_absolute_path
        )
        return None
    source_dir = Path(source_absolute_path)
    chapter_path = source_dir / body_path
    try:
        with source_lock(source_dir, shared=True):
            if chapter_path.exists():
                chapter = _read_json_file(chapter_path)
                if chapter is not None:
                    return chapter
                # A truncated loose file must not hide the member's body.
                logger.warning("Unreadable chapter file %s", chapter_path)
            compressed_path = source_dir / "json.7z"
            if compressed_path.exists():
                return _read_archive_member(compressed_path, body_path)

    except Exception as e:  # noqa: BLE001 -- a chapter read must degrade to None, never raise into callers
        logger.warning(
            "Error reading chapter body %s from %s: %s",
            body_path,
            source_absolute_path,
            e,
        )
    return None


class ChapterReadError(Exception):
    """A chapter that is present but could not be read (strict reads only)."""


class ArchiveStreamError(ChapterReadError):
    """A streamed read of json.7z failed: none of its bodies may be trusted."""


# A 7z stderr line that means the read failed, even when the exit code is 0.
_ARCHIVE_ERROR_RE = re.compile(r"error|data error|crc", re.IGNORECASE)

# Upper bound on one 7z call, so a wedged archive cannot hang a prune run. For a
# streamed read it is an inactivity timeout: the child is killed only after it has
# been silent this long, so a multi-GB archive is not cut off.
ARCHIVE_READ_TIMEOUT = 300


def _basename(name: str) -> str:
    return name.replace("\\", "/").rsplit("/", 1)[-1]


def _member_name(name: str) -> str:
    """An archive member as the folder-relative body name ``body_path`` gives.

    ``json.7z`` holds the names inside ``json/`` (``7z a json.7z json``), so the prefix is
    put back; a build that stores them bare reads the same.
    """
    return name if name.startswith("json/") else f"json/{_basename(name)}"


def _parse_chapter_bytes(data: bytes) -> dict[str, Any] | None:
    try:
        parsed: dict[str, Any] = json.loads(data.decode("utf-8"))
        return parsed
    except UnicodeDecodeError, ValueError:
        return None


def _read_json_file(path: Path | str) -> dict[str, Any] | None:
    try:
        with open(path, "rb") as f:
            return _parse_chapter_bytes(f.read())
    except OSError:
        return None


def _read_exact(fd: int, size: int, keep: bool, archive: Path | str) -> bytes:
    """Read exactly ``size`` bytes from the 7z stdout ``fd``; return them if ``keep``.

    Each wait is bounded by ``ARCHIVE_READ_TIMEOUT`` (inactivity). A stall or an early
    end of the stream raises ``ArchiveStreamError``.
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


def _stream_members(
    archive: Path, members: list[tuple[str, int, bool]], keep: Callable[[str], bool]
) -> Iterator[tuple[str, bytes]]:
    """Yield ``(name, body_bytes)`` for each member ``keep(name)`` accepts.

    ``members`` is the ``_list_archive_members`` listing. ``7z x -so`` writes every
    member back to back in listing order (folders and 0-byte members write nothing),
    so each member is cut out of the stream by its size. The bytes of a member that
    is not kept are read and dropped. The child's exit code and stderr are checked
    after the last member, and the stream must end exactly there; a failure raises
    ``ArchiveStreamError``, and the caller must then discard every body it got from
    this stream.
    """
    stderr = tempfile.SpooledTemporaryFile(max_size=1 << 16)  # noqa: SIM115 -- closed in the finally below, outlives the child
    proc = None
    try:
        try:
            proc = subprocess.Popen(  # noqa: S603 -- fixed argv, no shell
                ["7z", "x", "-so", "-bd", str(archive)],  # noqa: S607 -- 7z resolved via PATH by design
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=stderr,
            )
        except OSError as e:
            raise ArchiveStreamError(f"cannot run 7z on {archive}: {e}") from e
        assert proc.stdout is not None  # noqa: S101 -- PIPE was requested above, so stdout is never None here
        fd = proc.stdout.fileno()
        for name, size, is_folder in members:
            if is_folder or size <= 0:
                continue
            wanted = keep(name)
            data = _read_exact(fd, size, wanted, archive)
            if wanted:
                yield name, data
        # The listing must account for every byte: 7z exits 0 when its reader goes
        # away, so a listing that under-reports is only caught here. A healthy child is
        # at end-of-file as soon as its last byte is read.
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
            if proc.stdout and not proc.stdout.closed:
                proc.stdout.close()
            try:
                proc.wait(timeout=ARCHIVE_READ_TIMEOUT)
            except subprocess.TimeoutExpired:
                pass  # an unkillable child (wedged mount) must not hold the reader
        stderr.close()


def iter_source_chapters(
    source_absolute_path: str | Path | None,
    strict: bool = False,
    wanted_names: Iterable[str] | None = None,
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield ``(name, chapter)`` for a source, reading each body once.

    Loose ``json/*.json`` files come first, in name order. A loose file that does not
    parse is replaced by the archive member of the same name. Then, if ``json.7z``
    exists, one ``7z x -so`` stream reads the rest, under the same shared lock hold as
    the listing.

    The yielded key is the folder-relative body name (``chapter_access.body_path``
    values, e.g. ``json/<sha1(key)[:16]>.json`` for a v3 body). ``wanted_names`` selects
    which bodies to read; ``None`` reads every body. When every requested body is served
    by a loose file, the archive is not read at all.

    A failed archive read raises ``ArchiveStreamError`` after the stream has run, so a
    caller that collects the result gets nothing from it. With ``strict=True`` a
    requested chapter that is present but unreadable (a loose file that does not parse
    with no member to fall back on, or a member that does not parse) raises
    ``ChapterReadError``. Otherwise it is skipped.
    """
    if not source_absolute_path:
        return
    source_dir = Path(source_absolute_path)
    if not source_dir.is_dir():
        return
    names_set = None if wanted_names is None else set(wanted_names)
    if names_set is not None and not names_set:
        return  # nothing requested: no lock file, no read
    requested = names_set
    json_dir = source_dir / "json"
    archive = source_dir / "json.7z"

    def wanted_key(member: str) -> str | None:
        """The yield key of a body, or None when it was not asked for.

        ``member`` is folder-relative, as ``body_path`` gives it: a loose ``json/`` file or
        an archive member of the same shape.
        """
        if names_set is not None and member not in names_set:
            return None
        return member

    with source_lock(source_dir, shared=True):
        served = set()
        clean_names = set()
        bad = set()
        if json_dir.is_dir():
            for path in sorted(json_dir.glob("*.json")):
                key = wanted_key(f"json/{path.name}")
                if key is None:
                    continue
                chapter = _read_json_file(path)
                if chapter is None:
                    logger.warning("Unreadable chapter file %s", path)
                    bad.add(path.name)
                    continue
                served.add(key)
                clean_names.add(path.name)
                yield key, chapter

        resolved = set()
        unparsed = set()
        if archive.exists() and not (requested is not None and requested <= served):
            members = _list_archive_members(archive)
            if members is None:
                raise ArchiveStreamError(f"cannot list {archive}")

            def keep(name: str) -> bool:
                if _basename(name) in clean_names:
                    return False
                return wanted_key(_member_name(name)) is not None

            for name, data in _stream_members(archive, members, keep):
                chapter = _parse_chapter_bytes(data)
                if chapter is None:
                    logger.warning("Unreadable chapter %s in %s", name, archive)
                    unparsed.add(_basename(name))
                    continue
                resolved.add(_basename(name))
                key = wanted_key(_member_name(name))
                assert key is not None  # noqa: S101 -- keep() only streams wanted members, so the key is never None
                yield key, chapter

        if strict:
            for name in bad:
                if name not in resolved:
                    raise ChapterReadError(f"cannot parse {json_dir / name}")
            if unparsed:
                raise ChapterReadError(f"cannot parse {archive}/{min(unparsed)}")


def chapter_dict_has_content(chapter: dict[str, Any]) -> bool:
    """Whether a chapter dict has real content.

    ``success`` is authoritative only when True; a False may be a placeholder
    (the crawler writes an all-False meta.json before downloading bodies), so
    fall back to scanning the body. Used for chapter *files*, which carry body.
    """
    if chapter.get("success") is True:
        return True
    body = chapter.get("body") or ""
    return bool(body) and FAIL_MESSAGE not in body
