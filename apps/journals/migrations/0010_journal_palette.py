from django.db import migrations, models


def set_palette(value):
    def run(apps, schema_editor):
        apps.get_model("journals", "Journal").objects.update(palette=value)

    return run


class Migration(migrations.Migration):
    """La couleur unique de la revue devient une gamme. Toutes les revues commencent
    avec « Atelier », les couleurs que leurs numéros ont déjà."""

    dependencies = [("journals", "0009_second_reminder_days")]

    operations = [
        migrations.RenameField("journal", "accent_color", "palette"),
        migrations.AlterField(
            model_name="journal",
            name="palette",
            field=models.CharField(
                choices=[
                    ("atelier", "Atelier"),
                    ("rivage", "Rivage"),
                    ("jardin", "Jardin"),
                    ("affiche", "Affiche"),
                    ("encre", "Encre"),
                ],
                default="atelier",
                max_length=20,
                verbose_name="Gamme de couleurs",
            ),
        ),
        migrations.RunPython(set_palette("atelier"), set_palette("terracotta")),
    ]
