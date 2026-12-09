# -*- coding: utf-8 -*-
"""Xianhua Tales (xianhuatales.com). Disabled, see disable_reason."""

from lncrawl.core.crawler import Crawler
from lncrawl.templates.browser.challenge import PassiveChallengeMixin


class XianhuaTalesCrawler(PassiveChallengeMixin, Crawler):
    base_url = ["https://xianhuatales.com/"]
    language = "en"
    is_disabled = True
    disable_reason = (
        "STUB re-checked 2026-12-09. Blocker: Cloudflare challenge. curl_cffi gets HTTP 403 with the 'Just a moment' interstitial (5,526 bytes) on /, /novels and /novels/. "
        "Headless Chromium returned HTTP 429 on three attempts over about 8 minutes, so the passive check could not complete and no paywall count was made today. "
        "The earlier guest-sample login wall (5 free chapters per novel, 428 of 12,748 chapter rows, 3.4 percent) was not reproduced today and is not relied on here."
    )
