import pytest
from django.core.files.base import ContentFile
from django.urls import reverse

from apps.issues.models import Issue


def _url(journal, issue, name="final_pdf"):
    return reverse(f"issues:{name}", kwargs={"slug": journal.slug, "issue_id": issue.pk})


def _pdf(content=b"%PDF-1.7 numero"):
    return ContentFile(content, name="Numero final.pdf")


@pytest.fixture
def ready(issue):
    Issue.objects.filter(pk=issue.pk).update(state="sent_to_publisher")
    return Issue.objects.get(pk=issue.pk)


@pytest.mark.django_db
class TestFinalPdf:
    def test_upload_then_download(self, client, user, membership, journal, ready):
        client.force_login(user)
        client.post(_url(journal, ready), {"final_pdf": _pdf()})
        ready = Issue.objects.get(pk=ready.pk)
        assert "Numero" not in ready.final_pdf.name

        response = client.get(_url(journal, ready))
        assert b"".join(response.streaming_content) == b"%PDF-1.7 numero"

    def test_replacing_keeps_the_old_file_for_the_purge(self, client, user, membership, journal, ready):
        client.force_login(user)
        client.post(_url(journal, ready), {"final_pdf": _pdf()})
        ready = Issue.objects.get(pk=ready.pk)
        old = ready.final_pdf.name
        client.post(_url(journal, ready), {"final_pdf": _pdf(b"%PDF-1.7 corrige")})
        ready = Issue.objects.get(pk=ready.pk)
        assert ready.final_pdf.name != old
        assert ready.final_pdf.storage.exists(old)

    def test_other_formats_are_refused(self, client, user, membership, journal, ready):
        client.force_login(user)
        response = client.post(_url(journal, ready), {"final_pdf": _pdf(b"PK word")}, follow=True)
        ready = Issue.objects.get(pk=ready.pk)
        assert not ready.final_pdf
        assert "pas un PDF" in response.content.decode()

    def test_published_issue_accepts_it(self, client, user, membership, journal, ready):
        Issue.objects.filter(pk=ready.pk).update(state="published")
        client.force_login(user)
        client.post(_url(journal, ready), {"final_pdf": _pdf()})
        ready = Issue.objects.get(pk=ready.pk)
        assert ready.final_pdf

    def test_too_early(self, client, user, membership, journal, issue):
        client.force_login(user)
        client.post(_url(journal, issue), {"final_pdf": _pdf()})
        issue = Issue.objects.get(pk=issue.pk)
        assert not issue.final_pdf

    def test_delete(self, client, user, membership, journal, ready):
        client.force_login(user)
        client.post(_url(journal, ready), {"final_pdf": _pdf()})
        old = Issue.objects.get(pk=ready.pk).final_pdf.name
        client.post(_url(journal, ready, "final_pdf_delete"))
        ready = Issue.objects.get(pk=ready.pk)
        assert not ready.final_pdf
        assert ready.final_pdf.storage.exists(old)

    def test_outsider_cannot_download(self, client, journal, ready, django_user_model):
        ready.final_pdf.save("x.pdf", _pdf())
        client.force_login(django_user_model.objects.create_user(email="x@example.org", password="x"))
        assert client.get(_url(journal, ready)).status_code in (403, 404)


@pytest.mark.django_db
def test_removed_cover_stays_on_disk_for_the_purge(client, user, membership, journal, issue):
    issue.cover_image.save("image.png", ContentFile(b"x"))
    storage, name = issue.cover_image.storage, issue.cover_image.name
    client.force_login(user)
    client.patch(reverse("issues:cover", kwargs={"slug": journal.slug, "issue_id": issue.pk}))
    assert not Issue.objects.get(pk=issue.pk).cover_image
    assert storage.exists(name)
