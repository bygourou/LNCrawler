# Comment votes keyed by user, step 4 of 8: validate the foreign key added
# NOT VALID in 0143. Validation only scans; unvalidating is a no-op.

from django.db import migrations


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0143_commentvote_user_fk'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.RunSQL(
            'ALTER TABLE "lncrawler_api_commentvote" VALIDATE CONSTRAINT '
            '"lncrawler_api_commen_user_id_ceb6c543_fk_auth_app_"',
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
