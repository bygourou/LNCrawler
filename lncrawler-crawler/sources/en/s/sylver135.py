# -*- coding: utf-8 -*-
"""sylver135.wordpress.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class Sylver135Crawler(Crawler):
    base_url = ["https://sylver135.wordpress.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
