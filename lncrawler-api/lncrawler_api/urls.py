from django.contrib.sitemaps.views import index, sitemap
from django.urls import path, re_path
from django.views.decorators.cache import cache_page

from lncrawler_api.views import seo_views
from lncrawler_api.views.api_root import api_root
from lncrawler_api.views.csrf import get_csrf_token
from lncrawler_api.views.sitemap import (
    ChapterListSitemap,
    ImageGallerySitemap,
    NovelSitemap,
    SourceSitemap,
    StaticViewSitemap,
)

# Configure the sitemap
sitemaps = {
    "static": StaticViewSitemap,
    "novels": NovelSitemap,
    "sources": SourceSitemap,
    "chapterlists": ChapterListSitemap,
    "galleries": ImageGallerySitemap,
}

urlpatterns = [
    # API root: GET / (also /.json and ?format=json), as DRF's DefaultRouter served it.
    # Plain view in lncrawler_api/views/api_root.py.
    re_path(r"^(?:\.(?P<format>[a-z0-9]+)/?)?$", api_root, name="api-root"),
    # Chat lives in lncrawler_api/routers/chat.py (Django Ninja, mounted
    # first in api_project/urls.py). Comments (threaded lists, add, vote,
    # edit) live in lncrawler_api/routers/comments.py the same way.
    # The novels catalogue (list/detail/rate/autocomplete/home/search) lives
    # in lncrawler_api/routers/novels.py, and the library (bookmarks, items,
    # reorder), reader settings and reading history in
    # lncrawler_api/routers/library.py (Django Ninja, mounted first in
    # api_project/urls.py).
    # Reviews live in lncrawler_api/routers/reviews.py (Django Ninja,
    # mounted first in api_project/urls.py).
    # Source detail/chapters/chapter/gallery/vote and the EPUB download/prepare
    # pair live in lncrawler_api/routers/sources.py (Django Ninja, mounted first
    # in api_project/urls.py).
    # Novel detail/rate live in lncrawler_api/routers/novels.py (see above).
    # Downloader/jobs endpoints live in lncrawler_api/routers/downloader.py
    # (Django Ninja, mounted first in api_project/urls.py).
    # CSRF token endpoint
    path("csrf-token/", get_csrf_token, name="csrf_token"),
    # Frontend error reporting (browser -> backend -> GitHub issue) lives in
    # lncrawler_api/routers/report_error.py (Django Ninja, mounted first in
    # api_project/urls.py).
    # sitemap - 100h cache on the per-process `sitemap` alias (settings.CACHES):
    # large, freely regenerable bodies that must not occupy the shared DB cache.
    path(
        "sitemap.xml",
        cache_page(360000, cache="sitemap")(index),
        {"sitemaps": sitemaps},
        name="django.contrib.sitemaps.views.index",
    ),
    path(
        "sitemap-<section>.xml",
        cache_page(360000, cache="sitemap")(sitemap),
        {"sitemaps": sitemaps},
        name="django.contrib.sitemaps.views.sitemap",
    ),
    # Server-rendered pages for crawlers/social scrapers. Reached through an
    # internal nginx rewrite of the public content URLs (see nginx-proxy).
    # Trailing slash is optional so APPEND_SLASH never leaks the internal prefix.
    path("seo/", seo_views.seo_home, name="seo_home"),
    re_path(
        r"^seo/novels/(?P<novel_slug>[-\w]+)/?$", seo_views.seo_novel, name="seo_novel"
    ),
    re_path(
        r"^seo/novels/(?P<novel_slug>[-\w]+)/(?P<source_slug>[-\w]+)/?$",
        seo_views.seo_source,
        name="seo_source",
    ),
    re_path(
        r"^seo/novels/(?P<novel_slug>[-\w]+)/(?P<source_slug>[-\w]+)/chapterlist/?$",
        seo_views.seo_chapterlist,
        name="seo_chapterlist",
    ),
    re_path(
        r"^seo/novels/(?P<novel_slug>[-\w]+)/(?P<source_slug>[-\w]+)/chapter/(?P<chapter_number>\d+)/?$",
        seo_views.seo_chapter,
        name="seo_chapter",
    ),
    # Reading lists live in lncrawler_api/routers/reading_lists.py
    # (Django Ninja, mounted first in api_project/urls.py).
    # User search lives in lncrawler_api/routers/users.py (Django Ninja,
    # mounted first in api_project/urls.py).
    # NovelUpdates reading-list import lives in routers/imports.py
    # (Django Ninja, mounted first in api_project/urls.py).
    # Public profiles live in lncrawler_api/routers/profiles.py
    # (Django Ninja, mounted first in api_project/urls.py).
    # Friends live in lncrawler_api/routers/friends.py (Django Ninja,
    # mounted first in api_project/urls.py).
]
