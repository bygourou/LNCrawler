# -*- coding: utf-8 -*-
"""peachtea.agency (Peach Tea Agency) — English translations, Next.js.

Triage: the novel list is the sitemap (67 /books/N URLs) and a site-wide titles map
(80 ids) in the layout. Each book page carries its record and chapter list as an
AES-encrypted blob with a constant key from the client bundle. Sampled free share
(7 novels, anonymous): books 2, 12 and 30 are 100 percent free (isLicensed 0);
book 50 is 36 percent, book 70 is 28 percent, book 1 is 1.8 percent (licensed, 6 of
329 free), book 83 has no published chapters.
Chapter text is served only through a POST to /api/front/books/ID/UID/view that needs
a token from the client-side getValidToken() and browser-integrity telemetry. That
token call sits in chunks not reproduced here, so the content path is unverified.
This stub stays disabled.
"""

from lncrawl.core.crawler import Crawler


class PeachteaAgencyCrawler(Crawler):
    base_url = ["https://peachtea.agency/"]
    language = "en"
    is_disabled = True
    disable_reason = "STUB re-checked 2026-12-09. Blocker: encrypted API behind a client gate. /api/front/books/{id}/toc returns 404 'Header Data Not Found' to curl_cffi with and without Referer, Origin and x-request-times headers; POST /api/auth/anonymous also fails. The bundle decrypts the TOC client-side with a constant key and expects Bearer, x-request-timestamp and x-request-id headers. Headless Chromium shows a timed 'Adult Content Warning' step before any chapter data. Paywall not measurable: no chapter list was reachable (sitemap lists about 66 book URLs)."
