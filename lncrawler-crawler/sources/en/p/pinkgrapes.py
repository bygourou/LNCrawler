# -*- coding: utf-8 -*-
"""pink-grapes.blogspot.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class PinkGrapesCrawler(Crawler):
    base_url = ["https://pink-grapes.blogspot.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
