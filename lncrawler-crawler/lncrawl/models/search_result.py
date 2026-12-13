from typing import Any

from lncrawl.models.base import Model


class SearchResult(Model):
    def __init__(
        self,
        title: str,
        url: str,
        info: str | None = None,
        cover: str | None = None,
        **kwargs: Any,
    ) -> None:
        self.title = title
        self.url = url
        self.info = info
        self.cover = cover
        self.update(kwargs)
