"""Crumblyn (crumblyn.com) - Fictioneer theme.

Catalog is ``/all-novels/`` (not ``/stories/``). Chapter rows marked
``_premium`` are skipped by the base template and counted in the log.
Leading dashes left in chapter titles (e.g. "– Prologue") are removed.
"""

import re
from typing import ClassVar

from lncrawl.templates.fictioneer import FictioneerTemplate

_LEAD_DASH = re.compile(r"^\s*[–—-]+\s*")


class CrumblynCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://crumblyn.com/"]
    language = "en"
    has_mtl = False
    stories_path = "all-novels/"

    def read_novel_info(self) -> None:
        super().read_novel_info()
        for ch in self.chapters:
            ch.title = _LEAD_DASH.sub("", ch.title or "").strip() or f"Chapter {ch.id}"
