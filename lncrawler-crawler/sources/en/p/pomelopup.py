# -*- coding: utf-8 -*-
"""Pomelo Pup Translations (pomelopup.com), WordPress (nouvelle).

Disabled: the translator states on the home page that they are "editing MTLs
as I read", so the chapters are machine-translated drafts (SOURCE_GUIDE §0).
"""
from lncrawl.core.crawler import Crawler


class PomeloPupCrawler(Crawler):
    base_url = ["https://pomelopup.com/"]
    language = "en"
    has_mtl = True
    is_disabled = True
    disable_reason = "Machine-translated content: the translator says on the home page they are editing MTL drafts as they read, intentionally excluded"
