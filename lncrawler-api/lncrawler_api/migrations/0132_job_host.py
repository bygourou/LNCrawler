"""Pre-window, site live: the nullable ``Job.host`` column.

The host a download job fetches from, so the claim can keep one running download job per
site. Metadata-only ``ADD COLUMN ... NULL``; NULL for search, epub and m4b
jobs and for every row that existed before the column. Its index is the next migration, on
its own line, because a concurrent build is its own DDL statement.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0131_chapter_key_uniq'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.AddField(
            model_name='job',
            name='host',
            field=models.CharField(blank=True, max_length=255, null=True),
        ),
        # Reverse-only lock timeout, as in 0129: see its comment.
        migrations.RunSQL(migrations.RunSQL.noop, reverse_sql="SET lock_timeout = '5s'"),
    ]
