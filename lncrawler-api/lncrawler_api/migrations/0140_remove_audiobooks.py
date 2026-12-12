"""Remove the audiobook feature: drop its six tables.

Rolling back to 0138 recreates the six tables empty (data loss inherent to feature removal).
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('lncrawler_api', '0139_job_epub_only_constraint'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.DeleteModel(
            name='AudiobookChapter',
        ),
        migrations.DeleteModel(
            name='AudiobookDailyStat',
        ),
        migrations.DeleteModel(
            name='AudiobookPart',
        ),
        migrations.DeleteModel(
            name='ListeningProgress',
        ),
        migrations.DeleteModel(
            name='AudiobookWorker',
        ),
        migrations.DeleteModel(
            name='Audiobook',
        ),
    ]
