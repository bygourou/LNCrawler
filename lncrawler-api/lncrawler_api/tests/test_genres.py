"""Tests for the genre vote (refresh_name_counts) and genre links in tag merges."""

import itertools
from collections.abc import Iterable

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from lncrawler_api.admin.source_admin import TagAdmin
from lncrawler_api.models import ExternalSource, NovelFromSource, Tag
from lncrawler_api.services.merge_service import fold_tag, undo_tag_entry
from lncrawler_api.services.novel_rankings import refresh_name_counts
from lncrawler_api.tests.helpers import bare_novel


class GenreVoteTestCase(TestCase):
    def setUp(self) -> None:
        self.counter = itertools.count(1)
        self.fantasy = Tag.objects.create(name="Fantasy")
        self.drama = Tag.objects.create(name="Drama")
        self.western = Tag.objects.create(name="Western")
        self.plain = Tag.objects.create(name="Plain")

    def _source(
        self,
        site_name: str,
        genres: Iterable[Tag] = (),
        tag_only: Iterable[Tag] = (),
        plain: bool = True,
    ) -> NovelFromSource:
        """One novel/source on a new site named ``site_name``.

        ``genres`` are linked as both tag and genre (genres ⊆ tags);
        ``tag_only`` are linked only as tags. ``plain`` adds a tag-only
        Plain link, which alone makes the site a voter when it also has a
        genre link.
        """
        n = next(self.counter)
        external = ExternalSource.objects.create(source_name=site_name)
        novel = bare_novel(f"g{n}", f"g{n}")
        source = NovelFromSource.objects.create(
            novel=novel,
            external_source=external,
            title=f"N{n}",
            source_url=f"http://{site_name}/{n}",
        )
        tags = set(genres) | set(tag_only)
        if plain:
            tags.add(self.plain)
        source.tags.add(*tags)
        source.genres.add(*genres)
        return source

    def _votes(self, tag: Tag) -> tuple[int, int, bool]:
        tag.refresh_from_db()
        return tag.genre_sites, tag.tag_sites, tag.is_genre


class GenreVoteTests(GenreVoteTestCase):
    def test_single_box_sites_do_not_vote(self) -> None:
        # Only-genres site: every tag link is also a genre link.
        self._source("only-genres", genres=[self.fantasy], plain=False)
        self._source("only-genres-2", genres=[self.fantasy], plain=False)
        self._source("only-genres-3", genres=[self.fantasy], plain=False)
        # Only-tags site: no genre link at all.
        self._source("only-tags", genres=[], tag_only=[self.fantasy])
        self._source("only-tags-2", genres=[], tag_only=[self.fantasy])
        self._source("only-tags-3", genres=[], tag_only=[self.fantasy])
        # One real voter, for contrast.
        self._source("voter", genres=[self.fantasy])

        refresh_name_counts()

        # Only the voter counts, despite three only-genre and three only-tag sites.
        self.assertEqual(self._votes(self.fantasy), (1, 0, False))

    def test_site_with_genre_on_one_novel_and_same_tag_only_on_another_does_not_vote(
        self,
    ) -> None:
        # Diverging case: Fantasy is a genre on src1 and tag-only on src2 of
        # the same site, with no other tags. Site-wide Fantasy is a genre
        # link, so the site has no tag link that is not a genre link and
        # must not vote, even though src2 alone looks two-box.
        diverging = ExternalSource.objects.create(source_name="diverging")
        for genres in ([self.fantasy], []):
            n = next(self.counter)
            novel = bare_novel(f"g{n}", f"g{n}")
            source = NovelFromSource.objects.create(
                novel=novel,
                external_source=diverging,
                title=f"N{n}",
                source_url=f"http://diverging/{n}",
            )
            source.tags.add(self.fantasy)
            source.genres.add(*genres)

        # One honest two-box voter, for contrast.
        self._source("honest-voter", genres=[self.fantasy])

        refresh_name_counts()

        # Only the honest voter counts: the diverging site adds no genre vote.
        self.assertEqual(self._votes(self.fantasy), (1, 0, False))

    def test_counting_is_per_site_not_per_novel(self) -> None:
        external = ExternalSource.objects.create(source_name="big-site")
        for i in range(50):
            n = next(self.counter)
            novel = bare_novel(f"g{n}", f"g{n}")
            source = NovelFromSource.objects.create(
                novel=novel,
                external_source=external,
                title=f"N{n}",
                source_url=f"http://big/{n}",
            )
            source.tags.add(self.fantasy, self.plain)
            source.genres.add(self.fantasy)

        refresh_name_counts()

        self.assertEqual(self._votes(self.fantasy), (1, 0, False))
        # Plain is linked only as a tag on that one voting site.
        self.assertEqual(self._votes(self.plain), (0, 1, False))

    def test_site_linking_a_tag_both_ways_counts_it_as_genre_only(self) -> None:
        # One voting site: Fantasy as genre on one novel, only as tag on another.
        external = ExternalSource.objects.create(source_name="both-ways")
        for i, (genres, tag_only) in enumerate(
            [([self.fantasy], []), ([self.drama], [self.fantasy])]
        ):
            n = next(self.counter)
            novel = bare_novel(f"g{n}", f"g{n}")
            source = NovelFromSource.objects.create(
                novel=novel,
                external_source=external,
                title=f"N{n}",
                source_url=f"http://both/{n}",
            )
            source.tags.add(self.plain, *genres, *tag_only)
            source.genres.add(*genres)

        refresh_name_counts()

        self.assertEqual(self._votes(self.fantasy), (1, 0, False))

    def test_threshold_boundaries(self) -> None:
        # Fantasy: genre on 3 voting sites, tag-only on 2 -> 3 >= 3 and 3 > 2.
        self._source("fv1", genres=[self.fantasy, self.western])
        self._source("fv2", genres=[self.fantasy, self.western])
        self._source("fv3", genres=[self.fantasy])
        self._source("ft1", genres=[self.drama], tag_only=[self.fantasy])
        self._source("ft2", genres=[self.drama], tag_only=[self.fantasy])

        refresh_name_counts()

        self.assertEqual(self._votes(self.fantasy), (3, 2, True))
        # Western: genre on exactly 2 voting sites, tag-only nowhere -> below the minimum.
        self.assertEqual(self._votes(self.western), (2, 0, False))

        # A third tag-only vote ties it: strict > fails.
        self._source("ft3", genres=[self.drama], tag_only=[self.fantasy])
        refresh_name_counts()

        self.assertEqual(self._votes(self.fantasy), (3, 3, False))

    def test_dropping_below_threshold_flips_is_genre_back(self) -> None:
        sources = [self._source(f"dv{i}", genres=[self.fantasy]) for i in range(3)]
        solo = Tag.objects.create(name="SoloTag")
        self._source("solo-site", genres=[], tag_only=[solo])
        # Stale values on a tag no voting site links: the refresh must reset them.
        Tag.objects.filter(pk=solo.pk).update(genre_sites=5, tag_sites=4, is_genre=True)

        refresh_name_counts()
        self.assertEqual(self._votes(self.fantasy), (3, 0, True))
        self.assertEqual(self._votes(solo), (0, 0, False))

        # Removing one site's genre link leaves it a non-voter (Plain is its only tag link).
        sources[0].genres.remove(self.fantasy)
        refresh_name_counts()

        self.assertEqual(self._votes(self.fantasy), (2, 0, False))

    def test_second_refresh_updates_no_rows_once_settled(self) -> None:
        for i in range(3):
            self._source(f"settled{i}", genres=[self.fantasy])

        refresh_name_counts()
        self.assertEqual(self._votes(self.fantasy), (3, 0, True))

        # The IS DISTINCT FROM guard: nothing changed, so no rows are written.
        self.assertEqual(refresh_name_counts(), 0)


class GenreTagMergeTests(TestCase):
    def setUp(self) -> None:
        self.novel = bare_novel("n", "n")
        self.external = ExternalSource.objects.create(source_name="s")
        self.target = Tag.objects.create(name="SciFi")
        self.source_tag = Tag.objects.create(name="Sci-fi")
        # Same NovelFromSource carries both spellings as genres (and as tags).
        self.both = self._source("http://s/1")
        self.both.tags.add(self.source_tag, self.target)
        self.both.genres.add(self.source_tag, self.target)
        # A second source carries only the source spelling.
        self.only_source = self._source("http://s/2")
        self.only_source.tags.add(self.source_tag)
        self.only_source.genres.add(self.source_tag)

    def _source(self, url: str) -> NovelFromSource:
        return NovelFromSource.objects.create(
            novel=self.novel, external_source=self.external, title="N", source_url=url
        )

    def test_fold_moves_genre_links_once_and_undo_restores_them(self) -> None:
        entry = fold_tag(self.source_tag, self.target)

        # The source spelling's genre links moved to the target, once per source:
        # ``both`` already linked the target as a genre, so no duplicate.
        self.assertEqual(
            set(self.target.genre_sources.all()), {self.both, self.only_source}
        )
        self.assertCountEqual(
            entry["all_genre_source_ids"], [self.both.pk, self.only_source.pk]
        )
        self.assertCountEqual(entry["added_genre_source_ids"], [self.only_source.pk])

        result = undo_tag_entry(entry)

        restored = Tag.objects.get(pk=result["source_id"])
        self.assertEqual(restored.name, "Sci-fi")
        self.assertEqual(
            set(restored.genre_sources.all()), {self.both, self.only_source}
        )
        # Only the link the merge added is removed from the target; the link it
        # already had on ``both`` stays (mirrors the novels undo).
        self.assertEqual(set(self.target.genre_sources.all()), {self.both})
        self.assertEqual(set(restored.novels.all()), {self.both, self.only_source})
        self.assertEqual(set(self.target.novels.all()), {self.both})


class GenreAdminTests(TestCase):
    def test_tag_admin_shows_and_filters_the_vote_columns(self) -> None:
        for field in ("genre_sites", "tag_sites", "is_genre"):
            self.assertIn(field, TagAdmin.list_display)
        self.assertIn("is_genre", TagAdmin.list_filter)

        genre_tag = Tag.objects.create(
            name="ZzGenreTag", genre_sites=3, tag_sites=0, is_genre=True
        )
        plain_tag = Tag.objects.create(
            name="ZzPlainTag", genre_sites=0, tag_sites=2, is_genre=False
        )
        # Staff user with the view permission only (cf. make_staff in
        # test_admin_operations): no superuser bypass.
        staff = get_user_model().objects.create_user(
            "genre-admin", "genre-admin@example.com", "pw", is_staff=True
        )
        staff.user_permissions.add(
            Permission.objects.get(
                codename="view_tag", content_type__app_label="lncrawler_api"
            )
        )
        self.client.force_login(staff)

        # The boolean list filter's lookup is is_genre__exact (cf. Django's
        # BooleanFieldListFilter), so ?is_genre=1 alone would not filter.
        response = self.client.get(
            reverse("admin:lncrawler_api_tag_changelist"), {"is_genre__exact": "1"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, genre_tag.name)
        self.assertNotContains(response, plain_tag.name)
