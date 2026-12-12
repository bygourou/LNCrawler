"""Pre-window, site live: ``ext_source_key_uniq``, unique on the key.

An import looks a new novel's site up by the record's ``source_key``, so the key must
be unique. Hand-written ``CREATE UNIQUE INDEX CONCURRENTLY`` for the database, the equivalent
constraint in the state, one migration through ``SeparateDatabaseAndState``. Postgres treats
NULLs as distinct, so the un-backfilled rows (key NULL) never collide.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0134_external_source_key'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    "CREATE UNIQUE INDEX CONCURRENTLY ext_source_key_uniq "
                    "ON lncrawler_api_externalsource (key)",
                    reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS ext_source_key_uniq",
                ),
            ],
            state_operations=[
                migrations.AddConstraint(
                    model_name='externalsource',
                    constraint=models.UniqueConstraint(fields=('key',), name='ext_source_key_uniq'),
                ),
            ],
        ),
    ]
