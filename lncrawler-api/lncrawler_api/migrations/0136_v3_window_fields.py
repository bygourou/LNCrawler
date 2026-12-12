"""Window fields (one nullable column/table
each, operations in original order): the v3 columns on Chapter,
ExternalSource, NovelFromSource and Volume, and ChapterFingerprint. Prod had
not applied any of the originals, so no --fake history is needed there.
atomic=False and per-statement lock_timeout as in the originals.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ('lncrawler_api', '0135_ext_source_key_uniq'),
    ]

    operations = [
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='chapter',
            name='body_ref',
            field=models.CharField(blank=True, max_length=500, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='chapter',
            name='kind',
            field=models.SmallIntegerField(choices=[(0, 'Main'), (1, 'Side story'), (2, 'Prologue'), (3, 'Epilogue'), (4, 'Illustration'), (5, 'Notice')], default=0),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='chapter',
            name='locked',
            field=models.BooleanField(default=False),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='chapter',
            name='number',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=8, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='chapter',
            name='number_in_volume',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=8, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='chapter',
            name='number_source',
            field=models.SmallIntegerField(choices=[(0, 'None'), (1, 'Parsed from the title'), (2, 'Given by the site')], default=0),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='chapter',
            name='published_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='externalsource',
            name='consecutive_failures',
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='externalsource',
            name='failing_since',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='externalsource',
            name='last_failure_kind',
            field=models.CharField(blank=True, choices=[('dns', 'DNS'), ('http', 'HTTP'), ('zero_chapters', 'No chapters'), ('anomaly', 'Anomaly'), ('other', 'Other')], max_length=20, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='externalsource',
            name='last_success_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='externalsource',
            name='paused_until',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='novelfromsource',
            name='age_rating',
            field=models.CharField(choices=[('all', 'All'), ('r15', '15+'), ('r18', '18+')], default='all', max_length=10),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='novelfromsource',
            name='fingerprint_attempts',
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='novelfromsource',
            name='fingerprinted_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='novelfromsource',
            name='model_version',
            field=models.SmallIntegerField(default=2),
            preserve_default=False,
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.AlterField(
            model_name='novelfromsource',
            name='model_version',
            field=models.SmallIntegerField(default=3),
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='novelfromsource',
            name='original_language',
            field=models.CharField(blank=True, max_length=100, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='novelfromsource',
            name='original_status',
            field=models.CharField(blank=True, choices=[('Ongoing', 'Ongoing'), ('Completed', 'Completed'), ('Unknown', 'Unknown'), ('On Hiatus', 'On Hiatus'), ('Cancelled', 'Cancelled')], max_length=20, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='novelfromsource',
            name='source_rating',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=6, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='novelfromsource',
            name='source_views',
            field=models.BigIntegerField(default=0),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='novelfromsource',
            name='translation_status',
            field=models.CharField(blank=True, choices=[('Ongoing', 'Ongoing'), ('Completed', 'Completed'), ('Unknown', 'Unknown'), ('On Hiatus', 'On Hiatus'), ('Cancelled', 'Cancelled')], max_length=20, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='novelfromsource',
            name='translation_type',
            field=models.CharField(choices=[('original', 'Original'), ('fan_tl', 'Fan translation'), ('official_tl', 'Official translation'), ('mtl', 'Machine translation'), ('unknown', 'Unknown')], default='unknown', max_length=20),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='novelfromsource',
            name='work_type',
            field=models.CharField(choices=[('web_novel', 'Web novel'), ('light_novel', 'Light novel'), ('published_novel', 'Published novel'), ('fanfic', 'Fanfic'), ('unknown', 'Unknown')], default='unknown', max_length=20),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='novelfromsource',
            name='year',
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='volume',
            name='cover_file',
            field=models.CharField(blank=True, max_length=500, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='volume',
            name='isbn',
            field=models.CharField(blank=True, max_length=32, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='volume',
            name='number',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=8, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='volume',
            name='release_date',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.RunSQL(
            sql="SET lock_timeout = '5s'",
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.AddField(
            model_name='volume',
            name='synopsis',
            field=models.TextField(blank=True, null=True),
        ),
        migrations.RunSQL(
            sql='',
            reverse_sql="SET lock_timeout = '5s'",
        ),
        migrations.CreateModel(
            name='ChapterFingerprint',
            fields=[
                ('chapter', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True, related_name='fingerprint', serialize=False, to='lncrawler_api.chapter')),
                ('fingerprint', models.BigIntegerField()),
                ('norm_length', models.IntegerField()),
            ],
        ),
        migrations.AlterField(
            model_name='externalsource',
            name='status',
            field=models.CharField(choices=[('alive', 'Alive'), ('dead', 'Dead'), ('disabled', 'Disabled')], default='alive', max_length=10),
        ),
    ]
