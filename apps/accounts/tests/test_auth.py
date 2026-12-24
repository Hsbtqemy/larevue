import re

import pytest
from django.urls import reverse

from apps.accounts.models import User


@pytest.mark.django_db
class TestLogin:
    def test_valid_login_redirects(self, client, user, membership):
        # Login → redirige vers home, home → redirige vers dashboard (1 seule revue)
        response = client.post(
            reverse("account_login"),
            {"login": user.email, "password": "testpass123"},
            follow=True,
        )
        assert response.status_code == 200
        assert membership.journal.name in response.content.decode()

    def test_invalid_password_returns_form(self, client, user):
        response = client.post(
            reverse("account_login"),
            {"login": user.email, "password": "mauvais-mdp"},
        )
        assert response.status_code == 200

    def test_signup_does_not_create_user(self, client):
        # L'adapter bloque l'inscription — un POST ne crée aucun utilisateur.
        before = User.objects.count()
        client.post(
            reverse("account_signup"),
            {
                "email": "nouveau@example.com",
                "password1": "motdepasse123!",
                "password2": "motdepasse123!",
            },
        )
        assert User.objects.count() == before

    def test_login_keeps_requested_page(self, client, user):
        response = client.get(reverse("account_login"), {"next": "/profil/"})
        assert '<input type="hidden" name="next" value="/profil/">' in response.content.decode()


    def test_admin_login_goes_through_edito(self, client):
        response = client.post("/admin/login/", {"username": "a@example.com", "password": "x"})
        assert response.status_code == 302
        assert response["Location"].startswith(reverse("account_login"))

    def test_admin_opens_after_login(self, client, admin_user):
        client.force_login(admin_user)
        assert client.get("/admin/").status_code == 200

    def test_admin_refuses_other_accounts(self, client, user):
        client.force_login(user)
        assert client.get("/admin/", follow=True).status_code == 403

    def test_attempts_are_limited(self, client, user):
        url = reverse("account_login")
        for _ in range(5):
            client.post(url, {"login": user.email, "password": "faux"})
        response = client.post(url, {"login": user.email, "password": "testpass123"})
        assert response.context["form"].non_field_errors()
        assert "_auth_user_id" not in client.session

    def test_too_many_attempts_page(self, client):
        url = reverse("account_login")
        for _ in range(30):
            client.post(url)
        response = client.post(url)
        assert response.status_code == 429
        assert "Trop d'essais" in response.content.decode()


@pytest.mark.django_db
class TestPasswordReset:
    def test_full_reset(self, client, user, mailoutbox):
        page = client.get(reverse("account_reset_password"))
        assert "account/password_reset.html" in [t.name for t in page.templates]
        assert "css/edito.css" in page.content.decode()

        response = client.post(
            reverse("account_reset_password"), {"email": user.email}, follow=True
        )
        assert "E-mail envoyé" in response.content.decode()

        link = re.search(r"https?://[^/]+(/accounts/password/reset/key/\S+)", mailoutbox[0].body)
        form_page = client.get(link.group(1), follow=True)
        assert 'name="password1"' in form_page.content.decode()

        response = client.post(
            form_page.request["PATH_INFO"],
            {"password1": "Nouveau-mdp-42", "password2": "Nouveau-mdp-42"},
            follow=True,
        )
        assert "Mot de passe modifié" in response.content.decode()
        user.refresh_from_db()
        assert user.check_password("Nouveau-mdp-42")

    def test_invalid_link_offers_a_new_one(self, client):
        url = reverse("account_reset_password_from_key", kwargs={"uidb36": "1", "key": "faux"})
        html = client.get(url).content.decode()
        assert "Lien non valide" in html
        assert reverse("account_reset_password") in html

    def test_unknown_email_shows_error(self, client):
        response = client.post(reverse("account_reset_password"), {"email": "x@example.com"})
        assert 'role="alert"' in response.content.decode()

    def test_other_allauth_pages_use_edito_layout(self, client, user):
        client.force_login(user)
        html = client.get(reverse("account_change_password")).content.decode()
        assert "login-card" in html
        assert '<html lang="fr"' in html
