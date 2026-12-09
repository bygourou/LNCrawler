# -*- coding: utf-8 -*-
"""dndtranslation.blogspot.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class DndTranslationCrawler(Crawler):
    base_url = ["https://dndtranslation.blogspot.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
