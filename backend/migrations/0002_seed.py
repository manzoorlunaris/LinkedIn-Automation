from django.db import migrations
from django.utils import timezone
def seed(apps, schema_editor):
    Project = apps.get_model('backend','Project')
    for name,desc,topics,color in [('FahrQube','Digital platform for driving schools and training providers.','Driving schools, Student onboarding, Digital administration, Theory classes','#1764d8'),('Jurbyte','Legal technology for compliance and contract management.','Legal tech, Compliance, Contracts','#7559d9'),('LunarisFlow','AI workflows that turn ideas into measurable impact.','AI, Automation, Productivity','#34366b')]:
        p=Project(); p.payload=dict(id=str(p.id),name=name,description=desc,topics=topics,context=desc,prompt='Write useful, evidence-based LinkedIn content. Avoid invented claims.',sources='',web_search=True,brand='Professional, clear, accessible. Use clean layouts and brand colors.',color=color,created=timezone.now().isoformat()); p.save()
class Migration(migrations.Migration):
    dependencies=[('backend','0001_initial')]
    operations=[migrations.RunPython(seed,migrations.RunPython.noop)]
