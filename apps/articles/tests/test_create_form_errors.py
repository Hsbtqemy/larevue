import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.contacts.models import Contact
from apps.issues.models import Issue
from apps.journals.models import Journal, Membership


@pytest.mark.django_db
def test_chosen_author_is_kept_when_the_form_has_errors(client):
    user = get_user_model().objects.create_user(email="a@example.org", password="x")
    journal = Journal.objects.create(name="Revue", slug="revue")
    Membership.objects.create(user=user, journal=journal)
    issue = Issue.objects.create(journal=journal, number="1", thematic_title="Thème", editor_name="Editeur")
    author = Contact.objects.create(journal=journal, first_name="Omar", last_name="Belkacem")
    client.force_login(user)

    response = client.post(
        reverse("articles:create", kwargs={"slug": journal.slug, "issue_id": issue.pk}),
        {"title": "", "article_type": "article", "author_id": author.pk, "author_name": "Omar Belkacem"},
    )

    assert response.status_code == 200
    html = response.content.decode()
    assert "initialName: 'Omar Belkacem'" in html
    assert f"initialId: '{author.pk}'" in html
