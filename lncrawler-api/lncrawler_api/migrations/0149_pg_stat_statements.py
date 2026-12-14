# pg_stat_statements: per-statement statistics for the "20 costliest
# statements" report (docs/pg-stat-statements.md). The extension is inert
# until the server preloads the library (shared_preload_libraries in
# docker-compose.yml, effective at the next db recreate via
# `docker compose up -d db` — a plain restart does not apply a changed
# command), and
# creating it needs no preload — so it also succeeds on test databases,
# whose server runs without the preload and never queries the view.
# IF NOT EXISTS keeps a hand-created extension and dump/restore harmless.

from django.db import migrations


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0148_commentvote_drop_old_unique'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.RunSQL(
            "CREATE EXTENSION IF NOT EXISTS pg_stat_statements",
            reverse_sql="DROP EXTENSION IF EXISTS pg_stat_statements",
        ),
    ]
