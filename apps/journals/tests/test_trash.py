from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.articles.models import Article, InternalNote
from apps.issues.models import Issue
from apps.journals.models import Journal


def _trash(journal):
    return reverse("journal_trash", kwargs={"slug": journal.slug})


def _restore(journal, kind, obj):
    return reverse("journal_trash_restore", kwargs={"slug": journal.slug, "kind": kind, "pk": obj.pk})


@pytest.mark.django_db
class TestTrash:
    def test_member_restores_an_article(self, client, user, membership, journal, issue, article):
        client.force_login(user)
        article.delete()
        assert article.title in client.get(_trash(journal)).content.decode()

        response = client.post(_restore(journal, "article", article))
        assert response.url.endswith(f"/articles/{article.pk}/")
        assert client.get(response.url).status_code == 200
        assert InternalNote.objects.filter(article=article, content__contains="a restauré").exists()
        assert _restore(journal, "article", article) not in client.get(_trash(journal)).content.decode()

    def test_issue_comes_back_with_its_articles(self, client, user, membership, journal, issue, article):
        client.force_login(user)
        issue.delete()
        content = client.get(_trash(journal)).content.decode()
        assert "1 article" in content
        response = client.post(_restore(journal, "issue", issue))
        assert client.get(response.url).status_code == 200
        assert article.title in client.get(response.url).content.decode()

    def test_article_of_a_deleted_issue_waits_for_the_issue(
        self, client, user, membership, journal, issue, article
    ):
        client.force_login(user)
        article.delete()
        issue.delete()
        client.post(_restore(journal, "article", article))
        assert not Article.objects.filter(pk=article.pk).exists()
        client.post(_restore(journal, "issue", issue))
        assert not Article.objects.filter(pk=article.pk).exists()
        client.post(_restore(journal, "article", article))
        assert Article.objects.filter(pk=article.pk).exists()

    def test_article_of_an_archived_issue_stays(self, client, user, membership, journal, issue, article):
        client.force_login(user)
        article.delete()
        Issue.objects.filter(pk=issue.pk).update(state="published")
        assert "Numéro archivé" in client.get(_trash(journal)).content.decode()
        client.post(_restore(journal, "article", article))
        assert not Article.objects.filter(pk=article.pk).exists()

    def test_nothing_to_restore_after_30_days(self, client, user, membership, journal, issue):
        client.force_login(user)
        Issue.objects.filter(pk=issue.pk).update(deleted_at=timezone.now() - timedelta(days=31))
        assert "La corbeille est vide" in client.get(_trash(journal)).content.decode()
        client.post(_restore(journal, "issue", issue))
        assert not Issue.objects.filter(pk=issue.pk).exists()

    def test_other_journal_is_out_of_reach(self, client, user, membership, journal, issue):
        other = Journal.objects.create(name="Autre revue", slug="autre-revue")
        issue.delete()
        client.force_login(user)
        assert client.get(_trash(other)).status_code == 403
        assert client.post(_restore(other, "issue", issue)).status_code == 403
        Issue.all_objects.filter(pk=issue.pk).update(journal=other)
        client.post(_restore(journal, "issue", issue))
        assert not Issue.objects.filter(pk=issue.pk).exists()
        assert client.post(f"{_trash(journal)}contact/1/restaurer/").status_code == 302
