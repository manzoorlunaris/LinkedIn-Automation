import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

TYPES = [('personal', 'Personal profile'), ('company', 'Company page')]


class Migration(migrations.Migration):
    """Non-destructive: only adds columns. Existing projects and page connections become 'company'."""

    dependencies = [
        ('backend', '0003_pageconnection'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        # Pre-existing model drift reported by makemigrations (no schema change on SQLite).
        migrations.AlterField(model_name='pageconnection', name='id', field=models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
        migrations.AddField(model_name='project', name='owner', field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='content_projects', to=settings.AUTH_USER_MODEL)),
        migrations.AddField(model_name='project', name='account_type', field=models.CharField(choices=TYPES, default='company', max_length=10)),
        migrations.AlterField(model_name='pageconnection', name='organization_id', field=models.CharField(blank=True, max_length=20)),
        migrations.AddField(model_name='pageconnection', name='account_type', field=models.CharField(choices=TYPES, default='company', max_length=10)),
        migrations.AddField(model_name='pageconnection', name='auth_method', field=models.CharField(default='manual', max_length=10)),
        migrations.AddField(model_name='pageconnection', name='member_id', field=models.CharField(blank=True, max_length=100)),
        migrations.AddField(model_name='pageconnection', name='picture_url', field=models.CharField(blank=True, max_length=1000)),
        migrations.AddField(model_name='pageconnection', name='refresh_token', field=models.TextField(blank=True)),
        migrations.AddField(model_name='pageconnection', name='token_expires_at', field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='pageconnection', name='scopes', field=models.CharField(blank=True, max_length=500)),
        migrations.AddField(model_name='pageconnection', name='connected_at', field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='pageconnection', name='last_verified_at', field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='pageconnection', name='last_publish_status', field=models.CharField(blank=True, max_length=300)),
        migrations.AddField(model_name='pageconnection', name='last_publish_at', field=models.DateTimeField(blank=True, null=True)),
    ]
