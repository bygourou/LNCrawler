import json
from typing import Any

from django.test import Client, TestCase
from django.urls import reverse

from auth_app.models import CustomUser
from lncrawler_api.models.users_models import ReaderSettingsSlot
from lncrawler_api.services.library import READER_SETTINGS_MAX_BYTES
from lncrawler_api.tests.helpers import payload


class ReaderSettingsTests(TestCase):
    def setUp(self) -> None:
        self.user = CustomUser.objects.create_user(
            username="reader", email="reader@example.com", password="x"
        )
        self.other = CustomUser.objects.create_user(
            username="other", email="other@example.com", password="x"
        )
        self.client.force_login(self.user)

    def slot_url(self, slot: str = "desktop") -> str:
        return reverse("api:reader_settings_slot", kwargs={"slot": slot})

    def put(
        self,
        data: Any,
        base_revision: int | None,
        slot: str = "desktop",
        schema_version: int = 1,
    ) -> Any:  # test-client response (django-stubs gap, cf. helpers.payload)
        return self.client.put(
            self.slot_url(slot),
            data=json.dumps(
                {
                    "data": data,
                    "schema_version": schema_version,
                    "base_revision": base_revision,
                }
            ),
            content_type="application/json",
        )

    def test_requires_authentication(self) -> None:
        anonymous = Client()
        self.assertEqual(anonymous.get(self.slot_url()).status_code, 401)
        self.assertEqual(
            anonymous.get(reverse("api:list_reader_settings")).status_code, 401
        )

    def test_missing_copy_is_404(self) -> None:
        self.assertEqual(self.client.get(self.slot_url()).status_code, 404)

    def test_first_save_creates_revision_1(self) -> None:
        response = self.put({"fontSize": 20}, None)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["revision"], 1)

        response = self.client.get(self.slot_url())
        self.assertEqual(payload(response)["data"], {"fontSize": 20})
        self.assertEqual(payload(response)["revision"], 1)

    def test_save_from_current_revision_increments(self) -> None:
        self.put({"fontSize": 20}, None)
        response = self.put({"fontSize": 22}, 1)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload(response)["revision"], 2)
        self.assertEqual(payload(response)["data"], {"fontSize": 22})

    def test_stale_revision_is_refused_with_current_copy(self) -> None:
        self.put({"fontSize": 20}, None)
        self.put({"fontSize": 22}, 1)

        response = self.put({"fontSize": 30}, 1)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(payload(response)["code"], "revision_conflict")
        self.assertEqual(payload(response)["context"]["revision"], 2)
        self.assertEqual(payload(response)["context"]["data"], {"fontSize": 22})
        self.assertEqual(
            ReaderSettingsSlot.objects.get(user=self.user).data, {"fontSize": 22}
        )

    def test_first_save_cannot_overwrite_an_existing_copy(self) -> None:
        # A device that never saw the server copy sends null: it must not replace it
        self.put({"fontSize": 20}, None)
        response = self.put({"fontSize": 16}, None)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(payload(response)["code"], "revision_conflict")
        self.assertEqual(payload(response)["context"]["data"], {"fontSize": 20})

    def test_revision_without_copy_is_refused(self) -> None:
        response = self.put({"fontSize": 20}, 3)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(payload(response)["code"], "revision_conflict")
        self.assertEqual(payload(response)["context"], {"revision": None})
        self.assertFalse(ReaderSettingsSlot.objects.exists())

    def test_device_types_are_separate(self) -> None:
        self.put({"fontSize": 20}, None, slot="desktop")
        self.put({"fontSize": 16}, None, slot="mobile")

        self.assertEqual(
            payload(self.client.get(self.slot_url("desktop")))["data"], {"fontSize": 20}
        )
        self.assertEqual(
            payload(self.client.get(self.slot_url("mobile")))["data"], {"fontSize": 16}
        )
        listing = payload(self.client.get(reverse("api:list_reader_settings")))
        self.assertEqual([row["slot"] for row in listing], ["desktop", "mobile"])
        self.assertNotIn("data", listing[0])

    def test_unknown_device_type_is_404(self) -> None:
        self.assertEqual(self.client.get(self.slot_url("tablet")).status_code, 404)
        self.assertEqual(self.put({}, None, slot="tablet").status_code, 404)

    def test_invalid_payloads_are_refused(self) -> None:
        self.assertEqual(self.put(["not", "an", "object"], None).status_code, 400)
        self.assertEqual(
            self.put({"fontSize": 20}, None, schema_version=0).status_code, 400
        )
        too_large = {"text": "x" * READER_SETTINGS_MAX_BYTES}
        self.assertEqual(self.put(too_large, None).status_code, 400)
        self.assertFalse(ReaderSettingsSlot.objects.exists())

    def test_users_only_see_their_own_settings(self) -> None:
        ReaderSettingsSlot.objects.create(
            user=self.other, slot="desktop", data={"fontSize": 40}
        )

        self.assertEqual(self.client.get(self.slot_url()).status_code, 404)
        self.assertEqual(
            payload(self.client.get(reverse("api:list_reader_settings"))), []
        )
        self.assertEqual(self.put({"fontSize": 20}, None).status_code, 200)
        self.assertEqual(
            ReaderSettingsSlot.objects.get(user=self.other).data, {"fontSize": 40}
        )
