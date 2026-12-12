"""ProcessHeartbeat: the supervisor and the scheduler each upsert their row every 30 s.

One DDL statement (a CREATE TABLE) in a non-atomic migration. The table starts
empty and keeps one row per live process; old rows are swept by the writers.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("lncrawler_api", "0127_job_attempt"),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.CreateModel(
            name="ProcessHeartbeat",
            fields=[
                ("process", models.CharField(max_length=200, primary_key=True, serialize=False)),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("supervisor", "Crawler supervisor"),
                            ("scheduler", "Scheduler"),
                        ],
                        max_length=20,
                    ),
                ),
                ("last_beat", models.DateTimeField()),
                ("rss_mb", models.PositiveIntegerField(blank=True, null=True)),
            ],
            options={
                "ordering": ["kind", "process"],
            },
        ),
    ]
