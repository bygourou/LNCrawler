# -*- coding: utf-8 -*-
"""Next.js helpers shared by the sources.

Two page kinds carry their data in the HTML:

* App Router pages stream it as ``self.__next_f.push([<index>,"<text>"])``
  chunks. ``rsc_payload`` joins the chunks; ``rsc_objects`` and ``rsc_value``
  cut JSON values out of the joined text by brace balance.
* Pages Router pages put it in ``<script id="__NEXT_DATA__">``. ``next_data``
  parses that script.
"""

import json
import re
from typing import Any, Dict, List, Optional, Union

from bs4 import BeautifulSoup, Tag

__all__ = ["balanced_end", "next_data", "rsc_payload", "rsc_objects", "rsc_rows", "rsc_value"]

# Chunk text is a JSON string body: escapes are matched as a unit so that an
# escaped quote does not end the chunk.
_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[\d+,"((?:\\.|[^"\\])*)"\]\)')
# Both forms, in page order: the array push above and the bootstrap ``.rsc.push("...")``.
_RSC_PUSH_ANY = re.compile(
    r'(?:self\.__next_f\.push\(\[\d+,|\.rsc\.push\()"((?:\\.|[^"\\])*)"(?:\]\)|\))'
)
_RSC_ROW_ID = re.compile(rb"([0-9a-fA-F]+):")  # row ids are hex
_NEXT_DATA = re.compile(
    r'<script[^>]*\sid=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', re.S
)


def next_data(page: Union[str, BeautifulSoup, Tag, None]) -> Optional[Any]:
    """Parsed ``__NEXT_DATA__`` document of a Pages Router page, or None.

    ``page`` is the HTML text or a parsed tree. The whole document is returned
    (``props``, ``page``, ``buildId``...). None when the script is missing or
    its text is not valid JSON.
    """
    if isinstance(page, (BeautifulSoup, Tag)):
        tag = page
        if not (isinstance(tag, Tag) and tag.name == "script" and tag.get("id") == "__NEXT_DATA__"):
            tag = page.find("script", id="__NEXT_DATA__")
        raw = tag.get_text() if tag is not None else ""
    elif isinstance(page, str):
        match = _NEXT_DATA.search(page)
        raw = match.group(1) if match else ""
    else:
        return None
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def rsc_payload(html: str, *, rsc_push: bool = False) -> str:
    """Joined text of the App Router flight payload, chunks in page order.

    Chunks whose text is not a valid JSON string body are skipped. ``rsc_push``
    also reads the bootstrap ``.rsc.push("...")`` chunks (off by default).
    """
    parts: List[str] = []
    for raw in (_RSC_PUSH_ANY if rsc_push else _RSC_PUSH).findall(html):
        try:
            parts.append(json.loads(f'"{raw}"'))
        except ValueError:
            continue
    return "".join(parts)


def rsc_objects(payload: str, start: "re.Pattern") -> List[dict]:
    """Every JSON object in ``payload`` whose opening brace matches ``start``.

    Matches whose object is unbalanced or not valid JSON are skipped, and so
    are values that are not objects.
    """
    found: List[dict] = []
    for match in start.finditer(payload):
        end = balanced_end(payload, match.start())
        if end < 0:
            continue
        try:
            obj = json.loads(payload[match.start() : end])
        except ValueError:
            continue
        if isinstance(obj, dict):
            found.append(obj)
    return found


def rsc_value(payload: str, marker: str) -> Any:
    """The first JSON value whose opening bracket ends ``marker``.

    ``marker`` is a literal such as ``'"chapters":['``; the value (object or
    array) starts at its last character. None when the marker is missing, the
    value never closes, or it is not valid JSON.
    """
    index = payload.find(marker)
    if index < 0:
        return None
    start = index + len(marker) - 1
    end = balanced_end(payload, start)
    if end < 0:
        return None
    try:
        return json.loads(payload[start:end])
    except ValueError:
        return None


def rsc_rows(raw: Union[bytes, str]) -> Dict[str, Union[str, bytes]]:
    """Rows of a server-action response (``text/x-component``), keyed by row id.

    A ``<id>:T<hex-length>,`` row is followed by exactly that many bytes, not
    necessarily a newline: its value is that text, decoded as str. Any other row
    is its bytes up to the newline. A ``:``-prefixed line (a preload hint such as
    ``:HL[...]``) is not a data row and is skipped. Any other malformed row ends
    the scan; the rows read so far are returned.
    """
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    rows: Dict[str, Union[str, bytes]] = {}
    pos = 0
    while pos < len(data):
        if data[pos : pos + 1] == b"\n":
            pos += 1
            continue
        if data[pos : pos + 1] == b":":
            end = data.find(b"\n", pos)
            pos = len(data) if end < 0 else end + 1
            continue
        match = _RSC_ROW_ID.match(data, pos)
        if not match:
            break
        row_id = match.group(1).decode("ascii")
        start = match.end()
        if data[start : start + 1] == b"T":
            comma = data.find(b",", start + 1)
            if comma < 0:
                break
            try:
                size = int(data[start + 1 : comma], 16)
            except ValueError:
                break
            start = comma + 1
            rows[row_id] = data[start : start + size].decode("utf-8", "replace")
            pos = start + size
            continue
        end = data.find(b"\n", start)
        if end < 0:
            end = len(data)
        rows[row_id] = data[start:end]
        pos = end + 1
    return rows


def balanced_end(text: str, start: int) -> int:
    """Index just past the brace/bracket that closes the one at ``start``.

    Braces inside JSON strings are ignored. -1 when it never closes.
    """
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                return index + 1
    return -1


# Old private name, kept as an alias for one release.
_balanced_end = balanced_end
