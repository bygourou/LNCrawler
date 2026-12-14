# Comment votes keyed by user, step 8 of 8: drop the old unconditional
# (comment, ip_address) uniqueness — one IP may now carry one vote per
# account (0146) plus one guest vote (0147). Last, so the partial indexes
# already cover every duplicate the old constraint prevented.
#
# Hand-written database operation: with the partial (comment, ip_address)
# constraint from 0147 already in state, Django's ``AlterUniqueTogether``
# can no longer resolve the composed index to drop, so the state change
# rides in ``SeparateDatabaseAndState`` over an explicit DROP/ADD CONSTRAINT
# pair (the constraint name is the one 0010 created).

from django.db import migrations

OLD_UNIQUE = "lncrawler_api_commentvote_comment_id_ip_address_d5d09cdc_uniq"


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0147_commentvote_anon_ip_uniq'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    f'ALTER TABLE "lncrawler_api_commentvote" DROP CONSTRAINT "{OLD_UNIQUE}"',
                    reverse_sql=(
                        f'ALTER TABLE "lncrawler_api_commentvote" ADD CONSTRAINT "{OLD_UNIQUE}" '
                        'UNIQUE ("comment_id", "ip_address")'
                    ),
                ),
            ],
            state_operations=[
                migrations.AlterUniqueTogether(
                    name='commentvote',
                    unique_together=set(),
                ),
            ],
        ),
    ]
