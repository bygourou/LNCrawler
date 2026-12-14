# Comment votes keyed by user, step 1 of 8: the ``user_id`` column, no FK yet.
#
# Split one DDL per migration (``test_migration_rules``): the column is added
# bare through ``SeparateDatabaseAndState`` (0142 its index, 0143 the foreign
# key ``NOT VALID``, 0144 ``VALIDATE``), then ``ip_address`` becomes nullable
# (0145), the two partial unique indexes are built concurrently (0146 per
# user, 0147 per guest IP) and the old unconditional (comment, ip_address)
# uniqueness is dropped last (0148).
#
# Irreversible (data-wise, cf. 0140): rolling back past 0148 drops the user
# keying and restores the old unconditional uniqueness empty of ownership —
# several accounts on one IP can each hold a vote on the same comment, and
# merging those back into one row per (comment, IP) would discard votes, so
# no dedupe reverse is attempted.
#
# The drift is the same kind as 0127's: the database column carries no FK
# until 0143/0144, and the index in 0142 is database-only (the field's
# ``db_index`` in state covers it), so ``makemigrations --check`` stays quiet.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

ADD_COLUMN = 'ALTER TABLE "lncrawler_api_commentvote" ADD COLUMN "user_id" bigint NULL'
DROP_COLUMN = 'ALTER TABLE "lncrawler_api_commentvote" DROP COLUMN "user_id"'


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0140_remove_audiobooks'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunSQL(ADD_COLUMN, reverse_sql=DROP_COLUMN)],
            state_operations=[
                migrations.AddField(
                    model_name='commentvote',
                    name='user',
                    field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='comment_votes', to=settings.AUTH_USER_MODEL),
                ),
            ],
        ),
    ]
