"""Un relecteur choisi sans avoir été invité ouvre son espace depuis l'e-mail de demande."""

import re
import time
from unittest.mock import patch

import pytest
from django.core import mail
from django.core.cache import cache
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tokens import make_invitation_token
from apps.reviews.models import ReviewRequest

PASSWORD = {"password": "un-bon-mot-de-passe", "password_confirm": "un-bon-mot-de-passe"}


def _url(name, journal, issue, article, review):
    return reverse(f"articles:{name}", kwargs={
        "slug": journal.slug, "issue_id": issue.pk, "article_id": article.pk, "review_id": review.pk,
    })


def _activation_link(message):
    match = re.search(r"https?://[^/\s]+(/\S*activer/)", message.body)
    return match and match[1]


@pytest.fixture
def send(client, user, membership, journal, issue, article, review_request):
    client.force_login(user)
    return lambda: client.post(_url("review_send", journal, issue, article, review_request))


@pytest.fixture
def invited(send, contact, client):
    send()
    client.logout()
    contact.refresh_from_db()
    return contact.user


@pytest.fixture
def old_link(invited):
    with patch("django.core.signing.time.time", return_value=time.time() - 60 * 24 * 3600):
        token = make_invitation_token(invited)
    return reverse("accounts:reviewer_activate", kwargs={"token": token})


@pytest.mark.django_db
class TestFirstEmail:
    def test_from_email_to_review(self, client, invited, review_request):
        assert invited.is_pending
        assert invited.is_reviewer
        link = _activation_link(mail.outbox[-1])
        assert link in mail.outbox[-1].alternatives[0][0]
        response = client.post(link, PASSWORD, follow=True)
        assert review_request.article.title in response.content.decode()

    def test_open_account_gets_the_usual_link(self, send, contact):
        contact.user = User.objects.create_user(email=contact.email, password="x", is_reviewer=True)
        contact.save()
        send()
        assert _activation_link(mail.outbox[-1]) is None

    def test_account_is_not_duplicated(self, send, contact):
        existing = User.objects.create_user(email=contact.email.lower(), password="x")
        send()
        contact.refresh_from_db()
        assert contact.user == existing

    def test_failed_email_creates_nothing(self, send, contact):
        with patch("apps.core.mail.EmailMultiAlternatives.send", side_effect=OSError):
            send()
        assert not User.objects.filter(email=contact.email).exists()

    def test_reminder_never_shows_the_link_to_editors(
        self, client, user, membership, journal, issue, article, review_request, contact
    ):
        ReviewRequest.objects.filter(pk=review_request.pk).update(state=ReviewRequest.State.SENT)
        client.force_login(user)
        url = _url("review_reminder", journal, issue, article, review_request)
        assert "/activer/" not in client.get(url).content.decode()
        client.post(url, {"subject": "Rappel", "message": "Bonjour"})
        assert _activation_link(mail.outbox[-1])


@pytest.mark.django_db
class TestExpiredLink:
    @pytest.fixture(autouse=True)
    def no_limit_left_over(self):
        cache.clear()

    def test_new_link_goes_to_the_invited_address(self, client, invited, old_link):
        assert client.get(old_link).context["can_renew"]
        mail.outbox.clear()
        client.post(old_link, {"renew": "1"})
        assert mail.outbox[0].to == [invited.email]
        invited.refresh_from_db()
        assert invited.is_pending

    def test_cannot_choose_a_password(self, client, invited, old_link):
        client.post(old_link, PASSWORD)
        invited.refresh_from_db()
        assert invited.is_pending

    def test_renewals_are_limited(self, client, old_link):
        mail.outbox.clear()
        for _ in range(5):
            client.post(old_link, {"renew": "1"})
        assert len(mail.outbox) == 3

    def test_open_account_goes_to_login(self, client, invited, old_link):
        invited.set_password("x")
        invited.is_active = True
        invited.save()
        assert client.get(old_link).url == reverse("account_login")

    def test_disabled_account_gets_nothing(self, client, invited, old_link):
        invited.set_password("x")
        invited.save()
        mail.outbox.clear()
        client.post(old_link, {"renew": "1"})
        assert mail.outbox == []


@pytest.mark.django_db
def test_reviewer_of_another_journal_joins_the_contacts(client, user, membership, journal):
    reviewer = User.objects.create_user(email="lea@example.org", password="x", is_reviewer=True)
    client.force_login(user)
    url = reverse("reviewer_invite", kwargs={"slug": journal.slug})
    data = {"email": reviewer.email, "first_name": "Léa", "last_name": "Roy"}
    assert client.post(url, data).status_code == 302
    assert journal.contacts.get().user == reviewer
    assert mail.outbox[0].to == [reviewer.email]
    assert "déjà dans vos contacts" in client.post(url, data).content.decode()
    assert len(mail.outbox) == 1
