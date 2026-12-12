"""Pre-window, site live: ``job_unique_active_build`` narrowed to epub builds only.

The ``m4b`` job type is gone, so the one-active-build-per-key constraint now covers epub jobs
only. Django cannot rebuild a unique index concurrently, so the database gets the hand-written
index and the state gets the equivalent constraint through ``SeparateDatabaseAndState`` (cf.
0131/0133), which needs ``atomic = False``. Kept apart from the table drops in 0140: this is
the one risky step, and a failure here leaves the six tables untouched and rerunnable.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0138_v3_window_removals_genres'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.RemoveConstraint(
            model_name='job',
            name='job_unique_active_build',
        ),
        migrations.AlterField(
            model_name='job',
            name='job_type',
            field=models.CharField(choices=[('search', 'Search'), ('download', 'Download'), ('epub', 'EPUB'), ('verify', 'Verify')], default='search', max_length=20),
        ),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    "CREATE UNIQUE INDEX CONCURRENTLY job_unique_active_build ON lncrawler_api_job "
                    "(query) WHERE job_type IN ('epub') AND status IN ('created', 'downloading')",
                    reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS job_unique_active_build",
                ),
            ],
            state_operations=[
                migrations.AddConstraint(
                    model_name='job',
                    constraint=models.UniqueConstraint(condition=models.Q(('job_type__in', ['epub']), ('status__in', ['created', 'downloading'])), fields=('query',), name='job_unique_active_build'),
                ),
            ],
        ),
    ]
