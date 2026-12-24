"""Un membre qui relit un article n'y voit jamais les avis des autres."""

import datetime

import pytest
from django.core.files.base import ContentFile
from django.http import HttpResponse
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.articles.models import Article, InternalNote
from apps.contacts.models import Contact
from apps.issues.models import Issue
from apps.journals.models import Membership
from apps.reviews.models import ReviewRequest

SECRET = "Un commentaire réservé"


@pytest.fixture
def colleague(db, journal):
    user = User.objects.create_user(
        email="collegue@example.com", first_name="Ana", last_name="Roy", password="x"
    )
    Membership.objects.create(user=user, journal=journal)
    return user


@pytest.fixture
def other_review(review_request):
    """L'avis de quelqu'un d'autre, avec ses traces."""
    Issue.objects.filter(pk=review_request.article.issue_id).update(state=Issue.State.IN_REVIEW)
    Article.objects.filter(pk=review_request.article_id).update(state=Article.State.REVIEWS_RECEIVED)
    review_request.state = ReviewRequest.State.RECEIVED
    review_request.verdict = ReviewRequest.Verdict.FAVORABLE
    review_request.reviewer_comment = SECRET
    review_request.received_at = timezone.now()
    review_request.received_file.save("avis.pdf", ContentFile(b"v1"))
    InternalNote.objects.create(
        article=review_request.article, is_automatic=True,
        content="Relecture de Jean Dupont reçue — verdict : Favorable",
    )
    return ReviewRequest.objects.get(pk=review_request.pk)


@pytest.fixture
def my_review(other_review, user, membership, journal):
    """`user` est membre de la revue et relit le même article."""
    me = Contact.objects.create(
        journal=journal, first_name="Test", last_name="User", email=user.email, user=user
    )
    return ReviewRequest.objects.create(
        article=other_review.article, article_version=other_review.article_version, reviewer=me,
        reviewer_name_snapshot="Test User", deadline=datetime.date.today(),
        state=ReviewRequest.State.RECEIVED, verdict=ReviewRequest.Verdict.FAVORABLE,
        reviewer_comment="Mon commentaire", received_at=timezone.now(),
    )


def _url(name, review):
    kwargs = {
        "slug": review.article.issue.journal.slug, "issue_id": review.article.issue_id,
        "article_id": review.article_id,
    }
    if name != "detail":
        kwargs["review_id"] = review.pk
    return reverse(f"articles:{name}", kwargs=kwargs)


def _article_page(client, review):
    return client.get(_url("detail", review)).content.decode()


def _report(client, review, monkeypatch):
    monkeypatch.setattr(
        "apps.issues.views.html_or_pdf_response",
        lambda html, filename: HttpResponse(html),
    )
    issue = review.article.issue
    url = reverse("issues:report", kwargs={"slug": issue.journal.slug, "issue_id": issue.pk})
    return client.get(url + "?include_articles_detail=1&include_reviews_detail=1").content.decode()


@pytest.mark.django_db
class TestHidden:
    @pytest.mark.parametrize("state", [ReviewRequest.State.SENT, ReviewRequest.State.RECEIVED])
    def test_article_page(self, client, user, colleague, my_review, other_review, state):
        ReviewRequest.objects.filter(pk=my_review.pk).update(state=state)
        client.force_login(user)
        page = _article_page(client, other_review)
        assert "les avis des autres vous sont cachés" in page
        assert SECRET not in page
        assert "verdict : Favorable" not in page
        assert "Tous les avis sont favorables" not in page
        assert _url("review_download", other_review) not in page

    def test_own_review_stays_visible(self, client, user, colleague, my_review):
        client.force_login(user)
        assert "Mon commentaire" in _article_page(client, my_review)

    def test_file_and_edit_are_refused(self, client, user, colleague, my_review, other_review):
        client.force_login(user)
        assert client.get(_url("review_download", other_review)).status_code == 403
        response = client.post(
            _url("review_patch", other_review), {"field": "verdict", "value": "unfavorable"},
            content_type="application/json",
        )
        assert response.status_code == 403

    def test_dashboard_and_issue_do_not_hint_at_the_result(
        self, client, user, colleague, my_review, journal
    ):
        client.force_login(user)
        issue = my_review.article.issue
        for url in (
            reverse("journal_dashboard", kwargs={"slug": journal.slug}),
            reverse("issues:detail", kwargs={"slug": journal.slug, "issue_id": issue.pk}),
        ):
            page = client.get(url).content.decode()
            assert "Tous les avis sont favorables" not in page
            assert "La suite de l'article est à décider" in page.replace("&#x27;", "'")

    def test_report(self, client, user, colleague, my_review, other_review, monkeypatch):
        client.force_login(user)
        page = _report(client, other_review, monkeypatch)
        assert "avis caché" in page
        assert page.count("<strong>Favorable</strong>") == 1  # le sien

    def test_after_publication(self, client, user, colleague, my_review, other_review):
        Issue.objects.filter(pk=my_review.article.issue_id).update(state=Issue.State.PUBLISHED)
        client.force_login(user)
        assert SECRET not in _article_page(client, other_review)


@pytest.mark.django_db
class TestVisible:
    def test_colleague_who_does_not_review(self, client, colleague, my_review, other_review):
        client.force_login(colleague)
        page = _article_page(client, other_review)
        assert SECRET in page
        assert "verdict : Favorable" in page
        assert "Tous les avis sont favorables" in page
        assert client.get(_url("review_download", other_review)).status_code == 200

    def test_only_member(self, client, user, my_review, other_review):
        client.force_login(user)
        assert SECRET in _article_page(client, other_review)

    def test_pending_or_disabled_colleague_does_not_count(self, client, user, colleague, my_review, other_review):
        User.objects.filter(pk=colleague.pk).update(is_active=False)
        client.force_login(user)
        assert SECRET in _article_page(client, other_review)

    def test_after_declining(self, client, user, colleague, my_review, other_review):
        ReviewRequest.objects.filter(pk=my_review.pk).update(state=ReviewRequest.State.DECLINED)
        client.force_login(user)
        assert SECRET in _article_page(client, other_review)
