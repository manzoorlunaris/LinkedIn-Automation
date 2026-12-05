import uuid
from django.db import migrations, models
import django.db.models.deletion
class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(name='Project', fields=[('id',models.UUIDField(primary_key=True,default=uuid.uuid4,editable=False,serialize=False)),('payload',models.JSONField(default=dict)),('created',models.DateTimeField(auto_now_add=True))]),
        migrations.CreateModel(name='Draft', fields=[('id',models.UUIDField(primary_key=True,default=uuid.uuid4,editable=False,serialize=False)),('payload',models.JSONField(default=dict)),('created',models.DateTimeField(auto_now_add=True)),('project',models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,related_name='drafts',to='backend.project'))]),
    ]
