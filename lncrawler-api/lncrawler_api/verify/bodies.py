"""The bodies `verify` reads, accumulated in one pass over a source.

Two callers, one shape: an offline run streams a record's bodies out of the source folder
(one `iter_source_chapters` pass: loose `json/` files, then one `7z x -so` stream for the
archive — never one decompression per chapter), and a live run downloads three sample
chapters. Both feed the same `Bodies` object, so the checks do not know which mode they are
in.

What is kept is small on purpose: a large source has thousands of bodies and verifying it
must not hold them in RAM. Everything a check needs is a per-body fact — its word count, its
fingerprint, the set of lines it has — and only the three sample bodies the language and MTL
checks read are kept as text.
"""

import re
from collections import Counter
from dataclasses import dataclass, field
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ..utils import chapter_utils
from ..utils.chapter_access import body_path as chapter_body_path
from ..utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()

from lncrawl.core.fingerprint import fingerprint as simhash
from lncrawl.core.record import ChapterRecord, Record
from lncrawl.utils.words import count_words

# The first, middle and last body (the 3 samples; live mode fetches the same three).
SAMPLE_COUNT = 3

# Lines the footer check looks at: shorter ones are common words ("Chapter 1", "Next"), not
# the leaked menu / ad / footer the checks look for.
MIN_LINE_CHARS = 20

_TAG_RE = re.compile(r"<[^>]+>")
# Block level markup ends a line: after a `<p>` two sentences are two lines, as a reader sees them.
_BREAK_RE = re.compile(
    r"</?(?:p|div|br|li|ul|ol|h[1-6]|tr|td|blockquote|section|article|figure|pre)\b[^>]*>",
    re.IGNORECASE,
)
_SPACES_RE = re.compile(r"\s+")


def body_name(chapter: ChapterRecord, position: int) -> str:
    """The folder-relative name of a record chapter's body.

    A record chapter carries `body_file`, which is what an imported row's `body_ref` holds;
    a chapter without one is read by its position, the rule `body_path` applies to a legacy
    row whose `body_ref` is NULL — so this goes through `body_path` rather than formatting
    `json/<position>.json` by hand a second time.
    """
    return chapter_body_path(
        SimpleNamespace(body_ref=chapter.body_file, chapter_id=position)
    )


def text_lines(body: Any) -> set[str]:
    """The normalized lines of a body: tags out, whitespace collapsed, lowercased."""
    text = _TAG_RE.sub(" ", _BREAK_RE.sub("\n", str(body or "")))
    lines: set[str] = set()
    for line in unescape(text).split("\n"):
        line = _SPACES_RE.sub(" ", line).strip().lower()
        if len(line) >= MIN_LINE_CHARS:
            lines.add(line)
    return lines


def sample_indexes(count: int) -> set[int]:
    """The indexes of the bodies kept as samples: first, middle, last."""
    if count <= 0:
        return set()
    return {0, count // 2, count - 1}


@dataclass
class Bodies:
    """What one pass over a record's bodies yields, and only that."""

    chapters: int = 0
    read: int = 0
    # Chapter indexes a body was *asked* for (offline: every chapter; live: the samples).
    attempted: set[int] = field(default_factory=set)
    # Chapter indexes a non-empty body came back for.
    body_indexes: set[int] = field(default_factory=set)
    word_counts: dict[int, int] = field(default_factory=dict)
    # (index, fingerprint, norm_length) for every body with a usable fingerprint.
    fingerprints: list[tuple[int, int, int]] = field(default_factory=list)
    line_counts: Counter[str] = field(default_factory=Counter)
    # (index, text) of the sample bodies, kept for the language and MTL checks.
    samples: list[tuple[int, str]] = field(default_factory=list)
    sample_indexes: set[int] = field(default_factory=set)
    # A whole-source read failure (a corrupt archive): every body-based check is n/a.
    error: str = ""

    def attempt(self, index: int, chapter: ChapterRecord, body: Any) -> None:
        """Add the body the source gave for `index`'s chapter; an empty one is no body."""
        self.attempted.add(index)
        text = str(body or "")
        if not text.strip():
            return
        self.read += 1
        self.body_indexes.add(index)
        # Always measured from the text just read: the record's `word_count` /
        # `fingerprint` / `norm_length` are claims about the body, and catching a record
        # that lies about its bodies is the point of the body checks. A record value is
        # never substituted for the measurement.
        self.word_counts[index] = count_words(text)  # type: ignore[no-untyped-call]  # count_words is untyped in lncrawl.utils.words (cross-group)
        hashed = simhash(text)  # type: ignore[no-untyped-call]  # fingerprint is untyped in lncrawl.core.fingerprint (cross-group)
        if hashed is not None:
            self.fingerprints.append((index, hashed[0], hashed[1]))
        for line in text_lines(text):
            self.line_counts[line] += 1
        if index in self.sample_indexes:
            self.samples.append((index, text))


def collect_offline(record: Record, source_dir: str | Path | None) -> Bodies:
    """Every body of a record, read in one pass out of its source folder.

    A record's chapter order is the crawl's order, so the body of chapter *i* is asked for
    by the name its `body_file` gives, and one that has none by position *i + 1*.
    """
    chapters = record.chapters
    bodies = Bodies(
        chapters=len(chapters), sample_indexes=sample_indexes(len(chapters))
    )
    if not chapters:
        return bodies
    # A body_file may be shared by several chapters (e.g. a locked chapter pointing at
    # the same file as its neighbour): every chapter sharing a name is attempted with
    # the body read under that name, so `locked` sees them too.
    indexes: dict[str, list[int]] = {}
    for index, chapter in enumerate(chapters):
        indexes.setdefault(body_name(chapter, index + 1), []).append(index)
    if not source_dir:
        bodies.error = "no source folder to read the bodies from"
        return bodies
    # Every chapter's body was asked for, so every chapter is "attempted": that is what
    # lets the `locked` check say a locked chapter came back empty, and lets
    # `short_chapters` count a missing body as 0 words.
    bodies.attempted.update(index for group in indexes.values() for index in group)
    try:
        for name, entry in chapter_utils.iter_source_chapters(  # type: ignore[no-untyped-call]  # iter_source_chapters is untyped in utils.chapter_utils (cross-group)
            str(source_dir), wanted_names=list(indexes)
        ):
            for index in indexes.get(name) or []:
                bodies.attempt(index, chapters[index], (entry or {}).get("body"))
    except chapter_utils.ChapterReadError as error:
        # A corrupt archive poisons every body of the source, so
        # none of them may be trusted — discard everything accumulated in this pass and
        # return a fresh Bodies carrying only the error; every body check reports n/a.
        return Bodies(
            chapters=len(chapters),
            sample_indexes=sample_indexes(len(chapters)),
            error=f"{type(error).__name__}: {error}",
        )
    return bodies
