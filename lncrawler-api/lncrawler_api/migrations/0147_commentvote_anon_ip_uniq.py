# Comment votes keyed by user, step 7 of 8: one guest vote per (comment, IP).
# Cf. 0146; the old unconditional uniqueness is dropped in 0148.

from django.db import migrations, models


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0146_commentvote_user_uniq'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    "CREATE UNIQUE INDEX CONCURRENTLY unique_comment_vote_per_anon_ip ON lncrawler_api_commentvote "
                    "(comment_id, ip_address) WHERE user_id IS NULL AND ip_address IS NOT NULL",
                    reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS unique_comment_vote_per_anon_ip",
                ),
            ],
            state_operations=[
                migrations.AddConstraint(
                    model_name='commentvote',
                    constraint=models.UniqueConstraint(condition=models.Q(('ip_address__isnull', False), ('user__isnull', True)), fields=('comment', 'ip_address'), name='unique_comment_vote_per_anon_ip'),
                ),
            ],
        ),
    ]
