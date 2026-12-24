from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views import View

from apps.articles.models import Article
from apps.contacts.forms import ContactCreateForm, ContactEditForm
from apps.contacts.models import Contact
from apps.core.conflicts import CONFLICT_MESSAGE, fingerprint, has_conflict
from apps.core.mixins import JournalMemberRequiredMixin, JournalOwnedObjectMixin
from apps.core.views import JournalOwnedCreateView, JournalOwnedPatchView
from apps.issues.palette import assign_colors
from apps.issues.progress import contacts_now
from apps.reviews.models import ReviewRequest


def _contacts_now(journal):
    now = contacts_now(journal, journal.slug, timezone.localdate())
    assign_colors(journal, [item.issue for items in now.values() for item in items])
    return now


class ContactCreateView(JournalOwnedCreateView):
    form_class = ContactCreateForm
    template_name = "contacts/create.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        if self.request.method == "GET":
            role = self.request.GET.get("role", "")
            if role in Contact.Role.values:
                kwargs["initial"] = {"usual_roles": [role]}
        return kwargs

    def post_create(self, instance, form):
        messages.success(self.request, f"Contact {instance.full_name} ajouté.")

    def get_success_url(self, instance):
        return reverse("contacts:list", kwargs={"slug": self.request.journal.slug})


def _open_reviews(contact):
    """Les relectures que ce contact doit encore rendre, ou recevoir."""
    reviews = ReviewRequest.objects.filter(
        reviewer=contact,
        article__deleted_at__isnull=True,
        article__issue__deleted_at__isnull=True,
    ).select_related("article__issue")
    return [review for review in reviews if review.is_open]


def _delete_message(contact, reviews):
    message = "Ses articles gardent son nom, mais ne seront plus liés au contact."
    if contact.user_id and reviews:
        message += " Ses relectures restent dans les articles, mais disparaîtront de son espace relecteur."
    return message


class ContactListView(JournalMemberRequiredMixin, View):
    def get(self, request, **kwargs):
        contacts = list(Contact.objects.filter(journal=request.journal))
        now = _contacts_now(request.journal)
        for contact in contacts:
            contact.now = now.get(contact.pk, [])
        return render(request, "contacts/list.html", {
            "journal": request.journal,
            "user_journal_count": request.user.memberships.count(),
            "contacts": contacts,
            "roles": Contact.Role,
        })


class ContactDetailView(JournalOwnedObjectMixin, JournalMemberRequiredMixin, View):
    model = Contact

    def get(self, request, **kwargs):
        try:
            contact = Contact.objects.select_related("user").get(
                pk=self.kwargs["pk"], journal=request.journal
            )
        except Contact.DoesNotExist:
            raise Http404
        articles = (
            Article.objects
            .filter(author=contact)
            .select_related("issue")
            .order_by("-created_at")
        )
        reviews = (
            ReviewRequest.objects
            .filter(reviewer=contact)
            .select_related("article", "article__issue", "article_version")
            .order_by("-created_at")
        )
        assign_colors(request.journal, [a.issue for a in articles] + [r.article.issue for r in reviews])
        form = ContactEditForm(instance=contact)
        return render(request, "contacts/detail.html", {
            "journal": request.journal,
            "user_journal_count": request.user.memberships.count(),
            "contact": contact,
            "now": _contacts_now(request.journal).get(contact.pk, []),
            "articles": articles,
            "reviews": reviews,
            "form": form,
            "seen": fingerprint(contact, ContactEditForm.Meta.fields),
            "delete_message": _delete_message(contact, reviews),
            "patch_url": reverse(
                "contacts:patch",
                kwargs={"slug": request.journal.slug, "pk": contact.pk},
            ),
            "edit_url": reverse(
                "contacts:edit",
                kwargs={"slug": request.journal.slug, "pk": contact.pk},
            ),
            "delete_url": reverse(
                "contacts:delete",
                kwargs={"slug": request.journal.slug, "pk": contact.pk},
            ),
            "invite_url": reverse("reviewer_invite", kwargs={"slug": request.journal.slug}),
        })


def _follow_email_change(request, contact, old_email):
    """Les relectures suivent l'adresse du contact : l'ancien compte n'y a plus accès."""
    if contact.email.lower() == old_email.lower():
        return
    old_user = contact.user
    contact.link_account()
    contact.save(update_fields=["user"])
    if old_user and contact.user_id != old_user.pk:
        message = f"Le compte {old_user.email} ne voit plus les relectures de {contact.full_name}."
        if not contact.user_id and contact.email:
            message += f" Pour ouvrir un accès à {contact.email}, envoyez une invitation."
        messages.warning(request, message)


class ContactPatchView(JournalOwnedPatchView):
    model = Contact
    ALLOWED_FIELDS = {"first_name", "last_name", "email", "affiliation", "notes"}

    def after_save(self, obj, field_name, old_value, new_value):
        if field_name == "email":
            _follow_email_change(self.request, obj, old_value)


class ContactEditView(JournalOwnedObjectMixin, JournalMemberRequiredMixin, View):
    model = Contact

    def post(self, request, **kwargs):
        contact = self.get_object_or_404()
        if has_conflict(request, contact, ContactEditForm.Meta.fields):
            return JsonResponse({"error": CONFLICT_MESSAGE}, status=409)
        old_email = contact.email
        form = ContactEditForm(request.POST, instance=contact)
        if form.is_valid():
            form.save()
            _follow_email_change(request, contact, old_email)
            url = reverse(
                "contacts:detail",
                kwargs={"slug": request.journal.slug, "pk": contact.pk},
            )
            return JsonResponse({"redirect_url": url})
        errors = {
            field: [str(e.message) for e in errs]
            for field, errs in form.errors.as_data().items()
        }
        return JsonResponse({"errors": errors}, status=400)


class ContactSearchAPIView(JournalMemberRequiredMixin, View):
    def get(self, request, **kwargs):
        q = request.GET.get("q", "").strip()
        role = request.GET.get("role", "")

        contacts = Contact.objects.filter(journal=request.journal)
        if q:
            contacts = contacts.filter(
                Q(first_name__icontains=q)
                | Q(last_name__icontains=q)
                | Q(affiliation__icontains=q)
            )
        if role and role in Contact.Role.values:
            contacts = contacts.filter(usual_roles__contains=[role])

        results = [
            {"id": c.pk, "name": c.full_name, "affiliation": c.affiliation,
             "email": c.email, "first_name": c.first_name, "last_name": c.last_name}
            for c in contacts.order_by("last_name", "first_name")[:10]
        ]
        return JsonResponse({"results": results})


class ContactDeleteView(JournalOwnedObjectMixin, JournalMemberRequiredMixin, View):
    model = Contact

    def delete(self, request, **kwargs):
        contact = self.get_object_or_404()
        if count := len(_open_reviews(contact)):
            what = "une relecture en cours" if count == 1 else f"{count} relectures en cours"
            error = f"{contact.full_name} a {what}. Terminez-la ou retirez-la avant de supprimer ce contact."
            if count > 1:
                error = error.replace("Terminez-la ou retirez-la", "Terminez-les ou retirez-les")
            return JsonResponse({"error": error}, status=409)
        with transaction.atomic():
            Article.all_objects.filter(
                author=contact, author_name_override=""
            ).update(author_name_override=contact.full_name)
            Article.all_objects.filter(author=contact).update(author=None)
            contact.hard_delete()
        url = reverse("contacts:list", kwargs={"slug": request.journal.slug})
        return JsonResponse({"redirect_url": url})
