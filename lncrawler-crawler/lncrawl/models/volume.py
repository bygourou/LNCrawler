from typing import Any

from lncrawl.models.base import Model


class Volume(Model):
    def __init__(
        self,
        id: int,
        title: str = "",
        start_chapter: int | None = None,
        final_chapter: int | None = None,
        chapter_count: int | None = None,
        cover_url: str | None = None,
        **kwargs: Any,
    ) -> None:
        self.id = id
        self.title = title
        self.start_chapter = start_chapter
        self.final_chapter = final_chapter
        self.chapter_count = chapter_count
        self.cover_url = cover_url
        self.update(kwargs)
