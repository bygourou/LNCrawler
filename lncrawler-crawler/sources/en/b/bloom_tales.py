# -*- coding: utf-8 -*-
"""Bloom Tales (bloom-tales.com). Disabled: Convex SPA, chapters after chapter 1 are premium."""

from lncrawl.core.crawler import Crawler


class BloomTalesCrawler(Crawler):
    base_url = [
        "https://bloom-tales.com/",
    ]
    language = "en"

    is_disabled = True
    disable_reason = "Paywall: catalog 75 novels (anon Convex browse:browse, isDone). Of newest 2 chapters per novel, 45 of 147 free (30.6%). Sampled novel my-taming-skill...: ch1 open, ch46-48 locked (coin 4-5, timed release). Per-novel 80% not measurable: reader:getNovel returns null anonymously for 4 of 4 slugs, reader:listAllChapters 500s. Owner threshold (3 novels or 15 of 75 at >=80% free) not shown. Novel pages behind 18+ overlay. Tested 2026-12-09: curl_cffi scraper 200 (Cloudflare), headless browser 200 with 18+ overlay."
