from django.db import migrations

EX = 'Praktikum, Werkstudent, Ausbildung, Trainee, Volontariat'
# Only added when no area with this name exists yet, so edited or deleted-by-choice areas are never touched twice.
AREAS = [
    ('WordPress and Shopify', 'WordPress Entwickler, WordPress Developer, Shopify Entwickler, Shopify Developer, WooCommerce Entwickler, E-Commerce Entwickler, Webentwickler, Web Developer'),
    ('Cloud and Kubernetes', 'Azure Cloud Engineer, AWS Cloud Engineer, Kubernetes Engineer, Terraform Engineer, Cloud Architect, Cloud Entwickler, CI/CD Engineer, Cloud Migration Engineer'),
    ('UI/UX Design', 'UI/UX Designer, UX Designer, UI Designer, Product Designer, UX Researcher, Webdesigner, Web Designer'),
    ('QA and Testing', 'QA Engineer, Test Engineer, Software Tester, Testautomatisierer, Test Automation Engineer, API Tester, Softwaretester, QA Tester'),
    ('ERP and Odoo', 'Odoo Entwickler, Odoo Developer, Odoo Consultant, ERP Entwickler, ERP Berater, ERP Consultant, ERP Implementierung, SAP Entwickler'),
    ('AI Solutions', 'KI Entwickler, AI Engineer, Machine Learning Engineer, ML Engineer, Data Scientist, LLM Entwickler, AI Developer, Generative AI Engineer'),
]


def add(apps, schema_editor):
    FocusArea = apps.get_model('leads', 'FocusArea')
    for name, kw in AREAS:
        if not FocusArea.objects.filter(name__iexact=name).exists():
            FocusArea.objects.create(name=name, keywords=kw, exclude=EX)


class Migration(migrations.Migration):
    dependencies = [('leads', '0012_start_stop_heartbeat')]
    operations = [migrations.RunPython(add, migrations.RunPython.noop)]
