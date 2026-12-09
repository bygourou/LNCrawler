# -*- coding: utf-8 -*-
"""kscans.xyz (kScans) - a custom static site listing 67 novels.

Disabled: the site brands itself as machine translation. The header tagline
reads "Discover and read amazing AiMTL" and the meta keywords read
"AiMTL, machine translation". Intentionally excluded under the no-MTL rule.
"""
from lncrawl.core.crawler import Crawler


class KScansCrawler(Crawler):
    base_url = ["https://kscans.xyz/"]
    language = "en"
    has_mtl = True
    is_disabled = True
    disable_reason = "Machine-translated (MTL) content — extremely low quality, intentionally excluded"
