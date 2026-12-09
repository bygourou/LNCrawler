# -*- coding: utf-8 -*-
"""speeddrivezone.web.id - Blogger site. Disabled stub: chapters show machine-output signatures, no disclosure."""

from lncrawl.core.crawler import Crawler


class SpeedDriveZoneCrawler(Crawler):
    base_url = ["https://speeddrivezone.web.id/"]
    language = "en"
    has_mtl = True
    is_disabled = True
    disable_reason = "Machine-translated (MTL) content: chapters show machine-output signatures (Foolish Game of the Gods ch. 322) and the site has no disclosure - intentionally excluded"
