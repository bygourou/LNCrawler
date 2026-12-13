from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html

from lncrawler_api.admin._typed import TypedModelAdmin, TypedTabularInline
from lncrawler_api.admin.display import parent_link, truncate
from lncrawler_api.models.chat_models import ChatMessage


class ChatReplyInline(TypedTabularInline[ChatMessage, ChatMessage]):
    model = ChatMessage
    extra = 0
    fields = ("reply_link", "message_preview", "contains_spoiler", "created_at")
    readonly_fields = ("reply_link", "message_preview", "created_at")
    can_delete = True
    verbose_name = "Reply"
    verbose_name_plural = "Replies"
    fk_name = "parent"

    def reply_link(self, obj: ChatMessage) -> str:
        url = reverse("admin:lncrawler_api_chatmessage_change", args=[obj.id])
        return format_html('<a href="{}">{}</a>', url, obj.author_name)

    def message_preview(self, obj: ChatMessage) -> str:
        return truncate(obj.message, 50)


@admin.register(ChatMessage)
class ChatMessageAdmin(TypedModelAdmin[ChatMessage]):
    list_display = (
        "author_name",
        "message_preview",
        "contains_spoiler",
        "created_at",
        "user",
    )
    list_filter = ("contains_spoiler", "created_at")
    search_fields = ("author_name", "message")
    readonly_fields = ("id", "created_at", "parent_message")
    raw_id_fields = ("user", "parent")
    inlines = (ChatReplyInline,)

    @admin.display(description="Message")
    def message_preview(self, obj: ChatMessage) -> str:
        return truncate(obj.message, 60)

    @admin.display(description="Parent Message")
    def parent_message(self, obj: ChatMessage) -> str:
        return parent_link(
            obj, "admin:lncrawler_api_chatmessage_change", "Top-level message"
        )
