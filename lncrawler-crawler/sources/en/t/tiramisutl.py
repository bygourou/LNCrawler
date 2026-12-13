"""Tiramisutl (tiramisutl.com) — English translations of Chinese BL novels.

Stock Fictioneer site: stories at ``/story/<slug>/``, listing at
``/stories/``, one chapter group per story. The apex host answers a
WordPress.com hashcash challenge (``Checking your browser...``) to the
scraper, while the ``www.`` host serves the pages normally; every
request therefore goes to the ``www.`` host (the URLs the site links to
are rewritten on the way out only, never in results).
"""

from collections.abc import MutableMapping, Sequence
from typing import Any, ClassVar
from urllib.parse import urlsplit, urlunsplit

from bs4 import BeautifulSoup
from PIL import Image

from lncrawl.templates.fictioneer import FictioneerTemplate

_APEX_HOST = "tiramisutl.com"
_WWW_HOST = "www.tiramisutl.com"


def _via_www_one(url: str) -> str:
    parts = urlsplit(url)
    if (parts.hostname or "").lower() != _APEX_HOST:
        return url
    netloc = _WWW_HOST
    try:
        port = parts.port
    except ValueError:
        port = None
    if port:
        netloc = f"{netloc}:{port}"
    return urlunsplit(parts._replace(netloc=netloc))


def _via_www(url: str | Sequence[str] | None) -> str | Sequence[str] | None:
    if isinstance(url, str):
        return _via_www_one(url)
    if url:
        return [_via_www_one(u) for u in url if isinstance(u, str)]
    return url


class TiramisutlCrawler(FictioneerTemplate):
    base_url: ClassVar[str | list[str]] = ["https://www.tiramisutl.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".wordads-tag"])

    def get_soup(
        self, url: str | Sequence[str] | None, *args: Any, **kwargs: Any
    ) -> BeautifulSoup:
        return super().get_soup(_via_www(url), *args, **kwargs)

    def get_json(
        self, url: str | Sequence[str] | None, *args: Any, **kwargs: Any
    ) -> Any:
        return super().get_json(_via_www(url), *args, **kwargs)

    def download_image(
        self, url: str, headers: MutableMapping[str, Any] | None = None, **kwargs: Any
    ) -> Image.Image:
        return super().download_image(_via_www_one(url), headers=headers, **kwargs)
