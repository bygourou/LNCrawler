"""Window removals and the genre rewrite: drop ProcessHeartbeat,
verify job type, add the Tag vote columns (genre_sites/tag_sites/is_genre)
and the new NovelFromSource.genres M2M to Tag. Small tables only.

`atomic = False` because the concurrent drop of an orphan `tag_is_genre_idx`
(a DB that ran an earlier version of this migration may still have it) cannot
run inside a transaction. The drop is state-only: no model carries that index.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0137_v3_window_chapter_pos_swap'),
    ]

    operations = [
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.DeleteModel(
            name='ProcessHeartbeat',
        ),
        migrations.AlterField(
            model_name='job',
            name='job_type',
            field=models.CharField(choices=[('search', 'Search'), ('download', 'Download'), ('epub', 'EPUB'), ('m4b', 'M4B'), ('verify', 'Verify')], default='search', max_length=20),
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='tag',
            name='genre_sites',
            field=models.PositiveIntegerField(default=0, editable=False),
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='tag',
            name='tag_sites',
            field=models.PositiveIntegerField(default=0, editable=False),
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='tag',
            name='is_genre',
            field=models.BooleanField(default=False, editable=False),
        ),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql="DROP INDEX CONCURRENTLY IF EXISTS tag_is_genre_idx;",
                    reverse_sql="SELECT 1;",
                ),
            ],
            state_operations=[],
        ),
        migrations.AddField(
            model_name='novelfromsource',
            name='genres',
            field=models.ManyToManyField(blank=True, related_name='genre_sources', to='lncrawler_api.tag'),
        ),
    ]
