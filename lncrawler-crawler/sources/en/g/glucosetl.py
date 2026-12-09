# -*- coding: utf-8 -*-
"""Glucose Translations (glucosetl.xyz). Disabled: bot wall on every request."""

from lncrawl.core.crawler import Crawler


class GlucoseTlCrawler(Crawler):
    base_url = [
        "https://glucosetl.xyz/",
    ]
    language = "en"

    is_disabled = True
    disable_reason = (
        "Anubis proof-of-work bot wall: the home page (HTTP 200) serves the 'Making sure you're not a bot!' challenge (/.within.website/x/cmd/anubis/) instead of content. Tested 2026-12-09 with a plain client. Not bypassed."
    )
