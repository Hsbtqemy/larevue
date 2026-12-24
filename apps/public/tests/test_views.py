from unittest.mock import patch

import pytest
from django.core import mail
from django.urls import reverse

from apps.public.models import AccessRequest
from apps.public.views import MAX_REQUESTS_PER_HOUR

URL = reverse("public:access_request")


@pytest.fixture
def payload():
    return {
        "name": "Lucie Perrin",
        "email": "lucie@example.com",
        "kind": "journal",
        "project_name": "Revue de l'étang",
        "message": "Nous sommes trois.",
        "website": "",
    }


@pytest.mark.django_db
class TestLanding:
    def test_visitor_sees_public_page(self, client):
        response = client.get(reverse("home"))
        assert response.status_code == 200
        content = response.content.decode()
        assert URL in content
        assert reverse("account_login") in content

    def test_member_sees_public_page_and_way_back(self, client, user, membership):
        client.force_login(user)
        response = client.get(reverse("public:presentation"))
        assert response.status_code == 200
        content = response.content.decode()
        assert "Revenir à mon espace" in content
        assert reverse("account_login") not in content

    def test_visitor_is_sent_to_home(self, client):
        response = client.get(reverse("public:presentation"))
        assert response.status_code == 302
        assert response["Location"] == reverse("home")

    def test_menu_links_to_public_page(self, client, user, membership):
        client.force_login(user)
        url = reverse("journal_dashboard", kwargs={"slug": membership.journal.slug})
        assert reverse("public:presentation") in client.get(url).content.decode()


@pytest.mark.django_db
class TestAccessRequest:
    def test_form_is_public(self, client):
        assert client.get(URL).status_code == 200

    def test_valid_request_is_saved_and_emailed(self, client, payload, settings):
        settings.ACCESS_REQUEST_EMAIL = "contact@example.com"
        settings.DEFAULT_FROM_EMAIL = "noreply@example.com"
        response = client.post(URL, payload)
        assert response["Location"] == reverse("public:access_request_done")
        assert AccessRequest.objects.get().project_name == "Revue de l'étang"
        message = mail.outbox[0]
        assert message.to == ["contact@example.com"]
        assert message.reply_to == ["lucie@example.com"]
        assert "Revue de l'étang" in message.body

    def test_request_kept_when_email_fails(self, client, payload):
        with patch("apps.public.views.send_access_request", side_effect=OSError):
            response = client.post(URL, payload)
        assert response.status_code == 302
        assert AccessRequest.objects.count() == 1

    def test_invalid_request_shows_errors(self, client, payload):
        response = client.post(URL, payload | {"email": "pas-un-email"})
        assert response.status_code == 200
        assert response.context["form"].errors["email"]
        assert not AccessRequest.objects.exists()

    def test_newline_in_project_name_cannot_inject_headers(self, client, payload):
        client.post(URL, payload | {"project_name": "Revue\nBcc: x@example.com"})
        assert not mail.outbox or "\n" not in mail.outbox[0].subject

    def test_robot_is_silently_ignored(self, client, payload):
        response = client.post(URL, payload | {"website": "http://spam.example"})
        assert response.status_code == 302
        assert not AccessRequest.objects.exists()
        assert not mail.outbox

    def test_each_visitor_has_their_own_limit(self, client, payload):
        codes = [client.post(URL, payload, HTTP_X_REAL_IP="192.0.2.1").status_code for _ in range(6)]
        assert codes == [302] * 5 + [429]
        assert client.post(URL, payload, HTTP_X_REAL_IP="192.0.2.2").status_code == 302

    def test_hourly_limit(self, client, payload):
        AccessRequest.objects.bulk_create(
            [AccessRequest(name="x", email="x@example.com", project_name="x", message="x")
             for _ in range(MAX_REQUESTS_PER_HOUR)]
        )
        response = client.post(URL, payload)
        assert response.status_code == 429
        assert not mail.outbox


@pytest.mark.django_db
class TestLegalPages:
    @pytest.mark.parametrize("name", ["public:legal_notice", "public:privacy"])
    def test_shows_owner_and_contact(self, client, settings, name):
        settings.SITE_CONTACT_EMAIL = "contact@example.com"
        content = client.get(reverse(name)).content.decode()
        assert "Hugo Semilly" in content
        assert "mailto:contact@example.com" in content

    def test_linked_from_public_pages(self, client):
        for url in (reverse("home"), URL):
            content = client.get(url).content.decode()
            assert reverse("public:legal_notice") in content
            assert reverse("public:privacy") in content
