from unittest.mock import patch

import pytest
from django.core import mail
from django.urls import reverse

from apps.accounts.models import User
from apps.accounts.tokens import make_invitation_token
from apps.journals.models import Membership

PAYLOAD = {"email": "Collegue@Example.com", "first_name": "Ana", "last_name": "Ruiz"}


@pytest.fixture
def url(journal):
    return reverse("journal_team", kwargs={"slug": journal.slug})


@pytest.fixture
def member_client(client, user, membership):
    client.force_login(user)
    return client


def _activation_url(user):
    return reverse("accounts:reviewer_activate", kwargs={"token": make_invitation_token(user)})


@pytest.mark.django_db
class TestJournalTeam:
    def test_outsider_is_refused(self, client, user, url):
        client.force_login(user)
        assert client.get(url).status_code == 403
        assert client.post(url, PAYLOAD).status_code == 403
        assert not mail.outbox

    def test_visitor_goes_to_login(self, client, url):
        assert "/accounts/login/" in client.get(url)["Location"]

    def test_lists_members(self, member_client, url, user):
        assert user.email in member_client.get(url).content.decode()

    def test_new_colleague_is_invited_then_joins(self, member_client, url, journal, client):
        member_client.post(url, PAYLOAD)
        invited = User.objects.get(email="collegue@example.com")
        assert not invited.is_active
        assert not invited.is_reviewer
        assert Membership.objects.filter(user=invited, journal=journal).exists()
        assert mail.outbox[0].to == ["collegue@example.com"]
        assert "/activer/" in mail.outbox[0].body
        assert "Renvoyer l" in member_client.get(url).content.decode()

        client.logout()
        response = client.post(
            _activation_url(invited),
            {"password": "un-mot-de-passe-solide", "password_confirm": "un-mot-de-passe-solide"},
        )
        assert response["Location"] == reverse("home")
        dashboard = reverse("journal_dashboard", kwargs={"slug": journal.slug})
        assert client.get(dashboard).status_code == 200

    def test_resend_does_not_duplicate(self, member_client, url):
        member_client.post(url, PAYLOAD)
        member_client.post(url, PAYLOAD)
        assert len(mail.outbox) == 2
        assert User.objects.filter(email="collegue@example.com").count() == 1

    def test_existing_account_is_added(self, member_client, url, journal):
        other = User.objects.create_user(
            email="collegue@example.com", password="x", first_name="Anna", last_name="R"
        )
        member_client.post(url, PAYLOAD)
        other.refresh_from_db()
        assert other.first_name == "Anna"
        assert journal.memberships.filter(user=other).exists()
        assert "/activer/" not in mail.outbox[0].body

    def test_reviewer_becomes_member(self, member_client, url, journal):
        reviewer = User.objects.create_user(
            email="collegue@example.com", password="x", is_reviewer=True
        )
        member_client.post(url, PAYLOAD)
        reviewer.refresh_from_db()
        assert not reviewer.is_reviewer

    def test_current_member_is_refused(self, member_client, url, user):
        response = member_client.post(url, PAYLOAD | {"email": user.email})
        assert response.context["form"].errors["email"]
        assert not mail.outbox

    def test_disabled_account_stays_disabled(self, member_client, url, journal):
        disabled = User.objects.create_user(
            email="collegue@example.com", password="x", is_active=False
        )
        response = member_client.post(url, PAYLOAD)
        assert response.context["form"].errors["email"]
        assert not journal.memberships.filter(user=disabled).exists()

    def test_old_link_does_not_reopen_disabled_account(self, client):
        disabled = User.objects.create_user(
            email="collegue@example.com", password="x", is_active=False
        )
        response = client.post(
            _activation_url(disabled),
            {"password": "un-mot-de-passe-solide", "password_confirm": "un-mot-de-passe-solide"},
        )
        assert response.context["expired"]
        disabled.refresh_from_db()
        assert not disabled.is_active

    def test_email_failure_is_reported(self, member_client, url, journal):
        with patch("apps.accounts.team_views.send_member_invitation", side_effect=OSError):
            response = member_client.post(url, PAYLOAD, follow=True)
        assert "pas pu être envoyé" in response.content.decode()


@pytest.mark.django_db
def test_link_stops_working_once_the_address_is_corrected(client):
    invited = User(email="faute@example.com", first_name="Ana", last_name="Ruiz", is_active=False)
    invited.set_unusable_password()
    invited.save()
    old_link = _activation_url(invited)
    assert "form" in client.get(old_link).context

    invited.email = "correcte@example.com"
    invited.save()
    assert client.get(old_link).context["expired"]
    assert "form" in client.get(_activation_url(invited)).context
