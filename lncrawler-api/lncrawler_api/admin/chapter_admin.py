from typing import Any

from django.contrib import admin
from django.db.models import QuerySet
from django.forms import BaseModelForm
from django.http import HttpRequest
from django.urls import reverse
from django.utils.html import format_html

from lncrawler_api.admin._typed import TypedModelAdmin, TypedTabularInline
from lncrawler_api.admin.display import truncate
from lncrawler_api.admin.perf import CappedCountPaginator
from lncrawler_api.models import Chapter, Comment
from lncrawler_api.services.chapter_stats import refresh_chapter_stats


# Inline for showing comments in Chapter admin
class ChapterCommentInline(TypedTabularInline[Comment, Chapter]):
    model = Comment
    extra = 0
    fields = (
        "author_name",
        "message_preview",
        "contains_spoiler",
        "created_at",
        "vote_score",
    )
    readonly_fields = ("created_at", "vote_score", "message_preview")
    can_delete = True
    max_num = 50  # Limit displayed comments
    ordering = ("-created_at",)

    @admin.display(description="Message")
    def message_preview(self, obj: Comment) -> str:
        return truncate(obj.message, 30)

    @admin.display(description="Vote Score")
    def vote_score(self, obj: Comment) -> int:
        return int(obj.vote_score)


@admin.register(Chapter)
class ChapterAdmin(TypedModelAdmin[Chapter]):
    list_display = (
        "title",
        "link_to_novel_source",
        "chapter_id",
        "volume",
        "has_content",
        "comment_count",
    )
    list_filter = ("novel_from_source__external_source__source_name", "has_content")
    search_fields = ("title", "novel_from_source__title")
    raw_id_fields = ("novel_from_source",)
    # `key` is written by the import, never typed here; read-only keeps the form editable.
    readonly_fields = ("comment_count", "key")
    inlines = (ChapterCommentInline,)
    paginator = CappedCountPaginator
    show_full_result_count = False
    ordering = ("-id",)
    list_select_related = ("novel_from_source",)

    @admin.display(description="Novel From Source")
    def link_to_novel_source(self, obj: Chapter) -> str:
        url = reverse(
            "admin:lncrawler_api_novelfromsource_change",
            args=[obj.novel_from_source.id],
        )
        return format_html('<a href="{}">{}</a>', url, obj.novel_from_source.title)

    @admin.display(description="Comments")
    def comment_count(self, obj: Chapter) -> int:
        return int(obj.comments.count())  # ty: ignore[missing-attribute]  # ty does not synthesize reverse-FK managers

    # The chapter stats live on the source row: refresh every source a chapter
    # leaves or joins (ModelAdmin has no hook for this, so these wrap the save/delete).
    def save_model(
        self, request: HttpRequest, obj: Chapter, form: BaseModelForm[Any], change: bool
    ) -> None:
        old_source_id = None
        if obj.pk is not None:
            old_source_id = (
                Chapter.objects.filter(pk=obj.pk)
                .values_list("novel_from_source_id", flat=True)
                .first()
            )
        super().save_model(request, obj, form, change)
        refresh_chapter_stats(
            {
                sid
                for sid in (old_source_id, obj.novel_from_source_id)
                if sid is not None
            }
        )

    def delete_model(self, request: HttpRequest, obj: Chapter) -> None:
        source_id = obj.novel_from_source_id
        super().delete_model(request, obj)
        refresh_chapter_stats([source_id])

    def delete_queryset(
        self, request: HttpRequest, queryset: QuerySet[Chapter]
    ) -> None:
        source_ids = set(queryset.values_list("novel_from_source_id", flat=True))
        super().delete_queryset(request, queryset)
        refresh_chapter_stats(source_ids)
