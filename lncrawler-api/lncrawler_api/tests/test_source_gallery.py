"""The source image gallery: chapter images, the overview picture, and paging."""

import os
from typing import Any

from django.urls import reverse

from lncrawler_api.models import Chapter, ExternalSource, NovelFromSource
from lncrawler_api.tests.helpers import MergeTestCase, make_novel, payload


class SourceGalleryTests(MergeTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.novel = make_novel("Gallery", "gallery")
        self.source = self.make_source(
            self.novel,
            ExternalSource.objects.create(source_name="site"),
            title="Gallery",
            url="http://gallery/1",
            novel_folder="gallery",
            source_folder="site",
            chapters=3,
        )
        Chapter.objects.filter(novel_from_source=self.source, chapter_id=1).update(
            title="", images=["a.jpg", "b.jpg"]
        )
        Chapter.objects.filter(novel_from_source=self.source, chapter_id=3).update(
            title="Chapter 3", images=["c.jpg"]
        )
        for name in ["a.jpg", "b.jpg", "c.jpg"]:
            self.write_file(os.path.join("gallery", "site", "images", name))

    def write_file(self, relative: str) -> None:
        path = os.path.join(self.tmp, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"img")

    def get_gallery(
        self, **params: str | int
    ) -> Any:  # test-client response (django-stubs gap, cf. helpers.payload)
        url = reverse(
            "api:source_image_gallery",
            kwargs={"novel_slug": "gallery", "source_slug": "site"},
        )
        return self.client.get(url, params)

    def test_envelope_and_extras_keys(self) -> None:
        data = payload(self.get_gallery())
        self.assertEqual(
            set(data),
            {
                "count",
                "next",
                "previous",
                "total_pages",
                "results",
                "novel_id",
                "novel_title",
                "novel_slug",
                "source_id",
                "source_name",
                "source_slug",
            },
        )

    def test_lists_chapter_images_in_chapter_order(self) -> None:
        response = self.get_gallery()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["count"], 3)
        self.assertEqual(
            [image["image_name"] for image in payload(response)["results"]],
            ["a.jpg", "b.jpg", "c.jpg"],
        )
        self.assertEqual(
            payload(response)["results"][0]["chapter_display_title"], "Chapter 1"
        )

    def test_overview_picture_is_listed_first(self) -> None:
        self.source.overview_picture_file = "overview.png"
        self.source.save(update_fields=["overview_picture_file"])
        self.write_file("gallery/site/overview.png")
        response = self.get_gallery()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["count"], 4)
        self.assertEqual(payload(response)["results"][0]["image_name"], "overview.png")

    def test_overview_path_without_a_file_is_not_counted(self) -> None:
        self.source.overview_picture_file = "missing.png"
        self.source.save(update_fields=["overview_picture_file"])
        response = self.get_gallery()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["count"], 3)

    def test_second_page_with_small_page_size(self) -> None:
        response = self.get_gallery(page=2, page_size=2)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["total_pages"], 2)
        self.assertIsNone(payload(response)["next"])
        # The published API drops the page parameter on the link back to page 1
        self.assertNotIn("page=2", payload(response)["previous"])
        self.assertEqual(
            [image["image_name"] for image in payload(response)["results"]], ["c.jpg"]
        )

    def test_page_past_the_last_is_404(self) -> None:
        response = self.get_gallery(page=3, page_size=2)
        self.assertEqual(response.status_code, 404)

    def test_non_numeric_page_is_rejected(self) -> None:
        response = self.get_gallery(page="abc")
        self.assertEqual(response.status_code, 400)

    def test_invalid_page_size_is_rejected(self) -> None:
        cases: list[str | int] = ["abc", 0, 101]
        for raw in cases:
            with self.subTest(page_size=raw):
                response = self.get_gallery(page_size=raw)
                self.assertEqual(response.status_code, 400)
                self.assertIn("page_size", payload(response)["errors"])

    def test_source_without_a_source_path_does_not_500(self) -> None:
        NovelFromSource.objects.filter(pk=self.source.pk).update(source_folder=None)
        response = self.get_gallery()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["results"], [])
