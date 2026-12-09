# -*- coding: utf-8 -*-
"""motokare.xyz — novel site behind a JavaScript cookie gate.

Disabled: the page answers with an empty "Redirecting..." shell that sets a
cookie in JavaScript. A headless browser does not pass it on its own.
"""

from lncrawl.core.crawler import Crawler


class MotokareCrawler(Crawler):
    base_url = [
        "https://motokare.xyz/",
    ]
    language = "en"

    is_disabled = True
    disable_reason = (
        "JS cookie gate: https://motokare.xyz/ returns a 200 shell with only \"Redirecting...\" (0 chars of "
        "content). curl_cffi fails the TLS check (CertificateVerifyError: unable to get local issuer cert). "
        "A headless browser loads the same shell and then makes no further request in 20 s, so the "
        "gate does not pass on its own; no content is reachable. Tested 2026-12-09 with curl_cffi and a "
        "headless browser; nothing was clicked or solved."
    )
