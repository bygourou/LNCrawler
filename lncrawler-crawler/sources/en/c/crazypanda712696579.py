# -*- coding: utf-8 -*-
"""crazypanda712696579.wordpress.com — stub. Self-declared MTL in the blog text."""

from lncrawl.core.crawler import Crawler


class CrazyPandaCrawler(Crawler):
    base_url = ["https://crazypanda712696579.wordpress.com/"]
    language = "en"
    has_mtl = True
    is_disabled = True
    disable_reason = "Machine-translated (MTL) content — extremely low quality, intentionally excluded"
