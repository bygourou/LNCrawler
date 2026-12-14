"""Comment threads: the plain list response, score ranking, nested replies, replies
posted on a chapter, the comment summary of the chapter content payload, the
profile comments tab, and the write endpoints (add, vote, edit)."""

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient

from lncrawler_api.models import (
    Chapter,
    ExternalSource,
    Novel,
    NovelFromSource,
    ReadingHistory,
)
from lncrawler_api.models.comments_models import Comment, CommentVote
from lncrawler_api.tests.helpers import make_novel, make_source, payload
from lncrawler_api.utils import MAX_MESSAGE_LENGTH


class CommentThreadTests(TestCase):
    def setUp(self) -> None:
        self.client = APIClient()
        self.novel = make_novel("Comments", "comments")
        self.source = make_source(self.novel)
        self.source.source_slug = "site"
        self.source.save(update_fields=["source_slug"])
        self.chapter = self.add_chapter(self.source, 1)

    def add_chapter(self, source: NovelFromSource, number: int) -> Chapter:
        return Chapter.objects.create(
            novel_from_source=source,
            chapter_id=number,
            url=f"http://comments/{number}",
            title=f"Chapter {number}",
            has_content=True,
        )

    def add_source(self, novel: Novel, slug: str) -> NovelFromSource:
        canonical = novel.canonical_source
        assert canonical is not None
        return NovelFromSource.objects.create(
            novel=novel,
            external_source=ExternalSource.objects.create(source_name=f"{slug}-site"),
            title=canonical.title,
            source_url=f"http://{slug}/1",
            source_slug=slug,
            language="en",
        )

    def chapter_comment(
        self,
        message: str,
        chapter: Chapter | None = None,
        parent: Comment | None = None,
        **kwargs: Any,
    ) -> Comment:
        chapter = chapter or self.chapter
        return Comment.objects.create(
            chapter=chapter,
            parent=parent,
            author_name="reader",
            message=message,
            **kwargs,
        )

    def get_chapter_comments(self, **params: Any) -> Any:
        url = reverse(
            "chapter_comments",
            kwargs={
                "novel_slug": "comments",
                "source_slug": "site",
                "chapter_number": 1,
            },
        )
        return self.client.get(url, params)

    def add_reply_chain(self, label: str, depth: int = 3) -> Comment:
        root = self.chapter_comment(f"{label} root")
        parent = root
        for level in range(1, depth + 1):
            parent = self.chapter_comment(f"{label} level {level}", parent=parent)
        return root

    def get_chapter_content(self) -> Any:
        url = reverse(
            "chapter_content_by_number",
            kwargs={
                "novel_slug": "comments",
                "source_slug": "site",
                "chapter_number": 1,
            },
        )
        return self.client.get(url)

    def test_chapter_comments_returns_the_paginated_envelope(self) -> None:
        comment = self.chapter_comment("Hello")
        response = self.get_chapter_comments()
        self.assertEqual(response.status_code, 200)
        body = payload(response)
        self.assertEqual(
            set(body), {"count", "next", "previous", "total_pages", "results"}
        )
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["total_pages"], 1)
        self.assertIsNone(body["next"])
        self.assertEqual([item["id"] for item in body["results"]], [str(comment.id)])

    def test_roots_are_paginated_twenty_to_a_page(self) -> None:
        roots = [self.chapter_comment(f"Root {index}") for index in range(25)]
        first = payload(self.get_chapter_comments())
        self.assertEqual(first["count"], 25)
        self.assertEqual(first["total_pages"], 2)
        self.assertEqual(len(first["results"]), 20)
        self.assertIsNotNone(first["next"])
        second = payload(self.get_chapter_comments(page=2))
        self.assertEqual(len(second["results"]), 5)
        self.assertIsNone(second["next"])
        self.assertEqual(
            {item["id"] for item in first["results"] + second["results"]},
            {str(root.id) for root in roots},
        )

    def test_bad_pagination_params_are_400_and_past_last_page_404(self) -> None:
        self.chapter_comment("Hello")
        for params in ({"page": "abc"}, {"page_size": "abc"}, {"page_size": 101}):
            with self.subTest(params=params):
                self.assertEqual(self.get_chapter_comments(**params).status_code, 400)
        self.assertEqual(self.get_chapter_comments(page=2).status_code, 404)

    def test_oldest_root_keeps_its_reply_chain_on_its_page(self) -> None:
        # The oldest of 25 roots sits behind 24 newer ones (so on page 2) and
        # still returns its three-level reply chain there.
        old_root = self.chapter_comment("Old root")
        level_1 = self.chapter_comment("Level 1", parent=old_root)
        level_2 = self.chapter_comment("Level 2", parent=level_1)
        level_3 = self.chapter_comment("Level 3", parent=level_2)
        for index in range(24):
            self.chapter_comment(f"Root {index}")

        response = self.get_chapter_comments(page=2)
        results = payload(response)["results"]
        self.assertEqual(len(results), 5)
        oldest = next(item for item in results if item["id"] == str(old_root.id))
        reply = oldest["replies"][0]
        self.assertEqual(reply["id"], str(level_1.id))
        self.assertEqual(reply["replies"][0]["id"], str(level_2.id))
        self.assertEqual(reply["replies"][0]["replies"][0]["id"], str(level_3.id))
        self.assertEqual(reply["replies"][0]["replies"][0]["replies"], [])

    def test_replies_are_not_listed_as_roots(self) -> None:
        root = self.chapter_comment("Root")
        self.chapter_comment("Reply", parent=root)
        results = payload(self.get_chapter_comments())["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], str(root.id))

    def test_roots_are_ranked_by_score_then_newest(self) -> None:
        # Created oldest first: score 5, then 9, then 5 again (newest).
        first = self.chapter_comment("first", upvotes=5, downvotes=0)
        second = self.chapter_comment("second", upvotes=9, downvotes=0)
        third = self.chapter_comment("third", upvotes=7, downvotes=2)

        results = payload(self.get_chapter_comments())["results"]
        self.assertEqual(
            [c["id"] for c in results], [str(second.id), str(third.id), str(first.id)]
        )

    def test_replies_are_nested_under_their_root(self) -> None:
        root = self.chapter_comment("Root")
        reply = self.chapter_comment("Reply", parent=root)
        nested = self.chapter_comment("Nested", parent=reply)

        results = payload(self.get_chapter_comments())["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], str(root.id))
        self.assertEqual(len(results[0]["replies"]), 1)
        self.assertEqual(results[0]["replies"][0]["id"], str(reply.id))
        self.assertEqual(results[0]["replies"][0]["replies"][0]["id"], str(nested.id))

    def test_thread_query_count_does_not_grow_with_roots(self) -> None:
        # Each root carries a three-level reply chain. The reply levels are loaded
        # one query per level, so the count must not depend on the number of roots.
        def count_queries() -> int:
            with CaptureQueriesContext(connection) as context:
                response = self.get_chapter_comments()
            self.assertEqual(response.status_code, 200)
            return len(context.captured_queries)

        for index in range(5):
            self.add_reply_chain(f"Small {index}")
        with_five_roots = count_queries()

        for index in range(15):
            self.add_reply_chain(f"Large {index}")
        with_twenty_roots = count_queries()

        self.assertEqual(with_twenty_roots, with_five_roots)

    def test_reply_to_chapter_comment_is_created_with_chapter_labels(self) -> None:
        root = self.chapter_comment("Root")
        url = reverse(
            "add_chapter_comment",
            kwargs={
                "novel_slug": "comments",
                "source_slug": "site",
                "chapter_number": 1,
            },
        )
        response = self.client.post(
            url,
            {"parent_id": str(root.id), "message": "A reply", "author_name": "Replier"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(payload(response)["type"], "chapter")
        self.assertEqual(payload(response)["source_slug"], "site")
        self.assertEqual(payload(response)["chapter_display_title"], "Chapter 1")
        self.assertEqual(
            Comment.objects.get(pk=payload(response)["id"]).parent_id, root.id
        )

    def test_reply_on_chapter_route_to_another_chapter_is_not_found(self) -> None:
        other_chapter = self.add_chapter(self.source, 2)
        root = self.chapter_comment("On chapter two", chapter=other_chapter)
        url = reverse(
            "add_chapter_comment",
            kwargs={
                "novel_slug": "comments",
                "source_slug": "site",
                "chapter_number": 1,
            },
        )
        response = self.client.post(
            url,
            {"parent_id": str(root.id), "message": "Reply", "author_name": "Replier"},
            format="json",
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Comment.objects.filter(message="Reply").exists())

    def test_chapter_content_counts_replies_and_other_sources(self) -> None:
        other_source = self.add_source(self.novel, "other")
        other_chapter = self.add_chapter(other_source, 1)

        root = self.chapter_comment(
            "Spoiler root", contains_spoiler=True, upvotes=9, downvotes=1
        )
        self.chapter_comment("Reply", parent=root, upvotes=20)
        self.chapter_comment("Other source", chapter=other_chapter, upvotes=3)

        # Same chapter number on another novel does not count.
        stranger = make_novel("Stranger", "stranger")
        stranger_source = make_source(stranger)
        self.chapter_comment("Elsewhere", chapter=self.add_chapter(stranger_source, 1))

        data = payload(self.get_chapter_content())
        self.assertEqual(data["comment_count"], 3)
        self.assertEqual(data["top_comment"]["id"], str(root.id))
        # A spoiler's text is withheld from the summary.
        self.assertIsNone(data["top_comment"]["message"])
        self.assertTrue(data["top_comment"]["contains_spoiler"])
        self.assertEqual(data["top_comment"]["vote_score"], 8)
        self.assertEqual(data["top_comment"]["author_name"], "reader")

    def test_top_comment_message_is_truncated(self) -> None:
        self.chapter_comment("x" * 200)
        data = payload(self.get_chapter_content())
        self.assertEqual(len(data["top_comment"]["message"]), 160)

    def test_chapter_content_without_comments(self) -> None:
        data = payload(self.get_chapter_content())
        self.assertEqual(data["comment_count"], 0)
        self.assertIsNone(data["top_comment"])

    def test_novel_comments_returns_the_paginated_envelope(self) -> None:
        novel_comment = Comment.objects.create(
            novel=self.novel, author_name="reader", message="On the novel"
        )
        self.chapter_comment("On a chapter")
        url = reverse("novel_comments", kwargs={"novel_slug": "comments"})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        results = payload(response)["results"]
        self.assertEqual(len(results), 2)
        self.assertIn(str(novel_comment.id), [item["id"] for item in results])
        by_id = {item["id"]: item for item in results}
        self.assertEqual(by_id[str(novel_comment.id)]["type"], "novel")
        chapter_item = next(
            item for item in results if item["id"] != str(novel_comment.id)
        )
        self.assertEqual(chapter_item["type"], "chapter")
        self.assertEqual(chapter_item["source_slug"], "site")
        self.assertEqual(chapter_item["chapter_display_title"], "Chapter 1")


class CommentWriteTests(TestCase):
    def setUp(self) -> None:
        self.client = APIClient()
        self.novel = make_novel("Writes", "writes")
        self.owner = get_user_model().objects.create_user(
            username="owner", email="owner@example.com", password="x"
        )
        self.other = get_user_model().objects.create_user(
            username="other", email="other@example.com", password="x"
        )
        self.add_url = reverse("add_novel_comment", kwargs={"novel_slug": "writes"})

    def make_comment(
        self, message: str = "Hello", novel: Novel | None = None, **kwargs: Any
    ) -> Comment:
        return Comment.objects.create(
            novel=novel or self.novel, author_name="reader", message=message, **kwargs
        )

    def test_add_comment_creates_a_novel_comment(self) -> None:
        response = self.client.post(
            self.add_url,
            {"message": "  Hello  ", "author_name": "Guest"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(payload(response)["message"], "Hello")
        self.assertEqual(payload(response)["type"], "novel")
        self.assertEqual(Novel.objects.get(pk=self.novel.pk).comment_count, 1)

    def test_add_comment_rejects_a_blank_message(self) -> None:
        response = self.client.post(
            self.add_url, {"message": "   ", "author_name": "Guest"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Comment.objects.exists())

    def test_add_comment_rejects_a_message_that_is_too_long(self) -> None:
        response = self.client.post(
            self.add_url,
            {"message": "x" * (MAX_MESSAGE_LENGTH + 1), "author_name": "Guest"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Comment.objects.exists())

    def test_guest_comment_needs_an_author_name(self) -> None:
        response = self.client.post(self.add_url, {"message": "Hello"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("Author name", payload(response)["detail"])

    def test_reply_with_a_malformed_parent_id_is_bad_request(self) -> None:
        response = self.client.post(
            self.add_url,
            {"message": "Hello", "author_name": "Guest", "parent_id": "not-a-uuid"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Comment.objects.exists())

    def test_reply_keeps_the_parent_on_the_same_novel(self) -> None:
        root = self.make_comment("Root")
        response = self.client.post(
            self.add_url,
            {"message": "Reply", "author_name": "Guest", "parent_id": str(root.id)},
            format="json",
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(
            Comment.objects.get(pk=payload(response)["id"]).parent_id, root.id
        )

    def test_reply_to_a_comment_of_another_novel_is_not_found(self) -> None:
        other = make_novel("Elsewhere", "elsewhere")
        foreign = self.make_comment("Over there", novel=other)
        response = self.client.post(
            self.add_url,
            {"message": "Hello", "author_name": "Guest", "parent_id": str(foreign.id)},
            format="json",
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Comment.objects.filter(message="Hello").exists())

    def test_add_comment_rejects_an_invalid_spoiler_flag(self) -> None:
        response = self.client.post(
            self.add_url,
            {"message": "Hello", "author_name": "Guest", "contains_spoiler": "banana"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Comment.objects.exists())

    def test_spoiler_string_false_is_not_a_spoiler(self) -> None:
        response = self.client.post(
            self.add_url,
            {"message": "Hello", "author_name": "Guest", "contains_spoiler": "false"},
            format="multipart",
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertFalse(payload(response)["contains_spoiler"])
        self.assertFalse(
            Comment.objects.get(pk=payload(response)["id"]).contains_spoiler
        )

    def vote_url(self, comment: Comment) -> str:
        return reverse("vote_comment", kwargs={"comment_id": comment.id})

    def listed_user_vote(self, comment: Comment) -> Any:
        url = reverse("novel_comments", kwargs={"novel_slug": "writes"})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, payload(response))
        item = next(
            result
            for result in payload(response)["results"]
            if result["id"] == str(comment.id)
        )
        return item["user_vote"]

    def vote_summary(self, comment: Comment, vote_type: str) -> Any:
        response = self.client.post(
            self.vote_url(comment), {"vote_type": vote_type}, format="json"
        )
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        return (body["upvotes"], body["downvotes"], body["user_vote"])

    def test_vote_rejects_an_unknown_vote_type(self) -> None:
        comment = self.make_comment()
        response = self.client.post(
            self.vote_url(comment), {"vote_type": "sideways"}, format="json"
        )
        self.assertEqual(response.status_code, 400)

    def test_switching_a_vote_moves_the_counts(self) -> None:
        comment = self.make_comment()

        up = self.client.post(
            self.vote_url(comment), {"vote_type": "up"}, format="json"
        )
        self.assertEqual(payload(up)["id"], str(comment.id))
        self.assertEqual(payload(up)["user_vote"], "up")
        self.assertEqual(
            (
                payload(up)["upvotes"],
                payload(up)["downvotes"],
                payload(up)["vote_score"],
            ),
            (1, 0, 1),
        )

        down = self.client.post(
            self.vote_url(comment), {"vote_type": "down"}, format="json"
        )
        self.assertEqual(payload(down)["user_vote"], "down")
        self.assertEqual(
            (
                payload(down)["upvotes"],
                payload(down)["downvotes"],
                payload(down)["vote_score"],
            ),
            (0, 1, -1),
        )

    def test_voting_the_same_type_again_removes_the_vote(self) -> None:
        comment = self.make_comment()
        self.client.force_login(self.owner)

        up = self.client.post(
            self.vote_url(comment), {"vote_type": "up"}, format="json"
        )
        self.assertEqual((payload(up)["upvotes"], payload(up)["user_vote"]), (1, "up"))

        again = self.client.post(
            self.vote_url(comment), {"vote_type": "up"}, format="json"
        )
        self.assertEqual(again.status_code, 200, payload(again))
        self.assertEqual(
            (
                payload(again)["upvotes"],
                payload(again)["downvotes"],
                payload(again)["vote_score"],
                payload(again)["user_vote"],
            ),
            (0, 0, 0, None),
        )
        self.assertFalse(CommentVote.objects.filter(comment=comment).exists())
        comment.refresh_from_db()
        self.assertEqual((comment.upvotes, comment.downvotes), (0, 0))

    def test_guest_voting_the_same_type_again_removes_the_vote(self) -> None:
        comment = self.make_comment()
        self.client.post(self.vote_url(comment), {"vote_type": "down"}, format="json")
        again = self.client.post(
            self.vote_url(comment), {"vote_type": "down"}, format="json"
        )
        self.assertEqual(
            (payload(again)["downvotes"], payload(again)["user_vote"]), (0, None)
        )
        self.assertFalse(CommentVote.objects.filter(comment=comment).exists())

    def test_guest_vote_is_adopted_on_login_then_same_type_removes_it(self) -> None:
        # A guest who logs in on the same IP keeps their vote: it is adopted
        # into their account row, then the toggle applies to it.
        comment = self.make_comment()
        CommentVote.objects.create(
            comment=comment, ip_address="127.0.0.1", vote_type="up"
        )
        comment.refresh_from_db()
        self.assertEqual(comment.upvotes, 1)

        self.client.force_login(self.owner)
        removed = self.client.post(
            self.vote_url(comment), {"vote_type": "up"}, format="json"
        )
        self.assertEqual(
            (
                payload(removed)["upvotes"],
                payload(removed)["downvotes"],
                payload(removed)["user_vote"],
            ),
            (0, 0, None),
        )
        self.assertFalse(CommentVote.objects.filter(comment=comment).exists())
        comment.refresh_from_db()
        self.assertEqual((comment.upvotes, comment.downvotes), (0, 0))

    def test_guest_vote_is_adopted_on_login_then_other_type_switches_it(self) -> None:
        comment = self.make_comment()
        guest = CommentVote.objects.create(
            comment=comment, ip_address="127.0.0.1", vote_type="down"
        )
        comment.refresh_from_db()
        self.assertEqual(comment.downvotes, 1)

        self.client.force_login(self.owner)
        switched = self.client.post(
            self.vote_url(comment), {"vote_type": "up"}, format="json"
        )
        self.assertEqual(
            (
                payload(switched)["upvotes"],
                payload(switched)["downvotes"],
                payload(switched)["user_vote"],
            ),
            (1, 0, "up"),
        )
        # Adopted, not duplicated: still the one guest row, now the owner's
        # (and IP-less, as every authenticated vote is).
        adopted = CommentVote.objects.get(comment=comment)
        self.assertEqual(adopted.pk, guest.pk)
        self.assertEqual(adopted.user, self.owner)
        self.assertIsNone(adopted.ip_address)
        self.assertEqual(adopted.vote_type, "up")
        comment.refresh_from_db()
        self.assertEqual((comment.upvotes, comment.downvotes), (1, 0))

    def test_two_accounts_on_the_same_ip_vote_switch_and_toggle_independently(
        self,
    ) -> None:
        comment = self.make_comment()

        self.client.force_login(self.owner)
        self.assertEqual(self.vote_summary(comment, "up"), (1, 0, "up"))

        # The second account on the same IP gets its own vote, not a toggle
        # of (or adoption of) the owner's.
        self.client.force_login(self.other)
        self.assertEqual(self.vote_summary(comment, "up"), (2, 0, "up"))
        self.assertEqual(
            set(
                CommentVote.objects.filter(comment=comment).values_list(
                    "user__username", "vote_type"
                )
            ),
            {("owner", "up"), ("other", "up")},
        )
        self.assertEqual(self.listed_user_vote(comment), "up")

        self.assertEqual(self.vote_summary(comment, "down"), (1, 1, "down"))
        self.client.force_login(self.owner)
        self.assertEqual(self.listed_user_vote(comment), "up")

        self.client.force_login(self.other)
        self.assertEqual(self.listed_user_vote(comment), "down")
        self.assertEqual(self.vote_summary(comment, "down"), (1, 0, None))
        self.assertEqual(
            [
                (vote.user, vote.vote_type)
                for vote in CommentVote.objects.filter(comment=comment)
            ],
            [(self.owner, "up")],
        )
        self.assertIsNone(self.listed_user_vote(comment))
        self.client.force_login(self.owner)
        self.assertEqual(self.listed_user_vote(comment), "up")

    def test_switching_as_an_authenticated_user_moves_the_counts(self) -> None:
        comment = self.make_comment()
        self.client.force_login(self.owner)
        self.assertEqual(self.vote_summary(comment, "up"), (1, 0, "up"))
        vote = CommentVote.objects.get(comment=comment)
        self.assertEqual(vote.user, self.owner)
        self.assertIsNone(vote.ip_address)

        self.assertEqual(self.vote_summary(comment, "down"), (0, 1, "down"))
        vote.refresh_from_db()
        self.assertEqual(
            (vote.user, vote.vote_type, vote.ip_address), (self.owner, "down", None)
        )

    def test_authenticated_vote_without_remote_addr(self) -> None:
        comment = self.make_comment()
        self.client.force_login(self.owner)
        response = self.client.post(
            self.vote_url(comment),
            {"vote_type": "up"},
            format="json",
            REMOTE_ADDR="",
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["user_vote"], "up")
        vote = CommentVote.objects.get(comment=comment)
        self.assertEqual(vote.user, self.owner)
        self.assertIsNone(vote.ip_address)
        self.assertEqual(self.listed_user_vote(comment), "up")

    def test_deleting_accounts_sharing_an_ip_with_a_guest_vote(self) -> None:
        comment = self.make_comment()
        self.client.force_login(self.owner)
        self.assertEqual(self.vote_summary(comment, "up"), (1, 0, "up"))
        self.client.force_login(self.other)
        self.assertEqual(self.vote_summary(comment, "up"), (2, 0, "up"))
        self.client.logout()
        self.assertEqual(self.vote_summary(comment, "up"), (3, 0, "up"))

        # SET_NULL must not collide with the guest row sharing the IP:
        # authenticated rows carry no IP, so both accounts delete cleanly,
        # sequentially, and their votes survive as IP-less guest rows.
        self.owner.delete()
        self.other.delete()
        votes = list(CommentVote.objects.filter(comment=comment))
        self.assertEqual(len(votes), 3)
        self.assertTrue(all(vote.user_id is None for vote in votes))
        self.assertEqual(
            sorted(str(vote.ip_address) for vote in votes),
            ["127.0.0.1", "None", "None"],
        )
        comment.refresh_from_db()
        self.assertEqual(comment.upvotes, 3)

    def test_queryset_delete_recomputes_the_counts(self) -> None:
        # The admin bulk action deletes through the queryset too.
        comment = self.make_comment()
        self.client.force_login(self.owner)
        self.vote_summary(comment, "up")
        self.client.force_login(self.other)
        self.vote_summary(comment, "down")

        CommentVote.objects.filter(comment=comment, user=self.owner).delete()
        comment.refresh_from_db()
        self.assertEqual((comment.upvotes, comment.downvotes), (0, 1))

        CommentVote.objects.filter(comment=comment).delete()
        comment.refresh_from_db()
        self.assertEqual((comment.upvotes, comment.downvotes), (0, 0))

    def test_stale_copy_double_delete_does_not_drive_counts_negative(self) -> None:
        comment = self.make_comment()
        self.client.force_login(self.owner)
        self.vote_summary(comment, "up")
        first = CommentVote.objects.get(comment=comment)
        stale = CommentVote.objects.get(comment=comment)

        first.delete()
        stale.delete()
        comment.refresh_from_db()
        self.assertEqual((comment.upvotes, comment.downvotes), (0, 0))
        self.assertFalse(CommentVote.objects.filter(comment=comment).exists())

    def test_user_vote_is_only_the_voters_not_another_account_on_the_same_ip(
        self,
    ) -> None:
        comment = self.make_comment()
        list_url = reverse("novel_comments", kwargs={"novel_slug": "writes"})

        def listed_user_vote() -> Any:
            response = self.client.get(list_url)
            self.assertEqual(response.status_code, 200, payload(response))
            item = next(
                result
                for result in payload(response)["results"]
                if result["id"] == str(comment.id)
            )
            return item["user_vote"]

        self.client.force_login(self.owner)
        self.client.post(self.vote_url(comment), {"vote_type": "up"}, format="json")
        self.assertEqual(listed_user_vote(), "up")

        # A freshly registered account on the same IP (the test client is
        # 127.0.0.1 throughout) must not inherit the owner's vote.
        self.client.force_login(self.other)
        self.assertIsNone(listed_user_vote())

        self.client.logout()
        self.assertIsNone(listed_user_vote())

    def edit_url(self, comment: Comment) -> str:
        return reverse("edit_comment", kwargs={"comment_id": comment.id})

    def owned_comment(self) -> Comment:
        return Comment.objects.create(
            novel=self.novel, user=self.owner, author_name="owner", message="Original"
        )

    def test_edit_requires_login(self) -> None:
        comment = self.owned_comment()
        response = self.client.put(
            self.edit_url(comment), {"message": "Changed"}, format="json"
        )
        self.assertEqual(response.status_code, 401)

    def test_edit_is_forbidden_to_other_users(self) -> None:
        comment = self.owned_comment()
        self.client.force_login(self.other)
        response = self.client.put(
            self.edit_url(comment), {"message": "Changed"}, format="json"
        )
        self.assertEqual(response.status_code, 403)

    def test_edit_rejects_a_blank_message(self) -> None:
        comment = self.owned_comment()
        self.client.force_login(self.owner)
        response = self.client.put(
            self.edit_url(comment), {"message": "   "}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        comment.refresh_from_db()
        self.assertEqual(comment.message, "Original")
        self.assertFalse(comment.edited)

    def test_edit_rejects_an_invalid_spoiler_flag(self) -> None:
        comment = self.owned_comment()
        self.client.force_login(self.owner)
        response = self.client.put(
            self.edit_url(comment),
            {"message": "Changed", "contains_spoiler": "banana"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        comment.refresh_from_db()
        self.assertEqual(comment.message, "Original")
        self.assertFalse(comment.edited)

    def test_edit_updates_the_message_and_marks_it_edited(self) -> None:
        comment = self.owned_comment()
        self.client.force_login(self.owner)
        response = self.client.put(
            self.edit_url(comment),
            {"message": "  Changed  ", "contains_spoiler": True},
            format="json",
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertTrue(payload(response)["edited"])
        comment.refresh_from_db()
        self.assertEqual(comment.message, "Changed")
        self.assertTrue(comment.edited)
        self.assertTrue(comment.contains_spoiler)

    def test_edit_response_leaves_out_the_replies(self) -> None:
        comment = self.owned_comment()
        Comment.objects.create(
            novel=self.novel, parent=comment, author_name="reader", message="Reply"
        )
        self.client.force_login(self.owner)
        response = self.client.put(
            self.edit_url(comment), {"message": "Changed"}, format="json"
        )
        self.assertEqual(response.status_code, 200, payload(response))
        self.assertEqual(payload(response)["replies"], [])


class CommentVoteConcurrencyTests(TransactionTestCase):
    def test_concurrent_votes_from_distinct_accounts_all_count_once(self) -> None:
        novel = make_novel("Concurrent votes", "concurrent-votes")
        comment = Comment.objects.create(
            novel=novel, author_name="reader", message="Hello"
        )
        users = [
            get_user_model().objects.create_user(
                username=f"voter{index}",
                email=f"voter{index}@example.com",
                password="x",
            )
            for index in range(8)
        ]
        url = reverse("vote_comment", kwargs={"comment_id": comment.id})

        def vote(user: Any) -> Any:
            client = APIClient()
            client.force_login(user)
            try:
                return client.post(url, {"vote_type": "up"}, format="json")
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=8) as executor:
            responses = list(executor.map(vote, users))

        self.assertTrue(all(response.status_code == 200 for response in responses))
        comment.refresh_from_db()
        self.assertEqual((comment.upvotes, comment.downvotes), (8, 0))
        votes = list(CommentVote.objects.filter(comment=comment))
        self.assertEqual(len(votes), 8)
        self.assertEqual({vote.user_id for vote in votes}, {user.pk for user in users})
        self.assertTrue(all(vote.ip_address is None for vote in votes))


class ProfileCommentsTests(TestCase):
    def setUp(self) -> None:
        self.client = APIClient()
        self.novel = make_novel("Profiled", "profiled")
        self.source = make_source(self.novel)
        self.source.source_slug = "site"
        self.source.save(update_fields=["source_slug"])
        self.chapter = Chapter.objects.create(
            novel_from_source=self.source,
            chapter_id=1,
            url="http://profiled/1",
            title="Chapter 1",
            has_content=True,
        )
        self.owner = get_user_model().objects.create_user(
            username="commenter",
            email="commenter@example.com",
            password="x",
            privacy_settings={"comments": "public"},
        )

    def add_chain(
        self, label: str, on_chapter: bool = False, depth: int = 3
    ) -> tuple[Comment, list[Comment]]:
        # Every comment in the chain carries a guest (IP-keyed) vote, so its
        # count is real; user_vote itself only resolves for a signed-in voter.
        target = {"chapter": self.chapter} if on_chapter else {"novel": self.novel}
        root = Comment.objects.create(
            user=self.owner, author_name="commenter", message=f"{label} root", **target
        )
        CommentVote.objects.create(comment=root, ip_address="127.0.0.1", vote_type="up")
        replies = []
        parent = root
        for level in range(1, depth + 1):
            parent = Comment.objects.create(
                user=self.owner,
                author_name="commenter",
                message=f"{label} level {level}",
                parent=parent,
                **target,
            )
            CommentVote.objects.create(
                comment=parent, ip_address="127.0.0.1", vote_type="down"
            )
            replies.append(parent)
        return root, replies

    def get_profile_comments(self) -> Any:
        url = reverse("profile_user_comments", kwargs={"username": "commenter"})
        return self.client.get(url, {"page_size": 100})

    def test_profile_comments_keep_nesting_votes_and_targets(self) -> None:
        novel_root, novel_replies = self.add_chain("Novel chain")
        chapter_root, chapter_replies = self.add_chain("Chapter chain", on_chapter=True)

        response = self.get_profile_comments()
        self.assertEqual(response.status_code, 200, payload(response))
        by_id = {item["id"]: item for item in payload(response)["results"]}

        novel_item = by_id[str(novel_root.id)]
        self.assertEqual(novel_item["target_type"], "novel")
        self.assertEqual(novel_item["target_slug"], "profiled")
        # Anonymous viewers get no user_vote, even though guest votes exist.
        self.assertIsNone(novel_item["user_vote"])
        reply = novel_item["replies"][0]
        self.assertEqual(reply["id"], str(novel_replies[0].id))
        self.assertIsNone(reply["user_vote"])
        self.assertEqual(reply["replies"][0]["id"], str(novel_replies[1].id))
        self.assertEqual(
            reply["replies"][0]["replies"][0]["id"], str(novel_replies[2].id)
        )

        chapter_item = by_id[str(chapter_root.id)]
        self.assertEqual(chapter_item["target_type"], "chapter")
        self.assertEqual(chapter_item["target_title"], "Chapter 1")
        self.assertEqual(chapter_item["target_novel_slug"], "profiled")
        self.assertEqual(chapter_item["target_source_slug"], "site")
        self.assertEqual(chapter_item["target_chapter_number"], 1)
        self.assertEqual(chapter_item["replies"][0]["id"], str(chapter_replies[0].id))

        # An authenticated viewer gets only their own (user-keyed) votes,
        # and the novel target title prefers the source they read — on
        # replies too.
        viewer = get_user_model().objects.create_user(
            username="viewer", email="viewer@example.com", password="x"
        )
        CommentVote.objects.create(comment=novel_root, user=viewer, vote_type="up")
        CommentVote.objects.create(
            comment=novel_replies[0], user=viewer, vote_type="down"
        )
        ReadingHistory.objects.create(
            user=viewer,
            novel=self.novel,
            source=make_source(self.novel, title="Viewer's Title"),
        )
        self.client.force_login(viewer)
        response = self.get_profile_comments()
        self.assertEqual(response.status_code, 200, payload(response))
        auth_item = {item["id"]: item for item in payload(response)["results"]}[
            str(novel_root.id)
        ]
        self.assertEqual(auth_item["user_vote"], "up")
        self.assertEqual(auth_item["target_title"], "Viewer's Title")
        self.assertEqual(auth_item["replies"][0]["target_title"], "Viewer's Title")
        self.assertEqual(auth_item["replies"][0]["user_vote"], "down")

    def test_profile_comments_query_count_does_not_grow_with_comments(self) -> None:
        # Each chain is a root with a three-level reply chain, on a novel or a
        # chapter, every comment carrying a vote. The replies and the votes
        # must be resolved in bulk, so the count must not depend on how many
        # of the owner's comments the page holds — anonymous or authenticated
        # (the latter also prefetches the viewer's reading history per reply
        # level, which must stay one query per level, not per reply).
        def count_queries() -> tuple[int, int]:
            with CaptureQueriesContext(connection) as context:
                response = self.get_profile_comments()
            self.assertEqual(response.status_code, 200, payload(response))
            return len(payload(response)["results"]), len(context.captured_queries)

        for index in range(5):
            self.add_chain(f"Small {index}", on_chapter=index % 2 == 0)
        small_count, anon_with_five = count_queries()
        self.assertEqual(small_count, 20)

        viewer = get_user_model().objects.create_user(
            username="viewer", email="viewer@example.com", password="x"
        )
        ReadingHistory.objects.create(
            user=viewer,
            novel=self.novel,
            source=make_source(self.novel, title="Viewer's Title"),
        )
        self.client.force_login(viewer)
        auth_small_count, auth_with_five = count_queries()
        self.assertEqual(auth_small_count, 20)
        self.client.logout()

        for index in range(15):
            self.add_chain(f"Large {index}", on_chapter=index % 2 == 0)
        large_count, anon_with_twenty = count_queries()
        self.assertEqual(large_count, 80)

        self.client.force_login(viewer)
        auth_large_count, auth_with_twenty = count_queries()
        self.assertEqual(auth_large_count, 80)

        self.assertEqual(anon_with_twenty, anon_with_five)
        self.assertEqual(auth_with_twenty, auth_with_five)
        # The history is genuinely consulted for replies, not just prefetched.
        results = payload(self.get_profile_comments())["results"]
        novel_root = next(item for item in results if item["message"] == "Small 1 root")
        self.assertEqual(novel_root["replies"][0]["target_title"], "Viewer's Title")

    def test_profile_comments_pagination_envelope(self) -> None:
        comments = [
            Comment.objects.create(
                user=self.owner,
                author_name="commenter",
                novel=self.novel,
                message=f"Comment {index:02d}",
            )
            for index in range(25)
        ]
        url = reverse("profile_user_comments", kwargs={"username": "commenter"})

        # No params: the default page size is 20.
        first = self.client.get(url)
        self.assertEqual(first.status_code, 200, payload(first))
        self.assertEqual(
            set(payload(first)),
            {"count", "next", "previous", "total_pages", "results"},
        )
        self.assertEqual(payload(first)["count"], 25)
        self.assertEqual(payload(first)["total_pages"], 2)
        self.assertIsNotNone(payload(first)["next"])
        self.assertEqual(len(payload(first)["results"]), 20)

        second = self.client.get(url, {"page": 2})
        self.assertEqual(payload(second)["total_pages"], 2)
        self.assertIsNone(payload(second)["next"])
        self.assertEqual(len(payload(second)["results"]), 5)
        self.assertEqual(
            {item["id"] for item in payload(first)["results"]}
            | {item["id"] for item in payload(second)["results"]},
            {str(comment.id) for comment in comments},
        )

        # An out-of-range page is a 404, and a bad page_size a 400.
        self.assertEqual(self.client.get(url, {"page": 999}).status_code, 404)
        self.assertEqual(self.client.get(url, {"page_size": 101}).status_code, 400)

        # An explicit page_size is honoured.
        sized = self.client.get(url, {"page_size": 10})
        self.assertEqual(payload(sized)["total_pages"], 3)
        self.assertEqual(len(payload(sized)["results"]), 10)
