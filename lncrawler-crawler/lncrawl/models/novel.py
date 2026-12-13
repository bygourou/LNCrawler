from enum import Enum
from typing import Any

from lncrawl.models.base import Model
from lncrawl.models.chapter import Chapter
from lncrawl.models.volume import Volume


class NovelStatus(str, Enum):
    unknown = "Unknown"
    ongoing = "Ongoing"
    completed = "Completed"
    hiatus = "Hiatus"
    cancelled = "Cancelled"


class Novel(Model):
    def __init__(
        self,
        url: str,
        title: str,
        authors: list[str] | None = None,
        cover_url: str | None = None,
        chapters: list[Chapter] | None = None,
        volumes: list[Volume] | None = None,
        is_rtl: bool | None = None,
        synopsis: str | None = None,
        language: str | None = None,
        novel_tags: list[str] | None = None,
        alternative_titles: list[str] | None = None,
        has_manga: bool | None = None,
        has_mtl: bool | None = None,
        is_adult: bool = False,
        source: str | None = None,
        editors: list[str] | None = None,
        translators: list[str] | None = None,
        status: NovelStatus | None = NovelStatus.unknown,
        genres: list[str] | None = None,
        tags: list[str] | None = None,
        original_publisher: str | None = None,
        english_publisher: str | None = None,
        novelupdates_url: str | None = None,
        edition: str | None = None,
        source_version: int = 1,
        **kwargs: Any,
    ) -> None:
        self.url = url
        self.title = title
        self.authors = authors if authors is not None else []
        self.cover_url = cover_url
        self.chapters = chapters if chapters is not None else []
        self.volumes = volumes if volumes is not None else []
        self.is_rtl = is_rtl
        self.synopsis = synopsis
        self.language = language
        self.novel_tags = novel_tags if novel_tags is not None else []
        self.alternative_titles = (
            alternative_titles if alternative_titles is not None else []
        )
        self.has_manga = has_manga
        self.has_mtl = has_mtl
        self.is_adult = is_adult if is_adult is not None else False
        self.source = source
        self.editors = editors if editors is not None else []
        self.translators = translators if translators is not None else []
        self.status = status
        self.genres = genres if genres is not None else []
        self.tags = tags if tags is not None else []
        self.original_publisher = original_publisher
        self.english_publisher = english_publisher
        self.novelupdates_url = novelupdates_url
        self.edition = edition
        self.source_version = source_version
        self.update(kwargs)
