# -*- coding: utf-8 -*-
"""Machine Sliced Bread (machineslicedbread.xyz) - WordPress, posts per chapter, adult fiction.

The About page says "I do MTL", and its chapter posts are machine-translated. Disabled stub.
"""

from lncrawl.core.crawler import Crawler


class MachineSlicedBreadCrawler(Crawler):
    base_url = ["https://machineslicedbread.xyz/"]
    language = "en"
    has_mtl = True
    is_disabled = True
    disable_reason = "Machine-translated (MTL) content, per the site's About page (\"I do MTL\") - intentionally excluded"
