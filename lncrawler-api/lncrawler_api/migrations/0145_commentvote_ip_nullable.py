# Comment votes keyed by user, step 5 of 8: ``ip_address`` nullable, so an
# authenticated vote stores no IP (a guest vote's IP keys it, step 7).

from django.db import migrations, models


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0144_commentvote_user_fk_validate'),
    ]

    operations = [
        migrations.RunSQL("SET lock_timeout = '5s'", reverse_sql=migrations.RunSQL.noop),
        migrations.AlterField(
            model_name='commentvote',
            name='ip_address',
            field=models.GenericIPAddressField(blank=True, null=True),
        ),
    ]
