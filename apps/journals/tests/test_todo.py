import datetime
import io
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core import mail
from django.core.files.base import ContentFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.articles.models import Article, ArticleVersion
from apps.core.templatetags.edito import duration
from apps.issues.models import Issue, Section
from apps.issues.palette import PALETTES, _colors_from_image, journal_colors
from apps.journals.models import Journal
from apps.journals.todo import build_home
from apps.reviews.models import ReviewRequest

A = Article.State
R = ReviewRequest.State


def _days(n):
    return timezone.localdate() + datetime.timedelta(days=n)


def _set(obj, **fields):
    type(obj).objects.filter(pk=obj.pk).update(**fields)


def _labels(journal):
    home = build_home(journal)
    return [t.label for t in home["tasks"] + home["more_tasks"]]


@pytest.fixture
def running_issue(issue):
    _set(issue, state=Issue.State.IN_REVIEW, deadline_reviews=_days(60))
    return Issue.objects.get(pk=issue.pk)


@pytest.fixture
def late_review(running_issue, article, review_request):
    _set(article, state=A.IN_REVIEW)
    _set(review_request, state=R.SENT, deadline=_days(-9))
    return ReviewRequest.objects.get(pk=review_request.pk)


@pytest.mark.django_db
class TestArticleTasks:
    def test_waiting_for_text_is_not_a_task(self, journal, running_issue, article):
        assert _labels(journal) == []

    def test_missing_text_after_deadline(self, journal, running_issue, article):
        _set(running_issue, deadline_articles=_days(-1))
        assert _labels(journal) == ["Relancer Jean Dupont"]

    def test_received_without_reviewer(self, journal, running_issue, received_article):
        assert _labels(journal) == ["Choisir un relecteur"]

    def test_assigned_review_must_be_sent(self, journal, running_issue, article, review_request):
        _set(article, state=A.IN_REVIEW)
        assert _labels(journal) == ["Envoyer l'article à Jean Dupont"]

    def test_running_review_is_not_a_task(self, journal, late_review):
        _set(late_review, deadline=_days(3))
        assert _labels(journal) == []

    def test_all_reviews_received(self, journal, late_review):
        _set(late_review, state=R.RECEIVED)
        assert _labels(journal) == ["Lire les avis"]

    def test_locked_reviews_belong_to_previous_round(self, journal, late_review):
        _set(late_review, state=R.RECEIVED, locked_at=timezone.now())
        assert _labels(journal) == ["Choisir un relecteur"]

    @pytest.mark.parametrize(
        ("verdict", "label"),
        [
            ("favorable", "Valider l'article"),
            ("needs_revision", "Transmettre les avis à Jean Dupont"),
        ],
    )
    def test_decision_follows_verdicts(self, journal, late_review, article, verdict, label):
        _set(late_review, state=R.RECEIVED, verdict=verdict)
        _set(article, state=A.REVIEWS_RECEIVED)
        assert label in _labels(journal)

    def test_new_version_during_revision(self, journal, late_review, article, user):
        _set(late_review, state=R.RECEIVED)
        _set(article, state=A.IN_AUTHOR_REVISION)
        assert "Vérifier la V2" not in _labels(journal)
        ArticleVersion.objects.create(
            article=article, file=ContentFile(b"x", name="v2.pdf"), uploaded_by=user
        )
        assert "Vérifier la V2" in _labels(journal)

    def test_article_without_author(self, journal, running_issue, received_article):
        _set(received_article, author=None, state=A.PENDING)
        _set(running_issue, deadline_articles=_days(-1))
        assert _labels(journal) == ["Relancer l'auteur·ice"]


@pytest.mark.django_db
class TestReminderTasks:
    def test_late_tasks_are_apart_and_oldest_first(self, journal, late_review, received_article):
        _set(late_review.article.issue, deadline_reviews=_days(-2))
        home = build_home(journal)
        assert [t.label for t in [t for t in home["tasks"] if t.days_late]] == ["Relancer Jean Dupont", "Choisir un relecteur"]
        assert [t.days_late for t in [t for t in home["tasks"] if t.days_late]] == [9, 2]
        assert len(home["tasks"]) == 2

    def test_recent_reminder_is_silent_then_returns(self, journal, late_review):
        _set(late_review, reminder_sent_at=timezone.now() - datetime.timedelta(days=3))
        assert _labels(journal) == []
        _set(late_review, reminder_sent_at=timezone.now() - datetime.timedelta(days=8))
        assert _labels(journal) == ["Relancer Jean Dupont"]

    def test_long_list_is_folded(self, journal, running_issue, contact):
        for n in range(10):
            text = Article.objects.create(issue=running_issue, title=f"T{n}", author=contact)
            _set(text, state=A.RECEIVED)
        home = build_home(journal)
        assert (len(home["tasks"]), len(home["more_tasks"])) == (6, 4)

    def test_preview_shows_the_message_and_sends_nothing(self, client, user, membership, late_review):
        client.force_login(user)
        content = client.get(self._url(late_review)).content.decode()
        assert late_review.article.title in content
        assert "Envoyer la relance" in content
        assert mail.outbox == []

    def test_preview_without_address(self, client, user, membership, late_review, contact):
        _set(contact, email="")
        client.force_login(user)
        content = client.get(self._url(late_review)).content.decode()
        assert "Ajouter une adresse" in content
        assert "Envoyer la relance" not in content

    def _url(self, review):
        article = review.article
        args = [article.issue.journal.slug, article.issue_id, article.pk, review.pk]
        return reverse("articles:review_reminder", args=args) + "?fmt=task"

    def _post(self, client, user, review):
        client.force_login(user)
        return client.post(self._url(review))

    def test_sending_ticks_the_row(self, client, user, membership, late_review):
        content = self._post(client, user, late_review).content.decode()
        assert "is-done" in content
        assert len(mail.outbox) == 1

    def test_failed_sending_keeps_the_row(self, client, user, membership, late_review):
        with patch("apps.core.mail.send_template_email", side_effect=OSError):
            content = self._post(client, user, late_review).content.decode()
        assert "is-done" not in content
        assert "La relance n'est pas partie" in content
        late_review.refresh_from_db()
        assert late_review.reminder_sent_at is None


@pytest.mark.django_db
class TestIssueTasks:
    @pytest.mark.parametrize(
        ("issue_state", "article_state", "label"),
        [
            ("accepted", "received", "Passer le numéro en relecture"),
            ("in_review", "in_author_revision", "Passer à l'étape des V2"),
            ("in_revision", "validated", "Passer à la vérification finale"),
            ("final_check", "validated", "Envoyer le numéro à l'éditeur"),
        ],
    )
    def test_next_step_when_articles_are_ready(
        self, journal, issue, article, issue_state, article_state, label
    ):
        _set(issue, state=issue_state)
        assert label not in _labels(journal)
        _set(article, state=article_state)
        assert label in _labels(journal)

    def test_project_waits_for_a_decision(self, journal, issue):
        task, = build_home(journal)["tasks"]
        assert task.label == "Accepter ou refuser le numéro"
        assert f"/{issue.pk}/" in task.url

    def test_no_next_step_without_article(self, journal, issue):
        _set(issue, state="final_check")
        assert _labels(journal) == ["Ajouter un article", "Fixer les dates"]

    def test_publication_date_reached(self, journal, issue):
        _set(issue, state="sent_to_publisher", planned_publication_date=_days(5))
        assert _labels(journal) == []
        _set(issue, planned_publication_date=_days(0))
        assert _labels(journal) == ["Marquer comme publié"]

    def test_task_done_today_is_ticked(self, client, user, membership, issue, received_article):
        _set(issue, state="in_revision")
        _set(received_article, state=A.REVISED)
        client.force_login(user)
        url = reverse(
            "articles:transition", args=[membership.journal.slug, issue.pk, received_article.pk]
        )
        client.post(url, {"transition": "validate"})
        Issue.objects.update(deadline_v2=_days(60), deadline_final_check=_days(60))
        home = build_home(membership.journal)
        assert [t.label for t in home["tasks"]] == ["Passer à la vérification finale"]
        assert [(t.label, t.is_done) for t in home["done_tasks"]] == [("Article validé", True)]


@pytest.mark.django_db
class TestHomePage:
    def _get(self, client, user, journal):
        client.force_login(user)
        return client.get(reverse("journal_dashboard", args=[journal.slug]))

    def test_projects_are_apart_from_running_issues(self, journal, running_issue):
        project = Issue.objects.create(
            journal=journal, number="9", thematic_title="Projet", editor_name="E"
        )
        home = build_home(journal)
        assert home["running_issues"] == [running_issue]
        assert home["projects"] == [project]

    def test_new_journal_says_where_to_start(self, client, user, membership):
        content = self._get(client, user, membership.journal).content.decode()
        assert reverse("issues:create", args=[membership.journal.slug]) in content

    def test_missing_image_file_does_not_break_page(self, client, user, membership, late_review):
        _set(late_review.article.issue, cover_image="issues/covers/absente.jpg")
        assert self._get(client, user, membership.journal).status_code == 200

    def test_query_count_does_not_grow(self, journal, late_review, contact):
        with CaptureQueriesContext(connection) as before:
            build_home(journal)
        for n in range(5):
            extra = Issue.objects.create(
                journal=journal, number=f"9{n}", thematic_title="T", editor_name="E"
            )
            _set(extra, state=Issue.State.IN_REVIEW)
            text = Article.objects.create(issue=extra, title="T", author=contact)
            _set(text, state=A.RECEIVED)
        with CaptureQueriesContext(connection) as after:
            build_home(journal)
        assert len(after) == len(before)


@pytest.mark.parametrize(
    ("rgb", "expected"),
    [
        ((190, 50, 30), "brick"),
        ((40, 90, 150), "slate"),
        ((90, 110, 40), "olive"),
        ((230, 170, 40), "ochre"),
        ((128, 128, 128), None),
    ],
)
def test_image_color(rgb, expected):
    buffer = io.BytesIO()
    Image.new("RGB", (60, 40), rgb).save(buffer, "PNG")
    colors = _colors_from_image(
        ContentFile(buffer.getvalue(), name="image.png"), PALETTES["atelier"]
    )
    assert colors == ([expected] if expected else [])


@pytest.mark.django_db
@pytest.mark.parametrize("palette", Journal.Palette.values)
def test_neighbours_have_different_colors(journal, palette):
    journal.palette = palette
    for n in range(12):
        Issue.objects.create(
            journal=journal, number=str(n), thematic_title="T", editor_name="E", sort_order=n
        )
    colors = list(journal_colors(journal).values())
    assert all(a != b for a, b in zip(colors, colors[1:], strict=False))
    assert set(colors) == {f"{palette}-{key}" for key in PALETTES[palette]}


@pytest.mark.django_db
def test_image_color_follows_the_palette(journal):
    buffer = io.BytesIO()
    Image.new("RGB", (60, 40), (200, 80, 40)).save(buffer, "PNG")
    issue = Issue.objects.create(
        journal=journal, number="1", thematic_title="T", editor_name="E",
        cover_image=ContentFile(buffer.getvalue(), name="image.png"),
    )
    found = []
    for journal.palette in ("atelier", "rivage", "encre"):
        found.append(journal_colors(journal)[issue.pk])
    assert found == ["atelier-brick", "rivage-sand", "encre-1"]


def test_every_palette_color_is_in_the_stylesheet():
    css = (settings.BASE_DIR / "static/css/edito.css").read_text()
    assert set(PALETTES) == set(Journal.Palette.values)
    for palette, keys in PALETTES.items():
        assert f".palette-{palette} " in css
        for key in keys:
            assert f"\n.tint-{palette}-{key} " in css
            assert f'\n[data-theme="sombre"] .tint-{palette}-{key} ' in css


@pytest.mark.django_db
class TestReadableHome:
    def test_every_task_says_why_and_offers_a_button(self, journal, late_review, received_article):
        home = build_home(journal)

        assert [(t.reason, t.action) for t in home["tasks"]] == [
            ("Jean Dupont n'a pas rendu sa relecture", "Relancer"),
            ("Aucun relecteur n'est choisi", "Choisir un relecteur"),
        ]

    def test_issue_without_date_or_article(self, journal, running_issue):
        _set(running_issue, deadline_reviews=None)
        actions = [t.action for t in build_home(journal)["tasks"]]
        assert actions == ["Ajouter un article", "Fixer les dates"]

    def test_path_counts_articles_past_each_step(self, journal, running_issue, received_article):
        _set(running_issue, deadline_reviews=_days(-1))

        shown, = build_home(journal)["running_issues"]

        path = [(m.label, m.done, m.is_complete, m.is_late) for m in shown.milestones]
        assert path[:2] == [("Textes reçus", 1, True, False), ("Articles relus", 0, False, True)]
        assert path[-1][:2] == ("Parution", None)

    def test_contents_follow_sections(self, journal, running_issue, received_article, article):
        section = Section.objects.create(issue=running_issue, title="Dossier", order=1)
        Section.objects.create(issue=running_issue, title="Varia", order=2)
        _set(article, section=section)

        shown, = build_home(journal)["running_issues"]

        assert [(g.title, [a.pk for a in g.articles], g.arrived) for g in shown.contents] == [
            ("Dossier", [article.pk], 0),
            ("Varia", [], 0),
            ("", [received_article.pk], 1),
        ]
        awaited, received = shown.contents[0].articles[0], shown.contents[2].articles[0]
        assert (awaited.outlook, awaited.icon) == ("Texte attendu", "textAwaited")
        assert received.icon == "textReceived"

    def test_contents_name_the_reviewers(self, journal, late_review):
        shown, = build_home(journal)["running_issues"]
        assert shown.contents[0].articles[0].icon == "textReview"
        (name, answer, is_late), = shown.contents[0].articles[0].readers
        assert name == "Jean Dupont"
        assert answer.startswith("pour le ")
        assert is_late

    def test_missing_text_shows_the_date_it_passed(self, journal, running_issue, article):
        _set(running_issue, deadline_articles=_days(-3))
        shown, = build_home(journal)["running_issues"]
        assert shown.contents[0].articles[0].overdue == _days(-3)

    def test_calendar_keeps_the_late_step(self, client, user, membership, journal, running_issue):
        _set(running_issue, deadline_articles=_days(-30), deadline_reviews=_days(-2))
        client.force_login(user)
        page = client.get(reverse("journal_calendar", args=[journal.slug]))
        assert [(d.date, d.is_late) for d in page.context["upcoming_deadlines"]] == [(_days(-2), True)]

    def test_empty_project_is_not_called_a_number(self, client, user, membership):
        _set(membership.journal, kind=Journal.Kind.STANDALONE)
        client.force_login(user)

        page = client.get(reverse("journal_dashboard", args=[membership.journal.slug]))

        assert "Décrire le projet" in page.content.decode()
        assert "Créer un numéro" not in page.content.decode()
        assert "Nouvel article" not in page.content.decode()

    def test_long_presentation_unfolds(self, client, user, membership, running_issue):
        client.force_login(user)
        url = reverse("journal_dashboard", args=[membership.journal.slug])
        _set(running_issue, description="Un argumentaire court.")
        assert "Lire la suite" not in client.get(url).content.decode()
        _set(running_issue, description="mot " * 60)
        assert "Lire la suite" in client.get(url).content.decode()


@pytest.mark.parametrize(
    ("days", "words"),
    [(1, "1 jour"), (59, "59 jours"), (209, "6 mois"), (244, "8 mois"), (800, "2 ans")],
)
def test_duration(days, words):
    assert duration(days) == words


@pytest.mark.django_db
class TestIssueCards:
    def _html(self, client, user, journal):
        client.force_login(user)
        url = reverse("journal_dashboard", kwargs={"slug": journal.slug})
        return client.get(url).content.decode()

    def test_tally_follows_the_icons(self, journal, running_issue, article, review_request):
        """Une relecture envoyée compte même si l'article est resté « Reçu »."""
        _set(article, state=A.RECEIVED)
        _set(review_request, state=R.SENT)
        Article.objects.create(issue=running_issue, title="B", state=A.VALIDATED)
        Article.objects.create(issue=running_issue, title="C", state=A.VALIDATED)
        issue = build_home(journal)["running_issues"][0]
        assert issue.tally == [("textReview", "1 en relecture"), ("textDone", "2 validés")]

    def test_a_single_issue_is_open(
        self, client, user, membership, journal, running_issue, article
    ):
        html = self._html(client, user, journal)
        assert f'id="issue-body-{running_issue.pk}">' in html
        assert 'aria-expanded="true" aria-controls="issue-body-' in html

    def test_several_issues_are_folded(
        self, client, user, membership, journal, running_issue, article
    ):
        other = Issue.objects.create(
            journal=journal, number="99", thematic_title="Autre", editor_name="E",
            state=Issue.State.IN_REVIEW,
        )
        html = self._html(client, user, journal)
        for issue in (running_issue, other):
            assert f'id="issue-body-{issue.pk}" hidden>' in html


@pytest.mark.django_db
class TestFoldedTodo:
    def _html(self, client, user, journal):
        client.force_login(user)
        url = reverse("journal_dashboard", kwargs={"slug": journal.slug})
        return client.get(url).content.decode()

    def test_only_two_tasks_stay_visible(self, client, user, membership, journal, running_issue):
        _set(running_issue, deadline_articles=_days(-1))
        for title in "ABCDEFGH":
            Article.objects.create(issue=running_issue, title=title)
        home = build_home(journal)
        tasks = home["tasks"] + home["more_tasks"]
        assert [t.is_extra for t in tasks] == [False] * 2 + [True] * 6
        html = self._html(client, user, journal)
        assert "Voir les 6 autres" in html

    def test_no_fold_for_two_tasks(self, client, user, membership, journal, running_issue):
        _set(running_issue, deadline_articles=_days(-1))
        for title in "AB":
            Article.objects.create(issue=running_issue, title=title)
        html = self._html(client, user, journal)
        assert 'class="todo-fold"' not in html
        assert "is-single is-folded" not in html
