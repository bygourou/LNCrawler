# Comment votes keyed by user, step 3 of 8: the foreign key, added NOT VALID
# so existing rows are not scanned under lock (validated in 0144). The
# constraint carries Django's generated name; the field state already
# describes it since 0141, hence no state operation here.

from django.db import migrations

FK_NAME = 'lncrawler_api_commen_user_id_ceb6c543_fk_auth_app_'


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0142_commentvote_user_idx'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.RunSQL(
            f'ALTER TABLE "lncrawler_api_commentvote" ADD CONSTRAINT "{FK_NAME}" '
            'FOREIGN KEY ("user_id") REFERENCES "auth_app_customuser" ("id") '
            'DEFERRABLE INITIALLY DEFERRED NOT VALID',
            reverse_sql=f'ALTER TABLE "lncrawler_api_commentvote" DROP CONSTRAINT "{FK_NAME}"',
        ),
    ]
