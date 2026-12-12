"""Pre-window, site live: ``chapter_key_uniq``, unique on (source, key).

The v3 importer matches chapters on ``key``, so the index must be in place before the code
that relies on it. Django cannot build a unique index concurrently, so the database gets the
hand-written index and the state gets the equivalent constraint; the two are declared in one
migration through ``SeparateDatabaseAndState``, which keeps ``makemigrations --check`` clean.
The condition is what lets every un-upgraded row carry a NULL key.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0130_chapter_pos_idx'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    "CREATE UNIQUE INDEX CONCURRENTLY chapter_key_uniq ON lncrawler_api_chapter "
                    "(novel_from_source_id, key) WHERE key IS NOT NULL",
                    reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS chapter_key_uniq",
                ),
            ],
            state_operations=[
                migrations.AddConstraint(
                    model_name='chapter',
                    constraint=models.UniqueConstraint(
                        condition=models.Q(key__isnull=False),
                        fields=('novel_from_source', 'key'),
                        name='chapter_key_uniq',
                    ),
                ),
            ],
        ),
    ]
