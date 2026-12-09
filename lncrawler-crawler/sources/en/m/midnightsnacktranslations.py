# -*- coding: utf-8 -*-
"""midnightsnacktranslations.wordpress.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class MidnightSnackCrawler(Crawler):
    base_url = ["https://midnightsnacktranslations.wordpress.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
