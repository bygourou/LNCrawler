# -*- coding: utf-8 -*-
"""otakuscrolls.com — light novel reader (React SPA).

Intentionally excluded: the site's own About page says its catalog is machine
translated. Registered as a disabled stub only; no crawling code is shipped.
Its JSON API (otakuscrolls-backend.onrender.com) is open, so this is an MTL
decision, not an access problem.
"""

from lncrawl.core.crawler import Crawler


class OtakuScrollsCrawler(Crawler):
    base_url = [
        "https://otakuscrolls.com/",
    ]
    language = "en"
    has_mtl = True

    is_disabled = True
    disable_reason = (
        "Machine-translated (MTL) content — extremely low quality, intentionally excluded. "
        "Evidence: https://otakuscrolls.com/about-us says \"we're dedicated to bringing you the finest "
        "translated light novels using cutting-edge Machine Translation (MTL) technology\". "
        "Tested 2026-12-09: the JSON API (otakuscrolls-backend.onrender.com/api/v1/novels/get-novels, "
        "api-key from the public bundle) returns 14 novels with open chapter bodies, so the block is the MTL "
        "policy, not access. Checked with curl_cffi and a headless browser."
    )
