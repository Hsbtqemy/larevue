from datetime import timedelta

import pytest
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.core.models import UnusedFile
from apps.reviews.models import ReviewRequest

FIELD = "reviewer_guidelines_file"


def _edit_url(journal):
    return reverse("journal_edit", kwargs={"slug": journal.slug})


def _team_url(journal):
    return reverse("journal_guidelines_file", kwargs={"slug": journal.slug})


def _reviewer_url(review):
    return reverse("accounts:reviewer_guidelines_file", kwargs={"pk": review.pk})


def _data(journal, **extra):
    return {"name": journal.name, "palette": journal.palette, **extra}


@pytest.fixture
def member(client, user, membership):
    client.force_login(user)
    return client


@pytest.fixture
def with_file(journal):
    journal.reviewer_guidelines_file.save("citer.pdf", ContentFile(b"%PDF consignes"))
    return journal


@pytest.fixture
def sent_review(review_request, contact):
    contact.user = User.objects.create_user(
        email=contact.email, password="testpass123", is_reviewer=True
    )
    contact.save()
    ReviewRequest.objects.filter(pk=review_request.pk).update(
        state=ReviewRequest.State.SENT, sent_at=timezone.now()
    )
    return ReviewRequest.objects.get(pk=review_request.pk)


@pytest.mark.django_db
class TestSettings:
    def test_upload_then_download(self, member, journal):
        file = SimpleUploadedFile("Comment citer.docx", b"consignes")
        assert member.post(_edit_url(journal), _data(journal, **{FIELD: file})).status_code == 302
        assert _team_url(journal) in member.get(_edit_url(journal)).content.decode()
        response = member.get(_team_url(journal))
        assert b"".join(response.streaming_content) == b"consignes"
        assert f"consignes-{journal.slug}.docx" in response["Content-Disposition"]

    def test_saving_the_rest_keeps_the_file(self, member, with_file):
        name = with_file.reviewer_guidelines_file.name
        assert member.post(_edit_url(with_file), _data(with_file)).status_code == 302
        with_file.refresh_from_db()
        assert with_file.reviewer_guidelines_file.name == name

    def test_remove(self, member, with_file):
        member.post(_edit_url(with_file), _data(with_file, **{f"{FIELD}-clear": "on"}))
        with_file.refresh_from_db()
        assert not with_file.reviewer_guidelines_file
        assert member.get(_team_url(with_file)).status_code == 404

    def test_other_types_are_refused(self, member, journal):
        file = SimpleUploadedFile("consignes.exe", b"x")
        response = member.post(_edit_url(journal), _data(journal, **{FIELD: file}))
        page = response.content.decode()
        assert "Ce type de fichier" in page
        assert _team_url(journal) not in page
        journal.refresh_from_db()
        assert not journal.reviewer_guidelines_file

    def test_not_a_member(self, client, with_file):
        client.force_login(User.objects.create_user(email="other@test.com", password="pass"))
        assert client.get(_team_url(with_file)).status_code == 403


@pytest.mark.django_db
class TestReviewer:
    def test_link_and_download(self, client, with_file, sent_review, contact):
        client.force_login(contact.user)
        page = client.get(
            reverse("accounts:reviewer_review_submit", kwargs={"pk": sent_review.pk})
        ).content.decode()
        assert _reviewer_url(sent_review) in page
        response = client.get(_reviewer_url(sent_review))
        assert b"".join(response.streaming_content) == b"%PDF consignes"

    def test_no_file(self, client, sent_review, contact):
        client.force_login(contact.user)
        page = client.get(
            reverse("accounts:reviewer_review_submit", kwargs={"pk": sent_review.pk})
        ).content.decode()
        assert "Consignes de relecture" not in page
        assert client.get(_reviewer_url(sent_review)).status_code == 404

    def test_review_of_someone_else(self, client, with_file, sent_review):
        other = User.objects.create_user(email="other@test.com", password="pass", is_reviewer=True)
        client.force_login(other)
        assert client.get(_reviewer_url(sent_review)).status_code == 404


@pytest.mark.django_db
def test_purge_keeps_the_current_file_and_drops_the_old_one(with_file):
    field = with_file.reviewer_guidelines_file
    old, storage = field.name, field.storage
    field.save("citer.pdf", ContentFile(b"v2"))
    call_command("purge_deleted")
    UnusedFile.objects.filter(name=old).update(noticed_at=timezone.now() - timedelta(days=31))
    call_command("purge_deleted")
    assert not storage.exists(old)
    assert storage.exists(field.name)
