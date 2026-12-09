# -*- coding: utf-8 -*-
"""Yoru (yoru.world). Disabled: coin-locked freemium, AI translation platform."""

from lncrawl.core.crawler import Crawler


class YoruWorldCrawler(Crawler):
    base_url = [
        "https://yoru.world/",
    ]
    language = "en"

    is_disabled = True
    disable_reason = (
        "Coin-locked freemium: sampled novels are 20 to 25 percent free (story 50: 8 of 40 chapters free; story 60: 19 of 75), the rest cost 10 coins each, and no sampled novel reaches 80 percent free. The platform advertises AI Translations and the reader sits behind an 18+ overlay, so chapter text was not read and MTL status is unverified. Measured 2026-12-07 in headless Chromium."
    )
