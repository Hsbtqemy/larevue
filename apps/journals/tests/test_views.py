from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.articles.models import Article
from apps.issues.models import Issue
from apps.journals.models import Journal, Membership

# ------------------------------------------------------------------ #
# HomeView                                                            #
# ------------------------------------------------------------------ #


@pytest.mark.django_db
class TestHomeView:
    def test_visitor_sees_public_page(self, client):
        response = client.get(reverse("home"))
        assert response.status_code == 200
        assert "Demander un accès" in response.content.decode()

    def test_zero_journals_shows_empty_message(self, client, user):
        client.force_login(user)
        response = client.get(reverse("home"))
        assert response.status_code == 200
        assert "aucune revue" in response.content.decode().lower()

    def test_one_journal_redirects_to_dashboard(self, client, user, membership):
        client.force_login(user)
        response = client.get(reverse("home"))
        assert response.status_code == 302
        assert response["Location"] == reverse(
            "journal_dashboard", kwargs={"slug": membership.journal.slug}
        )

    def test_multiple_journals_shows_list(self, client, user, membership, db):
        second_journal = Journal.objects.create(name="Deuxième revue", slug="deuxieme-revue")
        Membership.objects.create(user=user, journal=second_journal)
        client.force_login(user)
        response = client.get(reverse("home"))
        assert response.status_code == 200
        content = response.content.decode()
        assert membership.journal.name in content
        assert second_journal.name in content

    def test_journals_grouped_by_kind(self, client, user, membership, db):
        project = Journal.objects.create(name="Mon projet", kind=Journal.Kind.STANDALONE)
        Membership.objects.create(user=user, journal=project)
        client.force_login(user)
        response = client.get(reverse("home"))
        groups = dict(response.context["journal_groups"])
        assert groups["Mes revues"] == [membership.journal]
        assert groups["Mes projets"] == [project]

    def test_standalone_project_shows_status_badge(self, client, user, membership, db):
        project = Journal.objects.create(name="Mon projet", kind=Journal.Kind.STANDALONE)
        Issue.objects.create(
            journal=project, number="1", thematic_title="Mon livre", editor_name="Moi",
        )
        Membership.objects.create(user=user, journal=project)
        client.force_login(user)
        response = client.get(reverse("home"))
        content = response.content.decode()
        assert Issue.State.UNDER_REVIEW.label in content

    def test_finished_project_shows_its_state(self, client, user, membership):
        project = Journal.objects.create(name="Mon projet", kind=Journal.Kind.STANDALONE)
        Issue.objects.create(
            journal=project, number="1", thematic_title="Mon livre", editor_name="Moi",
            state=Issue.State.PUBLISHED,
        )
        Membership.objects.create(user=user, journal=project)
        client.force_login(user)
        content = client.get(reverse("home")).content.decode()
        assert Issue.State.PUBLISHED.label in content

    def test_journal_shows_running_issues_and_lateness(self, client, user, membership, issue):
        other = Journal.objects.create(name="Autre revue")
        Membership.objects.create(user=user, journal=other)
        Issue.objects.filter(pk=issue.pk).update(
            state=Issue.State.IN_REVIEW,
            deadline_reviews=timezone.localdate() - timedelta(days=3),
        )
        Article.objects.create(issue=issue, title="Un article")
        client.force_login(user)
        content = client.get(reverse("home")).content.decode()
        assert "1 numéro en cours" in content
        assert "Aucun numéro en cours" in content
        assert "1 retard" in content
        assert "swatch" not in content


# ------------------------------------------------------------------ #
# PersonalProjectCreateView                                           #
# ------------------------------------------------------------------ #


@pytest.mark.django_db
class TestPersonalProjectCreateView:
    def test_unauthenticated_redirects_to_login(self, client):
        response = client.get(reverse("personal_project_create"))
        assert response.status_code == 302
        assert "/accounts/" in response["Location"]

    def test_get_renders_form(self, client, user):
        client.force_login(user)
        response = client.get(reverse("personal_project_create"))
        assert response.status_code == 200

    def test_valid_post_creates_journal_issue_and_membership(self, client, user):
        client.force_login(user)
        response = client.post(
            reverse("personal_project_create"),
            {"name": "Actes du colloque 2026", "description": "Textes réunis pour l'événement."},
        )

        journal = Journal.objects.get(name="Actes du colloque 2026")
        assert journal.kind == Journal.Kind.STANDALONE
        assert response.status_code == 302
        assert response["Location"] == reverse("journal_dashboard", kwargs={"slug": journal.slug})

        issue = Issue.objects.get(journal=journal)
        assert issue.thematic_title == "Actes du colloque 2026"
        assert issue.number == "1"
        assert issue.editor_name == user.get_full_name()

        assert Membership.objects.filter(user=user, journal=journal).exists()

    def test_duplicate_name_shows_form_error_without_creating(self, client, user, journal):
        client.force_login(user)
        response = client.post(
            reverse("personal_project_create"),
            {"name": journal.name, "description": ""},
        )
        assert response.status_code == 200
        assert "déjà" in response.content.decode()
        assert Journal.objects.filter(name=journal.name).count() == 1

    def test_missing_name_shows_form_error_without_creating(self, client, user):
        client.force_login(user)
        count_before = Journal.objects.count()
        response = client.post(reverse("personal_project_create"), {"name": "", "description": ""})
        assert response.status_code == 200
        assert Journal.objects.count() == count_before


# ------------------------------------------------------------------ #
# JournalDashboardView                                                #
# ------------------------------------------------------------------ #


@pytest.mark.django_db
class TestJournalDashboardView:
    def test_unauthenticated_redirects_to_login(self, client, journal):
        response = client.get(reverse("journal_dashboard", kwargs={"slug": journal.slug}))
        assert response.status_code == 302
        assert "/accounts/" in response["Location"]

    def test_member_can_access(self, client, user, membership):
        client.force_login(user)
        response = client.get(
            reverse("journal_dashboard", kwargs={"slug": membership.journal.slug})
        )
        assert response.status_code == 200
        assert membership.journal.name in response.content.decode()

    def test_non_member_gets_403(self, client, db):
        from apps.accounts.models import User

        other_user = User.objects.create_user(email="other@example.com", password="pass")
        other_journal = Journal.objects.create(name="Autre revue", slug="autre-revue")
        Membership.objects.create(user=other_user, journal=other_journal)

        intruder = User.objects.create_user(email="intrus@example.com", password="pass")
        client.force_login(intruder)
        response = client.get(
            reverse("journal_dashboard", kwargs={"slug": other_journal.slug})
        )
        assert response.status_code == 403

    def test_nonexistent_slug_returns_404(self, client, user):
        client.force_login(user)
        response = client.get(reverse("journal_dashboard", kwargs={"slug": "nexiste-pas"}))
        assert response.status_code == 404

    def test_active_issues_shown(self, client, user, membership, issue):
        client.force_login(user)
        response = client.get(
            reverse("journal_dashboard", kwargs={"slug": membership.journal.slug})
        )
        assert issue.thematic_title in response.content.decode()

    def test_published_issue_not_shown(self, client, user, membership, issue):
        # Bypass FSM protection for test setup
        from apps.issues.models import Issue as IssueModel

        IssueModel.objects.filter(pk=issue.pk).update(state=IssueModel.State.PUBLISHED)
        client.force_login(user)
        response = client.get(
            reverse("journal_dashboard", kwargs={"slug": membership.journal.slug})
        )
        assert issue.thematic_title not in response.content.decode()

    def test_issue_cards_link_to_detail_no_delete_trigger(self, client, user, membership, issue):
        client.force_login(user)
        response = client.get(
            reverse("journal_dashboard", kwargs={"slug": membership.journal.slug})
        )
        content = response.content.decode()
        expected_url = reverse(
            "issues:detail",
            kwargs={"slug": membership.journal.slug, "issue_id": issue.pk},
        )
        assert f'href="{expected_url}"' in content
        assert "confirmDelete" not in content
        assert "openModal()" not in content


# ------------------------------------------------------------------ #
# JournalDashboardView — contexte enrichi                             #
# ------------------------------------------------------------------ #


@pytest.mark.django_db
class TestDashboardContext:
    def test_upcoming_deadline_publication_date(self, client, user, membership, issue):
        import datetime

        from apps.issues.models import Issue as IssueModel

        future_date = datetime.date.today() + datetime.timedelta(days=30)
        IssueModel.objects.filter(pk=issue.pk).update(planned_publication_date=future_date)

        client.force_login(user)
        response = client.get(
            reverse("journal_calendar", kwargs={"slug": membership.journal.slug})
        )
        deadlines = response.context["upcoming_deadlines"]
        assert [(d.who, d.date) for d in deadlines] == [("Parution prévue", future_date)]

    def test_other_journal_issues_not_in_context(self, client, db):
        from apps.accounts.models import User
        from apps.issues.models import Issue as IssueModel
        from apps.journals.models import Journal, Membership

        user1 = User.objects.create_user(email="u1@test.com", password="pass")
        journal1 = Journal.objects.create(name="Revue 1", slug="revue-1")
        journal2 = Journal.objects.create(name="Revue 2", slug="revue-2")
        Membership.objects.create(user=user1, journal=journal1)

        IssueModel.objects.create(
            journal=journal2,
            number="99",
            thematic_title="Numéro de l'autre revue",
            editor_name="Editor",
        )

        client.force_login(user1)
        response = client.get(
            reverse("journal_dashboard", kwargs={"slug": journal1.slug})
        )
        active_issues = response.context["running_issues"] + response.context["projects"]
        assert all(i.journal_id == journal1.pk for i in active_issues)

    def test_active_issues_sorted_by_planned_date_asc_nulls_last(self, client, user, membership):
        import datetime

        from apps.issues.models import Issue as IssueModel

        journal = membership.journal
        today = datetime.date.today()

        near  = IssueModel.objects.create(journal=journal, number="10", thematic_title="Proche",   editor_name="E", planned_publication_date=today + datetime.timedelta(days=30))
        far   = IssueModel.objects.create(journal=journal, number="11", thematic_title="Lointain", editor_name="E", planned_publication_date=today + datetime.timedelta(days=365))
        null  = IssueModel.objects.create(journal=journal, number="12", thematic_title="Sans date", editor_name="E", planned_publication_date=None)

        # Ensure all three are in ACTIVE_STATES (default state is UNDER_REVIEW)
        assert near.state in IssueModel.ACTIVE_STATES
        assert far.state  in IssueModel.ACTIVE_STATES
        assert null.state in IssueModel.ACTIVE_STATES

        client.force_login(user)
        response = client.get(
            reverse("journal_dashboard", kwargs={"slug": journal.slug})
        )
        issues = response.context["running_issues"] + response.context["projects"]
        ids = [i.pk for i in issues]
        assert ids == [near.pk, far.pk, null.pk], f"Expected [near, far, null], got {ids}"

    def test_archived_issues_excluded_from_active_issues(self, client, user, membership):

        from apps.issues.models import Issue as IssueModel

        journal = membership.journal

        active  = IssueModel.objects.create(journal=journal, number="20", thematic_title="Actif",    editor_name="E")
        IssueModel.objects.filter(pk=active.pk).update(state=IssueModel.State.IN_REVIEW)

        for state in (IssueModel.State.PUBLISHED, IssueModel.State.REFUSED):
            IssueModel.objects.create(
                journal=journal,
                number=f"2{state.value[:1]}",
                thematic_title=f"Archivé {state}",
                editor_name="E",
                state=state,
            )

        client.force_login(user)
        response = client.get(
            reverse("journal_dashboard", kwargs={"slug": journal.slug})
        )
        active_issues = response.context["running_issues"] + response.context["projects"]
        states = {i.state for i in active_issues}
        assert IssueModel.State.PUBLISHED not in states
        assert IssueModel.State.REFUSED   not in states
        assert active.pk in [i.pk for i in active_issues]
