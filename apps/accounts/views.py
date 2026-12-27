import json
import logging

from allauth.account.models import EmailAddress
from allauth.core import ratelimit
from django.contrib import messages
from django.contrib.auth import get_user_model, login, update_session_auth_hash
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View

from apps.accounts.forms import (
    ProfilePasswordForm,
    ReviewerActivateForm,
    ReviewerInviteForm,
    ReviewerSubmitForm,
)
from apps.accounts.tokens import (
    load_email_change_token,
    load_invitation_token,
    make_email_change_token,
    make_invitation_token,
)
from apps.contacts.models import Contact
from apps.core.mail import (
    send_email_change,
    send_email_changed,
    send_review_received_editors,
    send_review_received_reviewer,
    send_review_resubmitted_editors,
    send_reviewer_added,
    send_reviewer_invitation,
)
from apps.core.mixins import JournalMemberRequiredMixin
from apps.core.utils import actor_name, create_audit_note, file_response, guidelines_response
from apps.issues.models import Issue
from apps.reviews.models import ReviewRequest

logger = logging.getLogger(__name__)

User = get_user_model()


def _memberships_for(user):
    return list(
        user.memberships
        .select_related("journal")
        .annotate(
            active_issue_count=Count(
                "journal__issues",
                filter=~Q(journal__issues__state__in=Issue.ARCHIVED_STATES),
                distinct=True,
            ),
            member_count=Count("journal__memberships", distinct=True),
        )
    )


def _ensure_contact(journal, email, first_name, last_name, user):
    contact = Contact.objects.filter(email__iexact=email, journal=journal).first()
    if not contact:
        Contact.objects.create(
            journal=journal, email=email,
            first_name=first_name, last_name=last_name, user=user,
        )
    elif contact.user_id != user.pk:
        contact.user = user
        contact.save(update_fields=["user"])


def _reviews_page(user):
    return "accounts:reviewer_dashboard" if user.is_reviewer else "accounts:mes_relectures"


def _reviews_qs(user):
    return (
        ReviewRequest.objects.filter(
            reviewer__user=user,
            article__deleted_at__isnull=True,
            article__issue__deleted_at__isnull=True,
            article__issue__journal__deleted_at__isnull=True,
        )
        .select_related("article", "article__issue", "article__issue__journal")
    )


def _reviews_for(user):
    all_reviews = list(_reviews_qs(user).select_related("article_version").order_by("deadline"))
    return (
        [r for r in all_reviews if r.is_open],
        [r for r in all_reviews if not r.is_open],
    )


def reviews_to_do(user, journal):
    """Ce que le tableau de bord d'une revue rappelle à un membre qui relit aussi.

    Une relecture pour une revue dont il n'est pas membre n'a pas d'autre tableau de bord."""
    own_journals = set(user.memberships.values_list("journal_id", flat=True)) - {journal.pk}
    reviews = _reviews_qs(user).filter(state=ReviewRequest.State.SENT).order_by("deadline")
    return [r for r in reviews if r.is_open and r.article.issue.journal_id not in own_journals]


def _reviews_by_journal(user):
    all_reviews = list(
        _reviews_qs(user).order_by("article__issue__journal__name", "deadline")
    )
    journals = {}
    for r in all_reviews:
        j = r.article.issue.journal
        if j.pk not in journals:
            journals[j.pk] = {"journal": j, "active": [], "done": []}
        if r.is_open:
            journals[j.pk]["active"].append(r)
        else:
            journals[j.pk]["done"].append(r)
    return list(journals.values())


class ProfileView(LoginRequiredMixin, View):
    template_name = "accounts/profile.html"

    def get(self, request):
        return render(request, self.template_name, {
            "patch_url": reverse("accounts:profile_patch"),
            "pw_form": ProfilePasswordForm(request.user),
            "pw_success": request.GET.get("pw") == "ok",
            "memberships": _memberships_for(request.user),
            "open_reviews": _reviews_for(request.user)[0],
        })


class ProfilePatchView(LoginRequiredMixin, View):
    ALLOWED_FIELDS = {"first_name", "last_name", "email"}

    def post(self, request):
        try:
            data = json.loads(request.body)
            field = data["field"]
            value = str(data.get("value", "")).strip()
        except (json.JSONDecodeError, KeyError, TypeError):
            return JsonResponse({"error": "Requête invalide."}, status=400)

        if field not in self.ALLOWED_FIELDS:
            return JsonResponse({"error": "Champ non modifiable."}, status=400)

        user = request.user
        if field == "email":
            return self._request_email_change(request, value.lower())

        setattr(user, field, value)
        try:
            # Validate only the field being patched; skip the other allowed fields
            # which may legitimately be empty (e.g. last_name="" on a fresh account).
            user.full_clean(exclude=[f for f in self.ALLOWED_FIELDS if f != field])
            user.save(update_fields=[field])
        except ValidationError as e:
            return JsonResponse({"error": " ".join(e.messages)}, status=400)

        return JsonResponse({"ok": True})

    def _request_email_change(self, request, new_email):
        """L'adresse ne change qu'une fois confirmée depuis la nouvelle boîte."""
        user = request.user
        if new_email == user.email.lower():
            return JsonResponse({"ok": True})
        candidate = User(email=new_email)
        try:
            candidate.clean_fields(exclude=["password", "first_name", "last_name"])
        except ValidationError as e:
            return JsonResponse({"error": " ".join(e.messages)}, status=400)
        if User.objects.filter(email__iexact=new_email).exists():
            return JsonResponse({"error": "Cette adresse est déjà utilisée par un compte."}, status=400)

        if not ratelimit.consume(request, action="email_change", user=user):
            return JsonResponse({"error": "Trop de demandes. Réessayez dans une heure."}, status=429)

        token = make_email_change_token(user, new_email)
        try:
            send_email_change(
                to=new_email,
                name=user.get_full_name(),
                confirm_url=request.build_absolute_uri(
                    reverse("accounts:email_change", kwargs={"token": token})
                ),
            )
        except Exception:
            logger.exception("send_email_change failed for user %s", user.pk)
            return JsonResponse(
                {"error": "L'e-mail de confirmation n'est pas parti. Vérifiez l'adresse, puis réessayez."},
                status=502,
            )
        return JsonResponse({
            "ok": True,
            "notice": f"Ouvrez le lien envoyé à {new_email} pour confirmer. D'ici là, votre adresse ne change pas.",
        })


class EmailChangeView(LoginRequiredMixin, View):
    """Lien reçu à la nouvelle adresse. Il faut être connecté au compte qui a fait la demande."""

    template_name = "accounts/email_change.html"

    def _render(self, request, new_email, error="", status=200):
        context = {"new_email": new_email, "error": error}
        return render(request, self.template_name, context, status=status)

    def get(self, request, token):
        return self._render(request, load_email_change_token(token, request.user))

    def post(self, request, token):
        user = request.user
        new_email = load_email_change_token(token, user)
        if new_email is None or User.objects.filter(email__iexact=new_email).exists():
            return self._render(request, None)
        if not ratelimit.consume(request, action="email_change_password", user=user):
            return self._render(request, new_email, "Trop d'essais. Réessayez dans quelques minutes.", 429)
        if not user.check_password(request.POST.get("password", "")):
            return self._render(request, new_email, "Mot de passe incorrect.")
        old_email = user.email
        user.email = new_email
        try:
            with transaction.atomic():
                user.save(update_fields=["email"])
                EmailAddress.objects.filter(user=user).delete()
                EmailAddress.objects.create(user=user, email=new_email, verified=True, primary=True)
                # Les demandes de relecture partent à l'adresse des fiches contact.
                user.linked_contacts.filter(email__iexact=old_email).update(email=new_email)
        except IntegrityError:
            return self._render(request, None)
        send_email_changed(to=old_email, name=user.get_full_name(), new_email=new_email)
        messages.success(request, f"Votre adresse est maintenant {new_email}.")
        return redirect("accounts:profile")


class ProfilePasswordView(LoginRequiredMixin, View):
    def _ctx(self, request, **extra):
        return {
            "patch_url": reverse("accounts:profile_patch"),
            "memberships": _memberships_for(request.user),
            "open_reviews": _reviews_for(request.user)[0],
            **extra,
        }

    def get(self, request):
        return render(request, ProfileView.template_name,
                      self._ctx(request, pw_form=ProfilePasswordForm(request.user), pw_open=True))

    def post(self, request):
        form = ProfilePasswordForm(request.user, request.POST)
        if form.is_valid():
            was_temporary = request.user.must_change_password
            request.user.set_password(form.cleaned_data["new_password"])
            request.user.must_change_password = False
            request.user.save()
            update_session_auth_hash(request, request.user)
            if request.user.is_reviewer and was_temporary:
                # Première connexion : il venait pour ses relectures, pas pour son profil.
                messages.success(request, "Votre mot de passe est modifié.")
                return redirect("accounts:reviewer_dashboard")
            return redirect(reverse("accounts:profile") + "?pw=ok")
        return render(request, ProfileView.template_name,
                      self._ctx(request, pw_form=form, pw_open=True))


class ReviewerArticleDownloadView(LoginRequiredMixin, View):
    def get(self, request, pk):
        review = get_object_or_404(
            _reviews_qs(request.user).select_related("article_version"),
            pk=pk,
            state__in=[ReviewRequest.State.SENT, ReviewRequest.State.RECEIVED],
        )
        if not (review.is_open or review.can_be_replaced):
            messages.error(request, "Cette relecture est close, l'article n'est plus disponible.")
            return redirect(_reviews_page(request.user))
        if review.article.issue.blind_review and review.anonymous_file:
            return file_response(review.anonymous_file)
        return file_response(review.article_version.file)


class ReviewerGuidelinesFileView(LoginRequiredMixin, View):
    def get(self, request, pk):
        review = get_object_or_404(
            _reviews_qs(request.user),
            pk=pk,
            state__in=[ReviewRequest.State.SENT, ReviewRequest.State.RECEIVED],
        )
        return guidelines_response(review.article.issue.journal)


class ReviewerOwnFileView(LoginRequiredMixin, View):
    """Le fichier que le relecteur a déposé, qu'il peut relire même une fois la relecture close."""

    def get(self, request, pk):
        review = get_object_or_404(
            _reviews_qs(request.user).exclude(received_file="").exclude(received_file=None), pk=pk
        )
        return file_response(review.received_file)


class MesRelecturesView(LoginRequiredMixin, View):
    template_name = "accounts/mes_relectures.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and getattr(request.user, "is_reviewer", False):
            return redirect("accounts:reviewer_dashboard")
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        return render(request, self.template_name, {
            "reviews_by_journal": _reviews_by_journal(request.user),
        })


class ReviewerInviteView(JournalMemberRequiredMixin, View):
    template_name = "accounts/reviewer_invite.html"

    def get(self, request, slug):
        contact_search_url = reverse("contacts:search", kwargs={"slug": slug})
        initial = {k: request.GET.get(k, "") for k in ("email", "first_name", "last_name")}
        return render(request, self.template_name, {
            "form": ReviewerInviteForm(initial=initial),
            "contact_search_url": contact_search_url,
        })

    def post(self, request, slug):
        form = ReviewerInviteForm(request.POST)
        contact_search_url = reverse("contacts:search", kwargs={"slug": slug})
        if not form.is_valid():
            return render(request, self.template_name, {"form": form, "contact_search_url": contact_search_url})

        email = form.cleaned_data["email"]
        first_name = form.cleaned_data["first_name"]
        last_name = form.cleaned_data["last_name"]
        existing = User.objects.filter(email=email).first()

        if existing and existing.is_active:
            if request.journal.contacts.filter(user=existing).exists():
                form.add_error("email", "Cette personne est déjà dans vos contacts et a déjà un compte.")
                return render(request, self.template_name, {"form": form, "contact_search_url": contact_search_url})
            _ensure_contact(request.journal, email, first_name, last_name, existing)
            send_reviewer_added(
                email=email,
                reviewer_name=existing.get_full_name() or email,
                journal_name=request.journal.name,
                profile_url=request.build_absolute_uri(reverse("accounts:profile")),
                journal=request.journal,
            )
            messages.success(request, f"{existing.get_full_name() or email} a déjà un compte Edito. Une notification lui a été envoyée.")
            return redirect(request.path)

        if existing:
            user = existing
            user.first_name = first_name
            user.last_name = last_name
            user.save(update_fields=["first_name", "last_name"])
        else:
            user = User(
                email=email,
                first_name=first_name,
                last_name=last_name,
                is_reviewer=True,
                is_active=False,
            )
            user.set_unusable_password()
            user.save()

        _ensure_contact(request.journal, email, first_name, last_name, user)

        token = make_invitation_token(user)
        activation_url = request.build_absolute_uri(
            reverse("accounts:reviewer_activate", kwargs={"token": token})
        )
        send_reviewer_invitation(
            email=email,
            reviewer_name=user.get_full_name() or email,
            journal_name=request.journal.name,
            activation_url=activation_url,
        )
        messages.success(request, f"Invitation envoyée à {email}.")
        return redirect(request.path)


class ReviewerActivateView(View):
    template_name = "accounts/reviewer_activate.html"

    def _resolve(self, token):
        user = load_invitation_token(token)
        if user is None:
            return None
        # Un compte désactivé après usage a déjà un mot de passe : l'ancien lien ne le rouvre pas.
        if not user.is_active and user.has_usable_password():
            return None
        return user

    def _expired(self, request, token, **context):
        """Un relecteur garde son e-mail plus de sept jours : on lui propose un nouveau lien."""
        user = load_invitation_token(token, accept_expired=True)
        if user and user.is_active:
            return redirect("account_login")
        can_renew = bool(user and user.is_pending and user.linked_contacts.exists())
        return render(
            request, self.template_name, {"expired": True, "can_renew": can_renew, **context}
        )

    def _renew(self, request, token):
        """Le nouveau lien part à l'adresse invitée, jamais à celle de qui le demande."""
        user = load_invitation_token(token, accept_expired=True)
        contact = user.linked_contacts.select_related("journal").first() if user else None
        if not contact or not user.is_pending:
            return self._expired(request, token)
        if not ratelimit.consume(request, action="invitation_renewal", user=user):
            return self._expired(request, token, error="Trop de demandes. Réessayez dans une heure.")
        try:
            send_reviewer_invitation(
                email=user.email,
                reviewer_name=user.get_full_name() or user.email,
                journal_name=contact.journal.name,
                activation_url=request.build_absolute_uri(
                    reverse("accounts:reviewer_activate", kwargs={"token": make_invitation_token(user)})
                ),
            )
        except Exception:
            logger.exception("invitation renewal failed for user %s", user.pk)
            return self._expired(request, token, error="L'e-mail n'est pas parti. Réessayez plus tard.")
        return render(request, self.template_name, {"expired": True, "renewed": True})

    def get(self, request, token):
        user = self._resolve(token)
        if user is None:
            return self._expired(request, token)
        if user.is_active:
            return redirect("account_login")
        return render(request, self.template_name, {"form": ReviewerActivateForm(), "token": token})

    def post(self, request, token):
        user = self._resolve(token)
        if user is None:
            if "renew" in request.POST:
                return self._renew(request, token)
            return self._expired(request, token)
        if user.is_active:
            return redirect("account_login")
        form = ReviewerActivateForm(request.POST)
        if not form.is_valid():
            return render(request, self.template_name, {"form": form, "token": token})
        user.set_password(form.cleaned_data["password"])
        user.is_active = True
        user.must_change_password = False
        user.save()
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        return redirect("accounts:reviewer_dashboard" if user.is_reviewer else "home")


class ReviewerDashboardView(LoginRequiredMixin, View):
    template_name = "accounts/reviewer_dashboard.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not request.user.is_reviewer:
            return redirect("accounts:mes_relectures")
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        active_reviews, done_reviews = _reviews_for(request.user)
        return render(request, self.template_name, {
            "active_reviews": active_reviews,
            "done_reviews": done_reviews,
        })


class ReviewerReviewSubmitView(LoginRequiredMixin, View):
    template_name = "accounts/reviewer_review_submit.html"

    def _get_review(self, request, pk):
        return (
            _reviews_qs(request.user)
            .select_related("article_version", "reviewer")
            .filter(pk=pk, state__in=[ReviewRequest.State.SENT, ReviewRequest.State.RECEIVED])
            .first()
        )

    @staticmethod
    def _is_locked(review):
        if review.state == ReviewRequest.State.RECEIVED:
            return not review.can_be_replaced
        return not review.is_open

    def _redirect_locked(self, request):
        messages.error(request, "Cette relecture est close, elle ne peut plus être modifiée.")
        return redirect(_reviews_page(request.user))

    def get(self, request, pk):
        review = self._get_review(request, pk)
        if review is None:
            return redirect(_reviews_page(request.user))
        if self._is_locked(review):
            return self._redirect_locked(request)
        is_resubmission = review.state == ReviewRequest.State.RECEIVED
        form = ReviewerSubmitForm(
            initial={"verdict": review.verdict, "reviewer_comment": review.reviewer_comment}
            if is_resubmission else None
        )
        if is_resubmission:
            form.fields["received_file"].required = False
        return render(request, self.template_name, {
            "review": review,
            "form": form,
            "is_resubmission": is_resubmission,
            "back_url": reverse(_reviews_page(request.user)),
        })

    def post(self, request, pk):
        review = self._get_review(request, pk)
        if review is None:
            return redirect(_reviews_page(request.user))
        if self._is_locked(review):
            return self._redirect_locked(request)
        is_resubmission = review.state == ReviewRequest.State.RECEIVED
        form = ReviewerSubmitForm(request.POST, request.FILES)
        if is_resubmission:
            form.fields["received_file"].required = False
        if not form.is_valid():
            return render(request, self.template_name, {"review": review, "form": form, "is_resubmission": is_resubmission, "back_url": reverse(_reviews_page(request.user))})

        update_fields = ["verdict", "reviewer_comment", "received_at"]
        review.verdict = form.cleaned_data["verdict"]
        review.reviewer_comment = form.cleaned_data["reviewer_comment"]
        review.received_at = timezone.now()
        if form.cleaned_data.get("received_file"):
            review.received_file = form.cleaned_data["received_file"]
            update_fields.append("received_file")
        if not is_resubmission:
            review.state = ReviewRequest.State.RECEIVED
            update_fields.append("state")
        review.save(update_fields=update_fields)

        if not is_resubmission:
            action = "a déposé sa relecture"
        elif "received_file" in update_fields:
            action = "a modifié sa relecture et remplacé le fichier"
        else:
            action = "a modifié sa relecture"
        create_audit_note(
            article=review.article, author=request.user,
            message=f"{actor_name(request.user)} {action} — verdict : {review.get_verdict_display()}",
        )

        if is_resubmission:
            send_review_resubmitted_editors(review)
            messages.success(request, "Votre relecture a bien été mise à jour.")
        else:
            send_review_received_reviewer(review)
            send_review_received_editors(review)
            messages.success(request, "Votre relecture a bien été déposée. Merci !")
        return redirect(_reviews_page(request.user))
