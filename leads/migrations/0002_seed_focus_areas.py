from django.db import migrations

AREAS = [
    ('Full Stack', 'Full Stack, Fullstack, Full-Stack Entwickler, Full Stack Developer, Full Stack Engineer', ''),
    ('Backend', 'Backend Entwickler, Backend Developer, Backend Engineer, Softwareentwickler Backend, Java Entwickler, Python Entwickler, PHP Entwickler, Node.js Entwickler, .NET Entwickler', ''),
    ('Frontend', 'Frontend Entwickler, Frontend Developer, Frontend Engineer, React Entwickler, Angular Entwickler, Vue Entwickler', ''),
    ('DevOps', 'DevOps Engineer, DevOps Entwickler, Cloud Engineer, Site Reliability Engineer, Platform Engineer', ''),
    ('Mobile and other tech', 'Flutter Entwickler, iOS Entwickler, Android Entwickler, Mobile Entwickler, Softwareentwickler, Software Engineer, Software Developer', 'Praktikum, Werkstudent, Ausbildung, Trainee'),
]


def seed(apps, schema_editor):
    FocusArea = apps.get_model('leads', 'FocusArea')
    for name, kw, ex in AREAS:
        FocusArea.objects.get_or_create(name=name, defaults={'keywords': kw, 'exclude': ex or 'Praktikum, Werkstudent, Ausbildung, Trainee, Volontariat'})


class Migration(migrations.Migration):
    dependencies = [('leads', '0001_initial')]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
