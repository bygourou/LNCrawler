# Comment votes keyed by user, step 6 of 8: one vote per (comment, user).
#
# Django cannot build a unique index concurrently, so the database gets the
# hand-written index and the state the equivalent constraint through
# ``SeparateDatabaseAndState`` (cf. 0131/0139). Irreversible in data terms
# (see 0141): the reverse only drops the index, it cannot restore which
# account cast which vote once the keying is gone.

from django.db import migrations, models


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0145_commentvote_ip_nullable'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    "CREATE UNIQUE INDEX CONCURRENTLY unique_comment_vote_per_user ON lncrawler_api_commentvote "
                    "(comment_id, user_id) WHERE user_id IS NOT NULL",
                    reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS unique_comment_vote_per_user",
                ),
            ],
            state_operations=[
                migrations.AddConstraint(
                    model_name='commentvote',
                    constraint=models.UniqueConstraint(condition=models.Q(('user__isnull', False)), fields=('comment', 'user'), name='unique_comment_vote_per_user'),
                ),
            ],
        ),
    ]
