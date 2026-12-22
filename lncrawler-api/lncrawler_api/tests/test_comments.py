"""Comment threads: the plain list response, score ranking, nested replies, replies
posted on a chapter, the comment summary of the chapter content payload, the
profile comments tab, and the write endpoints (add, vote, edit)."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from auth_app.models import CustomUser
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
        self.client = Client()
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
            "api:chapter_comments",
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
            "api:chapter_content_by_number",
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

    def test_reply_to_chapter_comment_is_created_with_chapter_labels(self) -> None:
        root = self.chapter_comment("Root")
        url = reverse(
            "api:add_chapter_comment",
            kwargs={
                "novel_slug": "comments",
                "source_slug": "site",
                "chapter_number": 1,
            },
        )
        response = self.client.post(
            url,
            {"parent_id": str(root.id), "message": "A reply", "author_name": "Replier"},
            content_type="application/json",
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
            "api:add_chapter_comment",
            kwargs={
                "novel_slug": "comments",
                "source_slug": "site",
                "chapter_number": 1,
            },
        )
        response = self.client.post(
            url,
            {"parent_id": str(root.id), "message": "Reply", "author_name": "Replier"},
            content_type="application/json",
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
        url = reverse("api:novel_comments", kwargs={"novel_slug": "comments"})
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
        self.client = Client()
        self.novel = make_novel("Writes", "writes")
        self.owner = get_user_model().objects.create_user(
            username="owner", email="owner@example.com", password="x"
        )
        self.other = get_user_model().objects.create_user(
            username="other", email="other@example.com", password="x"
        )
        self.add_url = reverse("api:add_novel_comment", kwargs={"novel_slug": "writes"})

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
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertEqual(payload(response)["message"], "Hello")
        self.assertEqual(payload(response)["type"], "novel")
        self.assertEqual(Novel.objects.get(pk=self.novel.pk).comment_count, 1)

    def test_add_comment_rejects_a_blank_message(self) -> None:
        response = self.client.post(
            self.add_url,
            {"message": "   ", "author_name": "Guest"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Comment.objects.exists())

    def test_add_comment_rejects_a_message_that_is_too_long(self) -> None:
        response = self.client.post(
            self.add_url,
            {"message": "x" * (MAX_MESSAGE_LENGTH + 1), "author_name": "Guest"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Comment.objects.exists())

    def test_guest_comment_needs_an_author_name(self) -> None:
        response = self.client.post(
            self.add_url, {"message": "Hello"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Author name", payload(response)["detail"])

    def test_reply_with_a_malformed_parent_id_is_bad_request(self) -> None:
        response = self.client.post(
            self.add_url,
            {"message": "Hello", "author_name": "Guest", "parent_id": "not-a-uuid"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Comment.objects.exists())

    def test_reply_keeps_the_parent_on_the_same_novel(self) -> None:
        root = self.make_comment("Root")
        response = self.client.post(
            self.add_url,
            {"message": "Reply", "author_name": "Guest", "parent_id": str(root.id)},
            content_type="application/json",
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
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Comment.objects.filter(message="Hello").exists())

    def test_add_comment_rejects_an_invalid_spoiler_flag(self) -> None:
        response = self.client.post(
            self.add_url,
            {"message": "Hello", "author_name": "Guest", "contains_spoiler": "banana"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Comment.objects.exists())

    def test_spoiler_string_false_is_not_a_spoiler(self) -> None:
        response = self.client.post(
            self.add_url,
            {"message": "Hello", "author_name": "Guest", "contains_spoiler": "false"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, payload(response))
        self.assertFalse(payload(response)["contains_spoiler"])
        self.assertFalse(
            Comment.objects.get(pk=payload(response)["id"]).contains_spoiler
        )

    def vote_url(self, comment: Comment) -> str:
        return reverse("api:vote_comment", kwargs={"comment_id": comment.id})

    def listed_user_vote(self, comment: Comment) -> Any:
        url = reverse("api:novel_comments", kwargs={"novel_slug": "writes"})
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
            self.vote_url(comment),
            {"vote_type": vote_type},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, payload(response))
        body = payload(response)
        return (body["upvotes"], body["downvotes"], body["user_vote"])

    def test_vote_rejects_an_unknown_vote_type(self) -> None:
        comment = self.make_comment()
        response = self.client.post(
            self.vote_url(comment),
            {"vote_type": "sideways"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def test_switching_a_vote_moves_the_counts(self) -> None:
        comment = self.make_comment()

        up = self.client.post(
            self.vote_url(comment), {"vote_type": "up"}, content_type="application/json"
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
            self.vote_url(comment),
            {"vote_type": "down"},
            content_type="application/json",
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
            self.vote_url(comment), {"vote_type": "up"}, content_type="application/json"
        )
        self.assertEqual((payload(up)["upvotes"], payload(up)["user_vote"]), (1, "up"))

        again = self.client.post(
            self.vote_url(comment), {"vote_type": "up"}, content_type="application/json"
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
        self.client.post(
            self.vote_url(comment),
            {"vote_type": "down"},
            content_type="application/json",
        )
        again = self.client.post(
            self.vote_url(comment),
            {"vote_type": "down"},
            content_type="application/json",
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
            self.vote_url(comment), {"vote_type": "up"}, content_type="application/json"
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
            self.vote_url(comment), {"vote_type": "up"}, content_type="application/json"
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
            content_type="application/json",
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
        list_url = reverse("api:novel_comments", kwargs={"novel_slug": "writes"})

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
        self.client.post(
            self.vote_url(comment), {"vote_type": "up"}, content_type="application/json"
        )
        self.assertEqual(listed_user_vote(), "up")

        # A freshly registered account on the same IP (the test client is
        # 127.0.0.1 throughout) must not inherit the owner's vote.
        self.client.force_login(self.other)
        self.assertIsNone(listed_user_vote())

        self.client.logout()
        self.assertIsNone(listed_user_vote())

    def edit_url(self, comment: Comment) -> str:
        return reverse("api:edit_comment", kwargs={"comment_id": comment.id})

    def owned_comment(self) -> Comment:
        return Comment.objects.create(
            novel=self.novel, user=self.owner, author_name="owner", message="Original"
        )

    def test_edit_requires_login(self) -> None:
        comment = self.owned_comment()
        response = self.client.put(
            self.edit_url(comment),
            {"message": "Changed"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 401)

    def test_edit_is_forbidden_to_other_users(self) -> None:
        comment = self.owned_comment()
        self.client.force_login(self.other)
        response = self.client.put(
            self.edit_url(comment),
            {"message": "Changed"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

    def test_edit_rejects_a_blank_message(self) -> None:
        comment = self.owned_comment()
        self.client.force_login(self.owner)
        response = self.client.put(
            self.edit_url(comment), {"message": "   "}, content_type="application/json"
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
            content_type="application/json",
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
            content_type="application/json",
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
            self.edit_url(comment),
            {"message": "Changed"},
            content_type="application/json",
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
        url = reverse("api:vote_comment", kwargs={"comment_id": comment.id})

        def vote(user: Any) -> Any:
            client = Client()
            client.force_login(user)
            try:
                return client.post(
                    url, {"vote_type": "up"}, content_type="application/json"
                )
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
        self.client = Client()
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
        url = reverse("api:profile_user_comments", kwargs={"username": "commenter"})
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
        url = reverse("api:profile_user_comments", kwargs={"username": "commenter"})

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


# --- Characterization: exact published bodies, pinned before the Ninja port ------
# Every assertion below was green against the published API first; the Ninja port must
# keep status + parsed body identical (accepted differences are updated
# here with a note when they become unavoidable).


def _invalid(field: str, message: str) -> dict[str, Any]:
    return {
        "detail": message,
        "code": "invalid",
        "errors": {field: [message]},
    }


_BASE_COMMENT_KEYS = [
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
NOVEL_COMMENT_KEYS = [*_BASE_COMMENT_KEYS, "type", "edited"]
CHAPTER_COMMENT_KEYS = [
    *_BASE_COMMENT_KEYS,
    "type",
    "chapter_display_title",
    "chapter_id",
    "source_name",
    "source_slug",
    "edited",
]
VOTE_SUMMARY_KEYS = ["upvotes", "downvotes", "vote_score", "id", "user_vote"]
ENVELOPE_KEYS = ["count", "next", "previous", "total_pages", "results"]


class CommentsListCharacterizationTests(TestCase):
    def setUp(self) -> None:
        self.user = CustomUser.objects.create_user(username="lister", password="pw")
        self.novel = make_novel("Listchar", "listchar")
        self.source = make_source(self.novel)
        self.source.source_slug = "site"
        self.source.save(update_fields=["source_slug"])
        self.chapter = Chapter.objects.create(
            novel_from_source=self.source,
            chapter_id=1,
            url="http://listchar/1",
            title="Chapter 1",
            has_content=True,
        )
        self.novel_url = reverse(
            "api:novel_comments", kwargs={"novel_slug": "listchar"}
        )
        self.chapter_url = reverse(
            "api:chapter_comments",
            kwargs={
                "novel_slug": "listchar",
                "source_slug": "site",
                "chapter_number": 1,
            },
        )

    def test_empty_envelope_exact(self) -> None:
        response = self.client.get(self.novel_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.json()), ENVELOPE_KEYS)
        self.assertEqual(
            response.json(),
            {
                "count": 0,
                "next": None,
                "previous": None,
                "total_pages": 1,
                "results": [],
            },
        )

    def test_populated_thread_key_order_and_shape(self) -> None:
        root = Comment.objects.create(
            novel=self.novel, user=self.user, author_name="lister", message="root"
        )
        reply = Comment.objects.create(
            novel=self.novel, parent=root, author_name="guest", message="reply"
        )
        Comment.objects.create(
            novel=self.novel, parent=reply, author_name="guest", message="nested"
        )
        CommentVote.objects.create(comment=root, user=self.user, vote_type="up")
        CommentVote.objects.create(comment=reply, user=self.user, vote_type="down")
        root.refresh_from_db()

        self.client.force_login(self.user)
        response = self.client.get(self.novel_url)
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        (item,) = body["results"]
        self.assertEqual(list(item), CHAPTER_COMMENT_KEYS)
        self.assertEqual(item["type"], "novel")
        self.assertEqual(item["user_vote"], "up")
        self.assertEqual(
            item["user"],
            {"id": self.user.id, "username": "lister", "profile_pic": None},
        )
        (reply_item,) = item["replies"]
        self.assertEqual(list(reply_item), CHAPTER_COMMENT_KEYS)
        self.assertEqual(reply_item["user_vote"], "down")
        self.assertIsNone(reply_item["user"])
        (nested,) = reply_item["replies"]
        self.assertEqual(list(nested), CHAPTER_COMMENT_KEYS)
        self.assertEqual(nested["replies"], [])
        self.assertIsNone(nested["user_vote"])

        # Anonymous viewers get no user_vote at all.
        self.client.logout()
        anon = self.client.get(self.novel_url).json()["results"][0]
        self.assertIsNone(anon["user_vote"])
        self.assertIsNone(anon["replies"][0]["user_vote"])

    def test_chapter_thread_key_order_and_labels(self) -> None:
        Comment.objects.create(
            chapter=self.chapter, author_name="guest", message="on chapter"
        )
        item = self.client.get(self.chapter_url).json()["results"][0]
        self.assertEqual(list(item), CHAPTER_COMMENT_KEYS)
        self.assertEqual(item["type"], "chapter")
        self.assertEqual(item["chapter_display_title"], "Chapter 1")
        self.assertEqual(item["chapter_id"], 1)
        self.assertEqual(item["source_slug"], "site")
        self.assertEqual(item["source_name"], self.source.external_source.source_name)

    def test_bad_pagination_params_exact_bodies(self) -> None:
        positive = "Must be a positive integer."
        cases = [
            ("page=abc", _invalid("page", positive)),
            ("page=0", _invalid("page", positive)),
            ("page=-1", _invalid("page", positive)),
            ("page=1.5", _invalid("page", positive)),
            ("page=1_0", _invalid("page", positive)),
            ("page=", _invalid("page", positive)),
            ("page=1,2", _invalid("page", positive)),
            ("page_size=abc", _invalid("page_size", positive)),
            ("page_size=0", _invalid("page_size", positive)),
            ("page_size=", _invalid("page_size", positive)),
            ("page_size=101", _invalid("page_size", "Must be at most 100.")),
        ]
        for query, expected in cases:
            with self.subTest(query=query):
                response = self.client.get(f"{self.novel_url}?{query}")
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(response.json(), expected)

    def test_repeated_page_param_last_wins_and_past_end_404(self) -> None:
        Comment.objects.create(novel=self.novel, author_name="guest", message="one")
        self.assertEqual(
            self.client.get(f"{self.novel_url}?page=9&page=1").status_code, 200
        )
        response = self.client.get(f"{self.novel_url}?page=1&page=9")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(), {"detail": "Invalid page.", "code": "not_found"}
        )
        ok = self.client.get(f"{self.novel_url}?page_size=100")
        self.assertEqual(ok.status_code, 200)

    def test_unknown_targets_exact_404_bodies(self) -> None:
        ghost_novel = reverse("api:novel_comments", kwargs={"novel_slug": "ghost"})
        response = self.client.get(ghost_novel)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(),
            {"detail": "No novel found matching 'ghost'.", "code": "not_found"},
        )
        ghost_source = reverse(
            "api:chapter_comments",
            kwargs={
                "novel_slug": "listchar",
                "source_slug": "ghost",
                "chapter_number": 1,
            },
        )
        response = self.client.get(ghost_source)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(),
            {
                "detail": "No NovelFromSource matches the given query.",
                "code": "not_found",
            },
        )
        ghost_chapter = reverse(
            "api:chapter_comments",
            kwargs={
                "novel_slug": "listchar",
                "source_slug": "site",
                "chapter_number": 99,
            },
        )
        response = self.client.get(ghost_chapter)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(),
            {"detail": "No Chapter matches the given query.", "code": "not_found"},
        )

    def test_malformed_path_params_are_plain_404(self) -> None:
        for url in (
            "/novels/ghost.slug/comments/",
            "/novels/listchar/site/chapter/abc/comments/",
            "/novels/listchar/site/chapter/-1/comments/",
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.json(), {"detail": "Not found.", "code": "not_found"}
                )

    def test_invalid_and_valid_token(self) -> None:
        from auth_app.models import ApiToken

        Comment.objects.create(novel=self.novel, author_name="guest", message="one")
        bad = self.client.get(self.novel_url, HTTP_AUTHORIZATION="Token deadbeef")
        self.assertEqual(bad.status_code, 401)
        self.assertEqual(
            bad.json(),
            {"detail": "Invalid token.", "code": "authentication_failed"},
        )
        self.assertEqual(bad.headers["WWW-Authenticate"], "Token")

        token = ApiToken.objects.create(user=self.user)
        ok = self.client.get(self.novel_url, HTTP_AUTHORIZATION=f"Token {token.key}")
        self.assertEqual(ok.status_code, 200)


class CommentAddCharacterizationTests(TestCase):
    def setUp(self) -> None:
        self.user = CustomUser.objects.create_user(username="adder", password="pw")
        self.novel = make_novel("Addchar", "addchar")
        self.source = make_source(self.novel)
        self.source.source_slug = "site"
        self.source.save(update_fields=["source_slug"])
        self.chapter = Chapter.objects.create(
            novel_from_source=self.source,
            chapter_id=1,
            url="http://addchar/1",
            title="Chapter 1",
            has_content=True,
        )
        self.chapter2 = Chapter.objects.create(
            novel_from_source=self.source,
            chapter_id=2,
            url="http://addchar/2",
            title="Chapter 2",
            has_content=True,
        )
        self.novel_add_url = reverse(
            "api:add_novel_comment", kwargs={"novel_slug": "addchar"}
        )
        self.chapter_add_url = reverse(
            "api:add_chapter_comment",
            kwargs={
                "novel_slug": "addchar",
                "source_slug": "site",
                "chapter_number": 1,
            },
        )

    def _post(self, url: str, payload: Any, token_key: str | None = None) -> Any:
        if token_key is not None:
            return self.client.post(
                url,
                data=json.dumps(payload),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Token {token_key}",
            )
        return self.client.post(
            url, data=json.dumps(payload), content_type="application/json"
        )

    def _post_raw(self, url: str, raw: Any) -> Any:
        return self.client.post(url, data=raw, content_type="application/json")

    def test_success_novel_exact_shape_and_key_order(self) -> None:
        response = self._post(
            self.novel_add_url, {"message": " hi ", "author_name": " guest "}
        )
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual(list(body), NOVEL_COMMENT_KEYS)
        self.assertEqual(body["message"], "hi")
        self.assertEqual(body["author_name"], "guest")
        self.assertEqual(body["type"], "novel")
        self.assertIsNone(body["user"])
        self.assertEqual(body["replies"], [])
        self.assertIsNone(body["user_vote"])
        self.assertFalse(body["edited"])
        self.assertEqual(
            (body["upvotes"], body["downvotes"], body["vote_score"]), (0, 0, 0)
        )

    def test_success_chapter_exact_shape_and_key_order(self) -> None:
        response = self._post(
            self.chapter_add_url, {"message": "hi", "author_name": "guest"}
        )
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual(list(body), CHAPTER_COMMENT_KEYS)
        self.assertEqual(body["type"], "chapter")
        self.assertEqual(body["chapter_display_title"], "Chapter 1")
        self.assertEqual(body["chapter_id"], 1)
        self.assertEqual(body["source_slug"], "site")
        self.assertEqual(body["source_name"], self.source.external_source.source_name)

    def test_token_authenticated_autofill_and_no_spoofing(self) -> None:
        from auth_app.models import ApiToken

        token = ApiToken.objects.create(user=self.user)
        for data in (
            {"message": "hi"},
            {"message": "hi", "author_name": None},
            {"message": "hi", "author_name": "   "},
            {"message": "hi", "author_name": "someoneelse"},
        ):
            with self.subTest(data=data):
                response = self._post(self.novel_add_url, data, token_key=token.key)
                self.assertEqual(response.status_code, 201, response.content)
                body = response.json()
                self.assertEqual(body["author_name"], "adder")
                self.assertEqual(
                    body["user"],
                    {"id": self.user.id, "username": "adder", "profile_pic": None},
                )
        comments = Comment.objects.filter(message="hi", novel=self.novel)
        self.assertEqual(comments.count(), 4)
        for comment in comments:
            self.assertEqual(comment.author_name, "adder")
            self.assertEqual(comment.user, self.user)

    def test_author_resolution_exact_bodies(self) -> None:
        required = _invalid(
            "author_name", "Author name is required for anonymous messages"
        )
        for data in (
            {"message": "hi"},
            {"message": "hi", "author_name": None},
            {"message": "hi", "author_name": ""},
            {"message": "hi", "author_name": "   "},
        ):
            with self.subTest(data=data):
                response = self._post(self.novel_add_url, data)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), required)
        impersonation = _invalid(
            "author_name",
            "This name belongs to a registered user. "
            "Please log in or pick another name.",
        )
        for name in ("adder", "ADDER", " adder "):
            with self.subTest(name=name):
                response = self._post(
                    self.novel_add_url, {"message": "hi", "author_name": name}
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), impersonation)
        too_long = _invalid("author_name", "Author name must be at most 100 characters")
        response = self._post(
            self.novel_add_url, {"message": "hi", "author_name": "x" * 101}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), too_long)
        self.client.force_login(self.user)
        response = self._post(
            self.novel_add_url, {"message": "hi", "author_name": "x" * 101}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), too_long)
        self.assertFalse(Comment.objects.exists())

    def test_message_field_exact_bodies_and_coercions(self) -> None:
        cases = [
            ({"author_name": "a"}, _invalid("message", "This field is required.")),
            (
                {"author_name": "a", "message": "   "},
                _invalid("message", "This field may not be blank."),
            ),
            (
                {"author_name": "a", "message": None},
                _invalid("message", "This field may not be null."),
            ),
            (
                {"author_name": "a", "message": True},
                _invalid("message", "Not a valid string."),
            ),
            (
                {"author_name": "a", "message": ["x"]},
                _invalid("message", "Not a valid string."),
            ),
            (
                {"author_name": "a", "message": {"x": 1}},
                _invalid("message", "Not a valid string."),
            ),
            (
                {"author_name": "a", "message": "x" * (MAX_MESSAGE_LENGTH + 1)},
                _invalid(
                    "message",
                    f"Ensure this field has no more than {MAX_MESSAGE_LENGTH} characters.",
                ),
            ),
        ]
        for data, expected in cases:
            with self.subTest(data=str(data)[:60]):
                response = self._post(self.novel_add_url, data)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(response.json(), expected)
        self.assertFalse(Comment.objects.exists())
        numeric = self._post(self.novel_add_url, {"message": 123, "author_name": 456})
        self.assertEqual(numeric.status_code, 201, numeric.content)
        self.assertEqual(numeric.json()["message"], "123")
        self.assertEqual(numeric.json()["author_name"], "456")

    def test_contains_spoiler_coercions_and_invalid(self) -> None:
        valid_cases: list[tuple[Any, bool]] = [
            (True, True),
            (False, False),
            (1, True),
            (0, False),
            ("true", True),
            ("false", False),
            ("True", True),
            ("1", True),
            ("0", False),
            ("yes", True),
            ("no", False),
        ]
        for value, expected in valid_cases:
            with self.subTest(value=value):
                response = self._post(
                    self.novel_add_url,
                    {
                        "message": "hi",
                        "author_name": "a",
                        "contains_spoiler": value,
                    },
                )
                self.assertEqual(response.status_code, 201, response.content)
                self.assertIs(response.json()["contains_spoiler"], expected)
        invalid = _invalid("contains_spoiler", "Must be a valid boolean.")
        for value in ("not-a-bool", 2, [], {}):
            with self.subTest(value=value):
                response = self._post(
                    self.novel_add_url,
                    {
                        "message": "hi",
                        "author_name": "a",
                        "contains_spoiler": value,
                    },
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), invalid)
        null_response = self._post(
            self.novel_add_url,
            {"message": "hi", "author_name": "a", "contains_spoiler": None},
        )
        self.assertEqual(null_response.status_code, 400)
        self.assertEqual(
            null_response.json(),
            _invalid("contains_spoiler", "This field may not be null."),
        )

    def test_parent_id_variants(self) -> None:
        root = Comment.objects.create(
            novel=self.novel, author_name="guest", message="root"
        )
        ok = self._post(
            self.novel_add_url,
            {"message": "r", "author_name": "a", "parent_id": root.id.int},
        )
        self.assertEqual(ok.status_code, 201, ok.content)
        self.assertEqual(Comment.objects.get(id=ok.json()["id"]).parent_id, root.id)
        for data in (
            {"message": "r", "author_name": "a", "parent_id": None},
            {"message": "r", "author_name": "a"},
        ):
            response = self._post(self.novel_add_url, data)
            self.assertEqual(response.status_code, 201)
            self.assertIsNone(Comment.objects.get(id=response.json()["id"]).parent_id)
        invalid = _invalid("parent_id", "Must be a valid UUID.")
        for parent_id in ("not-a-uuid", ["x"], 1.5):
            with self.subTest(parent_id=parent_id):
                response = self._post(
                    self.novel_add_url,
                    {"message": "r", "author_name": "a", "parent_id": parent_id},
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), invalid)
        unknown = self._post(
            self.novel_add_url,
            {
                "message": "r",
                "author_name": "a",
                "parent_id": str(uuid.uuid4()),
            },
        )
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(
            unknown.json(),
            {"detail": "No Comment matches the given query.", "code": "not_found"},
        )
        # A deleted parent is unknown too.
        doomed = Comment.objects.create(
            novel=self.novel, author_name="guest", message="doomed"
        )
        doomed_id = doomed.id
        doomed.delete()
        deleted = self._post(
            self.novel_add_url,
            {"message": "r", "author_name": "a", "parent_id": str(doomed_id)},
        )
        self.assertEqual(deleted.status_code, 404)
        self.assertEqual(deleted.json(), unknown.json())

    def test_reply_inherits_parent_target_across_routes(self) -> None:
        chapter_root = Comment.objects.create(
            chapter=self.chapter, author_name="guest", message="chapter root"
        )
        # On the novel route a reply to a chapter comment becomes a chapter
        # comment, with the chapter labels.
        response = self._post(
            self.novel_add_url,
            {
                "message": "r",
                "author_name": "a",
                "parent_id": str(chapter_root.id),
            },
        )
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertEqual(list(body), CHAPTER_COMMENT_KEYS)
        self.assertEqual(body["type"], "chapter")
        self.assertEqual(body["chapter_id"], 1)
        created = Comment.objects.get(id=body["id"])
        self.assertEqual(created.chapter_id, self.chapter.id)
        self.assertIsNone(created.novel_id)
        self.assertEqual(created.parent_id, chapter_root.id)

        # On the chapter route the parent must belong to that chapter number:
        # a novel comment and a chapter-2 comment are both 404.
        novel_root = Comment.objects.create(
            novel=self.novel, author_name="guest", message="novel root"
        )
        chapter2_root = Comment.objects.create(
            chapter=self.chapter2, author_name="guest", message="chapter2 root"
        )
        for parent in (novel_root, chapter2_root):
            with self.subTest(parent=parent.id):
                response = self._post(
                    self.chapter_add_url,
                    {
                        "message": "r",
                        "author_name": "a",
                        "parent_id": str(parent.id),
                    },
                )
                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.json(),
                    {
                        "detail": "No comment matches the given query.",
                        "code": "not_found",
                    },
                )

    def test_reply_on_chapter_route_ignores_the_source_slug(self) -> None:
        root = Comment.objects.create(
            chapter=self.chapter, author_name="guest", message="root"
        )
        url = reverse(
            "api:add_chapter_comment",
            kwargs={
                "novel_slug": "addchar",
                "source_slug": "ghost",
                "chapter_number": 1,
            },
        )
        response = self._post(
            url,
            {"message": "r", "author_name": "a", "parent_id": str(root.id)},
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["source_slug"], "site")

    def test_unknown_targets_and_validation_precedence(self) -> None:
        ghost_add = reverse("api:add_novel_comment", kwargs={"novel_slug": "ghost"})
        # Field/author validation runs before the novel lookup.
        response = self._post(ghost_add, {"message": "hi"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json(),
            _invalid("author_name", "Author name is required for anonymous messages"),
        )
        self.assertEqual(self._post(ghost_add, {"author_name": "a"}).status_code, 400)
        # A valid body reaches the novel lookup (before any parent lookup).
        response = self._post(
            ghost_add,
            {
                "message": "hi",
                "author_name": "a",
                "parent_id": str(uuid.uuid4()),
            },
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(),
            {"detail": "No novel found matching 'ghost'.", "code": "not_found"},
        )
        # Without a parent, the source and chapter of the route are checked.
        ghost_source = reverse(
            "api:add_chapter_comment",
            kwargs={
                "novel_slug": "addchar",
                "source_slug": "ghost",
                "chapter_number": 1,
            },
        )
        response = self._post(ghost_source, {"message": "hi", "author_name": "a"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(),
            {
                "detail": "No NovelFromSource matches the given query.",
                "code": "not_found",
            },
        )
        ghost_chapter = reverse(
            "api:add_chapter_comment",
            kwargs={
                "novel_slug": "addchar",
                "source_slug": "site",
                "chapter_number": 99,
            },
        )
        response = self._post(ghost_chapter, {"message": "hi", "author_name": "a"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(),
            {"detail": "No Chapter matches the given query.", "code": "not_found"},
        )

    def test_unknown_fields_are_ignored(self) -> None:
        response = self._post(
            self.novel_add_url,
            {"message": "hi", "author_name": "a", "surprise": 1, "user": 999},
        )
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(response.json()["user"])

    def test_malformed_empty_and_nonobject_bodies(self) -> None:
        malformed = self._post_raw(self.novel_add_url, "{not json")
        self.assertEqual(malformed.status_code, 400)
        self.assertEqual(malformed.json()["code"], "parse_error")
        self.assertTrue(malformed.json()["detail"].startswith("JSON parse error -"))
        empty = self._post_raw(self.novel_add_url, b"")
        self.assertEqual(empty.status_code, 400, empty.content)
        self.assertEqual(empty.json(), _invalid("message", "This field is required."))
        # Ported characterization (accepted difference, same as chat and
        # the downloader's required-field operations): the published API detailed
        # "Invalid data. Expected a dictionary, but got list." (and
        # "No data provided" for null); Ninja reports the missing
        # required field instead and cannot reconstruct the received
        # type from its errors. The body is still rejected, not accepted.
        for raw in ("[1, 2]", '"hi"', "123", "null", "true"):
            with self.subTest(raw=raw):
                response = self._post_raw(self.novel_add_url, raw)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(
                    response.json(),
                    _invalid("message", "This field is required."),
                )
        self.assertFalse(Comment.objects.exists())

    def test_form_body_rejected_and_text_plain_json_accepted(self) -> None:
        # Ported characterization (accepted difference, same as chat and
        # downloader): the published API accepted form/multipart bodies;
        # Ninja parses the body as JSON regardless of content type and
        # has no form parser, so a form body is now a 400 parse error
        # and text/plain JSON is accepted. The frontend sends JSON.
        form_response = self.client.post(
            self.novel_add_url, data={"message": "hi", "author_name": "a"}
        )
        self.assertEqual(form_response.status_code, 400, form_response.content)
        self.assertEqual(form_response.json()["code"], "parse_error")
        text_response = self.client.post(
            self.novel_add_url,
            data=json.dumps({"message": "hi", "author_name": "a"}),
            content_type="text/plain",
        )
        self.assertEqual(text_response.status_code, 201, text_response.content)

    def test_invalid_token_and_session_csrf(self) -> None:
        bad = self._post(
            self.novel_add_url,
            {"message": "hi", "author_name": "a"},
            token_key="deadbeef",
        )
        self.assertEqual(bad.status_code, 401)
        self.assertEqual(
            bad.json(),
            {"detail": "Invalid token.", "code": "authentication_failed"},
        )
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        response = csrf_client.post(
            self.novel_add_url,
            data=json.dumps({"message": "hi"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "permission_denied")
        self.assertTrue(response.json()["detail"].startswith("CSRF Failed:"))
        anon_csrf = Client(enforce_csrf_checks=True)
        ok = anon_csrf.post(
            self.novel_add_url,
            data=json.dumps({"message": "hi", "author_name": "a"}),
            content_type="application/json",
        )
        self.assertEqual(ok.status_code, 201)


class CommentVoteCharacterizationTests(TestCase):
    def setUp(self) -> None:
        self.user = CustomUser.objects.create_user(username="voterchar", password="pw")
        self.novel = make_novel("Votechar", "votechar")
        self.comment = Comment.objects.create(
            novel=self.novel, author_name="guest", message="hello"
        )
        self.vote_url = reverse(
            "api:vote_comment", kwargs={"comment_id": self.comment.id}
        )

    def _post(self, payload: Any, url: str | None = None) -> Any:
        return self.client.post(
            url or self.vote_url,
            data=json.dumps(payload),
            content_type="application/json",
        )

    def _post_raw(self, raw: Any, url: str | None = None) -> Any:
        return self.client.post(
            url or self.vote_url, data=raw, content_type="application/json"
        )

    def test_success_shape_key_order_and_toggle_off(self) -> None:
        up = self._post({"vote_type": "up"})
        self.assertEqual(up.status_code, 200, up.content)
        body = up.json()
        self.assertEqual(list(body), VOTE_SUMMARY_KEYS)
        self.assertEqual(
            body,
            {
                "upvotes": 1,
                "downvotes": 0,
                "vote_score": 1,
                "id": str(self.comment.id),
                "user_vote": "up",
            },
        )
        again = self._post({"vote_type": "up"})
        self.assertEqual(again.status_code, 200)
        self.assertEqual(list(again.json()), VOTE_SUMMARY_KEYS)
        self.assertEqual(
            (again.json()["upvotes"], again.json()["user_vote"]), (0, None)
        )

    def test_vote_type_field_exact_bodies(self) -> None:
        cases = [
            ({}, _invalid("vote_type", "This field is required.")),
            (
                {"vote_type": None},
                _invalid("vote_type", "This field may not be null."),
            ),
            (
                {"vote_type": "sideways"},
                _invalid("vote_type", '"sideways" is not a valid choice.'),
            ),
            (
                {"vote_type": 123},
                _invalid("vote_type", '"123" is not a valid choice.'),
            ),
            (
                {"vote_type": "UP"},
                _invalid("vote_type", '"UP" is not a valid choice.'),
            ),
        ]
        for data, expected in cases:
            with self.subTest(data=data):
                response = self._post(data)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(response.json(), expected)
        self.assertFalse(CommentVote.objects.exists())

    def test_unknown_and_malformed_ids(self) -> None:
        unknown = self._post(
            {"vote_type": "up"},
            url=reverse("api:vote_comment", kwargs={"comment_id": uuid.uuid4()}),
        )
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(
            unknown.json(),
            {"detail": "No Comment matches the given query.", "code": "not_found"},
        )
        malformed = self.client.post(
            "/comments/not-a-uuid/vote/",
            data=json.dumps({"vote_type": "up"}),
            content_type="application/json",
        )
        self.assertEqual(malformed.status_code, 404)
        self.assertEqual(
            malformed.json(), {"detail": "Not found.", "code": "not_found"}
        )

    def test_malformed_empty_and_nonobject_bodies(self) -> None:
        malformed = self._post_raw("{not json")
        self.assertEqual(malformed.status_code, 400)
        self.assertEqual(malformed.json()["code"], "parse_error")
        self.assertTrue(malformed.json()["detail"].startswith("JSON parse error -"))
        empty = self._post_raw(b"")
        self.assertEqual(empty.status_code, 400, empty.content)
        self.assertEqual(empty.json(), _invalid("vote_type", "This field is required."))
        # Ported characterization (accepted difference, as in
        # CommentAddCharacterizationTests): a non-object body reports
        # the missing required field, not the published "Invalid data..." text.
        for raw in ("[1]", '"x"', "123", "null", "true"):
            with self.subTest(raw=raw):
                response = self._post_raw(raw)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(
                    response.json(),
                    _invalid("vote_type", "This field is required."),
                )
        self.assertFalse(CommentVote.objects.exists())

    def test_anonymous_vote_without_ip_is_400(self) -> None:
        response = self.client.post(
            self.vote_url,
            data=json.dumps({"vote_type": "up"}),
            content_type="application/json",
            REMOTE_ADDR="",
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(
            response.json(),
            {"detail": "Could not identify the voter.", "code": "invalid"},
        )
        self.assertFalse(CommentVote.objects.exists())

    def test_invalid_token_is_401(self) -> None:
        response = self.client.post(
            self.vote_url,
            data=json.dumps({"vote_type": "up"}),
            content_type="application/json",
            HTTP_AUTHORIZATION="Token deadbeef",
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.json(),
            {"detail": "Invalid token.", "code": "authentication_failed"},
        )


class CommentEditCharacterizationTests(TestCase):
    def setUp(self) -> None:
        self.owner = CustomUser.objects.create_user(
            username="editchar", email="editchar@example.com", password="pw"
        )
        self.other = CustomUser.objects.create_user(
            username="editother", email="editother@example.com", password="pw"
        )
        self.novel = make_novel("Editchar", "editchar")
        self.source = make_source(self.novel)
        self.source.source_slug = "site"
        self.source.save(update_fields=["source_slug"])
        self.chapter = Chapter.objects.create(
            novel_from_source=self.source,
            chapter_id=1,
            url="http://editchar/1",
            title="Chapter 1",
            has_content=True,
        )
        self.comment = Comment.objects.create(
            novel=self.novel,
            user=self.owner,
            author_name="editchar",
            message="original",
            contains_spoiler=True,
        )

    def _put(self, comment_id: Any, payload: Any, token_key: str | None = None) -> Any:
        url = reverse("api:edit_comment", kwargs={"comment_id": comment_id})
        if token_key is not None:
            return self.client.put(
                url,
                data=json.dumps(payload),
                content_type="application/json",
                HTTP_AUTHORIZATION=f"Token {token_key}",
            )
        return self.client.put(
            url, data=json.dumps(payload), content_type="application/json"
        )

    def test_owner_success_exact_shape_spoiler_kept_and_vote_hidden(self) -> None:
        CommentVote.objects.create(
            comment=self.comment, user=self.owner, vote_type="up"
        )
        self.comment.refresh_from_db()
        self.client.force_login(self.owner)
        response = self._put(self.comment.id, {"message": " changed "})
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(list(body), NOVEL_COMMENT_KEYS)
        self.assertEqual(body["message"], "changed")
        self.assertTrue(body["edited"])
        # Absent flag keeps the current value.
        self.assertTrue(body["contains_spoiler"])
        # The edit response never reports the viewer's vote.
        self.assertIsNone(body["user_vote"])
        self.assertEqual(body["upvotes"], 1)

    def test_chapter_comment_edit_returns_chapter_shape(self) -> None:
        chapter_comment = Comment.objects.create(
            chapter=self.chapter,
            user=self.owner,
            author_name="editchar",
            message="original",
        )
        self.client.force_login(self.owner)
        response = self._put(chapter_comment.id, {"message": "changed"})
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(list(body), CHAPTER_COMMENT_KEYS)
        self.assertEqual(body["type"], "chapter")
        self.assertEqual(body["source_slug"], "site")
        self.assertEqual(body["chapter_display_title"], "Chapter 1")

    def test_auth_and_ownership_exact_bodies(self) -> None:
        anonymous = self._put(self.comment.id, {"message": "changed"})
        self.assertEqual(anonymous.status_code, 401)
        self.assertEqual(
            anonymous.json(),
            {
                "detail": "Authentication credentials were not provided.",
                "code": "not_authenticated",
            },
        )
        self.assertEqual(anonymous.headers["WWW-Authenticate"], "Token")
        bad_token = self._put(
            self.comment.id, {"message": "changed"}, token_key="deadbeef"
        )
        self.assertEqual(bad_token.status_code, 401)
        self.assertEqual(bad_token.json()["code"], "authentication_failed")
        forbidden_body = {
            "detail": "You can only edit your own comments",
            "code": "permission_denied",
        }
        self.client.force_login(self.other)
        response = self._put(self.comment.id, {"message": "changed"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), forbidden_body)
        # A guest-authored comment has no owner: nobody may edit it.
        guest = Comment.objects.create(
            novel=self.novel, author_name="guest", message="guest original"
        )
        self.client.force_login(self.owner)
        response = self._put(guest.id, {"message": "changed"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), forbidden_body)

    def test_field_validation_exact_bodies_and_coercions(self) -> None:
        self.client.force_login(self.owner)
        cases = [
            ({}, _invalid("message", "This field is required.")),
            (
                {"message": "   "},
                _invalid("message", "This field may not be blank."),
            ),
            (
                {"message": None},
                _invalid("message", "This field may not be null."),
            ),
            (
                {"message": True},
                _invalid("message", "Not a valid string."),
            ),
            (
                {"message": "x" * (MAX_MESSAGE_LENGTH + 1)},
                _invalid(
                    "message",
                    f"Ensure this field has no more than {MAX_MESSAGE_LENGTH} characters.",
                ),
            ),
            (
                {"message": "ok", "contains_spoiler": None},
                _invalid("contains_spoiler", "This field may not be null."),
            ),
            (
                {"message": "ok", "contains_spoiler": "banana"},
                _invalid("contains_spoiler", "Must be a valid boolean."),
            ),
        ]
        for data, expected in cases:
            with self.subTest(data=str(data)[:50]):
                response = self._put(self.comment.id, data)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(response.json(), expected)
                self.comment.refresh_from_db()
                self.assertEqual(self.comment.message, "original")
                self.assertFalse(self.comment.edited)
        numeric = self._put(self.comment.id, {"message": 123})
        self.assertEqual(numeric.status_code, 200)
        self.assertEqual(numeric.json()["message"], "123")

    def test_unknown_and_malformed_ids_are_404(self) -> None:
        self.client.force_login(self.owner)
        unknown = self._put(uuid.uuid4(), {"message": "changed"})
        self.assertEqual(unknown.status_code, 404)
        self.assertEqual(
            unknown.json(),
            {"detail": "No Comment matches the given query.", "code": "not_found"},
        )
        malformed = self.client.put(
            "/comments/not-a-uuid/edit/",
            data=json.dumps({"message": "changed"}),
            content_type="application/json",
        )
        self.assertEqual(malformed.status_code, 404)
        self.assertEqual(
            malformed.json(), {"detail": "Not found.", "code": "not_found"}
        )

    def test_validation_precedes_existence_and_ownership(self) -> None:
        # Ported characterization (accepted difference, same as chat):
        # The published API loaded the comment and checked ownership before the
        # input was validated (403/404 below); Ninja validates the payload
        # before the view runs, so an invalid body is a 400 that leaks
        # nothing.
        expected = _invalid("message", "This field is required.")
        self.client.force_login(self.other)
        response = self._put(self.comment.id, {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), expected)
        self.client.force_login(self.owner)
        response = self._put(uuid.uuid4(), {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), expected)

    def test_nonobject_and_malformed_bodies(self) -> None:
        self.client.force_login(self.owner)
        url = reverse("api:edit_comment", kwargs={"comment_id": self.comment.id})
        malformed = self.client.put(
            url, data="{not json", content_type="application/json"
        )
        self.assertEqual(malformed.status_code, 400)
        self.assertEqual(malformed.json()["code"], "parse_error")
        nonobject = self.client.put(url, data="[1, 2]", content_type="application/json")
        self.assertEqual(nonobject.status_code, 400, nonobject.content)
        # Ported characterization (accepted difference, as in the add
        # tests): Ninja reports the missing required field instead of
        # the published "Invalid data. Expected a dictionary, but got list.".
        self.assertEqual(
            nonobject.json(), _invalid("message", "This field is required.")
        )
        self.comment.refresh_from_db()
        self.assertEqual(self.comment.message, "original")

    def test_valid_token_can_edit_own_comment(self) -> None:
        from auth_app.models import ApiToken

        token = ApiToken.objects.create(user=self.owner)
        response = self._put(
            self.comment.id,
            {"message": "changed by token"},
            token_key=token.key,
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["message"], "changed by token")
