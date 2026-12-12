"""Pre-window, site live: the nullable ``Chapter.key`` column.

One DDL statement, a metadata-only ``ADD COLUMN ... NULL``: the table is not rewritten and
the v2 code, which never writes the column, keeps serving. ``SET lock_timeout`` turns the
ACCESS EXCLUSIVE lock into a 5 s failure instead of a wait behind a long query; because the
migration is not atomic, a re-run resumes at the statement that failed instead of replaying
the committed ones.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0128_process_heartbeat'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.AddField(
            model_name='chapter',
            name='key',
            field=models.CharField(max_length=500, null=True),
        ),
        # Reverse-only: unapplying drops the column under an ACCESS EXCLUSIVE lock, which must
        # fail after 5 s rather than queue behind a long query. Listed last, so it runs
        # first when the migration is reversed.
        migrations.RunSQL(migrations.RunSQL.noop, reverse_sql="SET lock_timeout = '5s'"),
    ]
