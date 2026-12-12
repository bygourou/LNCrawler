"""Job.lease_until: a running job is held by a lease, not by its status.

One DDL statement in a non-atomic migration. The column is nullable, so this is
metadata only on Postgres: the v2 code that is still running ignores it.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("lncrawler_api", "0125_weekly_source_view_is_bot"),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.AddField(
            model_name="job",
            name="lease_until",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
