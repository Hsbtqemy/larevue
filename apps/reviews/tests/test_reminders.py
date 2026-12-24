import datetime
from io import StringIO
from unittest.mock import patch

import pytest
from django.core import mail
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

from apps.articles.models import InternalNote
from apps.issues.models import Issue
from apps.reviews.models import ReviewRequest

SMTP_DOWN = patch(
    "apps.core.mail.EmailMultiAlternatives.send", side_effect=OSError("SMTP indisponible")
)


@pytest.fixture
def due_review(review_request, journal):
    """Relecture envoyée il y a 20 jours, dont le rappel est prévu aujourd'hui."""
    journal.auto_reminder_days = 7
    journal.save()
    review_request.state = ReviewRequest.State.SENT
    review_request.sent_at = timezone.now() - datetime.timedelta(days=20)
    review_request.deadline = timezone.localdate() + datetime.timedelta(days=7)
    review_request.save()
    return review_request


def _run(**options):
    call_command("send_reminders", stdout=StringIO(), stderr=StringIO(), **options)


def _set_deadline_in(review, days):
    review.deadline = timezone.localdate() + datetime.timedelta(days=days)
    review.save()


@pytest.mark.django_db
class TestSendRemindersCommand:
    def test_sends_once_on_due_date(self, due_review):
        _run()
        _run()
        assert [m.to for m in mail.outbox] == [[due_review.reviewer.email]]
        due_review.refresh_from_db()
        assert due_review.reminder_sent_at is not None

    def test_dry_run_sends_nothing(self, due_review):
        _run(dry_run=True)
        due_review.refresh_from_db()
        assert mail.outbox == []
        assert due_review.reminder_sent_at is None

    def test_failed_send_is_retried_next_day(self, due_review):
        with SMTP_DOWN, pytest.raises(CommandError):
            _run()
        due_review.refresh_from_db()
        assert due_review.reminder_sent_at is None

        _set_deadline_in(due_review, 6)
        _run()
        assert len(mail.outbox) == 1

    @pytest.mark.parametrize("days", [8, -1])
    def test_nothing_before_due_date_or_after_deadline(self, due_review, days):
        _set_deadline_in(due_review, days)
        _run()
        assert mail.outbox == []

    def test_no_reminder_when_request_sent_after_due_date(self, due_review):
        due_review.sent_at = timezone.now()
        _set_deadline_in(due_review, 5)
        _run()
        assert mail.outbox == []

    def test_no_reminder_when_disabled_for_journal(self, due_review, journal):
        journal.auto_reminder_days = None
        journal.save()
        _run()
        assert mail.outbox == []

    def test_ignores_archived_issue(self, due_review, issue):
        Issue.objects.filter(pk=issue.pk).update(state=Issue.State.PUBLISHED)
        _run()
        assert mail.outbox == []

    def test_ignores_deleted_article(self, due_review, article):
        article.delete()
        _run()
        assert mail.outbox == []

    def test_ignores_closed_review(self, due_review):
        due_review.locked_at = timezone.now()
        due_review.save()
        _run()
        assert mail.outbox == []

    @pytest.mark.parametrize("dry_run", [True, False])
    def test_ignores_review_without_reviewer(self, due_review, dry_run):
        due_review.reviewer = None
        due_review.save()
        _run(dry_run=dry_run)
        assert mail.outbox == []


@pytest.mark.django_db
class TestSecondReminder:
    @pytest.fixture
    def two_reminders(self, due_review, journal):
        journal.second_reminder_days = 3
        journal.save()
        return due_review

    def _reminded(self, review, days_ago):
        review.reminder_sent_at = timezone.now() - datetime.timedelta(days=days_ago)
        review.save()

    def test_first_then_second(self, two_reminders):
        _run()
        assert len(mail.outbox) == 1

        # Quatre jours plus tard : deadline dans 3 jours, premier rappel il y a 4 jours.
        _set_deadline_in(two_reminders, 3)
        two_reminders.refresh_from_db()
        self._reminded(two_reminders, days_ago=4)
        _run()
        _run()
        assert len(mail.outbox) == 2

    def test_nothing_between_the_two(self, two_reminders):
        _set_deadline_in(two_reminders, 5)
        self._reminded(two_reminders, days_ago=2)
        _run()
        assert mail.outbox == []

    def test_missed_first_is_not_sent_with_second(self, two_reminders):
        _set_deadline_in(two_reminders, 2)
        _run()
        _run()
        assert len(mail.outbox) == 1

    def test_recent_manual_reminder_replaces_second(self, two_reminders):
        _set_deadline_in(two_reminders, 2)
        self._reminded(two_reminders, days_ago=0)
        _run()
        assert mail.outbox == []

    def test_request_sent_between_the_two_gets_only_second(self, two_reminders):
        two_reminders.sent_at = timezone.now()
        _set_deadline_in(two_reminders, 5)
        _run()
        assert mail.outbox == []

        two_reminders.sent_at = timezone.now() - datetime.timedelta(days=2)
        _set_deadline_in(two_reminders, 3)
        _run()
        assert len(mail.outbox) == 1

    def test_single_reminder_journal_unchanged(self, due_review):
        _set_deadline_in(due_review, 3)
        self._reminded(due_review, days_ago=10)
        _run()
        assert mail.outbox == []


@pytest.mark.django_db
@pytest.mark.parametrize("query", ["", "?fmt=waiting"])
class TestManualReminder:
    def _post(self, client, user, review, query, **data):
        article = review.article
        client.force_login(user)
        url = reverse(
            "articles:review_reminder",
            kwargs={
                "slug": article.issue.journal.slug,
                "issue_id": article.issue_id,
                "article_id": article.pk,
                "review_id": review.pk,
            },
        )
        return client.post(url + query, data)

    def test_success(self, client, user, membership, due_review, query):
        response = self._post(client, user, due_review, query)
        due_review.refresh_from_db()
        assert response.status_code == 200
        assert len(mail.outbox) == 1
        assert due_review.reminder_sent_at is not None

    def test_edited_message_is_sent_as_written(self, client, user, membership, due_review, query):
        text = "Bonjour,\n\nL'article vous attend & l'équipe aussi <3"
        self._post(client, user, due_review, query, subject="Petit\nmot", message=text)
        sent, = mail.outbox
        html = sent.alternatives[0][0]
        assert sent.subject == "Petit mot"
        assert text in sent.body
        assert "Déposer ma relecture" in sent.body and "Déposer ma relecture" in html
        assert "&lt;3" in html and "Ceci est un rappel" not in sent.body + html

    def test_empty_message_is_refused(self, client, user, membership, due_review, query):
        response = self._post(client, user, due_review, query, subject="S", message=" ")
        assert response.status_code == 400
        assert mail.outbox == []

    def test_failure_is_shown_and_not_recorded(self, client, user, membership, due_review, query):
        with SMTP_DOWN:
            response = self._post(client, user, due_review, query)
        due_review.refresh_from_db()
        assert response.status_code == 502
        assert "pas partie" in response.json()["error"]
        assert due_review.reminder_sent_at is None
        assert not InternalNote.objects.filter(content__contains="a relancé").exists()


@pytest.mark.django_db
def test_calendar_loads_htmx_for_reminder_button(client, user, membership, due_review):
    """Sans htmx, le bouton « Relancer » du calendrier ne fait rien."""
    client.force_login(user)
    url = reverse("journal_calendar", kwargs={"slug": membership.journal.slug})
    content = client.get(url).content.decode()
    assert "?fmt=waiting" in content
    assert "js/htmx.min" in content


@pytest.mark.django_db
def test_proposed_message_is_plain_text(client, user, membership, due_review):
    """Une apostrophe reste une apostrophe, dans la fenêtre comme dans l'e-mail."""
    article = due_review.article
    type(article).objects.filter(pk=article.pk).update(title="L'absence")
    client.force_login(user)
    url = reverse(
        "articles:review_reminder",
        args=[membership.journal.slug, article.issue_id, article.pk, due_review.pk],
    )
    context = client.get(url).context
    assert "Article : L'absence" in context["message"]
    assert context["deposit_url"].startswith("http")
    client.post(url)
    assert "Article : L'absence" in mail.outbox[0].body
