"""Vritra Scans (vritrascans.com) - WordPress (vritra-reader theme), REST API.

Each novel is a WP category (``/category/<slug>/``). That category page carries
the novel header: cover, status badge (Completed / Ongoing / Dropped), genre
chips and the synopsis. Chapter titles ("Chapter 231: Dream Breaker") are kept
as published. Bodies come from the REST API and carry no navigation or
Patreon blocks (those live in the theme, outside ``content.rendered``).
"""

import logging
import re
from typing import Any, ClassVar

from lncrawl.models import NovelStatus
from lncrawl.templates.wp_categories import WPCategoryTemplate

logger = logging.getLogger(__name__)

_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.unknown,
}


class VritraScansCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = ["https://vritrascans.com/"]
    language = "en"
    has_mtl = False

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        soup = self.get_soup(
            cat.get("link") or f"{self.home_url}category/{cat['slug']}/"
        )
        header = soup.select_one(".novel-header")
        if header is None:
            logger.warning("No novel header on %s", cat.get("link"))
            return

        cover = header.select_one(".novel-header__cover img")
        if cover is not None:
            self.novel_cover = self.image_url(cover)

        badge = header.select_one(".novel-meta .badge")
        if badge is not None:
            self.status = _STATUS.get(
                badge.get_text(strip=True).lower(), NovelStatus.unknown
            )

        genres = [g.get_text(" ", strip=True) for g in header.select(".genre-chip")]
        if genres:
            self.novel_tags = genres

        paras = [
            p.get_text(" ", strip=True) for p in header.select(".novel-synopsis p")
        ]
        paras = [p for p in paras if p]
        if paras:
            paras[0] = re.sub(r"^Synopsis:\s*", "", paras[0])
            self.novel_synopsis = "\n".join(paras)
