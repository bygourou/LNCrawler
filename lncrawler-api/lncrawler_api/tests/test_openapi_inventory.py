"""Frozen OpenAPI inventory: operationIds and component names must not drift.

The lists below were taken from the committed ``openapi.yaml`` at the DRF
HEAD (95 operations, 138 components) -- the moment the Django Ninja
migration started. The port is pinned to keep the contract identical, so
any rename, addition or disappearance fails here with a readable diff,
instead of only showing up as churn in the generated frontend client.
Update a list only together with the committed schema regeneration, and
only when the change is intended.
"""

import importlib
import pkgutil
from pathlib import Path
from typing import Any

import yaml
from django.test import SimpleTestCase
from ninja import Router

import lncrawler_api.routers  # importing registers the Ninja routers on ninja_api
from api_project.ninja_api import ninja_api

OPENAPI_YAML = Path(__file__).resolve().parents[2] / "openapi.yaml"

EXPECTED_OPERATION_IDS = {
    "auth_change_password_create",
    "auth_forgot_password_create",
    "auth_login_create",
    "auth_logout_create",
    "auth_profile_partial_update",
    "auth_profile_retrieve",
    "auth_profile_update",
    "auth_register_create",
    "auth_reset_password_create",
    "auth_user_exists_retrieve",
    "chat_add_create",
    "chat_edit_update",
    "chat_retrieve",
    "comments_edit_update",
    "comments_vote_create",
    "download_source_epub",
    "downloader_download_results_retrieve",
    "downloader_download_start_create",
    "downloader_download_start_direct_create",
    "downloader_download_status_retrieve",
    "downloader_jobs_cancel_create",
    "downloader_search_results_retrieve",
    "downloader_search_start_create",
    "downloader_search_status_retrieve",
    "friends_remove_destroy",
    "friends_requests_respond_create",
    "friends_requests_retrieve",
    "friends_requests_send_create",
    "friends_retrieve",
    "get_job",
    "get_novel_detail",
    "get_reader_settings_slot",
    "get_reading_list",
    "get_source_detail",
    "imports_novelupdates_apply_create",
    "imports_novelupdates_parse_create",
    "list_jobs",
    "list_novels",
    "list_reader_settings",
    "list_reading_lists",
    "list_user_reading_lists",
    "novels_autocomplete_list",
    "novels_chapter_comments_add_create",
    "novels_chapter_comments_retrieve",
    "novels_chapter_retrieve",
    "novels_chapters_retrieve",
    "novels_comments_add_create",
    "novels_comments_retrieve",
    "novels_gallery_retrieve",
    "novels_home_retrieve",
    "novels_rate_create",
    "novels_reviews_add_create",
    "novels_reviews_retrieve",
    "novels_search_retrieve",
    "novels_vote_create",
    "prepare_source_epub",
    "reading_lists_add_novel_create",
    "reading_lists_collaborators_create",
    "reading_lists_collaborators_destroy",
    "reading_lists_collaborators_list",
    "reading_lists_collaborators_update",
    "reading_lists_create_create",
    "reading_lists_delete_destroy",
    "reading_lists_items_remove_destroy",
    "reading_lists_items_update_update",
    "reading_lists_reorder_create",
    "reading_lists_update_update",
    "report_error_create",
    "reviews_destroy",
    "reviews_reactions_add_create",
    "reviews_reactions_remove_destroy",
    "reviews_update",
    "update_reader_settings_slot",
    "users_bookmarks_novels_add_create",
    "users_bookmarks_novels_remove_destroy",
    "users_bookmarks_novels_retrieve",
    "users_library_folders_create",
    "users_library_folders_destroy",
    "users_library_folders_list",
    "users_library_folders_update",
    "users_library_items_partial_update",
    "users_library_items_update",
    "users_library_reorder_create",
    "users_profile_comments_retrieve",
    "users_profile_friends_retrieve",
    "users_profile_library_retrieve",
    "users_profile_pinned_create",
    "users_profile_pinned_destroy",
    "users_profile_reading_lists_retrieve",
    "users_profile_retrieve",
    "users_profile_reviews_retrieve",
    "users_reading_history_delete_destroy",
    "users_reading_history_position_chapter_create",
    "users_reading_history_retrieve",
    "users_search_list",
}

EXPECTED_COMPONENT_NAMES = {
    "ActionEnum",
    "AddChatMessageInputRequest",
    "AddCollaboratorInputRequest",
    "AddCommentInputRequest",
    "AddNovelToListInputRequest",
    "ApplyNovelUpdatesImportEntryRequest",
    "ApplyNovelUpdatesImportInputRequest",
    "AuthToken",
    "AuthTokenUser",
    "AutocompleteQuery",
    "AutocompleteSuggestion",
    "ChangePasswordRequest",
    "ChapterCard",
    "ChapterCardSourceChaptersExtrasPage",
    "ChapterContent",
    "ChapterTopComment",
    "ChaptersQuery",
    "ChatMessage",
    "ChatMessagePage",
    "ChatParentPreview",
    "Comment",
    "CommentChapter",
    "CommentNovel",
    "CommentThread",
    "CommentThreadPage",
    "CommentVoteSummary",
    "CurrentlyReading",
    "DownloadResults",
    "DownloadStatus",
    "EditChatMessageInputRequest",
    "EditCommentInputRequest",
    "EpubPrepare",
    "EpubQuery",
    "ForgotPasswordRequest",
    "FriendRequestsQuery",
    "Friendship",
    "FriendshipPage",
    "FriendshipStatusEnum",
    "GalleryImage",
    "GalleryImageSourceGalleryExtrasPage",
    "HomePage",
    "JobListQuery",
    "Job",
    "JobPage",
    "JobSearchResults",
    "JobStatusEnum",
    "JobTypeEnum",
    "LanguagesQuery",
    "LibraryFolder",
    "LibraryFolderInputRequest",
    "LibraryQuery",
    "LoginRequest",
    "NovelBookmark",
    "NovelCard",
    "NovelCardPage",
    "NovelCardSearchNovelsExtrasPage",
    "NovelDetail",
    "NovelLibrary",
    "NovelLibraryLibraryExtrasPage",
    "NovelPreview",
    "NovelSourceCard",
    "NovelSourceLibrary",
    "NovelSourcePreview",
    "NovelSourceSummary",
    "NovelStatusEnum",
    "NuImportApplyOutput",
    "NuImportEntryOutput",
    "NuImportParseOutput",
    "PageQuery",
    "ParseNovelUpdatesImportInputRequest",
    "PatchedUpdateLibraryItemInputRequest",
    "PatchedUserMeRequest",
    "PrivacyLevelEnum",
    "PrivacySettings",
    "PrivacySettingsRequest",
    "ProfileCommentProfile",
    "ProfileCommentProfilePage",
    "ProfilePinnedNovel",
    "RateNovelInputRequest",
    "RatingEnum",
    "RatingSummary",
    "Reaction",
    "ReactionCreateRequest",
    "ReaderSettingsSlot",
    "ReaderSettingsSlotSummary",
    "ReaderSettingsWriteRequest",
    "ReadingHistoryDetail",
    "ReadingHistoryLibrary",
    "ReadingHistoryListItemCard",
    "ReadingHistoryListItemCardPage",
    "ReadingListCard",
    "ReadingListCardPage",
    "ReadingListCardRequest",
    "ReadingListCollaborator",
    "ReadingListDetail",
    "ReadingListItem",
    "ReadingListPreviewItem",
    "ReadingListRoleEnum",
    "ReadingListSearchQuery",
    "ReadingResume",
    "RecentRead",
    "RegisterRequest",
    "ReorderLibraryItemInputRequest",
    "ReorderListItemsInputRequest",
    "ReportErrorInputRequest",
    "ResetPasswordRequest",
    "RespondFriendRequestInputRequest",
    "ReviewCard",
    "ReviewCreateRequest",
    "ReviewDetail",
    "ReviewDetailPage",
    "ReviewReactionEnum",
    "SaveReadingPositionInputRequest",
    "SearchNovelsFilters",
    "SearchNovelsQuery",
    "SearchResultGroup",
    "SearchResults",
    "SearchSource",
    "SearchStatus",
    "SelectedNovel",
    "ShowR18Enum",
    "SimilarNovelCard",
    "SlotEnum",
    "SocialLinks",
    "SocialLinksRequest",
    "SourceDetail",
    "SourceVoteSummary",
    "StartDirectDownloadInputRequest",
    "StartDownloadInputRequest",
    "StartSearchInputRequest",
    "TopGenre",
    "TranslationTypeEnum",
    "UpdateCollaboratorInputRequest",
    "UpdateLibraryItemInputRequest",
    "UpdateListItemInputRequest",
    "UserCompact",
    "UserCompactPage",
    "UserExists",
    "UserExistsQuery",
    "UserMe",
    "UserMeRequest",
    "UserPublic",
    "UserSearchQuery",
    "VolumeSummary",
    "VoteOnCommentInputRequest",
    "VoteOnSourceInputRequest",
    "VoteTypeEnum",
    "WorkTypeEnum",
}


class OpenApiInventoryTests(SimpleTestCase):
    doc: dict[str, Any]
    operation_ids: set[str]
    component_names: set[str]

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        with open(OPENAPI_YAML, encoding="utf-8") as handle:
            doc: dict[str, Any] = yaml.safe_load(handle)
        cls.doc = doc
        cls.operation_ids = {
            operation["operationId"]
            for path_item in (doc.get("paths") or {}).values()
            if isinstance(path_item, dict)
            for operation in path_item.values()
            if isinstance(operation, dict) and "operationId" in operation
        }
        cls.component_names = set(
            ((doc.get("components") or {}).get("schemas") or {}).keys()
        )

    def test_operation_ids_match_the_frozen_inventory(self) -> None:
        self.assertEqual(self.operation_ids, EXPECTED_OPERATION_IDS)

    def test_component_names_match_the_frozen_inventory(self) -> None:
        self.assertEqual(self.component_names, EXPECTED_COMPONENT_NAMES)

    def test_search_sort_by_publishes_the_popularity_default(self) -> None:
        parameters = self.doc["paths"]["/novels/search/"]["get"]["parameters"]
        sort_by = next(p for p in parameters if p["name"] == "sort_by")
        self.assertEqual(sort_by["schema"]["default"], "popularity")


class RouterDiscoveryTests(SimpleTestCase):
    """Auto-discovery in ``routers/__init__.py`` mounts every public module."""

    def test_every_public_router_module_is_registered_once_in_sorted_order(
        self,
    ) -> None:
        names = sorted(
            info.name
            for info in pkgutil.iter_modules(lncrawler_api.routers.__path__)
            if not info.name.startswith("_")
        )
        discovered: list[Router] = []
        for name in names:
            module = importlib.import_module(f"lncrawler_api.routers.{name}")
            router = getattr(module, "router", None)
            if not isinstance(router, Router):
                self.fail(f"lncrawler_api.routers.{name} has no ninja.Router")
            discovered.append(router)
        registered = [router for _prefix, router in ninja_api._routers]
        # Exactly once each, in sorted module order (the order that
        # determines OpenAPI/URL order), every one with prefix "".
        self.assertEqual([r for r in registered if r in discovered], discovered)
        self.assertTrue(
            all(
                prefix == ""
                for prefix, router in ninja_api._routers
                if router in discovered
            )
        )
