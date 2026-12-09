# -*- coding: utf-8 -*-
"""VampiraMTL (vampiramtl.com) - WordPress site that posts machine-translated novels.

The About page says: "Someone who is not very smart translating novels using MTL and editing it
to make it readable." Disabled stub.
"""

from lncrawl.core.crawler import Crawler


class VampiraMTLCrawler(Crawler):
    base_url = ["https://vampiramtl.com/", "https://www.vampiramtl.com/"]
    language = "en"
    has_mtl = True
    is_disabled = True
    disable_reason = "Machine-translated (MTL) content, per the site's About page (\"translating novels using MTL\") - intentionally excluded"
