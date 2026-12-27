import csv

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.accounts.views import reviews_to_do
from apps.core.conflicts import CONFLICT_MESSAGE, fingerprint, has_conflict
from apps.core.display import DEADLINE_LABELS, DEADLINE_TYPES
from apps.core.mixins import JournalMemberRequiredMixin
from apps.core.utils import csv_text, file_response, guidelines_response, html_or_pdf_response
from apps.issues.models import Issue
from apps.issues.palette import assign_colors
from apps.issues.progress import STATE_DEADLINE, Waiting, days_past, issue_url, review_waiting
from apps.journals.forms import JournalDocumentForm, JournalEditForm, PersonalProjectCreateForm
from apps.journals.logo import prepare_logo
from apps.journals.models import Journal, JournalDocument, Membership
from apps.journals.todo import build_home
from apps.public.views import landing
from apps.reviews.models import ReviewRequest


def _build_calendar_events(journal, active_issues=None):
    if active_issues is None:
        active_issues = list(journal.issues.filter(state__in=Issue.ACTIVE_STATES))

    assign_colors(journal, active_issues)
    colors = {issue.pk: issue.color for issue in active_issues}
    events = []
    for issue in active_issues:
        url = issue_url(issue, journal.slug)
        for field, evt_type in DEADLINE_TYPES.items():
            d = getattr(issue, field)
            if d:
                events.append({
                    "date": d.isoformat(),
                    "type": evt_type,
                    "color": issue.color,
                    "label": f"{DEADLINE_LABELS[field]}, numéro {issue.number}",
                    "url": url,
                })

    for rr in (
        ReviewRequest.objects
        .filter(
                state=ReviewRequest.State.SENT,
                locked_at__isnull=True,
                article__issue__in=active_issues,
                article__deleted_at__isnull=True,
            )
        .select_related("article__issue")
    ):
        url = issue_url(rr.article.issue, journal.slug)
        events.append({
            "date": rr.deadline.isoformat(),
            "type": "review_request",
            "color": colors[rr.article.issue_id],
            "label": f"Relecture de {rr.reviewer_name_snapshot}, numéro {rr.article.issue.number}",
            "url": url,
        })

    return events


def _get_journal_document_or_404(request, doc_id):
    try:
        return JournalDocument.objects.get(pk=doc_id, journal=request.journal)
    except JournalDocument.DoesNotExist:
        raise Http404


class HomeView(TemplateView):
    """Page publique pour les visiteurs, choix de la revue une fois connecté."""

    template_name = "home.html"

    def _get_journals(self):
        if not hasattr(self, "_journals"):
            self._journals = [
                m.journal
                for m in self.request.user.memberships.select_related("journal")
                .prefetch_related("journal__issues")
                .order_by("journal__name")
            ]
        return self._journals

    def get(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return landing(request)
        journals = self._get_journals()
        if len(journals) == 1:
            return redirect("journal_dashboard", slug=journals[0].slug)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        journals = self._get_journals()
        ctx["journals"] = journals
        for journal in journals:
            journal.board = build_home(journal)
        periodicals, standalones = Journal.split_by_kind(journals)
        ctx["journal_groups"] = [
            (label, group)
            for label, group in (
                ("Mes revues", periodicals),
                ("Mes projets", standalones),
            )
            if group
        ]
        return ctx


class PersonalProjectCreateView(LoginRequiredMixin, View):
    """Création en libre-service d'un projet ponctuel (livre, actes de colloque).

    Contrairement à JournalCreateView (administration, superuser-only), tout
    utilisateur connecté peut créer son propre projet ici. Crée une Journal
    (kind=STANDALONE) + son unique Issue + la Membership du créateur en une
    transaction, sur le même principe que JournalCreateView.
    """

    template_name = "journals/create_personal_project.html"

    def get(self, request):
        return render(request, self.template_name, {"form": PersonalProjectCreateForm()})

    def post(self, request):
        form = PersonalProjectCreateForm(request.POST)
        if not form.is_valid():
            return render(request, self.template_name, {"form": form})

        journal = form.save(commit=False)
        journal.kind = Journal.Kind.STANDALONE
        try:
            with transaction.atomic():
                journal.save()
                Issue.objects.create(
                    journal=journal,
                    number="1",
                    thematic_title=journal.name,
                    editor_name=request.user.get_full_name() or request.user.email,
                )
                Membership.objects.create(user=request.user, journal=journal)
        except IntegrityError:
            form.add_error("name", "Ce nom est déjà utilisé, choisissez-en un autre.")
            return render(request, self.template_name, {"form": form})

        messages.success(request, "Votre projet a été créé.")
        return redirect("journal_dashboard", slug=journal.slug)


class JournalDashboardView(JournalMemberRequiredMixin, TemplateView):
    """Tableau de bord d'une revue : numéros en cours et choses à faire."""

    template_name = "journals/home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        journal = self.request.journal
        ctx.update({
            "journal": journal,
            **build_home(journal, reviews_to_do(self.request.user, journal)),
        })
        if not ctx["running_issues"]:
            ctx.update({
                "has_past_issues": journal.issues.exists(),
                "has_team": journal.memberships.count() > 1,
                "has_contacts": journal.contacts.exists(),
            })
        return ctx


class JournalCalendarView(JournalMemberRequiredMixin, TemplateView):
    """Relectures en cours, prochaines échéances et calendrier."""

    template_name = "journals/calendar.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        journal = self.request.journal
        today = timezone.localdate()
        active_issues = list(journal.issues.filter(state__in=Issue.ACTIVE_STATES))
        sent_reviews = list(
            ReviewRequest.objects
            .filter(
                state=ReviewRequest.State.SENT,
                locked_at__isnull=True,
                article__issue__in=active_issues,
                article__deleted_at__isnull=True,
            )
            .select_related("article", "article__issue", "reviewer")
            .order_by("deadline")
        )

        # Une relecture en retard reste en tête de liste : on peut la relancer d'ici.
        upcoming = [review_waiting(review, journal.slug, today) for review in sent_reviews]
        # De même pour la date de l'étape en cours.
        for issue in active_issues:
            for field, label in DEADLINE_LABELS.items():
                date = getattr(issue, field, None)
                is_late = field == STATE_DEADLINE.get(issue.state) and bool(days_past(date, today))
                if date and (date >= today or is_late):
                    url = issue_url(issue, journal.slug)
                    upcoming.append(Waiting(label, "", url, date, is_late, issue=issue))
        upcoming.sort(key=lambda item: item.date)
        assign_colors(journal, [item.issue for item in upcoming])

        ctx.update({
            "journal": journal,
            "upcoming_deadlines": upcoming[:12],
            "calendar_events": _build_calendar_events(journal, active_issues),
            "today_iso": today.isoformat(),
        })
        return ctx


def _archived_issues_qs(journal, state_filter=None):
    qs = (
        journal.issues
        .filter(state__in=Issue.ARCHIVED_STATES)
        .annotate(
            article_count=Count(
                "articles", filter=Q(articles__deleted_at__isnull=True), distinct=True
            ),
            reviews_received_count=Count(
                "articles__review_requests",
                filter=Q(
                    articles__deleted_at__isnull=True,
                    articles__review_requests__deleted_at__isnull=True,
                    articles__review_requests__state="received",
                ),
                distinct=True,
            ),
        )
        .order_by(F("published_at").desc(nulls_last=True), F("refused_at").desc(nulls_last=True))
    )
    if state_filter in (Issue.State.PUBLISHED, Issue.State.REFUSED):
        qs = qs.filter(state=state_filter)
    return qs


class JournalArchivesView(JournalMemberRequiredMixin, TemplateView):
    template_name = "journals/archives.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        journal = self.request.journal

        archived_issues = list(_archived_issues_qs(journal))
        assign_colors(journal, archived_issues)

        years_data: dict[int, list] = {}
        for issue in archived_issues:
            year = issue.archive_date.year if issue.archive_date else 0
            years_data.setdefault(year, []).append(issue)

        ctx.update({
            "journal": journal,
            "years_groups": [
                (year, years_data[year])
                for year in sorted(years_data.keys(), reverse=True)
            ],
            "total_count": len(archived_issues),
            "export_url": reverse("journal_archives_export", kwargs={"slug": journal.slug}),
        })
        return ctx


class JournalArchivesExportView(JournalMemberRequiredMixin, View):
    def get(self, request, **kwargs):
        journal = request.journal
        state_filter = request.GET.get("state", "")
        issues = list(_archived_issues_qs(journal, state_filter=state_filter))

        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response.write("\ufeff")  # Excel reconnaît ainsi les accents.
        slug = journal.slug
        state_suffix = f"_{state_filter}" if state_filter in (Issue.State.PUBLISHED, Issue.State.REFUSED) else ""
        response["Content-Disposition"] = f'attachment; filename="archives_{slug}{state_suffix}.csv"'

        writer = csv.writer(response)
        writer.writerow([
            "Numéro", "Titre thématique", "Responsable éditorial·e",
            "État", "Articles", "Relectures reçues", "Date archivage",
        ])
        state_labels = dict(Issue.State.choices)
        for issue in issues:
            writer.writerow([
                csv_text(issue.number),
                csv_text(issue.thematic_title),
                csv_text(issue.editor_name),
                state_labels.get(issue.state, issue.state),
                issue.article_count,
                issue.reviews_received_count,
                issue.archive_date.strftime("%d/%m/%Y") if issue.archive_date else "",
            ])
        return response


class JournalBilanReportView(JournalMemberRequiredMixin, View):
    def get(self, request, **kwargs):
        journal = request.journal
        try:
            year = int(request.GET.get("year", 0))
        except (ValueError, TypeError):
            year = 0
        if not year:
            raise Http404

        issues = list(
            _archived_issues_qs(journal).filter(
                Q(published_at__year=year) | Q(refused_at__year=year)
            )
        )

        ctx = {
            "journal": journal,
            "year": year,
            "issues": issues,
            "total_issues": len(issues),
            "published_count": sum(1 for i in issues if i.state == Issue.State.PUBLISHED),
            "refused_count": sum(1 for i in issues if i.state == Issue.State.REFUSED),
            "total_articles": sum(i.article_count for i in issues),
            "total_reviews_received": sum(i.reviews_received_count for i in issues),
            "generated_at": timezone.now(),
        }
        html = render_to_string("journals/bilan.html", ctx, request=request)
        return html_or_pdf_response(html, filename=f"bilan_{journal.slug}_{year}.pdf")


class JournalDocumentCreateView(JournalMemberRequiredMixin, View):
    def post(self, request, **kwargs):
        form = JournalDocumentForm(request.POST, request.FILES)
        if form.is_valid():
            doc = form.save(commit=False)
            doc.journal = request.journal
            doc.uploaded_by = request.user
            doc.save()
        else:
            error_text = " ".join(msg for errors in form.errors.values() for msg in errors)
            messages.error(request, f"Impossible d'ajouter le document : {error_text}")
        return redirect(reverse("journal_edit", kwargs={"slug": request.journal.slug}))


class JournalDocumentDeleteView(JournalMemberRequiredMixin, View):
    def post(self, request, doc_id, **kwargs):
        doc = _get_journal_document_or_404(request, doc_id)
        doc.delete()
        return redirect(reverse("journal_edit", kwargs={"slug": request.journal.slug}))


class JournalDocumentDownloadView(JournalMemberRequiredMixin, View):
    def get(self, request, doc_id, **kwargs):
        doc = _get_journal_document_or_404(request, doc_id)
        if not doc.file:
            raise Http404
        return file_response(doc.file)


class JournalGuidelinesFileView(JournalMemberRequiredMixin, View):
    def get(self, request, **kwargs):
        return guidelines_response(request.journal)


class JournalLogoView(JournalMemberRequiredMixin, View):
    def post(self, request, **kwargs):
        file = request.FILES.get("logo")
        if not file:
            return JsonResponse({"error": "Aucun fichier reçu."}, status=400)
        try:
            request.journal.logo = prepare_logo(file)
        except ValidationError as e:
            return JsonResponse({"error": " ".join(e.messages)}, status=400)
        request.journal.save(update_fields=["logo"])
        return JsonResponse({"url": request.journal.logo.url})

    def patch(self, request, **kwargs):
        request.journal.logo = None
        request.journal.save(update_fields=["logo"])
        return JsonResponse({"url": None})


class JournalEditView(JournalMemberRequiredMixin, View):
    template_name = "journals/edit.html"

    def _context(self, form, seen):
        journal = self.request.journal
        _kw = {"slug": journal.slug}
        documents = list(journal.documents.select_related("uploaded_by"))
        for doc in documents:
            doc.download_url = reverse("journal_document_download", kwargs={**_kw, "doc_id": doc.pk})
            doc.delete_url = reverse("journal_document_delete", kwargs={**_kw, "doc_id": doc.pk})
        return {
            "journal": journal,
            "form": form,
            "seen": seen,
            "documents": documents,
            "doc_create_url": reverse("journal_document_create", kwargs=_kw),
            "doc_section_title": "Documents de la revue",
            "doc_add_modal_title": "Déposer un document",
            "is_editable": True,
            "user_journal_count": self.request.user.memberships.count(),
        }

    def get(self, request, **kwargs):
        form = JournalEditForm(instance=request.journal)
        seen = fingerprint(request.journal, JournalEditForm.Meta.fields)
        return render(request, self.template_name, self._context(form, seen))

    def post(self, request, **kwargs):
        seen = request.POST.get("seen", "")
        stale = has_conflict(request, request.journal, JournalEditForm.Meta.fields)
        form = JournalEditForm(request.POST, request.FILES, instance=request.journal)
        if stale:
            form.add_error(None, CONFLICT_MESSAGE)
        if form.is_valid():
            form.save()
            return redirect(reverse("journal_edit", kwargs={"slug": request.journal.slug}))
        return render(request, self.template_name, self._context(form, seen))
