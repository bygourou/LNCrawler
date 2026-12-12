"""Pre-window, site live: the unique index the window turns into a constraint.

Position uniqueness is still enforced by ``chapter_source_chapter_uniq``'s own index; this
one is built now, while the site serves traffic, so that the window can attach it as
``chapter_pos_uniq`` (``ADD CONSTRAINT ... UNIQUE USING INDEX ... DEFERRABLE INITIALLY
DEFERRED``) without a rebuild, then drop the old constraint. Django cannot model a unique
constraint with ``INCLUDE``,
nor build an index concurrently, so this index exists in the database only: ``Chapter.Meta``
never declares it, hence no state operation here. ``CONCURRENTLY`` needs its own
transaction, so the migration is not atomic.
"""

from django.db import migrations


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0129_chapter_key'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.RunSQL(
            "CREATE UNIQUE INDEX CONCURRENTLY chapter_pos_idx ON lncrawler_api_chapter "
            "(novel_from_source_id, chapter_id) INCLUDE (has_content)",
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS chapter_pos_idx",
        ),
    ]
