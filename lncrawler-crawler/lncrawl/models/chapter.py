from typing import Any

from lncrawl.models.base import Model


class Chapter(Model):
    def __init__(
        self,
        id: int,
        url: str = "",
        title: str = "",
        volume: int | None = None,
        volume_title: str | None = None,
        body: str | None = None,
        images: dict[str, str] | None = None,
        success: bool = False,
        **kwargs: Any,
    ) -> None:
        self.id = id
        self.url = url
        self.title = title
        self.volume = volume
        self.volume_title = volume_title
        self.body = body
        self.images = images if images is not None else {}
        self.success = success
        # Bookkeeping attached by the downloader / engine, not source output.
        self.locked: bool = False
        self.word_count: int | None = None
        self.fingerprint: int | None = None
        self.norm_length: int | None = None
        self.body_file: str | None = None
        self.volume_cover: str | None = None
        self.source_version: int | None = None
        self.extra: dict[str, Any] = {}
        self.post_id: int | str | None = None
        self.chapter_id: int | str | None = None
        self.update(kwargs)

    @staticmethod
    def without_body(item: Chapter) -> Chapter:
        result = item.copy()
        result.body = None
        return result
