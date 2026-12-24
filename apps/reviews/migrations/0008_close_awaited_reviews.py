from django.db import migrations
from django.db.models import F, Max, Q
from django.utils import timezone


def close_awaited_reviews(apps, schema_editor):
    """Clôt les demandes sans réponse des articles dont la relecture est déjà terminée."""
    ReviewRequest = apps.get_model("reviews", "ReviewRequest")
    awaited = (
        ReviewRequest.objects.filter(state="sent", locked_at__isnull=True)
        .annotate(latest=Max("article__versions__version_number"))
        .filter(
            Q(article__state__in=["reviews_received", "in_author_revision", "validated"])
            | Q(article__state="revised", article_version__version_number__lt=F("latest"))
        )
    )
    pks = list(awaited.values_list("pk", flat=True))
    ReviewRequest.objects.filter(pk__in=pks).update(locked_at=timezone.now())


class Migration(migrations.Migration):
    dependencies = [
        ("reviews", "0007_reviewer_comment_and_lock"),
        ("articles", "0009_article_section"),
    ]

    operations = [migrations.RunPython(close_awaited_reviews, migrations.RunPython.noop)]
