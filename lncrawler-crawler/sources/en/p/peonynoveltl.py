# -*- coding: utf-8 -*-
"""peonynoveltl.blogspot.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class PeonyNovelTLCrawler(Crawler):
    base_url = ["https://peonynoveltl.blogspot.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
