"""Tableau de bord d'une revue : chaque numéro (étapes, sommaire), et ce qui est à faire."""

from django.db.models import F, Prefetch
from django.utils import timezone

from apps.articles.models import InternalNote
from apps.articles.views import _ARTICLE_TRANSITIONS
from apps.issues.models import Issue
from apps.issues.palette import assign_colors
from apps.issues.progress import (
    STATE_DEADLINE,
    Task,
    article_icon,
    article_outlook,
    article_overdue,
    article_readers,
    article_tasks,
    article_url,
    articles_with_reviews,
    days_past,
    issue_contents,
    issue_milestones,
    issue_tally,
    latest_version,
    next_step_task,
    setup_tasks,
    state_words,
)

VISIBLE_TASKS = 6
# Sur petit écran, « À faire » passe avant les numéros : le reste se déplie.
FOLDED_TASKS = 2


def _done_today(journal, issues, today) -> list[Task]:
    """Décisions prises aujourd'hui, retrouvées dans les notes automatiques des articles."""
    labels = {
        _ARTICLE_TRANSITIONS["validate"]["audit_verb"]: "Article validé",
        _ARTICLE_TRANSITIONS["send_to_author"]["audit_verb"]: "Avis transmis à l'auteur·ice",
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
    issue.words = state_words(issue)
    issue.due = getattr(issue, STATE_DEADLINE.get(issue.state, ""), None)
    issue.days_late = days_past(issue.due, today)
    issue.milestones = issue_milestones(issue, articles, today)
    for article in articles:
        article.outlook = article_outlook(article, issue, today)
        article.overdue = article_overdue(article, issue, today)
        article.readers = article_readers(article, today)
        article.icon = article_icon(article)
        article.latest = latest_version(article)
    sections = list(issue.sections.all())
    issue.has_sections = bool(sections)
    issue.contents = issue_contents(sections, articles)
    issue.tally = issue_tally(articles)


def build_home(journal, my_reviews=()) -> dict:
    """`my_reviews` : relectures que la personne connectée doit rendre elle-même."""
    today = timezone.localdate()
    issues = list(
        journal.issues.filter(state__in=Issue.ACTIVE_STATES)
        .prefetch_related("sections", Prefetch("articles", queryset=articles_with_reviews()))
        .order_by(F("planned_publication_date").asc(nulls_last=True), "pk")
    )
    assign_colors(journal, issues)

    tasks, setup = [], []
    for issue in issues:
        _prepare(issue, today)
        articles = list(issue.articles.all())
        setup.extend(setup_tasks(issue, articles, journal.slug))
        if step := next_step_task(issue, articles, journal.slug, today):
            tasks.append(step)
        for article in articles:
            tasks.extend(article_tasks(article, issue, journal.slug, today))

    running = [i for i in issues if not i.is_project]
    projects = [i for i in issues if i.is_project]
    if not running:
        running, projects = projects, []

    # Une relecture à rendre soi-même n'est pas à relancer.
    mine = {review.pk for review in my_reviews}
    tasks = [t for t in tasks if not (t.review and t.review.pk in mine)]

    # Les retards d'abord, puis les numéros à compléter, puis le reste.
    late = sorted((t for t in tasks if t.days_late), key=lambda t: -t.days_late)
    tasks = late + setup + [t for t in tasks if not t.days_late]
    for position, item in enumerate([*my_reviews, *tasks]):
        item.is_extra = position >= FOLDED_TASKS
    return {
        "issue_count": len(issues),
        "running_issues": running,
        "projects": projects,
        "task_count": len(tasks) + len(mine),
        "extra_count": max(len(tasks) + len(mine) - FOLDED_TASKS, 0),
        "my_reviews": my_reviews,
        # Un numéro peut dépasser sa date sans qu'aucune action ne soit en retard.
        "late_count": len(late) or sum(1 for i in issues if i.days_late),
        "tasks": tasks[:VISIBLE_TASKS],
        "more_tasks": tasks[VISIBLE_TASKS:],
        "done_tasks": _done_today(journal, issues, today),
    }
