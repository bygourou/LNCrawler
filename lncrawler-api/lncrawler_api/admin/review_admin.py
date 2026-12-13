from django.contrib import admin

from lncrawler_api.admin._typed import TypedModelAdmin
from lncrawler_api.models import Review, ReviewReaction


@admin.register(Review)
class ReviewAdmin(TypedModelAdmin[Review]):
    list_display = (
        "title",
        "novel",
        "user",
        "rating_display",
        "created_at",
        "reaction_count_display",
    )
    list_select_related = ("novel__canonical_source", "user")
    list_filter = ("rating", "created_at", "updated_at")
    search_fields = (
        "title",
        "novel__canonical_source__title",
        "user__username",
        "content",
    )
    readonly_fields = ("id", "created_at", "updated_at", "reaction_count_display")
    raw_id_fields = ("novel", "user")

    @admin.display(description="Rating")
    def rating_display(self, obj: Review) -> str:
        return "★" * obj.rating

    @admin.display(description="Reactions")
    def reaction_count_display(self, obj: Review) -> int:
        return int(obj.get_reaction_count)

    fieldsets = (
        (
            "Review Information",
            {"fields": (("id", "novel", "user"), ("title", "rating"), "content")},
        ),
        (
            "Metadata",
            {"fields": (("created_at", "updated_at"), "reaction_count_display")},
        ),
    )


@admin.register(ReviewReaction)
class ReviewReactionAdmin(TypedModelAdmin[ReviewReaction]):
    list_display = ("review", "user_or_ip", "reaction_display", "created_at")
    list_filter = ("reaction", "created_at")
    search_fields = (
        "review__title",
        "user__username",
        "ip_address",
        "review__novel__canonical_source__title",
    )
    readonly_fields = ("id", "created_at")
    raw_id_fields = ("review", "user")

    @admin.display(description="Reaction")
    def reaction_display(self, obj: ReviewReaction) -> str:
        return obj.get_reaction_display()

    @admin.display(description="User/IP")
    def user_or_ip(self, obj: ReviewReaction) -> str:
        return obj.user.username if obj.user else f"Anonymous ({obj.ip_address})"

    fieldsets = (
        (
            "Reaction Information",
            {
                "fields": (
                    ("id", "review"),
                    ("user", "ip_address"),
                    "reaction",
                    "created_at",
                )
            },
        ),
    )
