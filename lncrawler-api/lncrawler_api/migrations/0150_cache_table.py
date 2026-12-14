# Shared cache table for the DatabaseCache default alias (settings.CACHES):
# exactly the table `createcachetable` creates (cache_key primary key, value,
# expires with its index), created by migration so every entry point --
# gunicorn, runserver, management commands, the test databases -- finds it
# without depending on start.sh having run. IF NOT EXISTS keeps a
# hand-created table (from the brief period when start.sh ran
# createcachetable) harmless. The index is built CONCURRENTLY per the
# migration rules; the table is new and empty, so it is instant either way.

from django.db import migrations


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0148_commentvote_drop_old_unique'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.RunSQL(
            'CREATE TABLE IF NOT EXISTS "lncrawler_cache" ("cache_key" varchar(255) NOT NULL PRIMARY KEY, "value" text NOT NULL, "expires" timestamp with time zone NOT NULL)',
            reverse_sql='DROP TABLE IF EXISTS "lncrawler_cache"',
        ),
        migrations.RunSQL(
            'CREATE INDEX CONCURRENTLY IF NOT EXISTS "lncrawler_cache_expires" ON "lncrawler_cache" ("expires")',
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
