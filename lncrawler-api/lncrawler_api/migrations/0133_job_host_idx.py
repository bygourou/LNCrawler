"""Pre-window, site live: the index on ``Job.host``, built concurrently.

A plain ``CREATE INDEX`` would take a SHARE lock that blocks writes to the job table for the
whole build; the concurrent build takes none. Django cannot emit ``CONCURRENTLY``, so the
index is hand-written and the state gets ``AddIndex`` through ``SeparateDatabaseAndState``.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0132_job_host'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    "CREATE INDEX CONCURRENTLY job_host_idx ON lncrawler_api_job (host)",
                    reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS job_host_idx",
                ),
            ],
            state_operations=[
                migrations.AddIndex(
                    model_name='job',
                    index=models.Index(fields=['host'], name='job_host_idx'),
                ),
            ],
        ),
    ]
