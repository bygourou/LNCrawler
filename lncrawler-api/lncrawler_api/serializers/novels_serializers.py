from typing import Any, ClassVar, cast

from django.core.cache import cache
from django.db.models import Prefetch, Q
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from lncrawler_api.languages import SHARED_CONSTANTS
from lncrawler_api.models import Novel, NovelBookmark, NovelFromSource, ReadingHistory
from lncrawler_api.serializers.fields import LanguagesField, RepeatedCharField
from lncrawler_api.serializers.mixins import ProfileFieldsMixin
from lncrawler_api.serializers.reading_history_serializers import (
    ReadingHistorySerializer,
)
from lncrawler_api.serializers.sources_serializers import NovelSourceSerializer
from lncrawler_api.utils import get_client_ip
from lncrawler_api.utils.query_helpers import (
    adult_allowed,
    exclude_adult,
    most_viewed_novel_ids,
    novel_queryset,
    rank_sources,
    reading_lists_queryset,
)


class NovelDetailQuerySerializer(serializers.Serializer[Any]):
    languages = LanguagesField()


class RateNovelInputSerializer(serializers.Serializer[Any]):
    rating = serializers.IntegerField(min_value=1, max_value=5)


class SearchNovelsQuerySerializer(serializers.Serializer[Any]):
    query = serializers.CharField(required=False, default="", allow_blank=True)
    tag = RepeatedCharField()
    exclude_tag = RepeatedCharField()
    author = RepeatedCharField()
    genre = RepeatedCharField()
    status = serializers.ChoiceField(
        choices=[value for value, _label in NovelFromSource.STATUS_CHOICES],
        required=False,
        default="",
        allow_blank=True,
    )
    languages = LanguagesField()
    language = LanguagesField()
    min_rating = serializers.FloatField(required=False, min_value=0, max_value=5)
    sort_by = serializers.ChoiceField(
        choices=SHARED_CONSTANTS["novel_sorts"], required=False, default="popularity"
    )
    sort_order = serializers.ChoiceField(choices=["asc", "desc"], required=False)
    adult = serializers.ChoiceField(choices=["hide", "show", "only"], required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        languages: list[str] = list(attrs.get("languages") or [])
        for code in attrs.get("language") or []:
            if code not in languages:
                languages.append(code)
        attrs["languages"] = languages
        if "sort_order" not in attrs:
            attrs["sort_order"] = (
                "desc" if attrs.get("sort_by", "popularity") == "popularity" else "asc"
            )
        if "adult" not in attrs:
            user = getattr(self.context.get("request"), "user", None)
            attrs["adult"] = "show" if adult_allowed(user) else "hide"
        return attrs


class SearchNovelsFiltersSerializer(serializers.Serializer[Any]):
    """The filter facets the search page offers, next to the search results."""

    statuses = serializers.ListField(child=serializers.CharField())


class SearchNovelsExtrasSerializer(serializers.Serializer[Any]):
    """Side data of a search page: the adult matches the hide filter dropped."""

    hidden_adult = serializers.IntegerField()
    filters = SearchNovelsFiltersSerializer()


class AutocompleteSuggestionQuerySerializer(serializers.Serializer[Any]):
    type = serializers.ChoiceField(choices=["tag", "genre", "author"])
    query = serializers.CharField(required=False, default="", allow_blank=True)
    limit = serializers.IntegerField(
        min_value=1, max_value=50, required=False, default=10
    )


class HomePageQuerySerializer(serializers.Serializer[Any]):
    languages = LanguagesField()


class RatingSummarySerializer(serializers.Serializer[Any]):
    """A novel's rating after the viewer rates it."""

    avg_rating = serializers.FloatField(allow_null=True)
    rating_count = serializers.IntegerField()
    user_rating = serializers.IntegerField()


class AutocompleteSuggestionSerializer(serializers.Serializer[Any]):
    """One autocomplete entry; ``alias`` is the matched name when it is an alias."""

    name = serializers.CharField()
    count = serializers.IntegerField()
    alias = serializers.CharField(required=False)


class HomePageSerializer(serializers.Serializer[Any]):
    """The home page sections, each serialized with its usual profile."""

    top_novels = serializers.SerializerMethodField()
    trending_novels = serializers.SerializerMethodField()
    top_rated_novels = serializers.SerializerMethodField()
    recently_added = serializers.SerializerMethodField()
    recently_updated = serializers.SerializerMethodField()
    recent_reviews = serializers.SerializerMethodField()
    recommended_novels = serializers.SerializerMethodField()

    def get_top_novels(self, obj: dict[str, Any]) -> Any:
        return NovelSerializer(obj["top_novels"], many=True, context=self.context).data

    def get_trending_novels(self, obj: dict[str, Any]) -> Any:
        return NovelSerializer(
            obj["trending_novels"], many=True, context=self.context
        ).data

    def get_top_rated_novels(self, obj: dict[str, Any]) -> Any:
        return NovelSerializer(
            obj["top_rated_novels"], many=True, context=self.context
        ).data

    def get_recently_added(self, obj: dict[str, Any]) -> Any:
        return NovelSerializer(
            obj["recently_added"], many=True, context=self.context
        ).data

    def get_recently_updated(self, obj: dict[str, Any]) -> Any:
        return NovelSourceSerializer(
            obj["recently_updated"],
            many=True,
            context=self.context,
            profile="card",
        ).data

    def get_recent_reviews(self, obj: dict[str, Any]) -> Any:
        # Local import: reviews -> users -> novels is a real import cycle.
        from lncrawler_api.serializers.reviews_serializers import ReviewSerializer

        return ReviewSerializer(
            obj["recent_reviews"], many=True, context=self.context, profile="card"
        ).data

    def get_recommended_novels(self, obj: dict[str, Any]) -> Any:
        return NovelSerializer(
            obj["recommended_novels"], many=True, context=self.context
        ).data


class NovelAggregatesMixin(ProfileFieldsMixin):
    """Computes the read-only counters shared by the novel profiles. They are
    read from the ``card_*`` annotations that ``novel_queryset`` puts on every
    queryset a novel payload is built from, so a novel rendered without them
    fails loudly instead of paying a query per row."""

    _context_sources_cache: dict[Any, list[NovelFromSource]]
    _history_cache: dict[Any, ReadingHistory | None]

    @property
    def source_profile(self) -> str:
        # Which NovelSourceSerializer profile the suggested/reading source uses.
        # detail = the source page is separate; nested sources only need the
        # lightweight summary; preview = thumbnail; library = the library card's
        # few columns; anything else = card.
        if self.profile == "detail":
            return "summary"
        if self.profile == "preview":
            return "preview"
        if self.profile == "library":
            return "library"
        return "card"

    def _context_sources(self, obj: Novel) -> list[NovelFromSource]:
        # Restrict to the languages the request was filtered by (when any) so
        # language badges and the suggested source agree with the filter; fall
        # back to all sources if none match. Memoized because the list serializer
        # instance is reused for every novel and reads this from suggested_source/languages.
        # (The view counters come from the card_* annotations, scoped to the same languages
        # but without the fall-back: callers only pass languages for lists already
        # filtered to novels with a matching source.)
        cache = getattr(self, "_context_sources_cache", None)
        if cache is None:
            cache = self._context_sources_cache = {}
        if obj.pk not in cache:
            sources = list(obj.sources.all())  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
            languages = self.context.get("languages") or []
            if languages:
                localized = [s for s in sources if s.language in languages]
                if localized:
                    sources = localized
            cache[obj.pk] = sources
        return cache[obj.pk]

    def _source_serializer(self, profile: str) -> NovelSourceSerializer:
        # Per-object state is keyed by obj.pk, so one serializer serves every novel.
        return self._child(NovelSourceSerializer, profile=profile)

    def _history_serializer(self) -> ReadingHistorySerializer:
        return self._child(
            ReadingHistorySerializer,
            profile="library" if self.profile == "library" else "detail",
        )

    @extend_schema_field(NovelSourceSerializer(profile="card"))
    def get_suggested_source(self, obj: Novel) -> dict[str, Any] | None:
        # The source a viewer opens: the best one in the languages the request was filtered by. When the
        # filter leaves no source of the novel, the canonical source (see services/novel_naming.py).
        # Sources come from the prefetch, so this costs no query per novel.
        sources = list(obj.sources.all())  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        languages = self.context.get("languages") or []
        localized = (
            [s for s in sources if s.language in languages] if languages else sources
        )
        if localized:
            suggested = rank_sources(localized, languages)
        else:
            suggested = next(
                (s for s in sources if s.pk == obj.canonical_source_id), None
            )
            if suggested is None:
                suggested = rank_sources(sources)
        if suggested is None:
            return None
        return self._source_serializer(self.source_profile).to_representation(suggested)

    def get_avg_rating(self, obj: Novel) -> float | None:
        # The average arrives as a SQL numeric, whose round() is half-even on the
        # decimal (2.45 -> 2.4); the float round matches the Python average it replaced.
        avg = cast(Any, obj).card_avg_rating
        return round(float(avg), 1) if avg is not None else None

    def get_rating_count(self, obj: Novel) -> int:
        return cast("int | None", cast(Any, obj).card_rating_count) or 0

    def get_total_views(self, obj: Novel) -> int:
        return cast("int | None", cast(Any, obj).card_total_views) or 0

    def get_weekly_views(self, obj: Novel) -> int:
        return cast("int | None", cast(Any, obj).card_weekly_views) or 0

    def get_is_bookmarked(self, obj: Novel) -> bool | None:
        if hasattr(obj, "user_bookmarks"):
            return bool(obj.user_bookmarks)
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            return NovelBookmark.objects.filter(novel=obj, user=request.user).exists()
        return None

    def _get_reading_history(self, obj: Novel) -> ReadingHistory | None:
        if hasattr(obj, "user_histories"):
            histories = cast(list[ReadingHistory], obj.user_histories)
            return histories[0] if histories else None
        # Library items never query progress themselves: without the prefetch there is none to show.
        if self.profile == "library":
            return None
        cache = getattr(self, "_history_cache", None)
        if cache is None:
            cache = self._history_cache = {}
        if obj.pk not in cache:
            request = self.context.get("request")
            history = None
            if request and request.user.is_authenticated:
                from lncrawler_api.utils.query_helpers import annotate_reading_history

                history = annotate_reading_history(
                    obj.reading_histories.select_related(  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
                        "source__latest_available_chapter",
                        "source__external_source",
                        "current_chapter",
                    ).filter(user=request.user)
                ).first()
            cache[obj.pk] = history
        return cache[obj.pk]

    @extend_schema_field(ReadingHistorySerializer(profile="detail"))
    def get_reading_history(self, obj: Novel) -> dict[str, Any] | None:
        history = self._get_reading_history(obj)
        if not history or not history.current_chapter:
            return None
        return self._history_serializer().to_representation(history)

    def _source_by_pk(self, obj: Novel, pk: int) -> NovelFromSource | None:
        # The reader's source is already in the prefetched ``sources`` list
        # (with authors/tags warm), unlike ``history.source`` whose M2M would
        # fire two queries per novel.
        for source in obj.sources.all():  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
            if source.pk == pk:
                return source
        return None

    @extend_schema_field(NovelSourceSerializer(profile="card"))
    def get_reading_source(self, obj: Novel) -> dict[str, Any] | None:
        history = self._get_reading_history(obj)
        if history and history.source:
            source = self._source_by_pk(obj, history.source_id) or history.source
            return self._source_serializer(self.source_profile).to_representation(
                source
            )
        return None


class NovelSerializer(
    NovelAggregatesMixin, ProfileFieldsMixin, serializers.ModelSerializer[Novel]
):
    """Serializes a novel through one of three profiles.

    ``card`` is the lightweight card (default), ``detail`` adds the nested
    sources / viewer rating / similar novels / reading lists, and ``library``
    is the bookmark row a library item shows: the bookmark's folder, note and
    rating plus the progress the viewer may see. Only the fields a profile
    emits are built, so detail-only work never runs for card rows.
    """

    sources = serializers.SerializerMethodField()
    avg_rating = serializers.SerializerMethodField()
    rating_count = serializers.SerializerMethodField()
    user_rating = serializers.SerializerMethodField()
    total_views = serializers.SerializerMethodField()
    weekly_views = serializers.SerializerMethodField()
    suggested_source = serializers.SerializerMethodField(allow_null=True)
    languages = serializers.SerializerMethodField()
    is_adult = serializers.SerializerMethodField()
    is_bookmarked = serializers.SerializerMethodField()
    reading_history = serializers.SerializerMethodField(allow_null=True)
    reading_source = serializers.SerializerMethodField(allow_null=True)
    similar_novels = serializers.SerializerMethodField()
    reading_lists = serializers.SerializerMethodField()
    bookmark_id = serializers.SerializerMethodField()
    note = serializers.SerializerMethodField()
    folder = serializers.SerializerMethodField()
    folder_name = serializers.SerializerMethodField()

    default_profile = "card"
    field_profiles: ClassVar[dict[str, list[str]]] = {
        "card": [
            "id",
            "slug",
            "avg_rating",
            "rating_count",
            "total_views",
            "weekly_views",
            "suggested_source",
            "languages",
            "is_adult",
            "is_bookmarked",
            "comment_count",
            "reading_history",
            "reading_source",
            "is_dmca",
            "created_at",
        ],
        "detail": [
            "id",
            "slug",
            "sources",
            "avg_rating",
            "rating_count",
            "user_rating",
            "total_views",
            "weekly_views",
            "suggested_source",
            "is_adult",
            "is_bookmarked",
            "comment_count",
            "reading_history",
            "reading_source",
            "similar_novels",
            "reading_lists",
            "is_dmca",
        ],
        "library": [
            "id",
            "slug",
            "is_adult",
            "is_dmca",
            "is_bookmarked",
            "bookmark_id",
            "note",
            "folder",
            "folder_name",
            "user_rating",
            "suggested_source",
            "reading_source",
            "reading_history",
        ],
        # Cover thumbnail for reading-list cards (first_item): only what the
        # card renders, so a list page doesn't serialize a full card per list.
        "preview": ["id", "suggested_source", "is_adult"],
    }

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = Novel

    def get_languages(self, obj: Novel) -> list[str]:
        """Returns a list of languages for the sources of the novel."""
        languages = {
            source.language for source in self._context_sources(obj) if source.language
        }
        return list(languages)

    def get_is_adult(self, obj: Novel) -> bool:
        return obj.is_adult

    @extend_schema_field(NovelSourceSerializer(many=True, profile="summary"))
    def get_sources(self, obj: Novel) -> Any:
        return NovelSourceSerializer(
            obj.sources.all(),  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
            many=True,
            context=self.context,
            profile="summary",
        ).data

    def get_user_rating(self, obj: Novel) -> int | None:
        # Library = the bookmark owner's star rating (already attached by the
        # view; no query). Detail = the requesting viewer's own rating.
        if self.profile == "library":
            if not self.context.get("show_ratings", True):
                return None
            bookmark = self._bookmark(obj)
            return (
                cast("int | None", getattr(bookmark, "owner_rating", None))
                if bookmark
                else None
            )

        request = self.context.get("request")
        if not request:
            return None

        if request.user.is_authenticated:
            rating = obj.ratings.filter(user=request.user).first()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        else:
            client_ip = get_client_ip(request)
            if not client_ip:
                return None
            rating = obj.ratings.filter(user__isnull=True, ip_address=client_ip).first()  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        return rating.rating if rating else None

    def get_similar_novels(self, obj: Novel) -> list[dict[str, Any]]:
        # Up to 12 similar novels. Evaluated as a list so len() is the row count: a sliced queryset's
        # count() is capped at the slice.
        # Pass the requesting user so bookmark/history lookups are prefetched
        # instead of firing a query per similar novel.
        user = getattr(self.context.get("request"), "user", None)
        languages = self.context.get("languages")
        similar_qs = obj.similar_to.filter(  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
            to_novel__is_dmca=False,
            similarity__gt=0,
        )
        if languages:
            similar_qs = similar_qs.filter(
                to_novel__in=NovelFromSource.objects.filter(
                    language__in=languages
                ).values("novel")
            )
        similar_qs = exclude_adult(similar_qs, user, "to_novel__")
        similar_novels: list[Any] = list(
            similar_qs.prefetch_related(
                Prefetch(
                    "to_novel",
                    queryset=novel_queryset(user=user, languages=languages),
                )
            ).order_by("-similarity")[:12]
        )

        # If we don't have enough similar novels, top up with most viewed novels
        if len(similar_novels) < 12:
            existing_ids = [item.to_novel_id for item in similar_novels]
            needed_count = 12 - len(existing_ids)

            # Most-viewed novel ids, cached briefly: ordering every novel on each
            # detail page scales with the catalogue size. Reads the indexed
            # rank_total_views projection (refreshed by the scheduler).
            most_viewed_key = f"similar:most_viewed:v4:{','.join(sorted(languages or []))}:{int(adult_allowed(user))}"
            most_viewed_ids = cache.get(most_viewed_key)
            if most_viewed_ids is None:
                candidates = None
                if languages:
                    candidates = Novel.objects.filter(
                        pk__in=NovelFromSource.objects.filter(
                            language__in=languages
                        ).values("novel")
                    )
                most_viewed_ids = most_viewed_novel_ids(user, 40, novels=candidates)
                cache.set(most_viewed_key, most_viewed_ids, 600)

            # Pick the most viewed novels not already in our list, keeping the cached order
            excluded_ids = set(existing_ids) | {obj.id}
            picked_ids = [pk for pk in most_viewed_ids if pk not in excluded_ids][
                :needed_count
            ]
            fetched = {
                novel.pk: novel
                for novel in novel_queryset(
                    exclude_adult(Novel.objects.filter(pk__in=picked_ids), user),
                    user,
                    languages=languages,
                )
            }
            most_viewed = [fetched[pk] for pk in picked_ids if pk in fetched]

            # Combine the results
            for novel in most_viewed:
                similar_novels.append({"to_novel": novel, "similarity": 0.0})

        # Serialize the novels, each with its similarity score.
        result: list[dict[str, Any]] = []
        for item in similar_novels:
            if hasattr(item, "to_novel"):
                # Regular NovelSimilarity object
                novel, similarity = item.to_novel, item.similarity
            else:
                # Dictionary from most viewed novels
                novel, similarity = item["to_novel"], item["similarity"]
            result.append(
                SimilarNovelSerializer(
                    novel,
                    context={**self.context, "similarity": similarity},
                ).data
            )

        return result

    def get_reading_lists(self, obj: Novel) -> Any:
        from lncrawler_api.serializers.reading_lists_serializers import (
            ReadingListSerializer,
        )

        # Only expose public lists, plus private ones the caller owns or helps on.
        request = self.context.get("request")
        user = getattr(request, "user", None)
        visibility = Q(is_public=True)
        if user is not None and user.is_authenticated:
            visibility |= Q(user=user) | Q(collaborators__user=user)

        reading_lists = obj.in_reading_lists.values_list("reading_list", flat=True)  # ty: ignore[missing-attribute] -- reverse-FK manager provided by the related_name; ty has no Django plugin
        # Reuse the reading-lists queryset so each list's items (and their
        # nested novels) are prefetched instead of firing per-list/per-item.
        # The card only renders the preview profile of each item, so full=False.
        lists = (
            reading_lists_queryset(user, full=False)
            .filter(id__in=reading_lists)
            .filter(visibility)
            .distinct()
        )

        return ReadingListSerializer(lists, many=True, context=self.context).data

    def _bookmark(self, obj: Novel) -> NovelBookmark | None:
        # Set by the library view; absent everywhere else.
        return cast("NovelBookmark | None", getattr(obj, "library_bookmark", None))

    def get_bookmark_id(self, obj: Novel) -> str | None:
        bookmark = self._bookmark(obj)
        return str(bookmark.id) if bookmark else None

    def get_note(self, obj: Novel) -> str | None:
        if not self.context.get("show_notes", True):
            return None
        bookmark = self._bookmark(obj)
        return bookmark.note if bookmark else None

    def get_folder(self, obj: Novel) -> str | None:
        bookmark = self._bookmark(obj)
        return str(bookmark.folder_id) if bookmark and bookmark.folder_id else None

    def get_folder_name(self, obj: Novel) -> str | None:
        bookmark = self._bookmark(obj)
        if bookmark is None or not bookmark.folder_id:
            return None
        folder = bookmark.folder
        return folder.name if folder is not None else None


class SimilarNovelSerializer(NovelSerializer):
    """A novel card carrying its similarity to the novel it was picked for.

    The score is not on the novel: the caller passes it in the context as
    ``similarity``.
    """

    similarity = serializers.SerializerMethodField()

    field_profiles: ClassVar[dict[str, list[str]]] = {
        **NovelSerializer.field_profiles,
        "card": [*NovelSerializer.field_profiles["card"], "similarity"],
    }

    def get_similarity(self, obj: Novel) -> float:
        return float(self.context.get("similarity") or 0.0)


def _attach_lazy_schema_fields() -> None:
    # Schema fields referencing classes defined below this module's own
    # classes: attached once every class exists. (Reading lists and reviews
    # cannot be attached here: their modules import this one, directly or
    # through users_serializers, so importing them at module load can hit a
    # partially initialized module depending on the entry point. The views
    # module attaches those two once every serializer module has loaded.)
    from lncrawler_api.serializers.sources_serializers import (
        SourceDetailSerializer,
    )

    NovelSerializer.get_similar_novels = extend_schema_field(  # type: ignore[method-assign]  # the schema field can only reference the class once it exists
        SimilarNovelSerializer(many=True)
    )(NovelSerializer.get_similar_novels)
    HomePageSerializer.get_top_novels = extend_schema_field(  # type: ignore[method-assign]  # NovelSerializer is defined below HomePageSerializer
        NovelSerializer(many=True)
    )(HomePageSerializer.get_top_novels)
    HomePageSerializer.get_trending_novels = extend_schema_field(  # type: ignore[method-assign]  # NovelSerializer is defined below HomePageSerializer
        NovelSerializer(many=True)
    )(HomePageSerializer.get_trending_novels)
    HomePageSerializer.get_top_rated_novels = extend_schema_field(  # type: ignore[method-assign]  # NovelSerializer is defined below HomePageSerializer
        NovelSerializer(many=True)
    )(HomePageSerializer.get_top_rated_novels)
    HomePageSerializer.get_recently_added = extend_schema_field(  # type: ignore[method-assign]  # NovelSerializer is defined below HomePageSerializer
        NovelSerializer(many=True)
    )(HomePageSerializer.get_recently_added)
    HomePageSerializer.get_recommended_novels = extend_schema_field(  # type: ignore[method-assign]  # NovelSerializer is defined below HomePageSerializer
        NovelSerializer(many=True)
    )(HomePageSerializer.get_recommended_novels)
    HomePageSerializer.get_recently_updated = extend_schema_field(  # type: ignore[method-assign]  # NovelSourceSerializer is defined below HomePageSerializer
        NovelSourceSerializer(many=True)
    )(HomePageSerializer.get_recently_updated)
    SourceDetailSerializer.get_novel = extend_schema_field(  # type: ignore[method-assign]  # sources_serializers imports NovelSerializer lazily
        NovelSerializer(profile="detail")
    )(SourceDetailSerializer.get_novel)


_attach_lazy_schema_fields()
