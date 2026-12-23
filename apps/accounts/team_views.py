import logging

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views import View

from apps.accounts.forms import MemberInviteForm
from apps.accounts.tokens import make_invitation_token
from apps.core.mail import send_member_added, send_member_invitation
from apps.core.mixins import JournalMemberRequiredMixin
from apps.journals.models import Membership

logger = logging.getLogger(__name__)
User = get_user_model()


class JournalTeamView(JournalMemberRequiredMixin, View):
    """Membres de la revue, et invitation de collègues par n'importe quel membre."""

    template_name = "accounts/journal_team.html"

    def _render(self, request, form):
        memberships = list(
            request.journal.memberships.select_related("user").order_by(
                "user__last_name", "user__first_name", "user__email"
            )
        )
        for membership in memberships:
            membership.is_pending = _is_pending(membership.user)
        return render(request, self.template_name, {
            "journal": request.journal,
            "memberships": memberships,
            "form": form,
        })

    def get(self, request, **kwargs):
        return self._render(request, MemberInviteForm())

    def post(self, request, **kwargs):
        form = MemberInviteForm(request.POST)
        if not form.is_valid():
            return self._render(request, form)

        journal = request.journal
        email = form.cleaned_data["email"]
        user = User.objects.filter(email__iexact=email).first()

        if user and not user.is_active and not _is_pending(user):
            form.add_error("email", "Ce compte est désactivé. Contactez l'administrateur·ice.")
            return self._render(request, form)
        if user and user.is_active and journal.memberships.filter(user=user).exists():
            form.add_error("email", "Cette personne fait déjà partie de l'équipe.")
            return self._render(request, form)

        with transaction.atomic():
            if user is None:
                user = User(email=email, is_active=False)
                user.set_unusable_password()
            if not user.is_active:
                user.first_name = form.cleaned_data["first_name"]
                user.last_name = form.cleaned_data["last_name"]
            # Un membre n'est pas limité au portail des relecteurs ; il garde ses relectures.
            user.is_reviewer = False
            user.save()
            Membership.objects.get_or_create(user=user, journal=journal)

        name = user.get_full_name() or user.email
        inviter_name = request.user.get_full_name() or request.user.email
        try:
            if user.is_active:
                send_member_added(
                    user=user, journal=journal, inviter_name=inviter_name,
                    dashboard_url=request.build_absolute_uri(
                        reverse("journal_dashboard", kwargs={"slug": journal.slug})
                    ),
                )
                messages.success(request, f"{name} fait maintenant partie de l'équipe.")
            else:
                send_member_invitation(
                    user=user, journal=journal, inviter_name=inviter_name,
                    activation_url=request.build_absolute_uri(
                        reverse(
                            "accounts:reviewer_activate",
                            kwargs={"token": make_invitation_token(user.pk)},
                        )
                    ),
                )
                messages.success(request, f"Invitation envoyée à {user.email}.")
        except Exception:
            logger.exception("team email failed for user %s", user.pk)
            messages.error(
                request, f"{name} a été ajouté·e, mais l'e-mail n'a pas pu être envoyé."
            )
        return redirect("journal_team", slug=journal.slug)


def _is_pending(user) -> bool:
    """Invité, mais n'a pas encore choisi son mot de passe."""
    return not user.is_active and not user.has_usable_password()
