# -*- coding: utf-8 -*-
"""deimostranslations.wordpress.com — stub. About page says "I mainly use MTL"."""

from lncrawl.core.crawler import Crawler


class DeimosTranslationsCrawler(Crawler):
    base_url = ["https://deimostranslations.wordpress.com/"]
    language = "en"
    has_mtl = True
    is_disabled = True
    disable_reason = "Machine-translated (MTL) content — extremely low quality, intentionally excluded"
