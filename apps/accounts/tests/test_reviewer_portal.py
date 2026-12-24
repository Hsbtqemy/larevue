import datetime
import importlib

import pytest
from django.apps import apps as django_apps
from django.core import mail
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tokens import make_email_change_token
from apps.articles.models import Article, ArticleVersion, InternalNote
from apps.core.mail import send_review_assigned
from apps.issues.models import Issue
from apps.journals.models import Journal, Membership
from apps.reviews.models import ReviewRequest

DASHBOARD = reverse("accounts:reviewer_dashboard")


@pytest.fixture
def reviewer(contact):
    user = User.objects.create_user(
        email=contact.email, first_name="Jean", last_name="Dupont",
        password="testpass123", is_reviewer=True,
    )
    contact.user = user
    contact.save()
    return user


@pytest.fixture
def sent_review(review_request, reviewer):
    Article.objects.filter(pk=review_request.article_id).update(state=Article.State.IN_REVIEW)
    review_request.state = ReviewRequest.State.SENT
    review_request.sent_at = timezone.now()
    review_request.save()
    return ReviewRequest.objects.get(pk=review_request.pk)


@pytest.fixture
def received_review(sent_review):
    sent_review.state = ReviewRequest.State.RECEIVED
    sent_review.verdict = ReviewRequest.Verdict.FAVORABLE
    sent_review.reviewer_comment = "Premier avis"
    sent_review.received_at = timezone.now()
    sent_review.received_file.save("avis.pdf", ContentFile(b"v1"))
    return sent_review


def _url(review):
    return reverse("accounts:reviewer_review_submit", kwargs={"pk": review.pk})


def _pdf():
    return SimpleUploadedFile("avis.pdf", b"%PDF-1.4", content_type="application/pdf")


def _set_article_state(review, state):
    Article.objects.filter(pk=review.article_id).update(state=state)


@pytest.mark.django_db
class TestDueSoon:
    @pytest.mark.parametrize(
        ("days", "label"),
        [(-1, ""), (0, "Dernier jour"), (1, "Plus qu'un jour"), (6, "Plus que 6 jours"), (7, "")],
    )
    def test_label(self, sent_review, days, label):
        sent_review.deadline = timezone.localdate() + datetime.timedelta(days=days)
        assert sent_review.due_soon_label == label
        assert sent_review.is_overdue is (days < 0)

    def test_no_label_before_request_is_sent(self, review_request):
        review_request.deadline = timezone.localdate()
        assert review_request.due_soon_label == ""

    @pytest.mark.parametrize(("days", "text"), [(3, "plus que 3 jours"), (-2, "en retard")])
    def test_shown_on_both_pages(self, client, sent_review, reviewer, days, text):
        sent_review.deadline = timezone.localdate() + datetime.timedelta(days=days)
        sent_review.save()
        client.force_login(reviewer)
        assert text in client.get(DASHBOARD).content.decode()

        reviewer.is_reviewer = False
        reviewer.save()
        client.force_login(reviewer)
        assert text in client.get(reverse("accounts:mes_relectures")).content.decode()


@pytest.mark.django_db
class TestSubmit:
    def test_first_submission_saves_comment_and_history(self, client, sent_review, reviewer):
        client.force_login(reviewer)
        client.post(_url(sent_review), {
            "verdict": "favorable", "received_file": _pdf(), "reviewer_comment": "Très bon <b>texte</b>",
        })
        sent_review.refresh_from_db()
        assert sent_review.state == ReviewRequest.State.RECEIVED
        assert sent_review.reviewer_comment == "Très bon <b>texte</b>"
        note = InternalNote.objects.get(article=sent_review.article_id)
        assert note.is_automatic
        assert "a déposé sa relecture" in note.content

    def test_comment_is_optional(self, client, sent_review, reviewer):
        client.force_login(reviewer)
        client.post(_url(sent_review), {"verdict": "favorable", "received_file": _pdf()})
        sent_review.refresh_from_db()
        assert sent_review.state == ReviewRequest.State.RECEIVED

    def test_comment_shown_escaped_to_editors(self, client, user, membership, received_review):
        received_review.reviewer_comment = "Très bon <b>texte</b>"
        received_review.save()
        article = received_review.article
        client.force_login(user)
        content = client.get(reverse("articles:detail", kwargs={
            "slug": membership.journal.slug, "issue_id": article.issue_id, "article_id": article.pk,
        })).content.decode()
        assert "Très bon &lt;b&gt;texte&lt;/b&gt;" in content

    def test_replacement_before_closing(self, client, received_review, reviewer):
        client.force_login(reviewer)
        assert _url(received_review) in client.get(DASHBOARD).content.decode()
        assert "Premier avis" in client.get(_url(received_review)).content.decode()

        client.post(_url(received_review), {
            "verdict": "unfavorable", "received_file": _pdf(), "reviewer_comment": "Second avis",
        })
        received_review.refresh_from_db()
        assert received_review.verdict == "unfavorable"
        assert received_review.reviewer_comment == "Second avis"
        assert InternalNote.objects.filter(content__contains="remplacé le fichier").exists()

    @pytest.mark.parametrize("state", ["reviews_received", "in_author_revision", "revised", "validated"])
    def test_no_replacement_once_closed(self, client, received_review, reviewer, state):
        _set_article_state(received_review, state)
        client.force_login(reviewer)
        assert _url(received_review) not in client.get(DASHBOARD).content.decode()
        assert client.get(_url(received_review)).status_code == 302

        client.post(_url(received_review), {"verdict": "unfavorable", "received_file": _pdf()})
        received_review.refresh_from_db()
        assert received_review.verdict == "favorable"
        assert mail.outbox == []

    def test_no_replacement_on_archived_issue(self, client, received_review, reviewer):
        Issue.objects.filter(pk=received_review.article.issue_id).update(state=Issue.State.PUBLISHED)
        client.force_login(reviewer)
        assert client.get(_url(received_review)).status_code == 302

    def test_late_first_submission_still_allowed(self, client, sent_review, reviewer):
        _set_article_state(sent_review, Article.State.REVIEWS_RECEIVED)
        client.force_login(reviewer)
        client.post(_url(sent_review), {"verdict": "favorable", "received_file": _pdf()})
        sent_review.refresh_from_db()
        assert sent_review.state == ReviewRequest.State.RECEIVED
        assert not ReviewRequest.objects.get(pk=sent_review.pk).can_be_replaced

    def test_new_round_does_not_reopen_previous_reviews(self, received_review):
        _set_article_state(received_review, Article.State.REVISED)
        article = Article.objects.get(pk=received_review.article_id)
        article.send_to_review()
        article.save()
        review = ReviewRequest.objects.get(pk=received_review.pk)
        assert review.article.state == Article.State.IN_REVIEW
        assert not review.can_be_replaced

    def test_first_round_does_not_lock(self, received_review):
        _set_article_state(received_review, Article.State.RECEIVED)
        article = Article.objects.get(pk=received_review.article_id)
        article.send_to_review()
        article.save()
        assert ReviewRequest.objects.get(pk=received_review.pk).can_be_replaced


@pytest.mark.django_db
def test_migration_locks_only_reviews_of_older_versions(received_review, user):
    migration = importlib.import_module("apps.reviews.migrations.0007_reviewer_comment_and_lock")

    migration.lock_previous_rounds(django_apps, None)
    received_review.refresh_from_db()
    assert received_review.locked_at is None

    ArticleVersion.objects.create(
        article=received_review.article, file=ContentFile(b"v2", name="v2.pdf"), uploaded_by=user,
    )
    migration.lock_previous_rounds(django_apps, None)
    received_review.refresh_from_db()
    assert received_review.locked_at is not None


def _download_url(review):
    return reverse("accounts:reviewer_article_download", kwargs={"pk": review.pk})


@pytest.mark.django_db
class TestDownload:
    @pytest.mark.parametrize(
        ("state", "status"), [("assigned", 404), ("sent", 200), ("received", 200), ("declined", 404)]
    )
    def test_depends_on_state(self, client, reviewer, sent_review, state, status):
        ReviewRequest.objects.filter(pk=sent_review.pk).update(state=state)
        client.force_login(reviewer)
        assert client.get(_download_url(sent_review)).status_code == status

    def test_closed_review(self, client, reviewer, sent_review):
        ReviewRequest.objects.filter(pk=sent_review.pk).update(locked_at=timezone.now())
        client.force_login(reviewer)
        assert client.get(_download_url(sent_review))["Location"] == DASHBOARD

        reviewer.is_reviewer = False
        reviewer.save()
        client.force_login(reviewer)
        assert client.get(_download_url(sent_review))["Location"] == reverse("accounts:mes_relectures")

    def test_published_issue(self, client, reviewer, received_review):
        Issue.objects.filter(pk=received_review.article.issue_id).update(state=Issue.State.PUBLISHED)
        client.force_login(reviewer)
        assert client.get(_download_url(received_review)).status_code == 302

    def test_deleted_article(self, client, reviewer, sent_review):
        sent_review.article.delete()
        client.force_login(reviewer)
        assert client.get(_download_url(sent_review)).status_code == 404
        assert client.get(DASHBOARD).context["active_reviews"] == []


@pytest.mark.django_db
class TestClosedReview:
    def _is_closed(self, client, reviewer, review):
        client.force_login(reviewer)
        client.post(_url(review), {"received_file": _pdf(), "verdict": "favorable"})
        review.refresh_from_db()
        page = client.get(DASHBOARD)
        return (
            review.state == ReviewRequest.State.SENT
            and page.context["active_reviews"] == []
            and "Close par la rédaction" in page.content.decode()
        )

    def test_closing_the_phase_closes_awaited_reviews(self, client, reviewer, sent_review):
        article = Article.objects.get(pk=sent_review.article_id)
        article.mark_reviews_received()
        article.save()
        assert self._is_closed(client, reviewer, sent_review)

    def test_published_issue(self, client, reviewer, sent_review):
        Issue.objects.filter(pk=sent_review.article.issue_id).update(state=Issue.State.PUBLISHED)
        assert self._is_closed(client, reviewer, sent_review)

    def test_new_round_keeps_requests_on_the_latest_version(self, sent_review):
        article = sent_review.article
        latest = ArticleVersion.objects.create(article=article, file=ContentFile(b"v2", name="v2.pdf"))
        current = ReviewRequest.objects.create(
            article=article, article_version=latest, reviewer_name_snapshot="Ana",
            deadline=sent_review.deadline, state=ReviewRequest.State.SENT,
        )
        _set_article_state(sent_review, Article.State.REVISED)
        article = Article.objects.get(pk=article.pk)
        article.send_to_review()
        sent_review.refresh_from_db()
        current.refresh_from_db()
        assert sent_review.locked_at
        assert current.locked_at is None

    @pytest.mark.parametrize(
        ("state", "closed"), [("in_review", False), ("received", False), ("validated", True), ("revised", False)]
    )
    def test_migration(self, sent_review, state, closed):
        _set_article_state(sent_review, state)
        migration = importlib.import_module("apps.reviews.migrations.0008_close_awaited_reviews")
        migration.close_awaited_reviews(django_apps, None)
        sent_review.refresh_from_db()
        assert bool(sent_review.locked_at) is closed

    def test_file_type(self, client, reviewer, sent_review):
        client.force_login(reviewer)
        response = client.post(
            _url(sent_review),
            {"received_file": SimpleUploadedFile("avis.html", b"x"), "verdict": "favorable"},
        )
        assert response.context["form"].errors["received_file"]


@pytest.mark.django_db
def test_temporary_password_can_be_changed(client, reviewer):
    reviewer.must_change_password = True
    reviewer.save()
    client.force_login(reviewer)
    page = client.get(DASHBOARD, follow=True)
    assert page.request["PATH_INFO"] == reverse("accounts:profile_password")

    response = client.post(
        reverse("accounts:profile_password"),
        {"new_password": "Nouveau-mdp-42", "new_password_confirm": "Nouveau-mdp-42"},
        follow=True,
    )
    assert response.request["PATH_INFO"] == DASHBOARD
    assert "Votre mot de passe est modifié" in response.content.decode()


MY_REVIEWS = reverse("accounts:mes_relectures")


@pytest.mark.django_db
class TestMemberWhoReviews:
    """Un membre de la revue qui relit aussi un article."""

    @pytest.fixture
    def member(self, reviewer, journal):
        Membership.objects.create(user=reviewer, journal=journal)
        return User.objects.get(pk=reviewer.pk)

    def test_membership_opens_the_journal_and_keeps_reviews(self, client, member, journal, sent_review):
        client.force_login(member)
        url = reverse("journal_dashboard", kwargs={"slug": journal.slug})
        assert client.get(url).status_code == 200
        assert sent_review.article.title in client.get(MY_REVIEWS).content.decode()

    def test_profile_linked_in_emails_shows_open_reviews(self, client, member, sent_review):
        client.force_login(member)
        page = client.get(reverse("accounts:profile")).content.decode()
        assert _url(sent_review) in page

    def test_dashboard_lists_my_review(self, client, member, journal, sent_review):
        client.force_login(member)
        ReviewRequest.objects.filter(pk=sent_review.pk).update(
            deadline=timezone.localdate() - datetime.timedelta(days=2)
        )
        response = client.get(reverse("journal_dashboard", kwargs={"slug": journal.slug}))
        page = response.content.decode()
        assert _url(sent_review) in page
        assert "Votre relecture est attendue" in page
        # Pas de relance à s'envoyer à soi-même.
        assert "n'a pas rendu sa relecture" not in page
        assert response.context["task_count"] == len(response.context["tasks"]) + 1

    def test_dashboard_ignores_reviews_of_others_and_done_ones(self, client, user, membership, member, journal, received_review):
        url = reverse("journal_dashboard", kwargs={"slug": journal.slug})
        for account in (user, member):
            client.force_login(account)
            assert client.get(url).context["my_reviews"] == []

    def test_dashboard_of_another_journal(self, client, member, sent_review):
        """Une autre revue du membre a déjà son tableau de bord ; sinon la relecture apparaît ici."""
        other = Journal.objects.create(name="Autre revue")
        Issue.objects.create(journal=other, number="9", thematic_title="T", editor_name="E")
        Membership.objects.create(user=member, journal=other)
        client.force_login(member)
        url = reverse("journal_dashboard", kwargs={"slug": other.slug})
        assert client.get(url).context["my_reviews"] == []
        Membership.objects.filter(user=member).exclude(journal=other).delete()
        assert client.get(url).context["my_reviews"] == [sent_review]

    def test_old_portal_address_leads_to_my_reviews(self, client, member):
        client.force_login(member)
        assert client.get(DASHBOARD)["Location"] == MY_REVIEWS

    def test_submission_returns_to_my_reviews(self, client, member, sent_review):
        client.force_login(member)
        page = client.get(_url(sent_review)).content.decode()
        assert page.count(f'href="{MY_REVIEWS}"') == 3  # menu, retour, annuler
        response = client.post(
            _url(sent_review), {"received_file": _pdf(), "verdict": "favorable"}, follow=True
        )
        assert response.request["PATH_INFO"] == MY_REVIEWS
        assert "Votre relecture a bien été déposée" in response.content.decode()

    def test_migration_frees_members_only(self, member, journal):
        User.objects.filter(pk=member.pk).update(is_reviewer=True)
        other = User.objects.create_user(
            email="seul@example.com", first_name="A", last_name="B", password="x", is_reviewer=True
        )
        module = importlib.import_module(
            "apps.journals.migrations.0011_members_are_not_limited_reviewers"
        )
        module.open_journals_to_members(django_apps, None)
        member.refresh_from_db()
        other.refresh_from_db()
        assert (member.is_reviewer, other.is_reviewer) == (False, True)


@pytest.mark.django_db
class TestSubmissionPage:
    def test_abstract_guidelines_and_article(self, client, reviewer, sent_review, journal):
        Article.objects.filter(pk=sent_review.article_id).update(abstract="Un résumé <b>")
        Journal.objects.filter(pk=journal.pk).update(reviewer_guidelines="Deux pages au plus.")
        client.force_login(reviewer)
        page = client.get(_url(sent_review)).content.decode()
        assert "Un résumé &lt;b&gt;" in page
        assert "Deux pages au plus." in page
        assert _download_url(sent_review) in page

    def test_guidelines_stay_out_of_emails(self, sent_review, journal):
        Journal.objects.filter(pk=journal.pk).update(reviewer_guidelines="Deux pages au plus.")
        review = ReviewRequest.objects.get(pk=sent_review.pk)
        assert send_review_assigned(review)
        assert "Deux pages" not in mail.outbox[-1].body

    def test_own_file(self, client, reviewer, received_review):
        url = reverse("accounts:reviewer_own_file", kwargs={"pk": received_review.pk})
        client.force_login(reviewer)
        assert url in client.get(_url(received_review)).content.decode()
        assert url in client.get(DASHBOARD).content.decode()
        assert b"".join(client.get(url).streaming_content) == b"v1"

    def test_file_of_someone_else(self, client, user, received_review):
        client.force_login(user)
        url = reverse("accounts:reviewer_own_file", kwargs={"pk": received_review.pk})
        assert client.get(url).status_code == 404


@pytest.mark.django_db
class TestReviewerProfile:
    def test_opens_without_journals(self, client, reviewer):
        client.force_login(reviewer)
        response = client.get(reverse("accounts:profile"))
        assert response.status_code == 200
        assert "Mes revues" not in response.content.decode()

    def test_chosen_password_change_stays_on_profile(self, client, reviewer):
        client.force_login(reviewer)
        response = client.post(reverse("accounts:profile_password"), {
            "current_password": "testpass123",
            "new_password": "Nouveau-mdp-42", "new_password_confirm": "Nouveau-mdp-42",
        })
        assert response["Location"] == reverse("accounts:profile") + "?pw=ok"

    def test_new_address_also_updates_contacts(self, client, reviewer, contact):
        client.force_login(reviewer)
        token = make_email_change_token(reviewer, "nouvelle@example.com")
        client.post(
            reverse("accounts:email_change", kwargs={"token": token}), {"password": "testpass123"}
        )
        contact.refresh_from_db()
        assert contact.email == "nouvelle@example.com"
