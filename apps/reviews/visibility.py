"""Un membre qui relit un article n'y voit pas les avis des autres, du début à la fin."""

from django.db.models import Q

from apps.reviews.models import ReviewRequest

_VERDICT_IN_NOTE = " — verdict : "


def _mine(user):
    return Q(reviewer__user=user) | Q(reviewer__email__iexact=user.email)


def articles_with_hidden_reviews(user, journal) -> set[int]:
    """Les articles de la revue dont cette personne ne peut pas lire les avis.

    Seule dans la revue, elle voit tout : personne d'autre ne pourrait décider."""
    if not journal.memberships.exclude(user=user).filter(user__is_active=True).exists():
        return set()
    return set(
        ReviewRequest.objects.filter(_mine(user), article__issue__journal=journal)
        .exclude(state=ReviewRequest.State.DECLINED)
        .values_list("article_id", flat=True)
    )


def mark_hidden_reviews(reviews, user, hidden_articles) -> None:
    """Pose `is_hidden` sur les avis à ne pas montrer ; le sien reste lisible."""
    reviews = [r for r in reviews if r.article_id in hidden_articles]
    if not reviews:
        return
    mine = set(
        ReviewRequest.objects.filter(_mine(user), pk__in=[r.pk for r in reviews])
        .values_list("pk", flat=True)
    )
    for review in reviews:
        review.is_hidden = review.pk not in mine


def is_hidden_from(review, user, journal) -> bool:
    mark_hidden_reviews([review], user, articles_with_hidden_reviews(user, journal))
    return review.is_hidden


def without_verdict(note_content: str) -> str:
    """Les notes automatiques citent l'avis rendu."""
    return note_content.split(_VERDICT_IN_NOTE)[0]
