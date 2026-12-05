from django.db import migrations, models
import django.db.models.deletion
class Migration(migrations.Migration):
    dependencies=[('backend','0002_seed')]
    operations=[migrations.CreateModel(name='PageConnection',fields=[('id',models.BigAutoField(primary_key=True,serialize=False)),('name',models.CharField(max_length=150)),('organization_id',models.CharField(max_length=20)),('url',models.CharField(max_length=500,blank=True)),('token',models.TextField()),('verified',models.BooleanField(default=False)),('revision',models.CharField(max_length=36)),('project',models.OneToOneField(on_delete=django.db.models.deletion.CASCADE,to='backend.project'))])]
