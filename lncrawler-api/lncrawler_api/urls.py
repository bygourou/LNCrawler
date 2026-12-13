from django.contrib.sitemaps.views import index, sitemap
from django.urls import include, path, re_path
from django.views.decorators.cache import cache_page
from rest_framework.routers import DefaultRouter

from lncrawler_api import views
from lncrawler_api.views import (
    chat_views,
    comments_views,
    friends_views,
    import_views,
    novels_views,
    profile_views,
    reading_lists_views,
    reviews_views,
    seo_views,
    sources_views,
    users_views,
)
from lncrawler_api.views.csrf import get_csrf_token
from lncrawler_api.views.errors_views import report_error
from lncrawler_api.views.sitemap import (
    ChapterListSitemap,
    ImageGallerySitemap,
    NovelSitemap,
    SourceSitemap,
    StaticViewSitemap,
)

# Configure the REST Framework router
router = DefaultRouter()

# Configure the sitemap
sitemaps = {
    "static": StaticViewSitemap,
    "novels": NovelSitemap,
    "sources": SourceSitemap,
    "chapterlists": ChapterListSitemap,
    "galleries": ImageGallerySitemap,
}

urlpatterns = [
    # API base routes
    path("", include(router.urls)),
    # Chat endpoints
    path("chat/", chat_views.list_chat, name="list_chat"),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("chat/add/", chat_views.add_chat_message, name="add_chat_message"),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "chat/<uuid:message_id>/edit/",
        chat_views.edit_chat_message,
        name="edit_chat_message",
    ),
    # Novel comments
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/<slug:novel_slug>/comments/",
        comments_views.novel_comments,
        name="novel_comments",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/<slug:novel_slug>/comments/add/",
        comments_views.add_comment,
        name="add_novel_comment",
    ),
    # Chapter comments
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/<slug:novel_slug>/<slug:source_slug>/chapter/<int:chapter_number>/comments/",
        comments_views.chapter_comments,
        name="chapter_comments",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/<slug:novel_slug>/<slug:source_slug>/chapter/<int:chapter_number>/comments/add/",
        comments_views.add_comment,
        name="add_chapter_comment",
    ),
    # Comment voting
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "comments/<uuid:comment_id>/vote/",
        comments_views.vote_comment,
        name="vote_comment",
    ),
    # Comment editing
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "comments/<uuid:comment_id>/edit/",
        comments_views.edit_comment,
        name="edit_comment",
    ),
    # Novel-related endpoints with new URL structure
    path("novels/", novels_views.list_novels, name="list_novels"),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/home/", novels_views.home_page, name="home_page"
    ),  # Add this new endpoint
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/search/", novels_views.search_novels, name="search_novels"
    ),  # Add this new endpoint
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/autocomplete/",
        novels_views.autocomplete_suggestion,
        name="autocomplete_suggestion",
    ),  # Add this new endpoint
    # User-specific Novel Bookmarking
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/bookmarks/novels/",
        users_views.list_bookmarked_novels,
        name="list_bookmarked_novels",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/bookmarks/novels/<slug:novel_slug>/add/",
        users_views.add_novel_bookmark,
        name="add_novel_bookmark",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/bookmarks/novels/<slug:novel_slug>/remove/",
        users_views.remove_novel_bookmark,
        name="remove_novel_bookmark",
    ),
    # Library folders / items / custom order
    path("users/library/folders/", users_views.library_folders, name="library_folders"),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/library/folders/<uuid:folder_id>/",
        users_views.library_folder_detail,
        name="library_folder_detail",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/library/items/<uuid:bookmark_id>/",
        users_views.update_library_item,
        name="update_library_item",
    ),
    path("users/library/reorder/", users_views.reorder_library, name="reorder_library"),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    # User Reading History
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/reader-settings/",
        users_views.list_reader_settings,
        name="list_reader_settings",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/reader-settings/<str:slot>/",
        users_views.reader_settings_slot,
        name="reader_settings_slot",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/reading-history/",
        users_views.list_reading_history,
        name="list_reading_history",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/reading-history/<uuid:history_id>/delete/",
        users_views.delete_reading_history,
        name="delete_reading_history",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/reading-history/position/<slug:novel_slug>/<slug:source_slug>/chapter/<int:chapter_number>/",
        users_views.save_reading_position,
        name="save_reading_position",
    ),
    # Review endpoints
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/<slug:novel_slug>/reviews/",
        reviews_views.novel_reviews,
        name="novel_reviews",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/<slug:novel_slug>/reviews/add/",
        reviews_views.add_review,
        name="add_review",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "reviews/<uuid:review_id>/", reviews_views.review_detail, name="review_detail"
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "reviews/<uuid:review_id>/reactions/add/",
        reviews_views.add_reaction,
        name="add_reaction",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "reviews/<uuid:review_id>/reactions/remove/",
        reviews_views.remove_reaction,
        name="remove_reaction",
    ),
    # Novel detail and source endpoints
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/<slug:novel_slug>/",
        novels_views.novel_detail_by_slug,
        name="novel_detail_by_slug",
    ),
    path("novels/<slug:novel_slug>/rate/", novels_views.rate_novel, name="rate_novel"),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/<slug:novel_slug>/<slug:source_slug>/",
        sources_views.source_detail,
        name="source_detail",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/<slug:novel_slug>/<slug:source_slug>/vote/",
        sources_views.vote_source,
        name="vote_source",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/<slug:novel_slug>/<slug:source_slug>/chapters/",
        sources_views.novel_chapters_by_source,
        name="novel_chapters_by_source",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/<slug:novel_slug>/<slug:source_slug>/chapter/<int:chapter_number>/",
        sources_views.chapter_content_by_number,
        name="chapter_content_by_number",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/<slug:novel_slug>/<slug:source_slug>/gallery/",
        sources_views.source_image_gallery,
        name="source_image_gallery",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/<slug:novel_slug>/<slug:source_slug>/download/",
        sources_views.download_source_epub,
        name="download_source_epub",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "novels/<slug:novel_slug>/<slug:source_slug>/download/prepare/",
        sources_views.prepare_source_epub,
        name="prepare_source_epub",
    ),
    # downloader endpoints
    path("downloader/search/start/", views.start_search, name="start_search"),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "downloader/search/status/<uuid:job_id>/",
        views.get_search_status,
        name="get_search_status",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "downloader/search/results/<uuid:job_id>/",
        views.get_search_results,
        name="get_search_results",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "downloader/download/start/<uuid:job_id>/",
        views.start_download,
        name="start_download",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "downloader/download/start-direct/",
        views.start_direct_download,
        name="start_direct_download",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "downloader/download/status/<uuid:job_id>/",
        views.get_download_status,
        name="get_download_status",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "downloader/download/results/<uuid:job_id>/",
        views.get_download_results,
        name="get_download_results",
    ),
    path("downloader/jobs/cancel/<uuid:job_id>/", views.cancel_job, name="cancel_job"),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("downloader/jobs/", views.list_jobs, name="list_jobs"),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path("downloader/jobs/<uuid:job_id>/", views.job_details, name="job_details"),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    # CSRF token endpoint
    path("csrf-token/", get_csrf_token, name="csrf_token"),
    # Frontend error reporting (browser -> backend -> GitHub issue)
    path("report-error/", report_error, name="report_error"),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    # sitemap - 100h cache
    path(
        "sitemap.xml",
        cache_page(360000)(index),
        {"sitemaps": sitemaps},
        name="django.contrib.sitemaps.views.index",
    ),
    path(
        "sitemap-<section>.xml",
        cache_page(360000)(sitemap),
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
    # Reading List endpoints
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "reading-lists/",
        reading_lists_views.list_all_reading_lists,
        name="list_all_reading_lists",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "reading-lists/create/",
        reading_lists_views.create_reading_list,
        name="create_reading_list",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "reading-lists/<uuid:list_id>/",
        reading_lists_views.reading_list_detail,
        name="reading_list_detail",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "reading-lists/<uuid:list_id>/update/",
        reading_lists_views.update_reading_list,
        name="update_reading_list",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "reading-lists/<uuid:list_id>/delete/",
        reading_lists_views.delete_reading_list,
        name="delete_reading_list",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "reading-lists/<uuid:list_id>/add-novel/",
        reading_lists_views.add_novel_to_list,
        name="add_novel_to_list",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "reading-lists/<uuid:list_id>/reorder/",
        reading_lists_views.reorder_list_items,
        name="reorder_list_items",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "reading-lists/<uuid:list_id>/items/<uuid:item_id>/update/",
        reading_lists_views.update_list_item,
        name="update_list_item",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "reading-lists/<uuid:list_id>/items/<uuid:item_id>/remove/",
        reading_lists_views.remove_novel_from_list,
        name="remove_novel_from_list",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "reading-lists/<uuid:list_id>/collaborators/",
        reading_lists_views.manage_collaborators,
        name="manage_collaborators",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "reading-lists/<uuid:list_id>/collaborators/<uuid:collaborator_id>/",
        reading_lists_views.collaborator_detail,
        name="collaborator_detail",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/reading-lists/",
        reading_lists_views.get_user_reading_lists,
        name="get_user_reading_lists",
    ),
    path("users/search/", users_views.search_users, name="search_users"),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    # NovelUpdates reading-list import (read-only, user-initiated)
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "imports/novelupdates/parse/",
        import_views.parse_novelupdates_import,
        name="parse_novelupdates_import",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "imports/novelupdates/apply/",
        import_views.apply_novelupdates_import,
        name="apply_novelupdates_import",
    ),
    # Public profiles
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/profile/pinned/<uuid:novel_id>/",
        profile_views.pinned_novel,
        name="pinned_novel",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/profile/<str:username>/",
        profile_views.user_public_profile,
        name="user_public_profile",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/profile/<str:username>/library/",
        profile_views.user_library,
        name="user_library",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/profile/<str:username>/reviews/",
        profile_views.user_reviews,
        name="profile_user_reviews",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/profile/<str:username>/comments/",
        profile_views.user_comments,
        name="profile_user_comments",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/profile/<str:username>/reading-lists/",
        profile_views.user_reading_lists,
        name="profile_user_reading_lists",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "users/profile/<str:username>/friends/",
        profile_views.user_friends,
        name="user_friends",
    ),
    # Friends
    path("friends/", friends_views.list_friends, name="list_friends"),  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "friends/requests/",
        friends_views.list_friend_requests,
        name="list_friend_requests",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "friends/requests/<str:username>/send/",
        friends_views.send_friend_request,
        name="send_friend_request",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "friends/requests/<uuid:friendship_id>/respond/",
        friends_views.respond_friend_request,
        name="respond_friend_request",
    ),
    path(  # ty: ignore[no-matching-overload] -- typed DRF/Django view callable; ty overload matching rejects it (mypy accepts)
        "friends/<str:username>/remove/",
        friends_views.remove_friend,
        name="remove_friend",
    ),
]
