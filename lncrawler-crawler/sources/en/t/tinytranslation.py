# -*- coding: utf-8 -*-
"""Tiny Translation (tinytranslation.xyz). Disabled stub; see disable_reason."""

from lncrawl.core.crawler import Crawler


class TinyTranslationCrawler(Crawler):
    base_url = [
        "https://tinytranslation.xyz/",
    ]
    language = "en"

    has_mtl = True
    is_disabled = True
    disable_reason = "Machine-translated (MTL) content, intentionally excluded: the site describes its own translations as machine translations"
