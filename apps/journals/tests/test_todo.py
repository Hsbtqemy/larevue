import datetime
import io
from unittest.mock import patch

import pytest
from django.core import mail
from django.core.files.base import ContentFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.articles.models import Article, ArticleVersion
from apps.issues.models import Issue
from apps.issues.palette import _color_from_image
from apps.journals.todo import build_todo
from apps.reviews.models import ReviewRequest

A = Article.State
R = ReviewRequest.State


def _days(n):
    return timezone.localdate() + datetime.timedelta(days=n)


def _set(obj, **fields):
    type(obj).objects.filter(pk=obj.pk).update(**fields)


def _labels(journal):
    busy, _ = build_todo(journal)
    return [t.label for i in busy for t in i.tasks + i.more_tasks if not t.is_done]


@pytest.fixture
def running_issue(issue):
    _set(issue, state=Issue.State.IN_REVIEW)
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
        assert _labels(journal) == ["Choisir un relecteur pour Dupont"]

    def test_assigned_review_must_be_sent(self, journal, running_issue, article, review_request):
        _set(article, state=A.IN_REVIEW)
        assert _labels(journal) == ["Envoyer l'article de Dupont à Jean Dupont"]

    def test_running_review_is_not_a_task(self, journal, late_review):
        _set(late_review, deadline=_days(3))
        assert _labels(journal) == []

    def test_all_reviews_received(self, journal, late_review):
        _set(late_review, state=R.RECEIVED)
        assert _labels(journal) == ["Lire les avis sur l'article de Dupont"]

    def test_locked_reviews_belong_to_previous_round(self, journal, late_review):
        _set(late_review, state=R.RECEIVED, locked_at=timezone.now())
        assert _labels(journal) == ["Choisir un relecteur pour Dupont"]

    @pytest.mark.parametrize(
        ("verdict", "label"),
        [
            ("favorable", "Valider l'article de Dupont"),
            ("needs_revision", "Envoyer les avis à Dupont"),
        ],
    )
    def test_decision_follows_verdicts(self, journal, late_review, article, verdict, label):
        _set(late_review, state=R.RECEIVED, verdict=verdict)
        _set(article, state=A.REVIEWS_RECEIVED)
        assert label in _labels(journal)

    def test_new_version_during_revision(self, journal, late_review, article, user):
        _set(late_review, state=R.RECEIVED)
        _set(article, state=A.IN_AUTHOR_REVISION)
        assert "Vérifier la V2 de Dupont" not in _labels(journal)
        ArticleVersion.objects.create(
            article=article, file=ContentFile(b"x", name="v2.pdf"), uploaded_by=user
        )
        assert "Vérifier la V2 de Dupont" in _labels(journal)

    def test_article_without_author_uses_title(self, journal, running_issue, received_article):
        _set(received_article, author=None)
        assert _labels(journal) == ["Choisir un relecteur pour « Article reçu »"]

    def test_name_starting_with_vowel(self, journal, running_issue, received_article, contact):
        _set(received_article, state=A.REVISED)
        _set(contact, last_name="Aubry")
        assert any("d'Aubry" in label for label in _labels(journal))


@pytest.mark.django_db
class TestReminderTasks:
    def test_late_review_comes_first(self, journal, late_review, received_article):
        busy, _ = build_todo(journal)
        first, second = busy[0].tasks
        assert first.label == "Relancer Jean Dupont"
        assert first.is_late
        assert not second.is_late

    def test_late_issue_comes_first(self, journal, late_review, contact):
        sooner = Issue.objects.create(
            journal=journal,
            number="7",
            thematic_title="Plus proche",
            editor_name="E",
            planned_publication_date=_days(1),
        )
        _set(sooner, state=Issue.State.IN_REVIEW)
        text = Article.objects.create(issue=sooner, title="T", author=contact)
        _set(text, state=A.RECEIVED)
        busy, _ = build_todo(journal)
        assert [i.pk for i in busy] == [late_review.article.issue_id, sooner.pk]

    def test_reminded_today_is_done(self, journal, late_review):
        _set(late_review, reminder_sent_at=timezone.now())
        busy, _ = build_todo(journal)
        assert [t.is_done for t in busy[0].tasks] == [True]

    def test_recent_reminder_is_silent_then_returns(self, journal, late_review):
        _set(late_review, reminder_sent_at=timezone.now() - datetime.timedelta(days=3))
        assert _labels(journal) == []
        _set(late_review, reminder_sent_at=timezone.now() - datetime.timedelta(days=8))
        assert _labels(journal) == ["Relancer Jean Dupont"]

    def test_late_tasks_are_never_folded(self, journal, late_review, article_version):
        for n in range(4):
            ReviewRequest.objects.create(
                article=late_review.article,
                article_version=article_version,
                reviewer_name_snapshot=f"Relecteur {n}",
                deadline=_days(-1),
                state=R.SENT,
            )
        busy, _ = build_todo(journal)
        assert len(busy[0].tasks) == 5
        assert busy[0].more_tasks == []

    def _post(self, client, user, review):
        client.force_login(user)
        article = review.article
        url = reverse(
            "articles:review_reminder",
            args=[article.issue.journal.slug, article.issue_id, article.pk, review.pk],
        )
        return client.post(url + "?fmt=task")

    def test_sending_ticks_the_row(self, client, user, membership, late_review):
        content = self._post(client, user, late_review).content.decode()
        assert "is-done" in content
        assert len(mail.outbox) == 1

    def test_failed_sending_keeps_the_row(self, client, user, membership, late_review):
        with patch("apps.core.mail.send_template_email", side_effect=OSError):
            content = self._post(client, user, late_review).content.decode()
        assert "is-done" not in content
        assert "Le rappel n&#x27;est pas parti" in content or "Le rappel n'est pas parti" in content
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
        busy, idle = build_todo(journal)
        assert [t.label for t in busy[0].tasks] == ["Accepter ou refuser le numéro"]
        assert f"/{issue.pk}/" in busy[0].tasks[0].url
        assert idle == []

    def test_no_next_step_without_article(self, journal, issue):
        _set(issue, state="final_check")
        assert _labels(journal) == []

    def test_publication_date_reached(self, journal, issue):
        _set(issue, state="sent_to_publisher", planned_publication_date=_days(5))
        assert _labels(journal) == []
        _set(issue, planned_publication_date=_days(0))
        assert _labels(journal) == ["Marquer le numéro comme publié"]

    def test_task_done_today_is_ticked(self, client, user, membership, issue, received_article):
        _set(issue, state="in_revision")
        _set(received_article, state=A.REVISED)
        client.force_login(user)
        url = reverse(
            "articles:transition", args=[membership.journal.slug, issue.pk, received_article.pk]
        )
        client.post(url, {"transition": "validate"})
        busy, _ = build_todo(membership.journal)
        assert [(t.label, t.is_done) for t in busy[0].tasks] == [
            ("Passer à la vérification finale", False),
            ("Valider l'article de Dupont", True),
        ]


@pytest.mark.django_db
class TestTodoPage:
    def _get(self, client, user, journal):
        client.force_login(user)
        return client.get(reverse("journal_dashboard", args=[journal.slug]))

    def test_idle_issue_shows_its_step(self, client, user, membership, issue):
        _set(issue, state="accepted")
        content = self._get(client, user, membership.journal).content.decode()
        assert "<strong>accepté</strong>" in content
        assert "rien à faire" in content

    def test_no_issue(self, client, user, membership):
        content = self._get(client, user, membership.journal).content.decode()
        assert "Aucun numéro en cours" in content

    def test_missing_image_file_does_not_break_page(self, client, user, membership, late_review):
        _set(late_review.article.issue, cover_image="issues/covers/absente.jpg")
        assert self._get(client, user, membership.journal).status_code == 200

    def test_query_count_does_not_grow(self, journal, late_review, contact):
        with CaptureQueriesContext(connection) as before:
            build_todo(journal)
        for n in range(5):
            extra = Issue.objects.create(
                journal=journal, number=f"9{n}", thematic_title="T", editor_name="E"
            )
            _set(extra, state=Issue.State.IN_REVIEW)
            text = Article.objects.create(issue=extra, title="T", author=contact)
            _set(text, state=A.RECEIVED)
        with CaptureQueriesContext(connection) as after:
            build_todo(journal)
        assert len(after) == len(before)


@pytest.mark.parametrize(
    ("rgb", "expected"),
    [
        ((190, 50, 30), "brick"),
        ((40, 90, 150), "slate"),
        ((90, 110, 40), "olive"),
        ((230, 170, 40), "ochre"),
        ((128, 128, 128), ""),
    ],
)
def test_image_color(rgb, expected):
    buffer = io.BytesIO()
    Image.new("RGB", (60, 40), rgb).save(buffer, "PNG")
    assert _color_from_image(ContentFile(buffer.getvalue(), name="image.png")) == expected
