"""Où en est un numéro, et ce que la rédaction doit faire.

Tout est déduit de l'état des articles et des relectures : rien n'est enregistré.
Une tâche disparaît quand l'article ou le numéro change d'état.
"""

import datetime
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta

from django.db.models import Prefetch
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format

from apps.articles.models import Article
from apps.core.templatetags.edito import date_tiny
from apps.issues.models import Issue
from apps.journals.models import Journal
from apps.reviews.models import ReviewRequest

# Après une relance, on laisse une semaine au relecteur avant de proposer de le relancer.
REMINDER_PAUSE = timedelta(days=7)

# Date que l'équipe vise dans chaque état du numéro.
STATE_DEADLINE = {
    Issue.State.ACCEPTED: "deadline_articles",
    Issue.State.IN_REVIEW: "deadline_reviews",
    Issue.State.IN_REVISION: "deadline_v2",
    Issue.State.FINAL_CHECK: "deadline_final_check",
    Issue.State.SENT_TO_PUBLISHER: "planned_publication_date",
}

_A = Article.State
_R = ReviewRequest.State
_REVIEWABLE = {_A.RECEIVED, _A.IN_REVIEW}
_BEFORE_REVIEWS = {_A.PENDING, _A.RECEIVED, _A.IN_REVIEW}
_BEFORE_REVISION = _BEFORE_REVIEWS | {_A.REVIEWS_RECEIVED}
_NOT_VALIDATED = set(_A.values) - {_A.VALIDATED}

# État du numéro → (états des articles qui bloquent l'étape suivante, tâche proposée).
_NEXT_STEP = {
    Issue.State.ACCEPTED: ({_A.PENDING}, "Passer le {noun} en relecture"),
    Issue.State.IN_REVIEW: (_BEFORE_REVISION, "Passer à l'étape des V2"),
    Issue.State.IN_REVISION: (_NOT_VALIDATED, "Passer à la vérification finale"),
    Issue.State.FINAL_CHECK: (_NOT_VALIDATED, "Envoyer le {noun} à l'éditeur"),
}
_NEXT_STEP_ACTIONS = {
    Issue.State.ACCEPTED: ("Tous les textes sont arrivés", "Passer en relecture"),
    Issue.State.IN_REVIEW: ("Tous les articles sont relus", "Passer aux V2"),
    Issue.State.IN_REVISION: ("Tous les articles sont validés", "Passer à la vérification"),
    Issue.State.FINAL_CHECK: ("Tous les articles sont validés", "Envoyer à l'éditeur"),
}


@dataclass
class Task:
    label: str
    url: str = ""
    days_late: int = 0
    # Sur l'accueil : pourquoi c'est à faire, et le bouton qui le fait.
    reason: str = ""
    action: str = ""
    # Demande de relecture à envoyer : le bouton l'envoie, après confirmation.
    to_send: ReviewRequest | None = None
    is_done: bool = False
    # Relance d'un relecteur : l'e-mail part de la ligne, après relecture du message.
    review: ReviewRequest | None = None
    article: Article | None = None
    issue: Issue | None = field(default=None, repr=False)


@dataclass
class Waiting:
    """Ce que la rédaction attend de quelqu'un d'autre."""

    who: str
    what: str
    url: str
    date: datetime.date | None = None
    is_late: bool = False
    review: ReviewRequest | None = None
    issue: Issue | None = field(default=None, repr=False)


@dataclass
class Step:
    label: str
    field: str = ""
    date: datetime.date | None = None
    is_past: bool = False
    is_current: bool = False
    days_late: int = 0
    # Ce qui reste à finir dans une étape passée : « 1 en retard ».
    remaining: str = ""


# L'état d'un numéro, dit par ce que l'on attend.
_STATE_WORDS = {
    Issue.State.ACCEPTED: "En attente des articles",
    Issue.State.SENT_TO_PUBLISHER: "Chez l'éditeur",
}


def state_words(issue) -> str:
    return _STATE_WORDS.get(issue.state, issue.get_state_display())


def days_past(date, today) -> int:
    return max((today - date).days, 0) if date else 0


def articles_with_reviews():
    """Articles avec tout ce que ce module lit, sans requête supplémentaire."""
    reviews = ReviewRequest.objects.select_related("article_version", "reviewer").order_by(
        "deadline", "pk"
    )
    return (
        Article.objects.select_related("author", "section")
        .prefetch_related("versions", Prefetch("review_requests", queryset=reviews))
        .order_by("order", "created_at")
    )


def _date_words(date) -> str:
    return f"{'1er' if date.day == 1 else date.day} {date_format(date, 'F')}"


def _plural(count, singular, plural=None):
    return f"{count} {singular if count < 2 else plural or singular + 's'}"


def _latest_version_number(article) -> int:
    return max((v.version_number for v in article.versions.all()), default=0)


def latest_version(article):
    """La dernière version déposée, s'il y a un fichier à ouvrir."""
    versions = [v for v in article.versions.all() if v.file]
    return max(versions, key=lambda v: v.version_number, default=None)


def _has_new_version(article) -> bool:
    """Une version plus récente que celle qui a été relue, ou renvoyée en correction."""
    reviewed = max(
        (r.article_version.version_number for r in article.review_requests.all()), default=1
    )
    return _latest_version_number(article) > max(reviewed, article.corrected_version)


def _author(article) -> str:
    return article.displayed_author_name or "l'auteur·ice"


def article_url(article, issue, slug) -> str:
    return reverse(
        "articles:detail",
        kwargs={"slug": slug, "issue_id": issue.pk, "article_id": article.pk},
    )


# ── Articles ─────────────────────────────────────────────────────────


def article_status(article) -> str:
    """Où en est l'article, en quelques mots."""
    reviews = [r for r in article.review_requests.all() if r.locked_at is None]
    count = {state: sum(r.state == state for r in reviews) for state in _R.values}
    received = _plural(count[_R.RECEIVED], "avis reçu", "avis reçus")

    if article.state == _A.PENDING:
        return "Texte attendu"
    if article.state in _REVIEWABLE:
        if count[_R.ASSIGNED]:
            return "Relecture à envoyer"
        if count[_R.SENT]:
            status = _plural(count[_R.SENT], "relecture en cours", "relectures en cours")
            return f"{status}, {received}" if count[_R.RECEIVED] else status
        return received if count[_R.RECEIVED] else "Texte reçu"
    if article.state == _A.REVIEWS_RECEIVED:
        return received if count[_R.RECEIVED] else "Avis reçus"
    if article.state == _A.IN_AUTHOR_REVISION:
        if _has_new_version(article):
            return f"V{_latest_version_number(article)} reçue"
        return f"V{_latest_version_number(article) + 1} attendue"
    if article.state == _A.REVISED:
        return f"V{_latest_version_number(article) or 2} reçue"
    return article.get_state_display()


def is_reminder_due(review, today) -> bool:
    if review.state != _R.SENT or review.locked_at or not days_past(review.deadline, today):
        return False
    reminded_on = review.reminder_sent_at and timezone.localdate(review.reminder_sent_at)
    return not reminded_on or today - reminded_on >= REMINDER_PAUSE


def _decision(article, issue, today):
    """(libellé, jours de retard, raison, bouton) de la prochaine décision, ou None."""
    author = _author(article)
    reviews = list(article.review_requests.all())
    reviews_late = days_past(issue.deadline_reviews, today)

    if article.state == _A.PENDING:
        if late := days_past(issue.deadline_articles, today):
            return f"Relancer {author}", late, f"{author} n'a pas rendu son texte", "Relancer"

    elif article.state in _REVIEWABLE:
        if to_send := next((r for r in reviews if r.state == _R.ASSIGNED), None):
            name = to_send.reviewer_name_snapshot
            reason = f"{name} n'a pas encore reçu l'article"
            return f"Envoyer l'article à {name}", reviews_late, reason, "Envoyer l'article"
        if any(r.state == _R.SENT and r.locked_at is None for r in reviews):
            return None
        # Un avis verrouillé appartient à un tour précédent.
        if any(r.state == _R.RECEIVED and r.locked_at is None for r in reviews):
            action = "Ouvrir l'article" if article.reviews_hidden else "Lire les avis"
            return action, reviews_late, "Tous les avis sont arrivés", action
        reason = "Aucun relecteur n'est choisi"
        return "Choisir un relecteur", reviews_late, reason, "Choisir un relecteur"

    elif article.state == _A.REVIEWS_RECEIVED:
        if article.reviews_hidden:
            # Proposer « Valider » ou « Transmettre » dirait ce que valent les avis.
            reason = "La suite de l'article est à décider"
            return "Ouvrir l'article", reviews_late, reason, "Ouvrir l'article"
        verdicts = {r.verdict for r in reviews if r.state == _R.RECEIVED and r.locked_at is None}
        if verdicts == {ReviewRequest.Verdict.FAVORABLE}:
            reason = "Tous les avis sont favorables"
            return "Valider l'article", reviews_late, reason, "Valider l'article"
        reason = f"{author} attend les avis"
        return f"Transmettre les avis à {author}", reviews_late, reason, "Transmettre les avis"

    elif article.state == _A.IN_AUTHOR_REVISION:
        if _has_new_version(article):
            version = f"la V{_latest_version_number(article)}"
            return f"Vérifier {version}", 0, f"L{version[1:]} est arrivée", f"Vérifier {version}"
        if late := days_past(issue.deadline_v2, today):
            version = f"sa V{_latest_version_number(article) + 1}"
            return f"Relancer {author}", late, f"{author} n'a pas rendu {version}", "Relancer"

    elif article.state == _A.REVISED:
        late = days_past(issue.deadline_final_check, today)
        version = f"la V{_latest_version_number(article) or 2}"
        return f"Vérifier {version}", late, f"L{version[1:]} est arrivée", f"Vérifier {version}"

    return None


def article_band(article, issue, today) -> dict:
    """La phrase et l'action en tête de la page d'un article."""
    author = _author(article)
    reviews = [r for r in article.review_requests.all() if r.locked_at is None]
    decision = _decision(article, issue, today)
    band = {
        "sentence": "",
        "days_late": decision[1] if decision else 0,
        "action": "",  # Fenêtre ou envoi : « upload », « reviewer », « send ».
        "transition": "",  # Changement d'état mis en avant.
        "review": None,
    }

    def expected(what, date):
        if days_past(date, today):
            return f"{author} n'a pas rendu {what}"
        when = f" pour le {_date_words(date)}" if date else ""
        return f"{what[0].upper()}{what[1:]} est attendu{'e' if 'V' in what else ''}{when}"

    if article.state == _A.PENDING:
        band |= {"sentence": expected("son texte", issue.deadline_articles), "action": "upload"}
    elif article.state in _REVIEWABLE:
        to_send = next((r for r in reviews if r.state == _R.ASSIGNED), None)
        running = sum(r.state == _R.SENT for r in reviews)
        if to_send:
            band |= {
                "sentence": f"L'article n'est pas encore envoyé à {to_send.reviewer_name_snapshot}",
                "action": "send",
                "review": to_send,
            }
        elif running:
            band["sentence"] = _plural(running, "relecture en cours", "relectures en cours")
        elif any(r.state == _R.RECEIVED for r in reviews):
            band |= {"sentence": "Tous les avis sont arrivés", "transition": "mark_reviews_received"}
        else:
            band |= {"sentence": "Aucun relecteur n'est choisi", "action": "reviewer"}
    elif article.state == _A.REVIEWS_RECEIVED:
        if article.reviews_hidden:
            band["sentence"] = "La suite de l'article est à décider"
        elif decision[0].startswith("Valider"):
            band |= {"sentence": "Tous les avis sont favorables", "transition": "validate"}
        else:
            band |= {
                "sentence": f"Les avis sont à transmettre à {author}",
                "transition": "send_to_author",
            }
    elif article.state == _A.IN_AUTHOR_REVISION:
        version = _latest_version_number(article)
        if _has_new_version(article):
            band |= {"sentence": f"La V{version} est arrivée", "transition": "mark_as_revised"}
        else:
            band |= {"sentence": expected(f"sa V{version + 1}", issue.deadline_v2), "action": "upload"}
    elif article.state == _A.REVISED:
        version = _latest_version_number(article) or 2
        band |= {"sentence": f"La V{version} est à vérifier", "transition": "validate"}
    elif article.state == _A.VALIDATED:
        band["sentence"] = "L'article est validé"
    return band


def article_tasks(article, issue, slug, today) -> list[Task]:
    if issue.state in Issue.ARCHIVED_STATES:
        return []
    url = article_url(article, issue, slug)
    tasks = [
        Task(
            f"Relancer {review.reviewer_name_snapshot}",
            url,
            days_past(review.deadline, today),
            reason=f"{review.reviewer_name_snapshot} n'a pas rendu sa relecture",
            action="Relancer",
            review=review,
            article=article,
            issue=issue,
        )
        for review in article.review_requests.all()
        if is_reminder_due(review, today)
    ]
    if found := _decision(article, issue, today):
        label, late, reason, action = found
        task = Task(label, url, late, reason, action, article=article, issue=issue)
        if action == "Envoyer l'article":
            task.to_send = next(r for r in article.review_requests.all() if r.state == _R.ASSIGNED)
        elif action == "Choisir un relecteur":
            task.url += "#relecteur"
        tasks.append(task)
    return tasks


def review_waiting(review, slug, today) -> Waiting:
    issue = review.article.issue
    return Waiting(
        review.reviewer_name_snapshot,
        "sa relecture",
        article_url(review.article, issue, slug),
        review.deadline,
        is_late=bool(days_past(review.deadline, today)),
        review=review,
        issue=issue,
    )


_ICONS = {
    _A.PENDING: "textAwaited",
    _A.REVIEWS_RECEIVED: "textReview",
    _A.IN_AUTHOR_REVISION: "textAuthor",
    _A.REVISED: "textReceived",
    _A.VALIDATED: "textDone",
}


def article_icon(article) -> str:
    """L'icône de l'article dans un sommaire. Le texte qui l'accompagne dit toujours l'état."""
    if article.state == _A.IN_AUTHOR_REVISION and _has_new_version(article):
        return "textReceived"
    if article.state in _REVIEWABLE:
        # Une relecture envoyée compte même si l'article est resté à l'étape « Reçu ».
        is_out = any(
            r.locked_at is None and r.state in {_R.SENT, _R.RECEIVED}
            for r in article.review_requests.all()
        )
        return "textReview" if is_out else "textReceived"
    return _ICONS[article.state]


# Le décompte des articles sur la fiche d'un numéro, du premier stade au dernier.
_TALLY_WORDS = {
    _A.PENDING: ("attendu", "attendus"),
    _A.RECEIVED: ("reçu", "reçus"),
    _A.IN_REVIEW: ("en relecture", "en relecture"),
    _A.REVIEWS_RECEIVED: ("relu", "relus"),
    _A.IN_AUTHOR_REVISION: ("en révision", "en révision"),
    _A.REVISED: ("révisé", "révisés"),
    _A.VALIDATED: ("validé", "validés"),
}
_TALLY_ICONS = _ICONS | {_A.RECEIVED: "textReceived", _A.IN_REVIEW: "textReview"}


def _tally_state(article) -> str:
    """Le stade que montre l'icône de l'article, parfois en avance ou en retard sur son état."""
    icon = article_icon(article)
    if article.state in _REVIEWABLE:
        return _A.IN_REVIEW if icon == "textReview" else _A.RECEIVED
    if article.state == _A.IN_AUTHOR_REVISION and icon == "textReceived":
        return _A.REVISED
    return article.state


def issue_tally(articles) -> list[tuple[str, str]]:
    """(icône, « 2 en relecture ») pour chaque stade où il y a au moins un article."""
    counts = Counter(_tally_state(article) for article in articles)
    return [
        (_TALLY_ICONS[state], _plural(counts[state], *words))
        for state, words in _TALLY_WORDS.items()
        if counts[state]
    ]


@dataclass
class ContentsGroup:
    """Une section du sommaire. Sans titre : les articles qui n'ont pas de section."""

    title: str
    articles: list[Article]

    @property
    def arrived(self) -> int:
        return sum(article.state != _A.PENDING for article in self.articles)


def issue_contents(sections, articles) -> list[ContentsGroup]:
    """Le sommaire dans l'ordre des sections, même vides ; les articles sans section à la fin."""
    groups = [
        ContentsGroup(section.title, [a for a in articles if a.section_id == section.pk])
        for section in sections
    ]
    if rest := [a for a in articles if a.section_id is None]:
        groups.append(ContentsGroup("", rest))
    return groups


def article_outlook(article, issue, today) -> str:
    """L'état de l'article dans le sommaire : où il en est, et jusqu'à quand."""

    def until(date, words):
        return f" {words} {_date_words(date)}" if date and date >= today else ""

    status = article_status(article)
    if article.state == _A.PENDING:
        return status + until(issue.deadline_articles, "pour le")
    if article.state == _A.IN_AUTHOR_REVISION and not _has_new_version(article):
        return status + until(issue.deadline_v2, "pour le")
    return status


def article_overdue(article, issue, today) -> datetime.date | None:
    """La date que l'auteur a dépassée, tant que son texte ou sa V2 manque."""
    if article.state == _A.PENDING:
        date = issue.deadline_articles
    elif article.state == _A.IN_AUTHOR_REVISION and not _has_new_version(article):
        date = issue.deadline_v2
    else:
        return None
    return date if days_past(date, today) else None


def article_readers(article, today) -> list[tuple[str, str, bool]]:
    """Qui relit l'article, tant que les avis ne sont pas tous lus : nom, date attendue, retard."""
    if article.state not in _REVIEWABLE:
        return []
    words = {_R.ASSIGNED: "", _R.RECEIVED: "avis rendu"}
    return [
        (
            r.reviewer_name_snapshot,
            words.get(r.state, f"pour le {date_tiny(r.deadline)}"),
            r.state == _R.SENT and bool(days_past(r.deadline, today)),
        )
        for r in article.review_requests.all()
        if r.locked_at is None and r.state in {_R.ASSIGNED, _R.SENT, _R.RECEIVED}
    ]


@dataclass
class Now:
    """Ce que fait un contact dans un numéro en cours."""

    issue: Issue
    text: str
    url: str
    is_late: bool = False


def _family_name(article) -> str:
    return article.author.last_name if article.author else article.displayed_author_name


def contacts_now(journal, slug, today) -> dict[int, list[Now]]:
    """Pour chaque contact, ce qu'il écrit ou relit dans les numéros en cours."""
    now: dict[int, list[Now]] = {}
    articles = articles_with_reviews().filter(
        issue__journal=journal, issue__state__in=Issue.ACTIVE_STATES
    )
    for article in articles.select_related("author", "section", "issue"):
        issue = article.issue
        url = article_url(article, issue, slug)
        if article.author_id:
            text, is_late = article_status(article), False
            if article.state == _A.PENDING:
                is_late = bool(days_past(issue.deadline_articles, today))
            elif article.state == _A.REVIEWS_RECEIVED:
                text = "Attend les avis"
            elif article.state == _A.IN_AUTHOR_REVISION and not _has_new_version(article):
                text = f"Prépare sa V{_latest_version_number(article) + 1}"
                is_late = bool(days_past(issue.deadline_v2, today))
            elif article.state == _A.RECEIVED:
                text = "Texte reçu"
            elif article.state == _A.IN_REVIEW:
                text = "Article en relecture"
            now.setdefault(article.author_id, []).append(Now(issue, text, url, is_late))
        for review in article.review_requests.all():
            if not review.reviewer_id or not review.is_open:
                continue
            who = _family_name(article) or f"« {article.title} »"
            if review.state == _R.ASSIGNED:
                item = Now(issue, f"Attend l'article à relire ({who})", url)
            else:
                text = f"Relit {who} pour le {_date_words(review.deadline)}"
                item = Now(issue, text, url, review.is_overdue)
            now.setdefault(review.reviewer_id, []).append(item)
    return now


# ── Numéro ───────────────────────────────────────────────────────────


def issue_url(issue, slug) -> str:
    return reverse("issues:detail", kwargs={"slug": slug, "issue_id": issue.pk})


def _noun(issue) -> str:
    """"projet" pour un livre ou des actes, "numéro" pour une revue."""
    return "projet" if issue.journal.kind == Journal.Kind.STANDALONE else "numéro"


def next_step_task(issue, articles, slug, today) -> Task | None:
    url = issue_url(issue, slug)
    if issue.state == Issue.State.SENT_TO_PUBLISHER:
        # La parution se constate : on la propose à partir de la date prévue.
        date = issue.planned_publication_date
        if date and date <= today:
            return Task(
                "Marquer comme publié",
                url,
                days_past(date, today),
                "La date de parution est arrivée",
                "Marquer comme publié",
                issue=issue,
            )
        return None
    if issue.state == Issue.State.UNDER_REVIEW:
        reason = f"Le {_noun(issue)} attend votre décision"
        label = f"Accepter ou refuser le {_noun(issue)}"
        return Task(label, url, reason=reason, action="Accepter ou refuser", issue=issue)
    if issue.state not in _NEXT_STEP or not articles:
        return None
    blocking, label = _NEXT_STEP[issue.state]
    if any(a.state in blocking for a in articles):
        return None
    late = days_past(getattr(issue, STATE_DEADLINE[issue.state]), today)
    reason, action = _NEXT_STEP_ACTIONS[issue.state]
    return Task(label.format(noun=_noun(issue)), url, late, reason, action, issue=issue)


def setup_tasks(issue, articles, slug) -> list[Task]:
    """Ce qui manque au numéro pour que son suivi serve à quelque chose."""
    if issue.state not in _NEXT_STEP:
        return []
    tasks = []
    if not articles:
        url = reverse("articles:create", kwargs={"slug": slug, "issue_id": issue.pk})
        reason = f"Le {_noun(issue)} n'a pas encore d'article"
        tasks.append(Task("Ajouter un article", url, 0, reason, "Ajouter un article", issue=issue))
    if not getattr(issue, STATE_DEADLINE[issue.state]):
        url = f"{issue_url(issue, slug)}#modifier"
        reason = "La date de l'étape en cours n'est pas fixée"
        tasks.append(Task("Fixer les dates", url, 0, reason, "Fixer les dates", issue=issue))
    return tasks


def blocking_articles(issue, articles) -> list[Article]:
    """Articles qui n'ont pas fini l'étape en cours."""
    if issue.state == Issue.State.SENT_TO_PUBLISHER:
        states = _NOT_VALIDATED
    else:
        states = _NEXT_STEP.get(issue.state, (set(), ""))[0]
    return [a for a in articles if a.state in states]


def blocking_sentence(issue, articles) -> str:
    """Ce qui empêche de passer à l'étape suivante, en une phrase."""

    def count(states):
        return sum(a.state in states for a in articles)

    if issue.state == Issue.State.UNDER_REVIEW:
        return "Le projet attend votre décision."
    if issue.state == Issue.State.SENT_TO_PUBLISHER:
        return f"Le {_noun(issue)} est chez l'éditeur."
    if issue.state not in _NEXT_STEP:
        return ""
    if not articles:
        return f"Le {_noun(issue)} n'a pas encore d'article."
    if issue.state == Issue.State.ACCEPTED:
        if n := count({_A.PENDING}):
            return f"{_plural(n, 'texte est encore attendu', 'textes sont encore attendus')}."
        return "Tous les textes sont arrivés."
    if issue.state == Issue.State.IN_REVIEW:
        if n := count(_BEFORE_REVIEWS):
            negated = _plural(n, "article n'est pas encore relu", "articles ne sont pas encore relus")
            if waiting := count({_A.REVIEWS_RECEIVED}):
                negated += f", {waiting} {'attend' if waiting == 1 else 'attendent'} votre réponse"
            return f"{negated}."
        if n := count({_A.REVIEWS_RECEIVED}):
            return f"Il reste à répondre aux auteurs de {_plural(n, 'article')}."
        return "Tous les articles sont relus."
    if n := count(_NOT_VALIDATED):
        return f"{_plural(n, 'article reste à valider', 'articles restent à valider')}."
    return "Tous les articles sont validés."


_STEPS = [
    (Issue.State.UNDER_REVIEW, "Évaluation", ""),
    (Issue.State.ACCEPTED, "Textes reçus", "deadline_articles"),
    (Issue.State.IN_REVIEW, "Articles relus", "deadline_reviews"),
    (Issue.State.IN_REVISION, "Révisions finies", "deadline_v2"),
    (Issue.State.FINAL_CHECK, "Articles validés", "deadline_final_check"),
    (None, "Envoi à l'éditeur", "deadline_sent_to_publisher"),
    (Issue.State.SENT_TO_PUBLISHER, "Parution", "planned_publication_date"),
]


def _remaining(state, articles, issue, today) -> str:
    """Ce qui traîne d'une étape que le numéro a déjà passée."""

    def count(states):
        return sum(a.state in states for a in articles)

    if state == Issue.State.ACCEPTED and (n := count({_A.PENDING})):
        late = days_past(issue.deadline_articles, today)
        return f"{n} en retard" if late else _plural(n, "attendu")
    if state == Issue.State.IN_REVIEW and (n := count(_BEFORE_REVIEWS)):
        return f"{n} en cours"
    if state == Issue.State.IN_REVISION:
        if n := count({_A.REVISED}):
            return f"{n} à vérifier"
        if n := count({_A.IN_AUTHOR_REVISION}):
            return _plural(n, "attendue")
    return ""


def issue_steps(issue, articles, today) -> list[Step]:
    """Étapes du numéro, de l'évaluation à la parution."""
    if issue.state == Issue.State.REFUSED:
        return []
    states = [state for state, _, _ in _STEPS]
    published = issue.state == Issue.State.PUBLISHED
    current = len(_STEPS) if published else states.index(issue.state)
    steps = []
    for index, (state, label, date_field) in enumerate(_STEPS):
        step = Step(label, date_field, getattr(issue, date_field) if date_field else None)
        step.is_past = index < current
        step.is_current = index == current
        if step.is_past and not published:
            step.remaining = _remaining(state, articles, issue, today)
        if not step.is_past:
            step.days_late = days_past(step.date, today)
        if index == 0 and step.is_past:
            step.label = "Projet accepté"
        steps.append(step)
    return steps


# Échéance → états où l'article a passé cette étape ; rien pour l'envoi et la parution.
_RELU = {_A.REVIEWS_RECEIVED, _A.IN_AUTHOR_REVISION, _A.REVISED, _A.VALIDATED}
_MILESTONES = {
    "deadline_articles": set(_A.values) - {_A.PENDING},
    "deadline_reviews": _RELU,
    "deadline_v2": {_A.REVISED, _A.VALIDATED},
    "deadline_final_check": {_A.VALIDATED},
}


@dataclass
class Milestone:
    label: str
    date: datetime.date | None
    done: int | None  # Articles qui ont passé l'étape ; rien pour l'envoi et la parution.
    total: int
    is_current: bool
    is_complete: bool
    is_late: bool


def issue_milestones(issue, articles, today) -> list[Milestone]:
    """Le chemin du numéro jusqu'à la parution, avec le nombre d'articles arrivés à chaque étape."""
    total = len(articles)
    milestones = []
    for step in issue_steps(issue, articles, today):
        if not step.field:
            continue
        states = _MILESTONES.get(step.field)
        done = None if states is None else sum(a.state in states for a in articles)
        is_complete = step.is_past if done is None else bool(total) and done == total
        milestones.append(
            Milestone(
                step.label,
                step.date,
                done,
                total,
                step.is_current,
                is_complete,
                is_late=not is_complete and bool(days_past(step.date, today)),
            )
        )
    return milestones
