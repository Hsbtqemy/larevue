from django.db import migrations


def open_journals_to_members(apps, schema_editor):
    """Les relecteurs ajoutés à une revue depuis l'Administration ne pouvaient pas l'ouvrir."""
    User = apps.get_model("accounts", "User")
    User.objects.filter(is_reviewer=True, memberships__isnull=False).update(is_reviewer=False)


class Migration(migrations.Migration):

    dependencies = [
        ("journals", "0010_journal_palette"),
        ("accounts", "0005_cache_table"),
    ]

    operations = [migrations.RunPython(open_journals_to_members, migrations.RunPython.noop)]
