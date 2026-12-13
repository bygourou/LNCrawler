"""Tests for the admin Operations page and the author soft delete actions."""

from collections.abc import Callable
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import formats, timezone

from auth_app.models import CustomUser
from lncrawler_api.models import Author, HarvestConfig, ScheduledTask


def make_staff(username: str, *codenames: str) -> CustomUser:
    """A staff user holding the given lncrawler_api permissions (no superuser bypass)."""
    user = get_user_model().objects.create_user(
        username, f"{username}@example.com", "pw", is_staff=True
    )
    for codename in codenames:
        user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="lncrawler_api", codename=codename
            )
        )
    return user


class OperationsPageTests(TestCase):
    def setUp(self) -> None:
        user = get_user_model().objects.create_superuser(
            "ops-admin", "ops@example.com", "pw"
        )
        self.client.force_login(user)
        self.url = reverse("admin:lncrawler_api_scheduledtask_management")
        self.home = reverse("admin:index")

    def test_page_renders_and_lists_the_last_run(self) -> None:
        last_run = timezone.now() - timedelta(hours=2)
        ScheduledTask.objects.create(
            name="prune_jobs",
            interval_seconds=86400,
            last_run_at=last_run,
            next_run_at=timezone.now() + timedelta(hours=22),
        )
        ScheduledTask.objects.create(
            name="prune_epub_cache",
            interval_seconds=86400,
            next_run_at=timezone.now(),
        )

        response = self.client.get(self.home)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Scheduled tasks")
        self.assertContains(response, "Last run")
        self.assertContains(response, formats.localize(timezone.localtime(last_run)))
        self.assertContains(response, "never")
        self.assertNotContains(response, "Library import")
        self.assertNotContains(response, "Test a source")

    def test_only_registered_tasks_are_listed(self) -> None:
        ScheduledTask.objects.create(
            name="update_popular_sources",
            interval_seconds=3600,
            next_run_at=timezone.now(),
        )

        response = self.client.get(self.home)

        self.assertNotContains(response, "update_popular_sources")

    def test_failed_task_links_to_its_change_page(self) -> None:
        task = ScheduledTask.objects.create(
            name="prune_jobs",
            interval_seconds=86400,
            next_run_at=timezone.now(),
            status="failed",
            error_message="boom",
        )

        response = self.client.get(self.home)

        change_url = reverse("admin:lncrawler_api_scheduledtask_change", args=[task.pk])
        self.assertContains(response, f'href="{change_url}"')
        self.assertContains(response, ">failed</a>")

    def test_run_task_pulls_next_run_at_forward(self) -> None:
        task = ScheduledTask.objects.create(
            name="prune_jobs",
            interval_seconds=86400,
            next_run_at=timezone.now() + timedelta(days=1),
            status="failed",
            error_message="boom",
        )

        response = self.client.post(self.url, {"action": "run_task", "name": task.name})

        self.assertEqual(response.status_code, 302)
        task.refresh_from_db()
        self.assertLessEqual(task.next_run_at, timezone.now())
        # Only next_run_at moves; the status and the error are left for the scheduler to write.
        self.assertEqual(task.status, "failed")
        self.assertEqual(task.error_message, "boom")

    def test_run_task_leaves_a_running_task_with_a_live_lock_alone(self) -> None:
        lock_until = timezone.now() + timedelta(minutes=10)
        later = timezone.now() + timedelta(days=1)
        task = ScheduledTask.objects.create(
            name="prune_jobs",
            interval_seconds=86400,
            next_run_at=later,
            status="running",
            locked_until=lock_until,
            worker_id="worker-1",
        )

        response = self.client.post(
            self.url,
            {"action": "run_task", "name": task.name},
            follow=True,
        )

        self.assertContains(response, "&#x27;prune_jobs&#x27; is already running.")
        task.refresh_from_db()
        self.assertEqual(task.status, "running")
        self.assertEqual(task.locked_until, lock_until)
        self.assertEqual(task.worker_id, "worker-1")
        self.assertEqual(task.next_run_at, later)

    def test_run_task_pulls_next_run_at_forward_for_a_running_task_with_an_expired_lock(
        self,
    ) -> None:
        lock_until = timezone.now() - timedelta(minutes=5)
        task = ScheduledTask.objects.create(
            name="prune_jobs",
            interval_seconds=86400,
            next_run_at=timezone.now() + timedelta(days=1),
            status="running",
            locked_until=lock_until,
            worker_id="worker-1",
        )

        self.client.post(self.url, {"action": "run_task", "name": task.name})

        task.refresh_from_db()
        self.assertLessEqual(task.next_run_at, timezone.now())
        # The expired lock is left for acquire_lock to take over, so the status is not rewritten here.
        self.assertEqual(task.status, "running")
        self.assertEqual(task.locked_until, lock_until)

    def test_run_task_refuses_a_name_the_scheduler_does_not_run(self) -> None:
        later = timezone.now() + timedelta(days=1)
        task = ScheduledTask.objects.create(
            name="update_popular_sources",
            interval_seconds=3600,
            next_run_at=later,
        )

        response = self.client.post(
            self.url,
            {"action": "run_task", "name": task.name},
            follow=True,
        )

        self.assertContains(
            response, "No task named &#x27;update_popular_sources&#x27;."
        )
        task.refresh_from_db()
        self.assertEqual(task.next_run_at, later)

    def test_harvest_actions_are_refused_without_change_harvestconfig(self) -> None:
        config = HarvestConfig.get_solo()
        enabled, concurrency = config.enabled, config.max_concurrent
        self.client.force_login(make_staff("ops-viewer", "change_scheduledtask"))

        for data in (
            {"action": "toggle_harvest"},
            {"action": "set_concurrency", "max_concurrent": "9"},
            {"action": "run_scan"},
        ):
            with self.subTest(action=data["action"]):
                response = self.client.post(self.url, data, follow=True)
                self.assertContains(
                    response, "You need permission to change the harvest settings."
                )
                self.assertNotContains(response, "Harvest scan started")

        config.refresh_from_db()
        self.assertEqual(
            (config.enabled, config.max_concurrent), (enabled, concurrency)
        )

    def test_harvest_toggle_works_with_change_harvestconfig(self) -> None:
        self.client.force_login(
            make_staff("harvest-ops", "change_scheduledtask", "change_harvestconfig")
        )
        enabled = HarvestConfig.get_solo().enabled

        self.client.post(self.url, {"action": "toggle_harvest"})

        self.assertNotEqual(HarvestConfig.get_solo().enabled, enabled)

    def test_run_scan_button_is_hidden_without_change_harvestconfig(self) -> None:
        self.assertContains(self.client.get(self.home), "Run scan now")
        self.client.force_login(make_staff("task-ops", "change_scheduledtask"))

        response = self.client.get(self.home)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Scheduled tasks")
        self.assertNotContains(response, "Run scan now")
        self.assertNotContains(response, 'name="max_concurrent"')
        self.assertNotContains(response, 'value="toggle_harvest"')

    def test_scheduled_task_changelist_redirects_to_the_home(self) -> None:
        response = self.client.get(
            reverse("admin:lncrawler_api_scheduledtask_changelist")
        )

        self.assertRedirects(response, self.home, fetch_redirect_response=False)

    def test_scheduled_task_change_page_still_works(self) -> None:
        task = ScheduledTask.objects.create(
            name="prune_jobs",
            interval_seconds=86400,
            next_run_at=timezone.now(),
        )

        response = self.client.get(
            reverse("admin:lncrawler_api_scheduledtask_change", args=[task.pk])
        )

        self.assertEqual(response.status_code, 200)


def _in_calling_thread(target: Callable[[], None]) -> None:
    """Stands in for the daemon-thread seam: runs the target in the calling thread."""
    target()


@patch("lncrawler_api.admin.scheduler_admin._in_thread", _in_calling_thread)
@patch("lncrawler_api.admin.scheduler_admin.connection")
class RunScanAdvisoryLockTests(TestCase):
    def setUp(self) -> None:
        user = get_user_model().objects.create_superuser(
            "scan-admin", "scan@example.com", "pw"
        )
        self.client.force_login(user)
        self.url = reverse("admin:lncrawler_api_scheduledtask_management")

    @patch("lncrawler_api.services.harvest_service.release_scan_lock")
    @patch("lncrawler_api.services.harvest_service.run_scan_subprocess")
    @patch(
        "lncrawler_api.services.harvest_service.acquire_scan_lock", return_value=False
    )
    def test_scan_is_skipped_when_the_advisory_lock_is_held(
        self,
        acquire: MagicMock,
        run_scan: MagicMock,
        release: MagicMock,
        _connection: MagicMock,
    ) -> None:
        with self.assertLogs("lncrawler_api.harvest", "INFO") as logs:
            response = self.client.post(self.url, {"action": "run_scan"}, follow=True)

        self.assertContains(response, "Harvest scan started in the background.")
        run_scan.assert_not_called()
        release.assert_not_called()
        self.assertTrue(any("skipped" in line for line in logs.output))

    @patch("lncrawler_api.services.harvest_service.release_scan_lock")
    @patch("lncrawler_api.services.harvest_service.run_scan_subprocess")
    @patch(
        "lncrawler_api.services.harvest_service.acquire_scan_lock", return_value=True
    )
    def test_scan_runs_and_releases_the_advisory_lock(
        self,
        acquire: MagicMock,
        run_scan: MagicMock,
        release: MagicMock,
        _connection: MagicMock,
    ) -> None:
        self.client.post(self.url, {"action": "run_scan"})

        run_scan.assert_called_once_with()
        release.assert_called_once_with()


class AuthorSoftDeleteAdminTests(TestCase):
    def setUp(self) -> None:
        user = get_user_model().objects.create_superuser(
            "author-admin", "author@example.com", "pw"
        )
        self.client.force_login(user)
        self.url = reverse("admin:lncrawler_api_author_changelist")
        self.author = Author.objects.create(name="Kiyoshi")

    def test_soft_delete_then_restore(self) -> None:
        response = self.client.post(
            self.url,
            {"action": "soft_delete_selected", "_selected_action": [self.author.pk]},
            follow=True,
        )

        self.assertContains(response, "Soft-deleted 1 author(s)")
        self.assertTrue(Author.all_objects.get(pk=self.author.pk).is_blocked)
        self.assertFalse(Author.objects.filter(pk=self.author.pk).exists())

        response = self.client.post(
            self.url,
            {"action": "restore_selected", "_selected_action": [self.author.pk]},
            follow=True,
        )

        self.assertContains(response, "Restored 1 author(s).")
        self.assertFalse(Author.all_objects.get(pk=self.author.pk).is_blocked)
        self.assertTrue(Author.objects.filter(pk=self.author.pk).exists())

    def test_autocomplete_offers_only_visible_authors_but_the_list_keeps_deleted_ones(
        self,
    ) -> None:
        autocomplete = reverse("admin:autocomplete")
        params = {
            "app_label": "lncrawler_api",
            "model_name": "novelfromsource",
            "field_name": "authors",
            "term": "Kiyoshi",
        }
        self.assertEqual(
            len(self.client.get(autocomplete, params).json()["results"]), 1
        )

        self.client.post(
            self.url,
            {"action": "soft_delete_selected", "_selected_action": [self.author.pk]},
        )

        self.assertEqual(self.client.get(autocomplete, params).json()["results"], [])
        self.assertContains(self.client.get(self.url), "Kiyoshi")

    def test_changelist_shows_the_deleted_filter(self) -> None:
        response = self.client.get(self.url)

        self.assertContains(response, "By Deleted")
