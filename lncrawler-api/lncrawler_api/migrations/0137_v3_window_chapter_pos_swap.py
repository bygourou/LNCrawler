"""The Chapter position-uniqueness swap: chapter_pos_idx (built pre-window, 0130) becomes the
deferrable chapter_pos_uniq constraint via USING INDEX, then the old
chapter_source_chapter_uniq index is dropped concurrently. Kept as its own
migration: the one risky window step on the 20M-row Chapter table.
"""

from django.db import migrations


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0136_v3_window_fields'),
    ]

    operations = [
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.RunSQL(
            sql="DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chapter_pos_uniq' AND conrelid = 'lncrawler_api_chapter'::regclass) THEN ALTER TABLE lncrawler_api_chapter ADD CONSTRAINT chapter_pos_uniq UNIQUE USING INDEX chapter_pos_idx DEFERRABLE INITIALLY DEFERRED; END IF; END $$",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.RunSQL(
            sql='DROP INDEX CONCURRENTLY IF EXISTS chapter_source_chapter_uniq',
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveConstraint(
                    model_name='chapter',
                    name='chapter_source_chapter_uniq',
                ),
            ],
        ),
    ]
