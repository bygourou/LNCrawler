"""Job.attempt: fencing counter against the zombie of a lease-reclaimed job.

Written out by hand for one DDL statement in a non-atomic migration: Django's
``AddField`` adds the column and then drops its default. The state operation is the plain
field, so ``makemigrations --check`` stays quiet; the only drift is the leftover column
default (0, the model's default), which no ORM write relies on.
"""

from django.db import migrations, models

# Django's AddField would emit the column and then drop its default; one statement keeps the
# default, which any INSERT that omits the column (the supervisor's self-check) then gets.
ADD_COLUMN = (
    'ALTER TABLE "lncrawler_api_job" '
    'ADD COLUMN "attempt" integer NOT NULL DEFAULT 0 CHECK ("attempt" >= 0)'
)
DROP_COLUMN = 'ALTER TABLE "lncrawler_api_job" DROP COLUMN "attempt"'


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("lncrawler_api", "0126_job_lease_until"),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.SeparateDatabaseAndState(
            database_operations=[migrations.RunSQL(ADD_COLUMN, reverse_sql=DROP_COLUMN)],
            state_operations=[
                migrations.AddField(
                    model_name="job",
                    name="attempt",
                    field=models.PositiveIntegerField(default=0),
                ),
            ],
        ),
    ]
