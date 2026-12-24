"""Un formulaire ouvert avant la modification d'un collègue ne l'écrase pas."""

import re

import pytest
from django.urls import reverse


def _pages(journal, issue, article, contact):
    base = {"slug": journal.slug}
    in_issue = {**base, "issue_id": issue.pk}
    return {
        "issue": (
            issue, "thematic_title", reverse("issues:detail", kwargs=in_issue),
            reverse("issues:edit", kwargs=in_issue),
            {"number": "1", "sort_order": "", "editor_name": "X", "thematic_title": "Mien"},
        ),
        "article": (
            article, "title",
            reverse("articles:detail", kwargs={**in_issue, "article_id": article.pk}),
            reverse("articles:edit", kwargs={**in_issue, "article_id": article.pk}),
            {"title": "Mien", "article_type": "article", "author_id": contact.pk},
        ),
        "contact": (
            contact, "last_name", reverse("contacts:detail", kwargs={**base, "pk": contact.pk}),
            reverse("contacts:edit", kwargs={**base, "pk": contact.pk}),
            {"first_name": "X", "last_name": "Mien", "email": contact.email},
        ),
    }


def _seen(client, url):
    return re.search(r'name="seen" value="(\w+)"', client.get(url).content.decode())[1]


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["issue", "article", "contact"])
def test_second_save_is_refused(client, user, membership, journal, issue, article, contact, name):
    obj, field, page, edit, data = _pages(journal, issue, article, contact)[name]
    client.force_login(user)
    seen = _seen(client, page)
    manager = type(obj).objects.filter(pk=obj.pk)
    manager.update(**{field: "Collègue"})

    response = client.post(edit, {**data, "seen": seen})
    assert response.status_code == 409
    assert "Rien n'est enregistré" in response.json()["error"]
    assert getattr(manager.get(), field) == "Collègue"

    assert client.post(edit, {**data, "seen": _seen(client, page)}).status_code == 200
    assert getattr(manager.get(), field) == "Mien"


@pytest.mark.django_db
def test_journal_settings_keep_what_was_typed(client, user, membership, journal):
    client.force_login(user)
    url = reverse("journal_edit", kwargs={"slug": journal.slug})
    seen = _seen(client, url)
    type(journal).objects.filter(pk=journal.pk).update(description="Collègue")
    data = {"name": "Mien", "palette": journal.palette, "seen": seen}
    page = client.post(url, data).content.decode()
    assert "Rien n&#x27;est enregistré" in page
    assert 'value="Mien"' in page
    # Renvoyer le même formulaire ne force pas le passage.
    assert client.post(url, data).status_code == 200
    journal.refresh_from_db()
    assert (journal.name, journal.description) == ("Revue de test", "Collègue")
    assert client.post(url, {**data, "seen": _seen(client, url)}).status_code == 302
