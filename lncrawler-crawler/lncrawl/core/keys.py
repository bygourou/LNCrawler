"""Source and chapter identity.

Two keys, both **derived**, neither stored per class as a literal:

- ``Crawler.key``: the site's identity, independent of the domain it is reached on.
  It is ``normalize_source_name(host of the first base_url)``, so the mirror domains one
  crawler handles collapse into a single ``ExternalSource``. A source overrides it by
  writing ``key = "..."`` in its class body — and only for a site that exposes a different
  id; a changed ``base_url`` host is a *new* key, never an edit of the old one
  (``sources/keys.lock`` is there to catch that).
- ``chapter_key(url)``: the identity of a chapter inside its source, with **no
  domain**, so the same chapter keeps its key when the site moves. It never depends on the
  position: the path, then the query parameters sorted by name with the tracking ones
  dropped.

``normalize_source_name`` is a copy of the API's ``prune/common.normalize_source_name``
(the crawler cannot import Django code); a test compares the two on every host of the real
registry, so the copy cannot drift unnoticed.
"""

import hashlib
import os
import re
import unicodedata
from collections.abc import Iterable
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlencode, urlsplit

from lncrawl.constants import SOURCES_DIR

if TYPE_CHECKING:
    from lncrawl.core.crawler import Crawler

# The DB column is `Chapter.key` CharField(max_length=500).
MAX_KEY_LENGTH = 500
# A key longer than the column keeps its head and a hash of the whole key, so two long
# keys that share a long prefix (a query string cut off mid-way, two ids differing at the
# end) stay distinct: a collision is a `chapter_key_uniq` violation the import cannot fix.
_TRUNCATION_MARK = "#"
_TRUNCATION_HASH_LENGTH = 16

# Tracking parameters: they change on every visit, so they cannot be part of an identity.
_DROPPED_PARAMS = frozenset(("fbclid", "gclid", "ref"))
_DROPPED_PREFIX = "utm_"

_INVALID_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|]')
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_WHITESPACE = re.compile(r"\s+")


def normalize_source_name(name: str) -> str:
    """A site name as the DB and the registry compare it (lowercase, no ``www.``, ASCII).

    The API's ``sanitize()`` runs on this before ``.lower()``; hosts are ASCII, so the steps
    are repeated here in the same order rather than imported (the crawler is Django-free).
    """
    text = str(name or "")
    if not text:
        return ""
    text = text.replace("\n", " ").replace("\r", " ").replace("\t", " ")
    text = text.replace("-", " ").replace("_", " ")
    text = text.replace("’", "'").replace("“", '"').replace("”", '"').strip()
    # Decompose and drop the combining marks (é -> e), as the API does.
    text = unicodedata.normalize("NFKD", text)
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = _INVALID_FILENAME_CHARS.sub("", text)
    text = _CONTROL_CHARS.sub(" ", text)
    text = _WHITESPACE.sub(" ", text).strip()
    text = text.rstrip(". ")
    text = text.lower()
    text = text.removeprefix("www.")
    return text


def source_key(base_urls: str | Iterable[str] | None) -> str:
    """``Crawler.key``: the first base URL's host, normalized."""
    if isinstance(base_urls, str):
        base_urls = [base_urls]
    # normalized below via list() so the loop sees a concrete iterable
    for url in base_urls or ():
        host = urlsplit(str(url).strip()).hostname
        if host:
            return normalize_source_name(host)
    return ""


def chapter_key(url: str) -> str:
    """The chapter's key inside its source: path plus sorted query, no domain.

    ``https://site.com/n/1/ch-2/?b=2&utm_source=x&a=1#top`` -> ``/n/1/ch-2?a=1&b=2``.

    An empty URL gives ``""``, not ``"/"``: a chapter with no URL has no identity, and the
    record schema rejects an empty key, so the bug surfaces there instead of every such
    chapter of the novel sharing the homepage's key.
    """
    text = str(url or "").strip()
    if not text:
        return ""
    parts = urlsplit(text)
    path = parts.path.rstrip("/") or "/"
    key = path
    if parts.query:
        params = [
            (name, value)
            for name, value in parse_qsl(parts.query, keep_blank_values=True)
            if name not in _DROPPED_PARAMS and not name.startswith(_DROPPED_PREFIX)
        ]
        if params:
            params.sort()
            key = path + "?" + urlencode(params)
    return _truncate(key)


def _truncate(key: str) -> str:
    """Fit the column without letting two long keys become one under the unique index."""
    if len(key) <= MAX_KEY_LENGTH:
        return key
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:_TRUNCATION_HASH_LENGTH]  # noqa: S324 -- non-cryptographic hash used only for file names/fingerprints
    head = key[: MAX_KEY_LENGTH - _TRUNCATION_HASH_LENGTH - 1]
    return head + _TRUNCATION_MARK + digest


def lock_text(crawlers: Iterable[type[Crawler]]) -> str:
    """The ``sources/keys.lock`` body: one ``key<TAB>source file`` line per crawler, sorted."""
    lines: list[str] = []
    for crawler in crawlers:
        path = getattr(crawler, "file_path", "") or ""
        # The file path is absolute and machine-specific: keep it relative to `sources/`,
        # so a checkout under a folder that happens to be named `sources` still matches.
        if path:
            relative = os.path.relpath(path, SOURCES_DIR)
            if not relative.startswith(".."):
                path = relative.replace(os.sep, "/")
        lines.append(f"{crawler.key}\t{path}")
    if not lines:
        return ""
    return "\n".join(sorted(lines)) + "\n"
