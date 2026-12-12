from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.utils.html import format_html

from ..models import Comment, Friendship, ProfilePinnedNovel, Review
from .display import comment_target, truncate

CustomUser = get_user_model()


# Inline for showing user comments
class UserCommentInline(admin.TabularInline):
    model = Comment
    extra = 0
    fields = (
        "admin_link",
        "target_display",
        "message_preview",
        "contains_spoiler",
        "created_at",
        "vote_score",
    )
    readonly_fields = (
        "admin_link",
        "target_display",
        "message_preview",
        "created_at",
        "vote_score",
    )
    can_delete = False
    max_num = 20
    ordering = ("-created_at",)

    @admin.display(description="Edit")
    def admin_link(self, obj):
        if obj.pk:
            url = f"/admin/lncrawler_api/comment/{obj.pk}/change/"
            return format_html('<a href="{}">{}</a>', url, f"Comment #{obj.pk}")
        return ""

    @admin.display(description="Target")
    def target_display(self, obj):
        return comment_target(obj)

    @admin.display(description="Message")
    def message_preview(self, obj):
        return truncate(obj.message, 30)

    @admin.display(description="Vote Score")
    def vote_score(self, obj):
        return obj.vote_score


# Inline for showing user reviews
class UserReviewInline(admin.TabularInline):
    model = Review
    extra = 0
    fields = (
        "admin_link",
        "novel",
        "content_preview",
        "created_at",
        "get_reaction_count",
    )
    readonly_fields = (
        "admin_link",
        "content_preview",
        "created_at",
        "get_reaction_count",
    )
    can_delete = False
    max_num = 5
    ordering = ("-created_at",)

    @admin.display(description="Edit")
    def admin_link(self, obj):
        if obj.pk:
            url = f"/admin/lncrawler_api/review/{obj.pk}/change/"
            return format_html('<a href="{}">{}</a>', url, f"Review #{obj.pk}")
        return ""

    @admin.display(description="Content")
    def content_preview(self, obj):
        return truncate(obj.content, 50)


# Extend the default User admin
@admin.register(CustomUser)
class CustomUserAdmin(UserAdmin):
    inlines = UserAdmin.inlines + (
        UserCommentInline,
        UserReviewInline,
    )


# Unregister the default User admin and register our custom one


@admin.register(Friendship)
class FriendshipAdmin(admin.ModelAdmin):
    list_display = ("requester", "addressee", "status", "created_at")
    list_filter = ("status",)
    search_fields = ("requester__username", "addressee__username")
    raw_id_fields = ("requester", "addressee")


@admin.register(ProfilePinnedNovel)
class ProfilePinnedNovelAdmin(admin.ModelAdmin):
    list_display = ("user", "novel", "position", "created_at")
    search_fields = ("user__username", "novel__canonical_source__title")
    raw_id_fields = ("user", "novel")
