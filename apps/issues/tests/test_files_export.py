import io
import zipfile

import pytest
from django.core.files.base import ContentFile
from django.urls import reverse

from apps.articles.models import Article, ArticleVersion
from apps.issues.models import Issue, Section


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.fixture
def files_url(membership, journal, issue):
    return reverse("issues:files", kwargs={"slug": journal.slug, "issue_id": issue.pk})


def _article(issue, title, state="validated", versions=1, **kwargs):
    article = Article.objects.create(
        issue=issue, title=title, state=state, order=Article.next_order(issue), **kwargs
    )
    for n in range(1, versions + 1):
        ArticleVersion.objects.create(
            article=article, file=ContentFile(f"{title} v{n}".encode(), name="texte.docx")
        )
    return article


def _zip(response):
    return zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content)))


@pytest.mark.django_db
class TestIssueFilesExport:
    def test_follows_the_table_of_contents(self, client, user, issue, files_url):
        varia = Section.objects.create(issue=issue, title="Varia", order=2)
        dossier = Section.objects.create(issue=issue, title="Dossier : l'été / l'hiver ?", order=1)
        _article(issue, "Premier", section=dossier, versions=2)
        _article(issue, "En cours", state="revised", section=dossier)
        _article(issue, "Troisième", section=dossier)
        _article(issue, "Note", section=varia)
        _article(issue, "Seul")
        client.force_login(user)

        response = client.get(files_url)

        assert response["Content-Disposition"] == 'attachment; filename="revue-de-test-1.zip"'
        archive = _zip(response)
        assert archive.testzip() is None
        assert archive.namelist() == [
            "revue-de-test-1/1 - Dossier l'été l'hiver/01-premier-v2.docx",
            "revue-de-test-1/1 - Dossier l'été l'hiver/03-troisieme-v1.docx",
            "revue-de-test-1/2 - Varia/01-note-v1.docx",
            "revue-de-test-1/Hors section/01-seul-v1.docx",
        ]
        assert archive.read(archive.namelist()[0]) == b"Premier v2"

    def test_final_pdf_and_image_at_the_root(self, client, user, issue, files_url):
        _article(issue, "Premier")
        issue.final_pdf.save("x.pdf", ContentFile(b"%PDF-1.7"), save=False)
        issue.cover_image.save("x.PNG", ContentFile(b"png"), save=False)
        issue.save()
        client.force_login(user)
        assert _zip(client.get(files_url)).namelist() == [
            "revue-de-test-1/01-premier-v1.docx",
            "revue-de-test-1/revue-de-test-1.pdf",
            "revue-de-test-1/image-du-numero.png",
        ]

    def test_deleted_article_is_left_out(self, client, user, issue, files_url):
        _article(issue, "Premier")
        _article(issue, "Retiré").delete()
        client.force_login(user)
        assert len(_zip(client.get(files_url)).namelist()) == 1

    def test_nothing_finished(self, client, user, issue, files_url):
        _article(issue, "En cours", state="revised")
        _article(issue, "Sans fichier", versions=0)
        client.force_login(user)
        response = client.get(files_url, follow=True)
        assert "Aucun fichier terminé à exporter" in response.content.decode()

    def test_page_says_what_is_missing(self, client, user, journal, issue, files_url):
        _article(issue, "Premier")
        _article(issue, "Sans fichier", versions=0)
        client.force_login(user)
        html = client.get(
            reverse("issues:detail", kwargs={"slug": journal.slug, "issue_id": issue.pk})
        ).content.decode()
        assert files_url in html
        assert "1 article validé, dans sa dernière version" in html
        assert "validé, sans fichier" in html

    def test_published_issue_can_be_exported(self, client, user, issue, files_url):
        _article(issue, "Premier")
        Issue.objects.filter(pk=issue.pk).update(state="published")
        client.force_login(user)
        assert client.get(files_url).status_code == 200

    def test_outsider_is_refused(self, client, files_url, django_user_model):
        client.force_login(django_user_model.objects.create_user(email="x@example.org", password="x"))
        assert client.get(files_url).status_code == 403

    def test_issue_of_another_journal(self, client, user, files_url, issue):
        from apps.journals.models import Journal

        other = Journal.objects.create(name="Autre", slug="autre")
        Issue.objects.filter(pk=issue.pk).update(journal=other)
        client.force_login(user)
        assert client.get(files_url).status_code == 404

    def test_missing_files_are_reported_and_skipped(self, client, user, issue, files_url):
        _article(issue, "Présent")
        lost = _article(issue, "Perdu").versions.get()
        lost.file.storage.delete(lost.file.name)
        issue.final_pdf.save("final.pdf", ContentFile(b"%PDF-"))
        issue.final_pdf.storage.delete(issue.final_pdf.name)
        client.force_login(user)

        assert _zip(client.get(files_url)).namelist() == ["revue-de-test-1/01-present-v1.docx"]
        page = client.get(files_url.removesuffix("fichiers/"))
        assert page.context["files"].missing == ["Perdu", "le PDF final"]
        assert "introuvables sur le serveur" in page.content.decode()
