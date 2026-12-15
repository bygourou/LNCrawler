"""Tests for the batched Author/Tag lookups and the split source reload.

``find_many``/``resolve_many`` must answer exactly as calling ``find``/``resolve``
per name does (visible-before-blocked ordering, alias following, one creation
per normalized key); ``_reload_sources`` must refresh the caller's objects in
place from one read.
"""

from django.test import TestCase

from lncrawler_api.models import (
    Author,
    AuthorAlias,
    Candidate,
    Chapter,
    NovelFromSource,
    Tag,
    TagAlias,
)
from lncrawler_api.services.llm_tasks import _pair_authors_batch
from lncrawler_api.services.split_service import _reload_sources
from lncrawler_api.tests.helpers import bare_novel, make_source
from lncrawler_api.utils.crawler_path import ensure_crawler_on_path

ensure_crawler_on_path()


class AuthorBulkTests(TestCase):
    def test_visible_author_wins_over_a_blocked_duplicate(self) -> None:
        blocked = Author.all_objects.create(name="Same Name", is_blocked=True)
        visible = Author.objects.create(name="same  name")
        self.assertLess(blocked.pk, visible.pk)  # ordering, not pk, decides

        found = Author.find_many(["SAME NAME", "same name"])
        self.assertEqual(found, [visible, visible])
        self.assertEqual(Author.find_many(["Same Name"]), [Author.find("Same Name")])

    def test_blocked_only_resolves_to_none_and_creates_nothing(self) -> None:
        Author.all_objects.create(name="Blocked Name", is_blocked=True)
        before = Author.all_objects.count()

        self.assertEqual(Author.find_many(["blocked name"]), [None])
        self.assertEqual(Author.resolve_many(["Blocked Name", ""]), [None, None])
        self.assertEqual(Author.all_objects.count(), before)

    def test_alias_is_followed(self) -> None:
        author = Author.objects.create(name="Canonical")
        AuthorAlias.objects.create(name="Old Name", author=author)

        self.assertEqual(Author.find_many(["old name"]), [author])
        self.assertEqual(Author.resolve_many(["Old Name"]), [author])

    def test_direct_match_wins_over_alias_of_another_author(self) -> None:
        direct = Author.objects.create(name="Shared Name")
        other = Author.objects.create(name="Canonical Other")
        AuthorAlias.objects.create(name="shared name", author=other)

        self.assertEqual(Author.find_many(["Shared Name"]), [direct])
        self.assertEqual(
            Author.find_many(["Shared Name"]), [Author.find("Shared Name")]
        )
        self.assertEqual(Author.resolve_many(["shared name"]), [direct])
        self.assertEqual(
            Author.resolve_many(["shared name"]), [Author.resolve("shared name")]
        )
        self.assertEqual(Author.objects.count(), 2)  # nothing created

    def test_blocked_direct_match_beats_visible_alias(self) -> None:
        # _find_any short-circuits on the direct (blocked) row: the alias is
        # never consulted, so the name resolves to None rather than the
        # visible author the alias points at.
        Author.all_objects.create(name="Blocked Shared", is_blocked=True)
        visible = Author.objects.create(name="Visible Canonical")
        AuthorAlias.objects.create(name="blocked shared", author=visible)
        before = Author.all_objects.count()

        self.assertEqual(Author.find_many(["Blocked Shared"]), [None])
        self.assertEqual(
            Author.find_many(["Blocked Shared"]), [Author.find("Blocked Shared")]
        )
        self.assertEqual(Author.resolve_many(["blocked shared"]), [None])
        self.assertEqual(
            Author.resolve_many(["blocked shared"]), [Author.resolve("blocked shared")]
        )
        self.assertEqual(Author.all_objects.count(), before)

    def test_resolve_many_creates_once_per_normalized_key(self) -> None:
        resolved = Author.resolve_many(
            ["New Author", "new  author", "Other Author", "NEW AUTHOR"]
        )
        created = resolved[0]
        other = resolved[2]

        self.assertIsNotNone(created)
        self.assertIsNotNone(other)
        assert created is not None and other is not None
        self.assertEqual(resolved[0], resolved[1])
        self.assertEqual(resolved[0], resolved[3])
        self.assertEqual(created.name, "New Author")  # first spelling wins
        self.assertNotEqual(created.pk, other.pk)
        self.assertEqual(Author.objects.count(), 2)


class TagBulkTests(TestCase):
    def test_find_many_folds_variants_and_follows_aliases(self) -> None:
        tag = Tag.objects.create(name="Action")
        TagAlias.objects.create(name="Old Action", tag=tag)

        self.assertEqual(
            Tag.find_many(["action", "ACTION", "old action", "missing"]),
            [tag, tag, tag, None],
        )

    def test_direct_match_wins_over_alias_of_another_tag(self) -> None:
        direct = Tag.objects.create(name="Shared Tag")
        other = Tag.objects.create(name="Canonical Other")
        TagAlias.objects.create(name="shared tag", tag=other)

        self.assertEqual(Tag.find_many(["Shared Tag"]), [direct])
        self.assertEqual(Tag.find_many(["Shared Tag"]), [Tag.find("Shared Tag")])
        self.assertEqual(Tag.resolve_many(["shared tag"]), [direct])
        self.assertEqual(Tag.resolve_many(["shared tag"]), [Tag.resolve("shared tag")])
        self.assertEqual(Tag.objects.count(), 2)  # nothing created

    def test_resolve_many_creates_once_per_normalized_key(self) -> None:
        resolved = Tag.resolve_many(["Fresh Tag", "fresh tags", "Other"])

        self.assertEqual(resolved[0], resolved[1])
        self.assertEqual(resolved[0].name, "Fresh Tag")  # first spelling wins
        self.assertNotEqual(resolved[0].pk, resolved[2].pk)
        self.assertEqual(Tag.objects.count(), 2)


class ReloadSourcesTests(TestCase):
    def test_reload_updates_the_callers_objects_in_place(self) -> None:
        novel = bare_novel("reload")
        first = make_source(novel, title="First")
        second = make_source(novel, title="Second")
        stale = list(NovelFromSource.objects.filter(novel=novel).order_by("pk"))
        self.assertEqual([s.pk for s in stale], [first.pk, second.pk])
        NovelFromSource.objects.filter(pk=first.pk).update(title="Changed")
        NovelFromSource.objects.filter(pk=second.pk).delete()

        result = _reload_sources(stale)

        self.assertIs(result[0], stale[0])
        self.assertIs(result[1], stale[1])
        self.assertEqual(result[0].title, "Changed")
        self.assertEqual(result[1].title, "Second")  # gone: left as it was
        self.assertEqual(result[0].novel.pk, novel.pk)  # FK caches repopulated

    def test_reload_populates_deferred_fields(self) -> None:
        novel = bare_novel("reload-deferred")
        row = make_source(novel, title="First", synopsis="Old synopsis")
        deferred = NovelFromSource.objects.only("title").get(pk=row.pk)
        self.assertIn("synopsis", deferred.get_deferred_fields())
        NovelFromSource.objects.filter(pk=row.pk).update(
            title="Changed", synopsis="New synopsis"
        )

        result = _reload_sources([deferred])

        self.assertIs(result[0], deferred)
        self.assertEqual(result[0].title, "Changed")
        self.assertEqual(result[0].synopsis, "New synopsis")
        self.assertNotIn("synopsis", result[0].get_deferred_fields())

    def test_reload_picks_up_an_fk_retargeted_in_the_database(self) -> None:
        novel = bare_novel("reload-fk-old")
        other_novel = bare_novel("reload-fk-new")
        row = make_source(novel, title="Moving")
        stale = NovelFromSource.objects.select_related("novel").get(pk=row.pk)
        self.assertEqual(stale.novel.pk, novel.pk)  # old novel cached
        NovelFromSource.objects.filter(pk=row.pk).update(novel=other_novel)

        result = _reload_sources([stale])

        self.assertEqual(result[0].novel_id, other_novel.pk)
        self.assertEqual(result[0].novel.pk, other_novel.pk)  # no stale cached FK

    def test_reload_clears_stale_prefetched_m2m_and_reverse_caches(self) -> None:
        novel = bare_novel("reload-stale-caches")
        row = make_source(novel, title="Stale")
        old_tag = Tag.objects.create(name="Old Tag")
        new_tag = Tag.objects.create(name="New Tag")
        author = Author.objects.create(name="Stale Author")
        row.tags.add(old_tag)
        row.authors.add(author)
        Chapter.objects.create(
            novel_from_source=row,
            chapter_id=1,
            url="https://example.test/1",
            title="Old Chapter",
        )
        prefetched = NovelFromSource.objects.prefetch_related(
            "tags", "authors", "chapters"
        ).get(pk=row.pk)
        self.assertEqual(list(prefetched.tags.all()), [old_tag])
        self.assertEqual(list(prefetched.authors.all()), [author])
        self.assertEqual(
            [chapter.title for chapter in prefetched.chapters.all()],  # ty: ignore[missing-attribute]  # reverse FK relation (django-stubs knows it; ty has no Django plugin)
            ["Old Chapter"],
        )
        # Mutate the relations in the database behind this instance's back.
        other = NovelFromSource.objects.get(pk=row.pk)
        other.tags.set([new_tag])
        other.authors.clear()
        Chapter.objects.create(
            novel_from_source=row,
            chapter_id=2,
            url="https://example.test/2",
            title="New Chapter",
        )

        result = _reload_sources([prefetched])

        self.assertEqual(list(result[0].tags.all()), [new_tag])
        self.assertEqual(list(result[0].authors.all()), [])
        self.assertEqual(
            [chapter.title for chapter in result[0].chapters.all()],  # ty: ignore[missing-attribute]  # reverse FK relation (django-stubs knows it; ty has no Django plugin)
            ["Old Chapter", "New Chapter"],
        )


class PairAuthorsBatchTests(TestCase):
    def test_pairs_grouped_in_pk_order_with_aliases_prefetched(self) -> None:
        first = Author.objects.create(name="First Author")
        second = Author.objects.create(name="Second Author")
        third = Author.objects.create(name="Third Author")
        AuthorAlias.objects.create(name="First Alias", author=first)

        def candidate(signature: str, ids: list[int]) -> Candidate:
            return Candidate.objects.create(
                kind=Candidate.KIND_AUTHOR_MERGE,
                signature=signature,
                target_ids=ids,
                target_names=[],
            )

        batch = [
            candidate("pair-a", [second.pk, first.pk]),
            candidate("pair-b", [third.pk, second.pk]),
            candidate("pair-gone", [first.pk, 999999]),
        ]
        pairs = _pair_authors_batch(batch)

        self.assertEqual(
            [[author.pk for author in pair] for pair in pairs],
            [[first.pk, second.pk], [second.pk, third.pk], [first.pk]],
        )
        self.assertIs(pairs[0][1], pairs[1][0])  # shared author read once
        aliases = pairs[0][0].aliases.all()  # ty: ignore[missing-attribute]  # reverse FK relation (django-stubs knows it; ty has no Django plugin)
        self.assertEqual([alias.name for alias in aliases], ["First Alias"])
