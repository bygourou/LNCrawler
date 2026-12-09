# -*- coding: utf-8 -*-
"""sharramycats.wordpress.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class SharramycatsCrawler(Crawler):
    base_url = [
        "https://sharramycats.wordpress.com/",
        "https://sharramycats.wpcomstaging.com/",
    ]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
