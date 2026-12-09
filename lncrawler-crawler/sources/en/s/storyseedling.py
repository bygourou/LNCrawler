# -*- coding: utf-8 -*-
"""storyseedling.com — English novels with glyph-obfuscated bodies.

Triage: chapter bodies are obfuscated with cls spans and CJK radicals and decoded client-side. Chapters 150 and later sit behind a Turnstile captcha. The free share is 52-77 percent of the sampled series. This stub stays disabled.
"""

from lncrawl.core.crawler import Crawler


class StorySeedlingCrawler(Crawler):
    base_url = ["https://storyseedling.com/"]
    language = "en"
    is_disabled = True
    disable_reason = "Glyph-obfuscated bodies (cls spans, CJK radicals) decoded client-side. Turnstile captcha on chapters 150 and later. Free share 52-77 percent of sampled series."
