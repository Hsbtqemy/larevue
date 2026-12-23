import pytest
from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import Client
from django.urls import reverse

from apps.journals.models import Journal


@pytest.mark.django_db
def test_unknown_page_uses_edito_template(client):
    response = client.get("/cette-page-n-existe-pas/")
    assert response.status_code == 404
    assert "Page introuvable" in response.content.decode()


@pytest.mark.django_db
def test_forbidden_page_uses_edito_template(client):
    user = get_user_model().objects.create_user(email="a@example.org", password="x")
    journal = Journal.objects.create(name="Revue", slug="revue")
    client.force_login(user)
    response = client.get(reverse("journal_dashboard", kwargs={"slug": journal.slug}))
    assert response.status_code == 403
    assert "Accès refusé" in response.content.decode()


@pytest.mark.django_db
def test_csrf_failure_page():
    response = Client(enforce_csrf_checks=True).post(reverse("account_login"), {})
    assert response.status_code == 403
    assert "Formulaire expiré" in response.content.decode()


def test_server_error_page_renders_without_context():
    """Django rend 500.html sans requête : la page ne doit dépendre de rien."""
    assert "Une erreur s'est produite" in render_to_string("500.html")
