from django.db import migrations, models


class Migration(migrations.Migration):
    """Non-destructive: per-connection LinkedIn app credentials (client secret stored encrypted)."""

    dependencies = [('backend', '0004_account_types')]

    operations = [
        migrations.AddField(model_name='pageconnection', name='client_id', field=models.CharField(blank=True, max_length=100)),
        migrations.AddField(model_name='pageconnection', name='client_secret', field=models.TextField(blank=True)),
    ]
