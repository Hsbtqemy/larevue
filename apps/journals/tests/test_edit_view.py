import pytest
from django.urls import reverse

from apps.journals.models import Journal, Membership


def _url(journal):
    return reverse("journal_edit", kwargs={"slug": journal.slug})


@pytest.mark.django_db
class TestJournalEditViewGet:
    def test_member_can_access(self, client, user, membership, journal):
        client.force_login(user)
        res = client.get(_url(journal))
        assert res.status_code == 200

    def test_institutional_fields_shown_for_periodical(self, client, user, membership, journal):
        client.force_login(user)
        res = client.get(_url(journal))
        assert "Informations institutionnelles" in res.content.decode()

    def test_institutional_fields_hidden_for_standalone_project(self, client, user):
        project = Journal.objects.create(name="Mon projet", kind=Journal.Kind.STANDALONE)
        Membership.objects.create(user=user, journal=project)
        client.force_login(user)
        res = client.get(_url(project))
        assert "Informations institutionnelles" not in res.content.decode()

    def test_vocabulary_says_projet_for_standalone(self, client, user):
        project = Journal.objects.create(name="Mon projet", kind=Journal.Kind.STANDALONE)
        Membership.objects.create(user=user, journal=project)
        client.force_login(user)
        content = client.get(_url(project)).content.decode()
        assert "Modifier le projet" in content
        assert "Modifier la revue" not in content

    def test_vocabulary_says_revue_for_periodical(self, client, user, membership, journal):
        client.force_login(user)
        content = client.get(_url(journal)).content.decode()
        assert "Modifier la revue" in content
        assert "Modifier le projet" not in content

    def test_non_member_gets_403(self, client, journal):
        from apps.accounts.models import User
        other = User.objects.create_user(email="other@test.com", password="pass")
        client.force_login(other)
        res = client.get(_url(journal))
        assert res.status_code == 403

    def test_unauthenticated_redirects(self, client, journal):
        res = client.get(_url(journal))
        assert res.status_code == 302
        assert "/accounts/" in res["Location"]

    def test_form_prepopulated_with_journal_name(self, client, user, membership, journal):
        client.force_login(user)
        res = client.get(_url(journal))
        assert journal.name in res.content.decode()

    def test_unknown_slug_returns_404(self, client, user):
        client.force_login(user)
        res = client.get(reverse("journal_edit", kwargs={"slug": "nonexistent"}))
        assert res.status_code == 404


@pytest.mark.django_db
class TestJournalEditViewPost:
    def test_valid_post_saves_name(self, client, user, membership, journal):
        client.force_login(user)
        res = client.post(_url(journal), {
            "name": "Nouvelle revue",
            "palette": "jardin",
            "description": "",
            "directors": "", "publisher": "", "issn_print": "",
            "issn_online": "", "periodicity": "", "founded_year": "", "website": "",
        })
        assert res.status_code == 302
        journal.refresh_from_db()
        assert journal.name == "Nouvelle revue"

    def test_valid_post_saves_palette(self, client, user, membership, journal):
        client.force_login(user)
        client.post(_url(journal), {
            "name": journal.name,
            "palette": "rivage",
            "description": "",
            "directors": "", "publisher": "", "issn_print": "",
            "issn_online": "", "periodicity": "", "founded_year": "", "website": "",
        })
        journal.refresh_from_db()
        assert journal.palette == "rivage"

    def test_valid_post_saves_institutional_fields(self, client, user, membership, journal):
        client.force_login(user)
        client.post(_url(journal), {
            "name": journal.name,
            "palette": "atelier",
            "description": "",
            "directors": "Marie Dupont",
            "publisher": "PUF",
            "issn_print": "1234-5678",
            "issn_online": "8765-4321",
            "periodicity": "Semestrielle",
            "founded_year": "2005",
            "website": "https://example.com",
        })
        journal.refresh_from_db()
        assert journal.directors == "Marie Dupont"
        assert journal.publisher == "PUF"
        assert journal.issn_print == "1234-5678"
        assert journal.issn_online == "8765-4321"
        assert journal.periodicity == "Semestrielle"
        assert journal.founded_year == 2005
        assert journal.website == "https://example.com"

    def test_valid_post_redirects_back_to_edit(self, client, user, membership, journal):
        client.force_login(user)
        res = client.post(_url(journal), {
            "name": journal.name,
            "palette": "atelier",
            "description": "",
            "directors": "", "publisher": "", "issn_print": "",
            "issn_online": "", "periodicity": "", "founded_year": "", "website": "",
        })
        assert res.status_code == 302
        assert res["Location"] == _url(journal)

    def test_invalid_name_rerenders_with_errors(self, client, user, membership, journal):
        client.force_login(user)
        res = client.post(_url(journal), {
            "name": "",
            "palette": "atelier",
            "description": "",
            "directors": "", "publisher": "", "issn_print": "",
            "issn_online": "", "periodicity": "", "founded_year": "", "website": "",
        })
        assert res.status_code == 200

    def test_duplicate_name_rerenders_with_errors(self, client, user, membership, journal):
        other = Journal.objects.create(name="Autre revue", slug="autre-revue-edit")
        client.force_login(user)
        res = client.post(_url(journal), {
            "name": other.name,
            "palette": "atelier",
            "description": "",
            "directors": "", "publisher": "", "issn_print": "",
            "issn_online": "", "periodicity": "", "founded_year": "", "website": "",
        })
        assert res.status_code == 200
        journal.refresh_from_db()
        assert journal.name != other.name

    def test_non_member_cannot_post(self, client, journal):
        from apps.accounts.models import User
        other = User.objects.create_user(email="other@test.com", password="pass")
        client.force_login(other)
        res = client.post(_url(journal), {"name": "Hack", "palette": "atelier"})
        assert res.status_code == 403
        journal.refresh_from_db()
        assert journal.name != "Hack"

    def test_invalid_palette_rerenders(self, client, user, membership, journal):
        client.force_login(user)
        original_palette = journal.palette
        res = client.post(_url(journal), {
            "name": journal.name,
            "palette": "inconnue",
            "description": "",
            "directors": "", "publisher": "", "issn_print": "",
            "issn_online": "", "periodicity": "", "founded_year": "", "website": "",
        })
        assert res.status_code == 200
        journal.refresh_from_db()
        assert journal.palette == original_palette


@pytest.mark.django_db
class TestReminderSettings:
    def _save(self, client, user, journal, first, second):
        client.force_login(user)
        return client.post(_url(journal), {
            "name": journal.name, "palette": journal.palette,
            "auto_reminder_days": first, "second_reminder_days": second,
        })

    @pytest.mark.parametrize(
        ("first", "second", "expected"),
        [("7", "3", (7, 3)), ("7", "", (7, None)), ("", "", (None, None))],
    )
    def test_valid(self, client, user, membership, journal, first, second, expected):
        assert self._save(client, user, journal, first, second).status_code == 302
        journal.refresh_from_db()
        assert (journal.auto_reminder_days, journal.second_reminder_days) == expected

    @pytest.mark.parametrize(
        ("first", "second", "error"),
        [
            ("3", "7", "plus proche de la deadline"),
            ("7", "7", "plus proche de la deadline"),
            ("", "3", "Renseignez d&#x27;abord le premier rappel"),
        ],
    )
    def test_invalid(self, client, user, membership, journal, first, second, error):
        response = self._save(client, user, journal, first, second)
        assert error in response.content.decode()
        journal.refresh_from_db()
        assert journal.second_reminder_days is None

    def test_picker_offers_every_palette_and_checks_the_current_one(self, client, user, membership, journal):
        Journal.objects.filter(pk=journal.pk).update(palette="jardin")
        client.force_login(user)
        page = client.get(_url(journal)).content.decode()
        for palette in Journal.Palette.values:
            assert f'name="palette" value="{palette}"' in page
        assert 'value="jardin" checked' in page
        assert page.count('name="palette"') == len(Journal.Palette)
