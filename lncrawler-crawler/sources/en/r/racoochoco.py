# -*- coding: utf-8 -*-
"""racoochoco.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class RacooChocoCrawler(Crawler):
    base_url = ["https://racoochoco.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
