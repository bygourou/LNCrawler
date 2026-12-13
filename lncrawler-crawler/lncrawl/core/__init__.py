"""Core machinery for lncrawler-crawler."""

import logging

from lncrawl.constants import PACKAGE_DIR, ROOT_DIR, SOURCES_DIR
from lncrawl.core.crawler import Crawler
from lncrawl.core.exeptions import *
from lncrawl.core.novel_info import format_novel, save_metadata

logger = logging.getLogger(__name__)


__all__ = [
    "PACKAGE_DIR",
    "ROOT_DIR",
    "SOURCES_DIR",
    "Crawler",
    "format_novel",
    "save_metadata",
]
