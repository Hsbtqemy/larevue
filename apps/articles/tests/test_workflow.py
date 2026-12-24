import pytest
from django.core.files.base import ContentFile
from django.utils import timezone
from django_fsm import TransitionNotAllowed

from apps.articles.models import Article, ArticleVersion
from apps.issues.progress import article_status
from apps.reviews.models import ReviewRequest


@pytest.mark.django_db
class TestArticleWorkflow:
    def test_initial_state(self, article):
        assert article.state == Article.State.PENDING

    def test_pending_to_received(self, article):
        article.mark_received()
        assert article.state == Article.State.RECEIVED

    def test_cannot_send_to_review_from_pending(self, article):
        with pytest.raises(TransitionNotAllowed):
            article.send_to_review()

    def test_cannot_validate_from_pending(self, article):
        with pytest.raises(TransitionNotAllowed):
            article.validate()

    def test_send_to_review(self, received_article):
        received_article.send_to_review()
        assert received_article.state == Article.State.IN_REVIEW

    def test_cancel_review(self, received_article):
        received_article.send_to_review()
        received_article.cancel_review()
        assert received_article.state == Article.State.RECEIVED

    def test_mark_reviews_received(self, received_article):
        received_article.send_to_review()
        received_article.mark_reviews_received()
        assert received_article.state == Article.State.REVIEWS_RECEIVED

    def test_reviews_can_be_closed_without_send_to_review(self, received_article, contact):
        """Les relecteurs s'ajoutent sans « Envoyer en relecture »."""
        with pytest.raises(TransitionNotAllowed):
            received_article.mark_reviews_received()
        version = ArticleVersion.objects.create(
            article=received_article, file=ContentFile(b"x", name="v1.pdf")
        )
        ReviewRequest.objects.create(
            article=received_article, article_version=version, reviewer=contact,
            reviewer_name_snapshot="x", deadline=timezone.localdate(), state="received",
        )
        received_article.mark_reviews_received()
        assert received_article.state == Article.State.REVIEWS_RECEIVED

    def test_send_to_author(self, received_article):
        received_article.send_to_review()
        received_article.mark_reviews_received()
        received_article.send_to_author()
        assert received_article.state == Article.State.IN_AUTHOR_REVISION

    def test_mark_as_revised(self, received_article):
        received_article.send_to_review()
        received_article.mark_reviews_received()
        received_article.send_to_author()
        received_article.mark_as_revised()
        assert received_article.state == Article.State.REVISED

    def test_second_review_round_from_revised(self, received_article):
        received_article.send_to_review()
        received_article.mark_reviews_received()
        received_article.send_to_author()
        received_article.mark_as_revised()
        received_article.send_to_review()
        assert received_article.state == Article.State.IN_REVIEW

    def test_validate_after_reviews_received(self, received_article):
        received_article.send_to_review()
        received_article.mark_reviews_received()
        received_article.validate()
        assert received_article.state == Article.State.VALIDATED

    def test_validate_after_revised(self, received_article):
        received_article.send_to_review()
        received_article.mark_reviews_received()
        received_article.send_to_author()
        received_article.mark_as_revised()
        received_article.validate()
        assert received_article.state == Article.State.VALIDATED

    def test_request_more_revision(self, received_article):
        received_article.send_to_review()
        received_article.mark_reviews_received()
        received_article.send_to_author()
        received_article.mark_as_revised()
        received_article.request_more_revision()
        assert received_article.state == Article.State.IN_AUTHOR_REVISION

    def test_cannot_validate_from_received(self, received_article):
        with pytest.raises(TransitionNotAllowed):
            received_article.validate()

    def test_cannot_validate_from_in_review(self, received_article):
        received_article.send_to_review()
        with pytest.raises(TransitionNotAllowed):
            received_article.validate()


@pytest.mark.django_db
def test_more_corrections_wait_for_the_next_version(received_article):
    def add_version():
        ArticleVersion.objects.create(article=received_article, file=ContentFile(b"x", name="v.pdf"))

    add_version()
    received_article.send_to_review()
    received_article.mark_reviews_received()
    received_article.send_to_author()
    add_version()
    assert article_status(received_article) == "V2 reçue"
    received_article.mark_as_revised()
    received_article.request_more_revision()
    received_article.save()
    assert article_status(received_article) == "V3 attendue"
    add_version()
    assert article_status(received_article) == "V3 reçue"
