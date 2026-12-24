import datetime
import os
from io import StringIO

import pytest
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.utils import timezone

from apps.articles.models import Article, ArticleVersion
from apps.contacts.models import Contact
from apps.issues.models import Issue
from apps.journals.models import Journal, JournalDocument
from apps.public.models import AccessRequest
from apps.reviews.models import ReviewRequest

OLD = datetime.timedelta(days=31)


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)


def _run(capture, **options):
    out = StringIO()
    with capture(execute=True):
        call_command("purge_deleted", stdout=out, **options)
    return out.getvalue()


def _age(field_file, by=OLD):
    stamp = (timezone.now() - by).timestamp()
    os.utime(field_file.path, (stamp, stamp))


def _delete(obj, ago=OLD):
    type(obj).all_objects.filter(pk=obj.pk).update(deleted_at=timezone.now() - ago)


@pytest.fixture
def document(journal):
    doc = JournalDocument.objects.create(
        journal=journal, name="Charte", file=ContentFile(b"x", name="charte.pdf")
    )
    _age(doc.file)
    return doc


@pytest.fixture
def capture(django_capture_on_commit_callbacks):
    return django_capture_on_commit_callbacks


@pytest.mark.django_db
class TestPurgeDeleted:
    def test_old_journal_goes_with_everything(self, capture, journal, review_request, article_version, document):
        _age(article_version.file)
        _delete(journal)
        _run(capture)
        for model in (Journal, Issue, Article, ReviewRequest, Contact):
            assert not model.all_objects.exists()
        assert not ArticleVersion.objects.exists()
        assert not os.path.exists(article_version.file.path)
        assert not os.path.exists(document.file.path)

    def test_recent_deletion_is_kept(self, capture, journal, review_request, article_version):
        _age(article_version.file)
        _delete(journal, datetime.timedelta(days=29))
        _run(capture)
        assert Journal.all_objects.exists()
        assert os.path.exists(article_version.file.path)

    def test_live_data_is_untouched(self, capture, journal, review_request, article_version, document):
        _age(article_version.file)
        assert "0 élément(s) effacés" in _run(capture)
        assert ReviewRequest.objects.exists()
        assert os.path.exists(article_version.file.path)
        assert os.path.exists(document.file.path)

    def test_dry_run_erases_nothing(self, capture, journal, review_request, article_version, document):
        _age(article_version.file)
        _delete(journal)
        output = _run(capture, dry_run=True, verbosity=2)
        assert "Fichiers inutilisés : 2" in output
        assert article_version.file.name in output
        assert Journal.all_objects.exists()
        assert ReviewRequest.all_objects.exists()
        assert os.path.exists(article_version.file.path)
        assert os.path.exists(document.file.path)

    def test_replaced_file(self, capture, review_request):
        review_request.anonymous_file = ContentFile(b"ancien", name="a.pdf")
        review_request.save()
        _age(review_request.anonymous_file)
        old = review_request.anonymous_file.path
        review_request.anonymous_file = ContentFile(b"nouveau", name="b.pdf")
        review_request.save()
        _age(review_request.anonymous_file)
        _run(capture)
        assert not os.path.exists(old)
        assert os.path.exists(review_request.anonymous_file.path)

    def test_recent_or_foreign_files_are_kept(self, capture, tmp_path):
        (tmp_path / "articles/versions").mkdir(parents=True)
        recent = tmp_path / "articles/versions/depot-en-cours.pdf"
        foreign = tmp_path / "autre.txt"
        recent.write_text("x")
        foreign.write_text("x")
        stamp = (timezone.now() - OLD).timestamp()
        os.utime(foreign, (stamp, stamp))
        _run(capture)
        assert recent.exists()
        assert foreign.exists()

    def test_author_of_a_live_article_is_kept(self, capture, article, contact):
        _delete(contact)
        _run(capture)
        assert Contact.all_objects.filter(pk=contact.pk).exists()

    def test_access_requests_last_a_year(self, capture):
        for name, days in (("vieille", 366), ("recente", 300)):
            request = AccessRequest.objects.create(name=name, email="x@example.com", project_name="x", message="x")
            AccessRequest.objects.filter(pk=request.pk).update(
                created_at=timezone.now() - datetime.timedelta(days=days)
            )
        _run(capture)
        assert AccessRequest.objects.get().name == "recente"
