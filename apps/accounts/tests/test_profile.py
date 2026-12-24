import json
import re

import pytest
from allauth.account.models import EmailAddress
from django.core import mail
from django.urls import reverse

from apps.accounts.models import User

PROFILE_URL = reverse("accounts:profile")
PATCH_URL = reverse("accounts:profile_patch")
PASSWORD_URL = reverse("accounts:profile_password")


def _confirm_path():
    return re.search(r"/profil/adresse/\S+", mail.outbox[-1].body)[0]


def _patch(client, field, value):
    return client.post(
        PATCH_URL,
        data=json.dumps({"field": field, "value": value}),
        content_type="application/json",
    )


@pytest.mark.django_db
class TestProfileView:
    def test_unauthenticated_redirects(self, client):
        res = client.get(PROFILE_URL)
        assert res.status_code == 302
        assert "/accounts/" in res["Location"]

    def test_authenticated_returns_200(self, client, user):
        client.force_login(user)
        res = client.get(PROFILE_URL)
        assert res.status_code == 200

    def test_shows_user_name(self, client, user):
        client.force_login(user)
        res = client.get(PROFILE_URL)
        assert user.first_name in res.content.decode()
        assert user.last_name in res.content.decode()

    def test_shows_user_email(self, client, user):
        client.force_login(user)
        res = client.get(PROFILE_URL)
        assert user.email in res.content.decode()

    def test_shows_only_own_journals(self, client, user, membership, journal):
        from apps.journals.models import Journal
        other = Journal.objects.create(name="Autre revue", slug="autre-revue-profile")
        client.force_login(user)
        res = client.get(PROFILE_URL)
        content = res.content.decode()
        assert journal.name in content
        assert other.name not in content

    def test_journal_counters_present(self, client, user, membership, journal):
        client.force_login(user)
        res = client.get(PROFILE_URL)
        content = res.content.decode()
        assert "0 numéro" in content
        assert "1 membre" in content


@pytest.mark.django_db
class TestProfilePatchView:
    def test_unauthenticated_redirects(self, client):
        res = _patch(client, "first_name", "Alice")
        assert res.status_code == 302

    def test_patch_first_name(self, client, user):
        client.force_login(user)
        res = _patch(client, "first_name", "Alice")
        assert res.status_code == 200
        user.refresh_from_db()
        assert user.first_name == "Alice"

    def test_patch_last_name(self, client, user):
        client.force_login(user)
        res = _patch(client, "last_name", "Martin")
        assert res.status_code == 200
        user.refresh_from_db()
        assert user.last_name == "Martin"

    def test_empty_first_name_returns_error(self, client, user):
        client.force_login(user)
        original = user.first_name
        res = _patch(client, "first_name", "")
        assert res.status_code == 400
        user.refresh_from_db()
        assert user.first_name == original

    def test_empty_last_name_returns_error(self, client, user):
        client.force_login(user)
        original = user.last_name
        res = _patch(client, "last_name", "")
        assert res.status_code == 400
        user.refresh_from_db()
        assert user.last_name == original

    def test_disallowed_field_returns_error(self, client, user):
        client.force_login(user)
        res = _patch(client, "is_staff", "true")
        assert res.status_code == 400
        user.refresh_from_db()
        assert not user.is_staff

    def test_invalid_json_returns_error(self, client, user):
        client.force_login(user)
        res = client.post(PATCH_URL, data="not-json", content_type="application/json")
        assert res.status_code == 400

    def test_each_user_patches_only_themselves(self, client, user):
        other = User.objects.create_user(
            email="other@test.com", password="pass",
            first_name="Other", last_name="User",
        )
        client.force_login(other)
        res = _patch(client, "first_name", "Hacked")
        assert res.status_code == 200
        user.refresh_from_db()
        assert user.first_name != "Hacked"
        other.refresh_from_db()
        assert other.first_name == "Hacked"

    def test_patch_email(self, client, user):
        client.force_login(user)
        res = _patch(client, "email", "nouveau@example.com")
        assert res.status_code == 200
        assert "nouveau@example.com" in res.json()["notice"]
        user.refresh_from_db()
        assert user.email != "nouveau@example.com"

        path = _confirm_path()
        assert mail.outbox[-1].to == ["nouveau@example.com"]
        assert client.get(path).context["new_email"] == "nouveau@example.com"
        old_email = user.email
        assert client.post(path, {"password": "faux"}).context["error"] == "Mot de passe incorrect."
        user.refresh_from_db()
        assert user.email == old_email

        client.post(path, {"password": "testpass123"})
        user.refresh_from_db()
        assert user.email == "nouveau@example.com"
        assert mail.outbox[-1].to == [old_email]
        assert "nouveau@example.com" in mail.outbox[-1].body
        assert client.post(path).context["new_email"] is None

    def test_email_link_only_works_for_the_account_that_asked(self, client, user):
        client.force_login(user)
        _patch(client, "email", "nouveau@example.com")
        other = User.objects.create_user(
            email="other@test.com", password="pass", first_name="O", last_name="U"
        )
        client.force_login(other)
        assert client.post(_confirm_path()).context["new_email"] is None
        other.refresh_from_db()
        assert other.email == "other@test.com"

    def test_email_taken_before_confirmation(self, client, user):
        client.force_login(user)
        _patch(client, "email", "nouveau@example.com")
        User.objects.create_user(
            email="Nouveau@example.com", password="pass", first_name="O", last_name="U"
        )
        assert client.post(_confirm_path()).context["new_email"] is None

    def test_old_email_no_longer_opens_the_account(self, client, user):
        EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
        client.force_login(user)
        _patch(client, "email", "nouveau@example.com")
        client.post(_confirm_path(), {"password": "testpass123"})
        assert list(EmailAddress.objects.values_list("email", flat=True)) == ["nouveau@example.com"]

    def test_email_requests_are_limited(self, client, user):
        client.force_login(user)
        codes = [_patch(client, "email", f"n{i}@example.com").status_code for i in range(6)]
        assert codes == [200] * 5 + [429]

    def test_password_attempts_are_limited_on_confirmation(self, client, user):
        client.force_login(user)
        _patch(client, "email", "nouveau@example.com")
        path = _confirm_path()
        for _ in range(5):
            client.post(path, {"password": "faux"})
        assert client.post(path, {"password": "testpass123"}).status_code == 429

    def test_email_failure_is_shown(self, client, user, monkeypatch):
        def fail(**kwargs):
            raise OSError

        monkeypatch.setattr("apps.accounts.views.send_email_change", fail)
        client.force_login(user)
        assert _patch(client, "email", "nouveau@example.com").status_code == 502

    def test_allauth_email_page_is_not_available(self, client, user):
        client.force_login(user)
        assert client.post("/accounts/email/", {"email": "x@example.com", "action_add": ""}).status_code == 302
        assert not EmailAddress.objects.exists()

    def test_duplicate_email_returns_error(self, client, user):
        other = User.objects.create_user(
            email="taken@example.com", password="pass",
            first_name="X", last_name="Y",
        )
        client.force_login(user)
        original = user.email
        res = _patch(client, "email", other.email)
        assert res.status_code == 400
        user.refresh_from_db()
        assert user.email == original

    def test_empty_email_returns_error(self, client, user):
        client.force_login(user)
        original = user.email
        res = _patch(client, "email", "")
        assert res.status_code == 400
        user.refresh_from_db()
        assert user.email == original

    def test_invalid_email_returns_error(self, client, user):
        client.force_login(user)
        original = user.email
        res = _patch(client, "email", "not-an-email")
        assert res.status_code == 400
        user.refresh_from_db()
        assert user.email == original

    def test_patch_first_name_when_last_name_empty(self, db, client):
        # Accounts created via createsuperuser may have empty last_name.
        # Patching first_name must succeed regardless.
        u = User.objects.create_user(
            email="partial@example.com",
            password="pass",
            first_name="",
            last_name="",
        )
        client.force_login(u)
        res = _patch(client, "first_name", "Hugo")
        assert res.status_code == 200
        u.refresh_from_db()
        assert u.first_name == "Hugo"
        assert u.last_name == ""

    def test_patch_last_name_when_first_name_empty(self, db, client):
        u = User.objects.create_user(
            email="partial2@example.com",
            password="pass",
            first_name="",
            last_name="",
        )
        client.force_login(u)
        res = _patch(client, "last_name", "Dupont")
        assert res.status_code == 200
        u.refresh_from_db()
        assert u.last_name == "Dupont"
        assert u.first_name == ""

    def test_patch_email_when_names_empty(self, db, client):
        u = User.objects.create_user(
            email="partial3@example.com",
            password="pass",
            first_name="",
            last_name="",
        )
        client.force_login(u)
        res = _patch(client, "email", "updated@example.com")
        assert res.status_code == 200
        client.post(_confirm_path(), {"password": "pass"})
        u.refresh_from_db()
        assert u.email == "updated@example.com"


def _change_password(client, current, new, confirm):
    return client.post(PASSWORD_URL, {
        "current_password": current,
        "new_password": new,
        "new_password_confirm": confirm,
    })


@pytest.mark.django_db
class TestProfilePasswordView:
    def test_unauthenticated_redirects(self, client):
        res = _change_password(client, "testpass123", "newpass456", "newpass456")
        assert res.status_code == 302
        assert "/accounts/" in res["Location"]

    def test_valid_change_redirects_with_success(self, client, user):
        client.force_login(user)
        res = _change_password(client, "testpass123", "newpass456", "newpass456")
        assert res.status_code == 302
        assert "pw=ok" in res["Location"]

    def test_valid_change_updates_password(self, client, user):
        client.force_login(user)
        _change_password(client, "testpass123", "newpass456", "newpass456")
        user.refresh_from_db()
        assert user.check_password("newpass456")

    def test_valid_change_preserves_session(self, client, user):
        client.force_login(user)
        _change_password(client, "testpass123", "newpass456", "newpass456")
        res = client.get(PROFILE_URL)
        assert res.status_code == 200

    def test_wrong_current_password_rerenders(self, client, user):
        client.force_login(user)
        res = _change_password(client, "wrong-password", "newpass456", "newpass456")
        assert res.status_code == 200
        user.refresh_from_db()
        assert user.check_password("testpass123")

    def test_new_password_too_short_rerenders(self, client, user):
        client.force_login(user)
        res = _change_password(client, "testpass123", "short", "short")
        assert res.status_code == 200
        user.refresh_from_db()
        assert user.check_password("testpass123")

    def test_confirmation_mismatch_rerenders(self, client, user):
        client.force_login(user)
        res = _change_password(client, "testpass123", "newpass456", "different789")
        assert res.status_code == 200
        user.refresh_from_db()
        assert user.check_password("testpass123")

    def test_get_profile_password_returns_200(self, client, user):
        client.force_login(user)
        res = client.get(PASSWORD_URL)
        assert res.status_code == 200

    def test_must_change_password_no_current_required(self, client):
        u = User.objects.create_user(
            email="newbie@example.com",
            password="temppass123",
            first_name="Alice",
            last_name="Durand",
        )
        u.must_change_password = True
        u.save()
        client.force_login(u)
        res = _change_password(client, "", "newpass456", "newpass456")
        assert res.status_code == 302
        u.refresh_from_db()
        assert u.check_password("newpass456")
        assert not u.must_change_password

    def test_must_change_password_cleared_after_success(self, client):
        u = User.objects.create_user(
            email="newbie2@example.com",
            password="temppass123",
            first_name="Bob",
            last_name="Martin",
        )
        u.must_change_password = True
        u.save()
        client.force_login(u)
        _change_password(client, "", "newpass456", "newpass456")
        u.refresh_from_db()
        assert not u.must_change_password

    def test_missing_current_password_rejected_for_normal_user(self, client, user):
        client.force_login(user)
        res = _change_password(client, "", "newpass456", "newpass456")
        assert res.status_code == 200
        user.refresh_from_db()
        assert user.check_password("testpass123")

    @pytest.mark.parametrize("weak", ["12345678", "password", "test@example"])
    def test_weak_password_is_refused(self, client, user, weak):
        client.force_login(user)
        res = _change_password(client, "testpass123", weak, weak)
        assert res.context["pw_form"].errors["new_password"]
        user.refresh_from_db()
        assert user.check_password("testpass123")
