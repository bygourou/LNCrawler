# -*- coding: utf-8 -*-
"""suzurantranslations.wordpress.com: disabled. No comment."""

from lncrawl.core.crawler import Crawler


class SuzuranTranslationsCrawler(Crawler):
    base_url = ["https://suzurantranslations.wordpress.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "No comment."
