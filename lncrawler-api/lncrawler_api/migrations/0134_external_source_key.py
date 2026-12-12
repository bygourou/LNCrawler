"""Pre-window, site live: the nullable ``ExternalSource.key`` column.

The site's identity independent of its domain, filled once by the window backfill
and by ``get_or_create`` for a site first seen later. Metadata-only
``ADD COLUMN ... NULL``; its unique index is the next migration.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0133_job_host_idx'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.AddField(
            model_name='externalsource',
            name='key',
            field=models.CharField(max_length=100, null=True),
        ),
        # Reverse-only lock timeout, as in 0129: see its comment.
        migrations.RunSQL(migrations.RunSQL.noop, reverse_sql="SET lock_timeout = '5s'"),
    ]
