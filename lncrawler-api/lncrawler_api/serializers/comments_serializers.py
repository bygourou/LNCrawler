from typing import Any, ClassVar, cast

from django.http import HttpRequest
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.utils.serializer_helpers import ReturnDict

from lncrawler_api.models.chapter_models import Chapter
from lncrawler_api.models.comments_models import Comment, CommentVote
from lncrawler_api.models.novels_models import Novel
from lncrawler_api.serializers.fields import AuthorResolutionSerializer
from lncrawler_api.serializers.mixins import ProfileFieldsMixin
from lncrawler_api.serializers.users_serializers import UserSerializer
from lncrawler_api.utils.authoring import MAX_MESSAGE_LENGTH
from lncrawler_api.utils.ip_utils import get_client_ip


def chapter_comment_context(request: HttpRequest, chapter: Chapter) -> dict[str, Any]:
    """Serializer context for the chapter comment profile, derived from a chapter."""
    source = chapter.novel_from_source
    return {
        "request": request,
        "chapter_display_title": chapter.display_title,
        "chapter_id": chapter.chapter_id,
        "source_name": source.external_source.source_name,
        "source_slug": source.source_slug,
    }


class AddCommentInputSerializer(AuthorResolutionSerializer):
    message = serializers.CharField(trim_whitespace=True, max_length=MAX_MESSAGE_LENGTH)
    contains_spoiler = serializers.BooleanField(required=False, default=False)
    author_name = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        trim_whitespace=True,
    )
    parent_id = serializers.UUIDField(required=False, allow_null=True)


class EditCommentInputSerializer(serializers.Serializer[Any]):
    message = serializers.CharField(trim_whitespace=True, max_length=MAX_MESSAGE_LENGTH)
    # No default: an absent flag keeps the comment's current value.
    contains_spoiler = serializers.BooleanField(required=False)


class VoteOnCommentInputSerializer(serializers.Serializer[Any]):
    vote_type = serializers.ChoiceField(choices=CommentVote.VOTE_CHOICES)


class CommentSerializer(ProfileFieldsMixin, serializers.ModelSerializer[Comment]):
    """Serializes a comment through one of several profiles.

    ``novel`` is the default comment thread; ``chapter`` adds the target
    labels carried in the serializer context; ``profile`` adds the target a
    comment was posted on (for the profile comments tab).
    """

    replies = serializers.SerializerMethodField()
    # A guest comment has no user: the API returns null.
    user = UserSerializer(read_only=True, allow_null=True, profile="compact")
    vote_score = serializers.IntegerField(read_only=True)
    upvotes = serializers.IntegerField(read_only=True)
    downvotes = serializers.IntegerField(read_only=True)
    user_vote = serializers.SerializerMethodField()
    type = serializers.SerializerMethodField()
    edited = serializers.BooleanField(read_only=True)
    chapter_display_title = serializers.SerializerMethodField()
    chapter_id = serializers.SerializerMethodField()
    source_name = serializers.SerializerMethodField()
    source_slug = serializers.SerializerMethodField()
    target_type = serializers.SerializerMethodField()
    target_title = serializers.SerializerMethodField()
    target_slug = serializers.SerializerMethodField()
    target_novel_slug = serializers.SerializerMethodField()
    target_source_slug = serializers.SerializerMethodField()
    target_chapter_number = serializers.SerializerMethodField()

    default_profile = "novel"
    _base_fields: ClassVar[list[str]] = [
        "id",
        "author_name",
        "message",
        "contains_spoiler",
        "created_at",
        "upvotes",
        "downvotes",
        "vote_score",
        "user",
        "replies",
        "user_vote",
    ]
    field_profiles: ClassVar[dict[str, list[str]]] = {
        "novel": _base_fields + ["type", "edited"],
        "chapter": _base_fields
        + [
            "type",
            "chapter_display_title",
            "chapter_id",
            "source_name",
            "source_slug",
            "edited",
        ],
        # Thread listings mix novel and chapter comments in one list, so the
        # chapter labels are derived per comment (null on a novel comment)
        # and ``type`` follows the comment's own target.
        "thread": _base_fields
        + [
            "type",
            "chapter_display_title",
            "chapter_id",
            "source_name",
            "source_slug",
            "edited",
        ],
        "profile": _base_fields
        + [
            "target_type",
            "target_title",
            "target_slug",
            "target_novel_slug",
            "target_source_slug",
            "target_chapter_number",
        ],
    }

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = Comment
        read_only_fields = ("id", "created_at", "upvotes", "downvotes", "vote_score")

    def get_replies(self, obj: Comment) -> list[ReturnDict[str, Any]]:
        # The thread views pass the whole reply tree as a prebuilt
        # ``comment_children`` map so the recursion never queries. Elsewhere
        # (single comment, profile tab) fall back to the related manager, which
        # is a no-op when the caller prefetched ``replies``.
        children = self.context.get("comment_children")
        if children is not None:
            replies = children.get(obj.id, [])
        else:
            replies = obj.replies.all()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        return [
            CommentSerializer(reply, context=self.context, profile=self.profile).data
            for reply in replies
        ]

    def get_user_vote(self, obj: Comment) -> str | None:
        # Batch path: the thread views precompute {comment_id: vote_type} for
        # the viewer in one query and drop it in the context.
        if "comment_user_votes" in self.context:
            return cast("str | None", self.context["comment_user_votes"].get(obj.id))
        request = self.context.get("request")
        if request:
            ip_address = get_client_ip(request)
            vote = CommentVote.objects.filter(
                comment=obj, ip_address=ip_address
            ).first()
            if vote:
                return vote.vote_type
        return None

    def get_type(self, obj: Comment) -> str | None:
        if self.profile == "thread":
            return "chapter" if obj.chapter_id else "novel"
        return self.profile

    def _own_chapter(self, obj: Comment) -> Chapter | None:
        # Chapter labels are carried in the context for a single chapter
        # comment; otherwise (thread listings) derive them off the comment's
        # own chapter, which the caller has select_related.
        chapter = obj.chapter
        return chapter if obj.chapter_id and chapter is not None else None

    def get_chapter_display_title(self, obj: Comment) -> str | None:
        if "chapter_display_title" in self.context:
            return cast("str | None", self.context.get("chapter_display_title"))
        chapter = self._own_chapter(obj)
        return chapter.display_title if chapter is not None else None

    def get_chapter_id(self, obj: Comment) -> int | None:
        if "chapter_id" in self.context:
            return cast("int | None", self.context.get("chapter_id"))
        chapter = self._own_chapter(obj)
        return chapter.chapter_id if chapter is not None else None

    def get_source_name(self, obj: Comment) -> str | None:
        if "source_name" in self.context:
            return cast("str | None", self.context.get("source_name"))
        chapter = self._own_chapter(obj)
        return (
            chapter.novel_from_source.external_source.source_name
            if chapter is not None
            else None
        )

    def get_source_slug(self, obj: Comment) -> str | None:
        if "source_slug" in self.context:
            return cast("str | None", self.context.get("source_slug"))
        chapter = self._own_chapter(obj)
        return chapter.novel_from_source.source_slug if chapter is not None else None

    def _target(self, obj: Comment) -> tuple[str | None, Novel | Chapter | None]:
        novel = obj.novel
        if obj.novel_id and novel is not None:
            return "novel", novel
        chapter = obj.chapter
        if obj.chapter_id and chapter is not None:
            return "chapter", chapter
        return None, None

    def get_target_type(self, obj: Comment) -> str | None:
        return self._target(obj)[0]

    def get_target_title(self, obj: Comment) -> str | None:
        _, target = self._target(obj)
        if target is None:
            return None
        if isinstance(target, Chapter):
            return target.display_title
        # Novels: like the novel cards, the source the viewer reads, else the novel's canonical
        # source (its canonical_source is prefetched by the profile comments view).
        histories = getattr(
            target, "viewer_histories", None
        )  # Novel branch: prefetched by the profile view
        if histories and histories[0].source.title:
            return cast(str, histories[0].source.title)
        return str(target)

    def get_target_slug(self, obj: Comment) -> str | None:
        _, target = self._target(obj)
        if isinstance(target, Novel):
            return target.slug
        return None

    def get_target_novel_slug(self, obj: Comment) -> str | None:
        _, target = self._target(obj)
        if isinstance(target, Novel):
            return target.slug
        if isinstance(target, Chapter):
            return target.novel_from_source.novel.slug
        return None

    def get_target_source_slug(self, obj: Comment) -> str | None:
        _, target = self._target(obj)
        if isinstance(target, Chapter):
            return target.novel_from_source.source_slug
        return None

    def get_target_chapter_number(self, obj: Comment) -> int | None:
        _, target = self._target(obj)
        if isinstance(target, Chapter):
            return target.chapter_id
        return None


# ``replies`` is recursive: the serializer cannot reference itself inside its
# own class body, so the schema field is attached once the class exists.
CommentSerializer.get_replies = extend_schema_field(CommentSerializer(many=True))(  # type: ignore[method-assign]  # the schema field can only reference the class once it exists
    CommentSerializer.get_replies
)
