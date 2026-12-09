# -*- coding: utf-8 -*-
"""neverlandtls.wordpress.com — the WordPress.com blog of a translation group.

Disabled: the blog's posts say "The novel has been migrated to a new website".
The new host, neverlandtls.com, does not resolve, so there is nothing to read.
"""

from lncrawl.core.crawler import Crawler


class NeverlandTlsCrawler(Crawler):
    base_url = [
        "https://neverlandtls.wordpress.com/",
        "https://neverlandtls.com/",
    ]
    language = "en"

    is_disabled = True
    disable_reason = (
        "Site moved: every post on neverlandtls.wordpress.com says \"The novel has been migrated to a new "
        "website\" (WP.com API, 19 of the 20 newest posts mention the migration; 95 posts total). The new host neverlandtls.com and "
        "www.neverlandtls.com do not resolve (curl: \"Could not resolve host\"; getent hosts: empty). "
        "Tested 2026-12-09 with curl_cffi and a headless browser: both fail at DNS. Re-check if the new domain "
        "comes back."
    )
