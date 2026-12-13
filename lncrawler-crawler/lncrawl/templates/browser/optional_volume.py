from collections.abc import Generator, Iterable

from bs4 import Tag

from lncrawl.models import Chapter, Volume
from lncrawl.templates.browser.general import GeneralBrowserTemplate
from lncrawl.templates.soup.optional_volume import OptionalVolumeSoupTemplate


class OptionalVolumeBrowserTemplate(GeneralBrowserTemplate, OptionalVolumeSoupTemplate):
    """Attempts to crawl using the native backend first, if failed use the browser."""

    def parse_chapter_list_in_browser(
        self,
    ) -> Generator[Chapter | Volume]:
        vol_id = 0
        chap_id = 0
        for vol in self.select_volume_tags_in_browser():
            if not isinstance(vol, Tag):
                continue
            vol_id += 1
            vol_item = self.parse_volume_item_in_browser(vol, vol_id)
            yield vol_item
            for tag in self.select_chapter_tags_in_browser(vol):
                if not isinstance(tag, Tag):
                    continue
                chap_id += 1
                item = self.parse_chapter_item_in_browser(tag, chap_id, vol_item)
                item.volume = vol_id
                yield item

        if chap_id > 0:
            return

        chap_id = 0
        parent = self.browser.soup.select_one("html")
        assert parent is not None  # noqa: S101 -- invariant guard narrowing an Optional for the checker
        for tag in self.select_chapter_tags_in_browser(parent):
            if not isinstance(tag, Tag):
                continue
            chap_id += 1
            item = self.parse_chapter_item_in_browser(tag, chap_id, None)
            yield item

    def select_volume_tags_in_browser(self) -> Iterable[Tag]:
        """Select volume list item tags from the browser"""
        return self.select_volume_tags(self.browser.soup)

    def parse_volume_item_in_browser(self, tag: Tag, id: int) -> Volume:
        """Parse a single volume from volume list item tag from the browser"""
        return self.parse_volume_item(tag, id)

    def select_chapter_tags_in_browser(self, tag: Tag) -> Iterable[Tag]:
        """Select chapter list item tags from volume tag from the browser"""
        return self.select_chapter_tags(tag)

    def parse_chapter_item_in_browser(
        self, tag: Tag, id: int, vol: Volume | None
    ) -> Chapter:
        """Parse a single chapter from chapter list item tag from the browser"""
        return self.parse_chapter_item(tag, id, vol)
