"""sutekisteaktranslations.com: WordPress + Jetpack/Elementor. One category =
one novel, posts = chapters (WP REST). Lock state measured on 12 of 82
novels (~2,600 chapters listed, 60 bodies sampled): no protected posts, no
lock markup. Novel cover from the series page (/series/<slug>/)."""

import re
from typing import Any, ClassVar
from urllib.parse import urlparse

from lncrawl.templates.wp_categories import WPCategoryTemplate


class SutekiSTeaKCrawler(WPCategoryTemplate):
    base_url: ClassVar[str | list[str]] = [
        "https://sutekisteaktranslations.com/",
        "https://www.sutekisteaktranslations.com/",
    ]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        # Jetpack series box ("This entry is part N of N in the series ...")
        self.cleaner.bad_css.add(".pps-series-post-details")

    def parse_novel_extras(self, cat: dict[str, Any]) -> None:
        slug = urlparse(cat["link"]).path.rstrip("/").split("/")[-1]
        soup = self.get_soup(f"{self.home_url}series/{slug}/")
        for img in soup.find_all("img"):
            src = self.image_url(img) or ""
            if "/wp-content/uploads/" in src and not re.search(
                r"giphy|logo", src, re.IGNORECASE
            ):
                self.novel_cover = src
                break
