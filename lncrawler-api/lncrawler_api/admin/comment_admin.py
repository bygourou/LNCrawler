from django.contrib import admin
from django.db.models import Count
from django.urls import reverse
from django.utils.html import format_html

from ..models import (
    Comment,
    CommentVote,
)
from .display import comment_target, parent_link, truncate


# Inline for showing comment votes in Comment admin
class CommentVoteInline(admin.TabularInline):
    model = CommentVote
    extra = 0
    fields = ("ip_address", "vote_type", "created_at")
    readonly_fields = ("ip_address", "created_at")
    can_delete = True
    max_num = 100  # Limit displayed votes


# Inline for showing replies in Comment admin
class CommentReplyInline(admin.TabularInline):
    model = Comment
    extra = 0
    fields = (
        "reply_link",
        "message_preview",
        "contains_spoiler",
        "created_at",
        "vote_score",
    )
    readonly_fields = ("reply_link", "message_preview", "created_at", "vote_score")
    can_delete = True
    verbose_name = "Reply"
    verbose_name_plural = "Replies"
    fk_name = "parent"  # Specify which foreign key to use

    @admin.display(description="Vote Score")
    def vote_score(self, obj):
        return obj.vote_score

    @admin.display(description="Author")
    def reply_link(self, obj):
        url = reverse("admin:lncrawler_api_comment_change", args=[obj.id])
        return format_html('<a href="{}">{}</a>', url, obj.author_name)

    @admin.display(description="Message")
    def message_preview(self, obj):
        url = reverse("admin:lncrawler_api_comment_change", args=[obj.id])
        preview = truncate(obj.message, 50)
        return format_html('<a href="{}">{}</a>', url, preview)


@admin.register(Comment)
class CommentAdmin(admin.ModelAdmin):
    list_display = (
        "author_name",
        "target_display",
        "message_preview",
        "contains_spoiler",
        "created_at",
        "vote_score_display",
        "reply_count",
    )
    list_filter = ("contains_spoiler", "created_at")
    list_select_related = (
        "novel__canonical_source",
        "chapter__novel_from_source__novel",
    )
    search_fields = (
        "author_name",
        "message",
        "novel__canonical_source__title",
        "chapter__title",
    )
    readonly_fields = (
        "id",
        "created_at",
        "vote_score_display",
        "parent_comment",
        "target_link",
    )
    raw_id_fields = ("novel", "chapter", "parent")
    fieldsets = (
        (
            "Comment Information",
            {
                "fields": (
                    "id",
                    "author_name",
                    "target_link",
                    "parent_comment",
                    "contains_spoiler",
                    "created_at",
                )
            },
        ),
        ("Content", {"fields": ("message",)}),
        ("Votes", {"fields": ("upvotes", "downvotes", "vote_score_display")}),
        ("Source", {"fields": ("ip_address",)}),
    )
    inlines = [CommentReplyInline, CommentVoteInline]

    @admin.display(description="Message")
    def message_preview(self, obj):
        # Truncate long messages for display in the list
        return truncate(obj.message, 50)

    @admin.display(description="Vote Score")
    def vote_score_display(self, obj):
        return obj.vote_score

    def get_queryset(self, request):
        # Count replies in the list query instead of one query per row.
        return super().get_queryset(request).annotate(reply_total=Count("replies"))

    @admin.display(
        description="Replies",
        ordering="reply_total",
    )
    def reply_count(self, obj):
        return obj.reply_total

    @admin.display(description="Target")
    def target_display(self, obj):
        return comment_target(obj)

    @admin.display(description="Parent Comment")
    def parent_comment(self, obj):
        return parent_link(
            obj, "admin:lncrawler_api_comment_change", "Top-level comment"
        )

    @admin.display(description="Target")
    def target_link(self, obj):
        if obj.novel:
            url = reverse("admin:lncrawler_api_novel_change", args=[obj.novel.id])
            return format_html('<a href="{}">{}</a>', url, obj.novel)
        elif obj.chapter:
            url = reverse("admin:lncrawler_api_chapter_change", args=[obj.chapter.id])
            return format_html('<a href="{}">{}</a>', url, obj.chapter.display_title)
        return "Unknown"


@admin.register(CommentVote)
class CommentVoteAdmin(admin.ModelAdmin):
    list_display = ("comment_preview", "ip_address", "vote_type", "created_at")
    list_filter = ("vote_type", "created_at")
    search_fields = ("comment__message", "comment__author_name", "ip_address")
    readonly_fields = ("created_at", "updated_at", "comment_link")
    raw_id_fields = ("comment",)

    @admin.display(description="Comment")
    def comment_preview(self, obj) -> str:
        preview = truncate(obj.comment.message, 30)
        return f"{obj.comment.author_name}: {preview}"

    @admin.display(description="Comment")
    def comment_link(self, obj):
        url = reverse("admin:lncrawler_api_comment_change", args=[obj.comment.id])
        return format_html(
            '<a href="{}">{}</a>', url, f"Comment by {obj.comment.author_name}"
        )
