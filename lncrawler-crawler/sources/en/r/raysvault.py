# -*- coding: utf-8 -*-
"""Rays Vault (raysvault.com). Disabled: most novels are paywalled after a free preview."""

from lncrawl.core.crawler import Crawler


class RaysVaultCrawler(Crawler):
    base_url = [
        "https://raysvault.com/",
    ]
    language = "en"

    is_disabled = True
    disable_reason = (
        "Paywalled: 12 of 13 novels end in a Patreon-only tail. The first locked chapter sits at 16 to 57 percent of each novel (bisected on the REST bodies), so most of each novel is locked. Only long-live-summons is fully free; the locked body reads 'This chapter is for patrons only'."
    )
