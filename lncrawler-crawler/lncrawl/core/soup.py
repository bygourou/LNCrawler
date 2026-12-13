import logging

from bs4 import BeautifulSoup

from lncrawl.core.exeptions import LNException

logger = logging.getLogger(__name__)

DEFAULT_PARSER = "lxml"


class SoupMaker:
    def __init__(self, parser: str | None = None) -> None:
        self.init_parser(parser)

    def init_parser(self, parser: str | None = None) -> None:
        """Select the BeautifulSoup parser. Sources may override this."""
        self._parser = parser or DEFAULT_PARSER

    def make_soup(
        self,
        data: object | bytes | str,
        encoding: str | None = None,
    ) -> BeautifulSoup:
        if hasattr(data, "content"):
            return self.make_soup(data.content, encoding)
        if isinstance(data, bytes):
            html = data.decode(encoding or "utf8", "ignore")
        elif isinstance(data, str):
            html = data
        else:
            raise LNException("Could not parse response")
        return BeautifulSoup(html, features=self._parser)
