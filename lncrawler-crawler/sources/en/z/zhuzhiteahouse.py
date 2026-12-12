"""Zhuzhi Teahouse (zhuzhiteahouse.com).

WordPress on the REST API: one category per novel, one post per chapter. Some
chapters are Patreon-only. Their body is a stub ("To view this content, you must
be a member of Zhuzhi Teahouse Patreon") and the post is not password-protected,
so the REST ``protected`` flag misses them. The list excerpt carries the same
stub, so locked chapters are found at list time and skipped, and counted in the
log. In the sampled catalog, 7 of 19 novels have a locked tail (1107 of 3443
chapters); the other 12 are fully free.

The novel page is the WP page ``/<slug>/`` with the same slug as the category.
It lists the original title, translator, author, total / free / paid chapter
counts, status and the one-line summary.
"""

import logging
import re
from html import unescape
from typing import Any, ClassVar

from lncrawl.models import Chapter, NovelStatus, Volume
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_PATREON_RE = re.compile(r"To view this content|Patreon", re.IGNORECASE)
_STATUS = {"completed": NovelStatus.completed, "ongoing": NovelStatus.ongoing}


class ZhuzhiTeahouseCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://zhuzhiteahouse.com/"]
    language = "en"
    has_mtl = False

    locked_body_re = re.compile(
        r"To view this content, you must be a member|Premium Chapter Locked|This chapter is locked",
        re.IGNORECASE,
    )

    def read_novel_info(self) -> None:
        cat = self.novel_category()
        self.novel_title = cat["name"].strip()
        posts: list[dict[str, Any]] = []
        for page in range(1, 51):
            data = self.get_json(
                f"{self.api}posts?categories={cat['id']}&per_page=100&page={page}"
                "&orderby=date&order=asc&_fields=id,link,title,content.protected,excerpt.rendered"
            )
            if not isinstance(data, list) or not data:
                break
            posts += data
            if len(data) < 100:
                break

        locked = 0
        seen = set()
        for p in posts:
            title = unescape(p.get("title", {}).get("rendered", "")).strip()
            excerpt = (p.get("excerpt") or {}).get("rendered", "")
            if (p.get("content") or {}).get("protected") or _PATREON_RE.search(excerpt):
                locked += 1
                continue
            if p["link"] in seen:
                continue
            seen.add(p["link"])
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    title=title,
                    url=p["link"],
                    volume=1,
                    extra={"post_id": p["id"]},
                )
            )
        if locked:
            logger.info(
                "Skipped %d Patreon-locked chapter(s) of %s", locked, self.novel_url
            )
        self.volumes = [Volume(id=1)]
        self.parse_novel_extras(cat)

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        slug = cat["slug"]
        soup = self.get_soup(f"{self.home_url}{slug}/")
        body = soup.select_one("div.entry-content")
        if body is None:
            return
        lines = [x.strip() for x in body.get_text("\n").split("\n") if x.strip()]

        for i, line in enumerate(lines):
            if line == "by" and i + 1 < len(lines):
                self.novel_author = lines[i + 1]
            if line == "Status" and i + 1 < len(lines):
                value = lines[i + 1].lower()
                self.status = next(
                    (s for k, s in _STATUS.items() if value.startswith(k)),
                    NovelStatus.unknown,
                )
                self._read_blurb(lines[i + 2 :])
                break

        img = body.select_one("img[src*='wp-content/uploads']")
        if img is not None:
            self.novel_cover = self.image_url(img)

    def _read_blurb(self, lines: list[str]) -> None:
        # Some novels put a bracketed tag line before the blurb; some start the
        # blurb with "One-line Summary:". Both precede the synopsis body.
        if lines and lines[0].startswith("[") and lines[0].endswith("]"):
            self.novel_tags = [
                t.strip() for t in lines[0][1:-1].split("+") if t.strip()
            ]
            lines = lines[1:]
        blurb: list[str] = []
        for line in lines:
            if line.startswith(("Setting Notes", "Share", "Like this", "Related")):
                break
            if line.lower().startswith("one-line summary"):
                tail = line.split(":", 1)[1].strip() if ":" in line else ""
                if tail:
                    blurb.append(tail)
                continue
            blurb.append(line)
        if blurb:
            self.novel_synopsis = "\n".join(blurb)
