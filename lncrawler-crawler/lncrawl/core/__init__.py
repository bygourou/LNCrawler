"""Core machinery for lncrawler-crawler."""

import logging

from ..constants import PACKAGE_DIR, ROOT_DIR, SOURCES_DIR
from .crawler import Crawler
from .exeptions import *
from .novel_info import format_novel, save_metadata

logger = logging.getLogger(__name__)


__all__ = [
    "PACKAGE_DIR",
    "ROOT_DIR",
    "SOURCES_DIR",
    "Crawler",
    "format_novel",
    "save_metadata",
]
