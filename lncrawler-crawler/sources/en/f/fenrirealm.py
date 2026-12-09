# -*- coding: utf-8 -*-
"""fenrirealm.com (Fenrir Realm) - English novels, behind a Cap proof-of-work captcha.

Triage: series pages (/series/<slug>) and chapter pages (/series/<slug>/<n>) are SvelteKit SSR. The chapter payload carries content_format "locked" with an empty body on chapter 1 of every series sampled (anomaly, absolute-regression, rcw-real-cultivation-world, the-supreme-martial-emperor-of-yongcheon, i-m-the-strategic-genius-of-this-order). The page shows "Verifying access..." and a Cap captcha widget (/cap/539ab5b437/). A headless Chromium render still shows the spinner after 25 seconds. The captcha is never solved here, so no free body text is reachable. This stub stays disabled.
"""

from lncrawl.core.crawler import Crawler


class FenrirRealmCrawler(Crawler):
    base_url = ["https://fenrirealm.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "Cap proof-of-work captcha gates every chapter body (Verifying access... in a real browser). Chapter SSR payload is an empty content_format 'locked' placeholder. The captcha is not solved."
