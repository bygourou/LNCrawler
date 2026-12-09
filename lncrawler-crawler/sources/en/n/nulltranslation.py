# -*- coding: utf-8 -*-
"""Null Translation (nulltranslation.com). Disabled: chapter bodies are encrypted.

The catalog (/api/book/search) and chapter lists (chaptersIn in the book page's Next.js
RSC payload) are readable, but each chapter page ships its body as a binary RSC chunk
of about 7.99 bits/byte, and /api/chapter/unlocked/chapter/<id> answers 401 without a
site session. Checked on book 2DriHV4e, chapters bukAYeAR and xWLJvpMZ, curl_cffi.
"""

from lncrawl.core.crawler import Crawler


class NullTranslationCrawler(Crawler):
    base_url = [
        "https://nulltranslation.com/",
    ]
    language = "en"

    is_disabled = True
    disable_reason = (
        "Chapter bodies are encrypted: the chapter page ships the text as a base64 binary RSC chunk "
        "at about 7.99 bits per byte, and the unlock API /api/chapter/unlocked/chapter/<id> answers 401 "
        "without a site session; catalog and chapter lists are readable but no body can be read"
    )
