# -*- coding: utf-8 -*-
"""jaybrooke0.wordpress.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class Jaybrooke0Crawler(Crawler):
    base_url = ["https://jaybrooke0.wordpress.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
