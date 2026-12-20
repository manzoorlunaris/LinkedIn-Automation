from django.db import migrations


def move(apps, schema_editor):
    """Emails already copied into the mailbox before v15 stay in the Drafts tab: move them to 'Approved' (= Moved to Hostinger)."""
    OutreachEmail = apps.get_model('leads', 'OutreachEmail')
    OutreachEmail.objects.filter(status='Draft').exclude(mailbox_saved_at=None).update(status='Approved')


class Migration(migrations.Migration):
    dependencies = [('leads', '0008_mailbox_account')]
    operations = [migrations.RunPython(move, migrations.RunPython.noop)]
