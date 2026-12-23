"""Accueil d'une revue : les numéros en cours, ce qui est à faire, ce qu'on attend."""

import datetime

from django.db.models import F, Prefetch
from django.utils import timezone

from apps.articles.models import InternalNote
from apps.articles.views import _ARTICLE_TRANSITIONS
from apps.issues.models import Issue
from apps.issues.palette import assign_colors
from apps.issues.progress import (
    STATE_DEADLINE,
    Task,
    article_counts,
    article_tasks,
    article_url,
    article_waiting,
    articles_with_reviews,
    days_past,
    next_step_task,
)

VISIBLE_NEXT = 8

# Sur l'accueil, l'état dit ce que l'on attend.
_STATE_WORDS = {
    Issue.State.ACCEPTED: "En attente des articles",
    Issue.State.SENT_TO_PUBLISHER: "Chez l'éditeur",
}


def _done_today(journal, issues, today) -> list[Task]:
    """Décisions prises aujourd'hui, retrouvées dans les notes automatiques des articles."""
    labels = {
        _ARTICLE_TRANSITIONS["validate"]["audit_verb"]: "Article validé",
        _ARTICLE_TRANSITIONS["send_to_author"]["audit_verb"]: "Avis envoyés à l'auteur·ice",
        _ARTICLE_TRANSITIONS["mark_reviews_received"]["audit_verb"]: "Avis lus",
        "a relancé ": "Relance envoyée à ",
    }
    by_pk = {issue.pk: issue for issue in issues}
    notes = (
        InternalNote.objects.filter(
            article__issue__in=issues,
            article__deleted_at__isnull=True,
            is_automatic=True,
            created_at__date=today,
        )
        .select_related("article")
        .order_by("-created_at")
    )
    done = {}
    for note in notes:
        for verb, label in labels.items():
            if verb in note.content:
                if label.endswith(" "):
                    label += note.content.split(verb, 1)[1]
                issue = by_pk[note.article.issue_id]
                done.setdefault(
                    (label, note.article_id),
                    Task(
                        label,
                        article_url(note.article, issue, journal.slug),
                        is_done=True,
                        article=note.article,
                        issue=issue,
                    ),
                )
    return list(done.values())


def _prepare(issue, today):
    """Ce que la carte du numéro affiche."""
    articles = list(issue.articles.all())
    issue.is_project = issue.state == Issue.State.UNDER_REVIEW or (
        issue.state == Issue.State.ACCEPTED and not articles
    )
    issue.words = _STATE_WORDS.get(issue.state, issue.get_state_display())
    issue.due = getattr(issue, STATE_DEADLINE.get(issue.state, ""), None)
    issue.days_late = days_past(issue.due, today)
    issue.has_articles = bool(articles)
    issue.counts = article_counts(articles)


def build_home(journal) -> dict:
    today = timezone.localdate()
    issues = list(
        journal.issues.filter(state__in=Issue.ACTIVE_STATES)
        .prefetch_related(Prefetch("articles", queryset=articles_with_reviews()))
        .order_by(F("planned_publication_date").asc(nulls_last=True), "pk")
    )
    assign_colors(journal, issues)

    tasks, waiting = [], []
    for issue in issues:
        _prepare(issue, today)
        articles = list(issue.articles.all())
        if step := next_step_task(issue, articles, journal.slug, today):
            tasks.append(step)
        for article in articles:
            tasks.extend(article_tasks(article, issue, journal.slug, today))
            waiting.extend(article_waiting(article, issue, journal.slug, today))

    running = [i for i in issues if not i.is_project]
    projects = [i for i in issues if i.is_project]
    if not running:
        running, projects = projects, []

    upcoming = [t for t in tasks if not t.days_late]
    return {
        "running_issues": running,
        "projects": projects,
        "late_tasks": sorted((t for t in tasks if t.days_late), key=lambda t: -t.days_late),
        "next_tasks": upcoming[:VISIBLE_NEXT],
        "more_tasks": upcoming[VISIBLE_NEXT:],
        "done_tasks": _done_today(journal, issues, today),
        "waiting": sorted(waiting, key=lambda w: w.date or datetime.date.max),
    }
