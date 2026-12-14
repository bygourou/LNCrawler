# Comment votes keyed by user, step 2 of 8: the FK column's index, built
# concurrently (the field's ``db_index`` in state covers it; cf. 0133).

from django.db import migrations


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0141_commentvote_user_column'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.RunSQL(
            "CREATE INDEX CONCURRENTLY lncrawler_api_commentvote_user_id_ceb6c543 ON lncrawler_api_commentvote (user_id)",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS lncrawler_api_commentvote_user_id_ceb6c543",
        ),
    ]
