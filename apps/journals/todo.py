"""Liste « À faire » : ce que la rédaction doit faire, déduit de l'état des articles.

Rien n'est enregistré. Une tâche disparaît quand l'article ou le numéro change d'état.
"""

from dataclasses import dataclass
from datetime import timedelta

from django.db.models import F, Prefetch
from django.urls import reverse
from django.utils import timezone

from apps.articles.models import Article, InternalNote
from apps.articles.views import _ARTICLE_TRANSITIONS
from apps.issues.models import Issue
from apps.issues.palette import assign_colors
from apps.reviews.models import ReviewRequest

VISIBLE_TASKS = 3
# Après un rappel, on laisse une semaine au relecteur avant de proposer de le relancer.
REMINDER_PAUSE = timedelta(days=7)

# Échéance que l'équipe vise dans chaque état du numéro.
STATE_DEADLINE = {
    Issue.State.ACCEPTED: "deadline_articles",
    Issue.State.IN_REVIEW: "deadline_reviews",
    Issue.State.IN_REVISION: "deadline_v2",
    Issue.State.FINAL_CHECK: "deadline_final_check",
    Issue.State.SENT_TO_PUBLISHER: "deadline_sent_to_publisher",
}

_A = Article.State
_R = ReviewRequest.State
_A_REVIEWABLE = {_A.RECEIVED, _A.IN_REVIEW}

# État du numéro → (états des articles qui bloquent l'étape suivante, tâche proposée).
_NEXT_STEP = {
    Issue.State.ACCEPTED: ({_A.PENDING}, "Passer le numéro en relecture"),
    Issue.State.IN_REVIEW: (
        {_A.PENDING, _A.RECEIVED, _A.IN_REVIEW, _A.REVIEWS_RECEIVED},
        "Passer à l'étape des V2",
    ),
    Issue.State.IN_REVISION: (
        set(_A.values) - {_A.VALIDATED},
        "Passer à la vérification finale",
    ),
    Issue.State.FINAL_CHECK: (
        set(_A.values) - {_A.VALIDATED},
        "Envoyer le numéro à l'éditeur",
    ),
}


@dataclass
class Task:
    label: str
    url: str = ""
    is_late: bool = False
    is_done: bool = False
    review: ReviewRequest | None = None  # Rappel : la ligne envoie l'e-mail après confirmation.
    with_article: bool = False


def _is_past(date, today) -> bool:
    return date is not None and date < today


def _author_name(article) -> str:
    if article.author_name_override:
        return article.author_name_override
    return article.author.last_name if article.author else ""


def _of(name: str) -> str:
    return f"d'{name}" if name[0].lower() in "aàâeéèêëiîïoôuù" else f"de {name}"


def _wording(article) -> dict:
    """Façons de nommer l'article : par son auteur, ou par son titre à défaut."""
    name = _author_name(article)
    if name:
        return {
            "for": name,
            "on": f"l'article {_of(name)}",
            "of": _of(name),
            "to": name,
        }
    title = f"« {article.title} »"
    return {"for": title, "on": title, "of": f"de {title}", "to": f"l'auteur de {title}"}


def reminder_label(review, *, with_article=False) -> str:
    label = f"Relancer {review.reviewer_name_snapshot}"
    if with_article:
        label += f" pour {_wording(review.article)['on']}"
    return label


def _latest_version_number(article) -> int:
    return max((v.version_number for v in article.versions.all()), default=0)


def _reminder_tasks(sent, today):
    overdue = [r for r in sent if _is_past(r.deadline, today)]
    names = [r.reviewer_name_snapshot for r in overdue]
    for review in overdue:
        # Le même relecteur peut avoir deux avis en retard : on précise alors l'article.
        with_article = names.count(review.reviewer_name_snapshot) > 1
        label = reminder_label(review, with_article=with_article)
        reminded_on = review.reminder_sent_at and timezone.localdate(review.reminder_sent_at)
        if not reminded_on or today - reminded_on >= REMINDER_PAUSE:
            yield Task(label, is_late=True, review=review, with_article=with_article)
        elif reminded_on == today:
            yield Task(label, is_done=True)


def _article_task(article, issue, today):
    """(libellé, en retard) de la prochaine action sur l'article, ou None."""
    state = article.state
    words = _wording(article)
    author = article.displayed_author_name or words["to"]
    reviews = list(article.review_requests.all())
    reviews_late = _is_past(issue.deadline_reviews, today)

    if state == _A.PENDING:
        if _is_past(issue.deadline_articles, today):
            return f"Relancer {author}", True

    elif state in _A_REVIEWABLE:
        to_send = next((r for r in reviews if r.state == _R.ASSIGNED), None)
        if to_send:
            return f"Envoyer {words['on']} à {to_send.reviewer_name_snapshot}", reviews_late
        if any(r.state == _R.SENT for r in reviews):
            return None
        # Un avis verrouillé appartient à un tour précédent.
        if any(r.state == _R.RECEIVED and r.locked_at is None for r in reviews):
            return f"Lire les avis sur {words['on']}", reviews_late
        return f"Choisir un relecteur pour {words['for']}", reviews_late

    elif state == _A.REVIEWS_RECEIVED:
        verdicts = {r.verdict for r in reviews if r.state == _R.RECEIVED and r.locked_at is None}
        if verdicts == {ReviewRequest.Verdict.FAVORABLE}:
            return f"Valider {words['on']}", reviews_late
        return f"Envoyer les avis à {words['to']}", reviews_late

    elif state == _A.IN_AUTHOR_REVISION:
        latest = _latest_version_number(article)
        reviewed = max((r.article_version.version_number for r in reviews), default=1)
        if latest > reviewed:
            return f"Vérifier la V{latest} {words['of']}", False
        if _is_past(issue.deadline_v2, today):
            return f"Relancer {author}", True

    elif state == _A.REVISED:
        late = _is_past(issue.deadline_final_check, today)
        return f"Vérifier la V{_latest_version_number(article) or 2} {words['of']}", late

    return None


def _next_step_task(issue, articles, url, today):
    if issue.state == Issue.State.SENT_TO_PUBLISHER:
        # La parution se constate : on la propose à partir de la date prévue.
        date = issue.planned_publication_date
        if date and date <= today:
            return Task("Marquer le numéro comme publié", url, is_late=date < today)
        return None
    if issue.state == Issue.State.UNDER_REVIEW:
        return Task("Accepter ou refuser le numéro", url)
    if issue.state not in _NEXT_STEP or not articles:
        return None
    blocking, label = _NEXT_STEP[issue.state]
    if any(a.state in blocking for a in articles):
        return None
    is_late = _is_past(getattr(issue, STATE_DEADLINE[issue.state]), today)
    return Task(label, url, is_late=is_late)


def _done_today(issues, today) -> dict:
    """Tâches cochées aujourd'hui, retrouvées dans les notes automatiques des articles."""
    labels = {
        _ARTICLE_TRANSITIONS["validate"]["audit_verb"]: lambda w: f"Valider {w['on']}",
        _ARTICLE_TRANSITIONS["send_to_author"]["audit_verb"]: (
            lambda w: f"Envoyer les avis à {w['to']}"
        ),
        _ARTICLE_TRANSITIONS["mark_reviews_received"]["audit_verb"]: (
            lambda w: f"Lire les avis sur {w['on']}"
        ),
    }
    notes = InternalNote.objects.filter(
        article__issue__in=issues,
        article__deleted_at__isnull=True,
        is_automatic=True,
        created_at__date=today,
    ).select_related("article__author")
    done = {}
    for note in notes:
        for verb, build in labels.items():
            if verb in note.content:
                done.setdefault(note.article.issue_id, []).append(build(_wording(note.article)))
    return done


def _issue_tasks(issue, slug, done_labels, today):
    issue_url = reverse("issues:detail", kwargs={"slug": slug, "issue_id": issue.pk})
    articles = list(issue.articles.all())
    tasks = []

    if step := _next_step_task(issue, articles, issue_url, today):
        tasks.append(step)
    sent = [r for a in articles for r in a.review_requests.all() if r.state == _R.SENT]
    tasks.extend(_reminder_tasks(sent, today))
    for article in articles:
        if found := _article_task(article, issue, today):
            label, is_late = found
            url = reverse(
                "articles:detail",
                kwargs={"slug": slug, "issue_id": issue.pk, "article_id": article.pk},
            )
            tasks.append(Task(label, url, is_late=is_late))

    pending = {t.label for t in tasks}
    tasks.extend(
        Task(label, is_done=True) for label in dict.fromkeys(done_labels) if label not in pending
    )
    # Tri stable : en retard, puis à faire, puis déjà fait.
    return sorted(tasks, key=lambda t: (t.is_done, not t.is_late))


def build_todo(journal):
    """Retourne (numéros avec des tâches, numéros sans tâche)."""
    today = timezone.localdate()
    reviews = ReviewRequest.objects.select_related("article_version").order_by("deadline")
    articles = (
        Article.objects.select_related("author")
        .prefetch_related("versions", Prefetch("review_requests", queryset=reviews))
        .order_by("order", "created_at")
    )
    issues = list(
        journal.issues.filter(state__in=Issue.ACTIVE_STATES)
        .prefetch_related(Prefetch("articles", queryset=articles))
        .order_by(F("planned_publication_date").asc(nulls_last=True), "pk")
    )
    done = _done_today(issues, today)

    busy, idle = [], []
    for issue in issues:
        tasks = _issue_tasks(issue, journal.slug, done.get(issue.pk, []), today)
        # Une tâche en retard n'est jamais repliée.
        shown = max(VISIBLE_TASKS, sum(t.is_late for t in tasks))
        issue.tasks, issue.more_tasks = tasks[:shown], tasks[shown:]
        issue.more_is_done = all(t.is_done for t in issue.more_tasks)
        issue.has_late = any(t.is_late for t in tasks)
        (busy if tasks else idle).append(issue)

    busy.sort(key=lambda i: not i.has_late)
    assign_colors(busy)
    return busy, idle
