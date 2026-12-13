from abc import abstractmethod
from collections.abc import Generator, Iterable

from bs4 import BeautifulSoup, Tag

from lncrawl.models import Chapter, Volume
from lncrawl.templates.soup.general import GeneralSoupTemplate


class OptionalVolumeSoupTemplate(GeneralSoupTemplate):
    def parse_chapter_list(self, soup: BeautifulSoup) -> Generator[Chapter | Volume]:
        vol_id = 0
        chap_id = 0
        for vol in self.select_volume_tags(soup):
            if not isinstance(vol, Tag):
                continue
            vol_id += 1
            vol_item = self.parse_volume_item(vol, vol_id)
            yield vol_item
            for tag in self.select_chapter_tags(vol):
                if not isinstance(tag, Tag):
                    continue
                chap_id += 1
                item = self.parse_chapter_item(tag, chap_id, vol_item)
                item.volume = vol_id
                yield item

        if chap_id > 0:
            return

        chap_id = 0
        parent = soup.select_one("html")
        assert parent is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        for tag in self.select_chapter_tags(parent):
            if not isinstance(tag, Tag):
                continue
            chap_id += 1
            item = self.parse_chapter_item(tag, chap_id, None)
            yield item

    def select_volume_tags(self, soup: BeautifulSoup) -> Iterable[Tag]:
        return []

    def parse_volume_item(self, tag: Tag, id: int) -> Volume:
        return Volume(id=id)

    @abstractmethod
    def select_chapter_tags(self, parent: Tag) -> Iterable[Tag]:
        raise NotImplementedError()

    @abstractmethod
    def parse_chapter_item(self, tag: Tag, id: int, vol: Volume | None) -> Chapter:
        raise NotImplementedError()
