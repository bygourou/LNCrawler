# Adopts the existing ``authtoken_token`` table (created by the removed
# rest_framework.authtoken app) without copying data. The state change is a
# CreateModel; the database work is skipped when the table is already there.

from typing import Any

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def create_if_missing(apps: Any, schema_editor: Any) -> None:  # historical-model registry: typed as Any (see django-stubs migration-state limits)
    connection = schema_editor.connection
    if "authtoken_token" in connection.introspection.table_names():
        return
    api_token = apps.get_model("auth_app", "ApiToken")
    schema_editor.create_model(api_token)


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("auth_app", "0013_remove_customuser_word_read"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name="ApiToken",
                    fields=[
                        (
                            "key",
                            models.CharField(
                                max_length=40,
                                primary_key=True,
                                serialize=False,
                                verbose_name="Key",
                            ),
                        ),
                        (
                            "created",
                            models.DateTimeField(
                                auto_now_add=True, verbose_name="Created"
                            ),
                        ),
                        (
                            "user",
                            models.OneToOneField(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="auth_token",
                                to=settings.AUTH_USER_MODEL,
                                verbose_name="User",
                            ),
                        ),
                    ],
                    options={
                        "verbose_name": "Token",
                        "verbose_name_plural": "Tokens",
                        "db_table": "authtoken_token",
                    },
                ),
            ],
            database_operations=[],
        ),
        migrations.RunPython(create_if_missing, migrations.RunPython.noop),
    ]
