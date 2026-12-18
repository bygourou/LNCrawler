"""Migration auth_app 0014_apitoken adopts ``authtoken_token``: it creates the table only when it is absent.

Adoption keeps the rows as they are, both forward and back to 0013. The reverse only changes
the state, so the table survives it.
"""

from datetime import UTC, datetime
from typing import Any
from unittest import mock

from django.conf import settings
from django.db import connection
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

BEFORE = [("auth_app", "0013_remove_customuser_word_read")]
AFTER = [("auth_app", "0014_apitoken")]
CREATED = datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)
LEGACY_KEY = "a" * 40


class ApiTokenAdoptionMigrationTests(TransactionTestCase):
    def setUp(self) -> None:
        # Restore the schema to the latest migration for subsequent tests.
        self.addCleanup(self._migrate_to_latest)

    def _migrate(self, targets: list[tuple[str, str]]) -> Any:
        MigrationExecutor(connection).migrate(targets)
        return MigrationExecutor(connection).loader.project_state(targets).apps

    def _migrate_to_latest(self) -> None:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def _table_exists(self) -> bool:
        return "authtoken_token" in connection.introspection.table_names()

    def _insert_legacy_token(self, user_id: int) -> None:
        # The row shape DRF's authtoken.Token wrote: key, user_id, created.
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO authtoken_token (key, user_id, created) VALUES (%s, %s, %s)",
                [LEGACY_KEY, user_id, CREATED],
            )

    def _legacy_rows(self) -> list[tuple[str, int, datetime]]:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT key, user_id, created FROM authtoken_token ORDER BY key"
            )
            return list(cursor.fetchall())

    def test_existing_table_is_adopted_with_rows_intact(self) -> None:
        old_apps = self._migrate(BEFORE)
        self.assertTrue(self._table_exists())
        user = old_apps.get_model(settings.AUTH_USER_MODEL).objects.create(
            username="legacy", email="legacy@example.com"
        )
        self._insert_legacy_token(user.pk)
        rows_before = self._legacy_rows()

        with mock.patch.object(
            BaseDatabaseSchemaEditor, "create_model", autospec=True
        ) as create_model:
            new_apps = self._migrate(AFTER)

        create_model.assert_not_called()
        self.assertEqual(self._legacy_rows(), rows_before)
        token = new_apps.get_model("auth_app", "ApiToken").objects.get(key=LEGACY_KEY)
        self.assertEqual(token.user_id, user.pk)

        # Reversing 0014 changes the state only: the table and its rows stay.
        self._migrate(BEFORE)
        self.assertTrue(self._table_exists())
        self.assertEqual(self._legacy_rows(), rows_before)

    def test_missing_table_is_created_empty(self) -> None:
        self._migrate(BEFORE)
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE authtoken_token")
        self.assertFalse(self._table_exists())

        with mock.patch.object(
            BaseDatabaseSchemaEditor,
            "create_model",
            autospec=True,
            side_effect=BaseDatabaseSchemaEditor.create_model,
        ) as create_model:
            new_apps = self._migrate(AFTER)

        create_model.assert_called_once()
        self.assertTrue(self._table_exists())
        self.assertFalse(new_apps.get_model("auth_app", "ApiToken").objects.exists())
