import json
from collections import Counter

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import F, Prefetch
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import redirect
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.articles.models import Article, InternalNote
from apps.core.conflicts import CONFLICT_MESSAGE, fingerprint, has_conflict
from apps.core.display import DEADLINE_LABELS
from apps.core.models import DELETED_DAYS
from apps.core.mixins import JournalMemberRequiredMixin, JournalOwnedObjectMixin
from apps.core.utils import actor_name, create_audit_note, file_response, html_or_pdf_response
from apps.core.views import (
    JournalOwnedCreateView,
    JournalOwnedPatchView,
    JournalOwnedTransitionView,
    compute_transitions,
)
from apps.issues.export import build_zip, issue_file_stem, issue_files
from apps.issues.forms import FinalPdfForm, IssueCreateForm, IssueDocumentForm, IssueEditForm
from apps.issues.models import Issue, IssueDocument, Section
from apps.issues.palette import assign_colors
from apps.issues.progress import (
    STATE_DEADLINE,
    article_icon,
    article_outlook,
    article_overdue,
    article_readers,
    article_tasks,
    articles_with_reviews,
    blocking_articles,
    blocking_sentence,
    days_past,
    issue_steps,
    latest_version,
    state_words,
)
from apps.journals.models import Journal
from apps.reviews.models import ReviewRequest
from apps.reviews.visibility import articles_with_hidden_reviews, mark_hidden_reviews


def _check_has_articles(issue):
    if issue.articles.count() == 0:
        return False, "Le numéro doit contenir au moins un article."
    return True, ""


_ISSUE_TRANSITIONS = {
    # ── Flux normal ───────────────────────────────────────────────────
    "accept": {
        "label": "Accepter le projet",
        "description": "Le numéro attend ensuite ses articles.",
        "audit_verb": "a accepté le projet",
        "ui_group": "primary",
        "ui_variant": "primary",
    },
    "refuse": {
        "label": "Refuser le projet",
        "description": "Le projet passe dans les archives. C'est définitif.",
        "audit_verb": "a refusé le projet",
        "ui_group": "primary",
        "ui_variant": "danger-ghost",
    },
    "send_to_reviewers": {
        "label": "Passer en relecture",
        "force_label": "Passer quand même",
        "description": "Vous pourrez revenir à l'attente des articles.",
        "audit_verb": "a envoyé le numéro aux relecteurs",
        "precondition": _check_has_articles,
        "ui_group": "primary",
        "ui_variant": "primary",
    },
    "reviews_received_return_to_authors": {
        "label": "Passer à l'étape des V2",
        "force_label": "Passer quand même",
        "description": "Les auteurs reprennent leurs textes. Vous pourrez revenir aux relectures.",
        "audit_verb": "a renvoyé le numéro aux auteurs pour révision",
        "ui_group": "primary",
        "ui_variant": "primary",
    },
    "v2_received_final_check": {
        "label": "Passer à la vérification finale",
        "force_label": "Passer quand même",
        "description": "Vous pourrez revenir à l'étape des V2.",
        "audit_verb": "a lancé la vérification finale",
        "ui_group": "primary",
        "ui_variant": "primary",
    },
    "send_to_publisher": {
        "label": "Envoyer à l'éditeur",
        "force_label": "Envoyer quand même",
        "description": "Edito n'envoie aucun e-mail à l'éditeur. Vous pourrez revenir à la vérification finale.",
        "audit_verb": "a envoyé le numéro à l'éditeur",
        "precondition": _check_has_articles,
        "ui_group": "primary",
        "ui_variant": "primary",
    },
    "mark_as_published": {
        "label": "Marquer comme publié",
        "force_label": "Publier quand même",
        "description": "Le numéro passe dans les archives et ne se modifie plus. Vous pourrez le dépublier.",
        "audit_verb": "a marqué le numéro comme publié",
        "ui_group": "primary",
        "ui_variant": "primary",
    },
    # ── Rollbacks ─────────────────────────────────────────────────────
    "reopen_for_review": {
        "label": "Revenir à l'évaluation",
        "description": "Le numéro repasse en évaluation.",
        "audit_verb": "a remis le numéro en évaluation",
        "ui_group": "advanced",
        "ui_variant": "ghost",
    },
    "recall_reviewers": {
        "label": "Revenir à l'attente des articles",
        "description": "Le numéro attend de nouveau ses articles.",
        "audit_verb": "a annulé l'envoi aux relecteurs",
        "ui_group": "advanced",
        "ui_variant": "ghost",
    },
    "recall_to_authors": {
        "label": "Revenir aux relectures",
        "description": "Le numéro attend de nouveau les relectures.",
        "audit_verb": "a annulé l'envoi aux auteurs",
        "ui_group": "advanced",
        "ui_variant": "ghost",
    },
    "reopen_revision": {
        "label": "Revenir à l'étape des V2",
        "description": "Le numéro attend de nouveau les V2.",
        "audit_verb": "a rouvert la phase de révision",
        "ui_group": "advanced",
        "ui_variant": "ghost",
    },
    "recall_final_check": {
        "label": "Revenir à la vérification finale",
        "description": "Le numéro repasse en vérification finale.",
        "audit_verb": "a rappelé le numéro de chez l'éditeur",
        "ui_group": "advanced",
        "ui_variant": "ghost",
    },
    "unpublish": {
        "label": "Dépublier",
        "description": "Le numéro repasse à l'état « Envoyé à l'éditeur ».",
        "audit_verb": "a dépublié le numéro",
        "ui_group": "advanced",
        "ui_variant": "danger-ghost",
    },
}


def _delete_message(count):
    if not count:
        text = "Le numéro sera supprimé."
    elif count == 1:
        text = "Son article, ses versions et ses relectures seront supprimés."
    else:
        text = f"Ses {count} articles, leurs versions et leurs relectures seront supprimés."
    return f"{text} Vous pourrez le restaurer pendant {DELETED_DAYS} jours, depuis la corbeille des réglages."


class IssueListView(JournalMemberRequiredMixin, TemplateView):
    """Les numéros en cours. Les numéros parus ou refusés sont dans les archives."""

    template_name = "issues/list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        journal = self.request.journal
        today = timezone.localdate()
        issues = list(
            journal.issues.filter(state__in=Issue.ACTIVE_STATES)
            .order_by(F("planned_publication_date").asc(nulls_last=True), "pk")
            .prefetch_related(Prefetch("articles", queryset=articles_with_reviews()))
        )
        assign_colors(journal, issues)
        for issue in issues:
            issue.words = state_words(issue)
            issue.sentence = blocking_sentence(issue, list(issue.articles.all()))
            deadline = STATE_DEADLINE.get(issue.state)
            issue.days_late = days_past(getattr(issue, deadline), today) if deadline else 0
        numbers = Counter(issue.number for issue in issues)

        ctx.update({
            "journal": journal,
            "active_issues": issues,
            "duplicate_numbers": {number for number, count in numbers.items() if count > 1},
        })
        return ctx


class IssueCreateView(JournalOwnedCreateView):
    form_class = IssueCreateForm
    template_name = "issues/create.html"

    def get_success_url(self, instance):
        return reverse(
            "issues:detail",
            kwargs={"slug": self.request.journal.slug, "issue_id": instance.pk},
        )


class IssueDetailView(JournalOwnedObjectMixin, JournalMemberRequiredMixin, TemplateView):
    model = Issue
    pk_url_kwarg = "issue_id"
    template_name = "issues/detail.html"

    def get(self, request, *args, **kwargs):
        self.object = self.get_object_or_404()
        return self.render_to_response(self.get_context_data())

    @staticmethod
    def _compute_transitions(issue):
        return compute_transitions(_ISSUE_TRANSITIONS, issue)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        issue = self.object
        journal = self.request.journal

        today = timezone.localdate()
        articles = list(articles_with_reviews().filter(issue=issue))
        hidden = articles_with_hidden_reviews(self.request.user, journal)
        for article in articles:
            article.reviews_hidden = article.pk in hidden
            article.outlook = article_outlook(article, issue, today)
            article.overdue = article_overdue(article, issue, today)
            article.icon = article_icon(article)
            article.latest = latest_version(article)
            article.tasks = article_tasks(article, issue, journal.slug, today)
            # Un relecteur nommé dans « À faire » n'est pas répété à côté.
            named = {
                review.reviewer_name_snapshot
                for task in article.tasks
                if (review := task.review or task.to_send)
            }
            article.readers = [r for r in article_readers(article, today) if r[0] not in named]
        assign_colors(journal, [issue])

        sections = list(issue.sections.all())
        _by_section = {}
        for a in articles:
            _by_section.setdefault(a.section_id, []).append(a)
        for s in sections:
            s.articles_list = _by_section.get(s.pk, [])
        ungrouped_articles = _by_section.get(None, [])

        member_names = [
            m.user.get_full_name() or m.user.email
            for m in journal.memberships.select_related("user").all()
        ]
        if issue.editor_name and issue.editor_name not in member_names:
            member_names = [issue.editor_name] + member_names

        is_editable = issue.state not in Issue.ARCHIVED_STATES
        transition_url = reverse(
            "issues:transition",
            kwargs={"slug": journal.slug, "issue_id": issue.pk},
        )

        _doc_kw = {"slug": journal.slug, "issue_id": issue.pk}
        documents = list(issue.documents.select_related("uploaded_by"))
        for doc in documents:
            doc.download_url = reverse(
                "issues:document_download", kwargs={**_doc_kw, "doc_id": doc.pk}
            )
            doc.delete_url = reverse(
                "issues:document_delete", kwargs={**_doc_kw, "doc_id": doc.pk}
            )

        _sec_kw = {"slug": journal.slug, "issue_id": issue.pk}
        for s in sections:
            s.patch_url = reverse("issues:section_patch", kwargs={**_sec_kw, "section_id": s.pk})
            s.delete_url = reverse("issues:section_delete", kwargs={**_sec_kw, "section_id": s.pk})

        ctx.update({
            "issue": issue,
            "journal": journal,
            "articles": articles,
            "sections": sections,
            "ungrouped_articles": ungrouped_articles,
            "task_count": sum(len(a.tasks) for a in articles),
            "section_create_url": reverse("issues:section_create", kwargs=_sec_kw) if is_editable else None,
            "section_reorder_url": reverse("issues:section_reorder", kwargs=_sec_kw) if is_editable else None,
            "documents": documents,
            "files": issue_files(issue, articles, sections),
            "doc_create_url": reverse("issues:document_create", kwargs=_doc_kw),
            "doc_section_title": "Documents du numéro",
            "doc_add_modal_title": "Déposer un document",
            "is_editable": is_editable,
            "can_change_pdf": issue.state in _FINAL_PDF_STATES,
            "transitions": self._compute_transitions(issue),
            "transition_url": transition_url,
            "member_names": member_names,
            "user_journal_count": self.request.user.memberships.count(),
            "steps": issue_steps(issue, articles, today),
            "sentence": blocking_sentence(issue, articles),
            "blocking": blocking_articles(issue, articles),
            "seen": fingerprint(issue, IssueEditForm.Meta.fields),
            "delete_word": journal.name if journal.kind == Journal.Kind.STANDALONE else issue.number,
            "delete_title": f"Supprimer le numéro {issue.number} ?",
            "delete_message": _delete_message(len(articles)),
            "number_conflict": issue.state in Issue.ACTIVE_STATES and journal.issues.filter(
                state__in=Issue.ACTIVE_STATES, number=issue.number
            ).exclude(pk=issue.pk).exists(),
        })
        return ctx


class IssuePatchView(JournalOwnedPatchView):
    model = Issue
    pk_url_kwarg = "issue_id"
    ALLOWED_FIELDS = {
        "number", "sort_order", "thematic_title", "editor_name", "planned_publication_date", "description",
        "deadline_articles", "deadline_reviews", "deadline_v2",
        "deadline_final_check", "deadline_sent_to_publisher",
    }
    AUDIT_FIELDS = ALLOWED_FIELDS
    FULL_CLEAN_EXCLUDE = ["state", "cover_image", "final_pdf"]

    def check_editable(self, obj):
        return _check_issue_archived(obj)

    def create_audit_note(self, obj, field_name, old_value, new_value, field_obj):
        InternalNote.objects.create(
            issue=obj,
            author=self.request.user,
            content=f"{field_obj.verbose_name} modifié·e : « {old_value} » → « {new_value} »",
            is_automatic=True,
        )


class IssueImageUploadView(JournalOwnedObjectMixin, JournalMemberRequiredMixin, View):
    model = Issue
    pk_url_kwarg = "issue_id"

    def post(self, request, issue_id, **kwargs):
        issue = self.get_object_or_404()
        guard = _check_issue_archived(issue)
        if guard:
            return guard

        file = request.FILES.get("cover_image")
        if not file:
            return JsonResponse({"error": "Aucun fichier reçu."}, status=400)

        try:
            forms.ImageField().clean(file)
        except ValidationError as e:
            return JsonResponse({"error": " ".join(e.messages)}, status=400)

        issue.cover_image = file
        try:
            issue.full_clean(exclude=["state", "final_pdf"])
            issue.save(update_fields=["cover_image"])
        except ValidationError as e:
            return JsonResponse({"error": " ".join(e.messages)}, status=400)

        return JsonResponse({"url": issue.cover_image.url})

    def patch(self, request, issue_id, **kwargs):
        issue = self.get_object_or_404()
        guard = _check_issue_archived(issue)
        if guard:
            return guard

        issue.cover_image = None
        issue.save(update_fields=["cover_image"])
        return JsonResponse({"ok": True})


class IssueEditView(JournalOwnedObjectMixin, JournalMemberRequiredMixin, View):
    model = Issue
    pk_url_kwarg = "issue_id"

    def post(self, request, issue_id, **kwargs):
        issue = self.get_object_or_404()
        guard = _check_issue_archived(issue)
        if guard:
            return guard

        if has_conflict(request, issue, IssueEditForm.Meta.fields):
            return JsonResponse({"error": CONFLICT_MESSAGE}, status=409)

        form = IssueEditForm(request.POST, instance=issue)
        if form.is_valid():
            form.save()
            url = reverse(
                "issues:detail",
                kwargs={"slug": request.journal.slug, "issue_id": issue_id},
            )
            return JsonResponse({"redirect_url": url})

        errors = {
            field: [str(e.message) for e in errs]
            for field, errs in form.errors.as_data().items()
        }
        return JsonResponse({"errors": errors}, status=400)


class IssueDeleteView(JournalOwnedObjectMixin, JournalMemberRequiredMixin, View):
    model = Issue
    pk_url_kwarg = "issue_id"

    def delete(self, request, issue_id, **kwargs):
        issue = self.get_object_or_404()
        guard = _check_issue_archived(issue)
        if guard:
            return guard
        issue.delete()
        url = reverse("journal_dashboard", kwargs={"slug": request.journal.slug})
        return JsonResponse({"redirect_url": url})


class IssueTransitionView(JournalOwnedTransitionView):
    model = Issue
    pk_url_kwarg = "issue_id"
    journal_field_path = "journal"
    TRANSITION_SPECS = _ISSUE_TRANSITIONS

    def create_audit_note(self, obj, user, message):
        create_audit_note(issue=obj, author=user, message=message)

    def get_success_url(self, obj):
        return reverse(
            "issues:detail",
            kwargs={"slug": self.request.journal.slug, "issue_id": obj.pk},
        )


def _get_document_or_404(request, issue_id, doc_id):
    try:
        return IssueDocument.objects.select_related("issue").get(
            pk=doc_id,
            issue_id=issue_id,
            issue__journal=request.journal,
        )
    except IssueDocument.DoesNotExist:
        raise Http404


def _check_issue_archived(issue):
    if issue.state in Issue.ARCHIVED_STATES:
        return JsonResponse({"error": "Ce numéro ne peut plus être modifié."}, status=403)
    return None


def _detail_redirect(request, issue_id):
    return redirect(
        reverse("issues:detail", kwargs={"slug": request.journal.slug, "issue_id": issue_id})
    )


# Le PDF revient de l'éditeur : on peut encore le déposer une fois le numéro publié.
_FINAL_PDF_STATES = frozenset({
    Issue.State.FINAL_CHECK, Issue.State.SENT_TO_PUBLISHER, Issue.State.PUBLISHED,
})


class IssueFinalPdfView(JournalOwnedObjectMixin, JournalMemberRequiredMixin, View):
    """Télécharger le PDF final (GET), le déposer ou le remplacer (POST)."""

    model = Issue
    pk_url_kwarg = "issue_id"

    def get(self, request, issue_id, **kwargs):
        issue = self.get_object_or_404()
        if not issue.final_pdf:
            raise Http404
        return file_response(issue.final_pdf, filename=f"{issue_file_stem(issue)}.pdf")

    def post(self, request, issue_id, **kwargs):
        issue = self.get_object_or_404()
        if issue.state not in _FINAL_PDF_STATES:
            messages.error(request, "Le PDF final se dépose à partir de la vérification finale.")
            return _detail_redirect(request, issue_id)

        form = FinalPdfForm(request.POST, request.FILES)
        if not form.is_valid():
            messages.error(request, " ".join(form.errors["final_pdf"]))
            return _detail_redirect(request, issue_id)

        # L'ancien fichier reste 30 jours sur le disque : purge_deleted l'effacera.
        old = issue.final_pdf.name
        issue.final_pdf = form.cleaned_data["final_pdf"]
        issue.save(update_fields=["final_pdf"])

        verb = "remplacé" if old else "déposé"
        create_audit_note(issue=issue, author=request.user, message=f"{actor_name(request.user)} a {verb} le PDF final")
        messages.success(request, f"Le PDF final est {verb}.")
        return _detail_redirect(request, issue_id)


class IssueFinalPdfDeleteView(JournalOwnedObjectMixin, JournalMemberRequiredMixin, View):
    model = Issue
    pk_url_kwarg = "issue_id"

    def post(self, request, issue_id, **kwargs):
        issue = self.get_object_or_404()
        if issue.final_pdf and issue.state in _FINAL_PDF_STATES:
            issue.final_pdf = None
            issue.save(update_fields=["final_pdf"])
            create_audit_note(issue=issue, author=request.user, message=f"{actor_name(request.user)} a supprimé le PDF final")
            messages.success(request, "Le PDF final est supprimé.")
        return _detail_redirect(request, issue_id)


class IssueDocumentCreateView(JournalOwnedObjectMixin, JournalMemberRequiredMixin, View):
    model = Issue
    pk_url_kwarg = "issue_id"

    def post(self, request, issue_id, **kwargs):
        issue = self.get_object_or_404()
        guard = _check_issue_archived(issue)
        if guard:
            return guard

        form = IssueDocumentForm(request.POST, request.FILES)
        if not form.is_valid():
            error_text = " ".join(msg for errors in form.errors.values() for msg in errors)
            messages.error(request, f"Impossible d'ajouter le document : {error_text}")
            return _detail_redirect(request, issue_id)

        doc = form.save(commit=False)
        doc.issue = issue
        doc.uploaded_by = request.user
        doc.save()

        create_audit_note(issue=issue, author=request.user, message=f"{actor_name(request.user)} a ajouté le document « {doc.name} »")
        return _detail_redirect(request, issue_id)


class IssueDocumentDeleteView(JournalMemberRequiredMixin, View):
    def post(self, request, issue_id, doc_id, **kwargs):
        doc = _get_document_or_404(request, issue_id, doc_id)
        guard = _check_issue_archived(doc.issue)
        if guard:
            return guard

        doc_name = doc.name
        issue = doc.issue
        doc.delete()

        create_audit_note(issue=issue, author=request.user, message=f"{actor_name(request.user)} a supprimé le document « {doc_name} »")
        return _detail_redirect(request, issue_id)


class IssueDocumentDownloadView(JournalMemberRequiredMixin, View):
    def get(self, request, issue_id, doc_id, **kwargs):
        doc = _get_document_or_404(request, issue_id, doc_id)
        if not doc.file:
            raise Http404
        return file_response(doc.file)


class IssueFilesView(JournalOwnedObjectMixin, JournalMemberRequiredMixin, View):
    """Les fichiers terminés du numéro, en ZIP."""

    model = Issue
    pk_url_kwarg = "issue_id"

    def get(self, request, issue_id, **kwargs):
        issue = self.get_object_or_404()
        articles = list(issue.articles.prefetch_related("versions"))
        files = issue_files(issue, articles, list(issue.sections.all()))
        if not files.entries:
            messages.error(request, "Aucun fichier terminé à exporter dans ce numéro.")
            return _detail_redirect(request, issue_id)
        stem = issue_file_stem(issue)
        return FileResponse(build_zip(files.entries, stem), as_attachment=True, filename=f"{stem}.zip")


def _build_report_context(request, issue, options):
    prefetch = ["review_requests"]
    if options["include_articles_detail"]:
        prefetch += ["versions", "review_requests__reviewer"]

    articles = list(
        issue.articles
        .select_related("section")
        .prefetch_related(*prefetch)
        .order_by("order", "created_at")
    )
    hidden = articles_with_hidden_reviews(request.user, request.journal)
    mark_hidden_reviews([r for a in articles for r in a.review_requests.all()], request.user, hidden)
    for a in articles:
        rrs = list(a.review_requests.all())
        a.reviews = rrs
        a.reviews_received = sum(1 for r in rrs if r.state == ReviewRequest.State.RECEIVED)
        a.reviews_total = len(rrs)
        if options["include_articles_detail"]:
            a.all_versions = list(a.versions.all())

    sections = list(issue.sections.all())
    _by_section = {}
    for a in articles:
        _by_section.setdefault(a.section_id, []).append(a)
    for s in sections:
        s.articles_list = _by_section.get(s.pk, [])
    ungrouped_articles = _by_section.get(None, [])

    issue_notes = (
        list(issue.internal_notes.select_related("author"))
        if options["include_notes"] else []
    )
    documents = (
        list(issue.documents.select_related("uploaded_by"))
        if options["include_documents"] else []
    )

    deadlines = [
        (label, v)
        for field, label in DEADLINE_LABELS.items()
        if (v := getattr(issue, field))
    ]

    return {
        "journal": request.journal,
        "issue": issue,
        "articles": articles,
        "sections": sections,
        "ungrouped_articles": ungrouped_articles,
        "issue_notes": issue_notes,
        "documents": documents,
        "deadlines": deadlines,
        "options": options,
        "generated_at": timezone.now(),
    }


class IssueReportView(JournalOwnedObjectMixin, JournalMemberRequiredMixin, View):
    model = Issue
    pk_url_kwarg = "issue_id"

    def get(self, request, issue_id, **kwargs):
        issue = self.get_object_or_404()

        options = {
            "include_notes": request.GET.get("include_notes", "1") == "1",
            "include_reviews_detail": request.GET.get("include_reviews_detail", "1") == "1",
            "include_articles_detail": request.GET.get("include_articles_detail", "1") == "1",
            "include_documents": request.GET.get("include_documents", "1") == "1",
        }

        ctx = _build_report_context(request, issue, options)
        html = render_to_string("issues/report.html", ctx)

        filename = f"rapport_{ctx['journal'].slug}_n{issue.number}_{ctx['generated_at'].date()}.pdf"
        return html_or_pdf_response(html, filename=filename)


# ── Section views ────────────────────────────────────────────────────────────

class _SectionIssueMixin:
    raise_exception = True

    def _get_editable_issue(self, request, issue_id):
        try:
            issue = Issue.objects.get(pk=issue_id, journal=request.journal)
        except Issue.DoesNotExist:
            raise Http404
        err = _check_issue_archived(issue)
        return (None, err) if err else (issue, None)

    def _get_section(self, issue, section_id):
        try:
            return Section.objects.get(pk=section_id, issue=issue)
        except Section.DoesNotExist:
            raise Http404


class SectionCreateView(_SectionIssueMixin, JournalMemberRequiredMixin, View):
    def post(self, request, issue_id, **kwargs):
        issue, err = self._get_editable_issue(request, issue_id)
        if err:
            return err
        section = Section.objects.create(
            issue=issue,
            title="Nouvelle section",
            order=Section.next_order(issue),
        )
        _kw = {"slug": request.journal.slug, "issue_id": issue_id, "section_id": section.pk}
        return JsonResponse({
            "ok": True,
            "id": section.pk,
            "title": section.title,
            "patch_url": reverse("issues:section_patch", kwargs=_kw),
            "delete_url": reverse("issues:section_delete", kwargs=_kw),
        })


class SectionPatchView(_SectionIssueMixin, JournalMemberRequiredMixin, View):
    def post(self, request, issue_id, section_id, **kwargs):
        issue, err = self._get_editable_issue(request, issue_id)
        if err:
            return err
        section = self._get_section(issue, section_id)
        try:
            data = json.loads(request.body)
            # Compatible avec le format {field, value} de inlineEdit Alpine
            if "field" in data:
                if data["field"] != "title":
                    return JsonResponse({"error": "Champ invalide."}, status=400)
                title = str(data.get("value", "")).strip()
            else:
                title = str(data.get("title", "")).strip()
        except (json.JSONDecodeError, TypeError):
            return JsonResponse({"error": "JSON invalide."}, status=400)
        if not title:
            return JsonResponse({"error": "Le titre ne peut pas être vide."}, status=400)
        section.title = title[:200]
        section.updated_at = timezone.now()
        section.save(update_fields=["title", "updated_at"])
        return JsonResponse({"ok": True, "value": section.title})


class SectionDeleteView(_SectionIssueMixin, JournalMemberRequiredMixin, View):
    def post(self, request, issue_id, section_id, **kwargs):
        issue, err = self._get_editable_issue(request, issue_id)
        if err:
            return err
        section = self._get_section(issue, section_id)
        Article.all_objects.filter(section=section).update(section=None, updated_at=timezone.now())
        section.delete()
        return JsonResponse({"ok": True})


class SectionReorderView(_SectionIssueMixin, JournalMemberRequiredMixin, View):
    def post(self, request, issue_id, **kwargs):
        issue, err = self._get_editable_issue(request, issue_id)
        if err:
            return err
        try:
            data = json.loads(request.body)
        except (json.JSONDecodeError, ValueError):
            return JsonResponse({"error": "JSON invalide."}, status=400)
        if not isinstance(data, list) or not data:
            return JsonResponse({"error": "Format invalide."}, status=400)
        try:
            order_map = {int(item["id"]): int(item["order"]) for item in data}
        except (KeyError, ValueError, TypeError):
            return JsonResponse({"error": "Format invalide."}, status=400)
        if len(order_map) != len(data):
            return JsonResponse({"error": "Format invalide."}, status=400)
        orders = list(order_map.values())
        if len(set(orders)) != len(orders) or any(v <= 0 for v in orders):
            return JsonResponse({"error": "Format invalide."}, status=400)
        sections = list(Section.objects.filter(issue=issue))
        if set(order_map.keys()) != {s.pk for s in sections}:
            return JsonResponse({"error": "Sections introuvables."}, status=400)
        now = timezone.now()
        for section in sections:
            section.order = order_map[section.pk]
            section.updated_at = now
        Section.objects.bulk_update(sections, ["order", "updated_at"])
        return JsonResponse({"ok": True})
