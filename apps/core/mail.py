import logging
from email.headerregistry import Address
from email.utils import parseaddr

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse

from apps.accounts.tokens import make_invitation_token

logger = logging.getLogger(__name__)


def _sender(name: str) -> str:
    """« De : » au nom de la revue, quelle que soit sa ponctuation."""
    address = parseaddr(settings.DEFAULT_FROM_EMAIL)[1]
    return str(Address(display_name=" ".join(name.split()), addr_spec=address))


def send_template_email(
    to: str, subject: str, template_base: str, context: dict, *, journal=None, reply_to=None
) -> None:
    """Envoie un email HTML + texte brut à partir d'un nom de template de base."""
    context.setdefault("site_url", settings.SITE_URL)
    context.setdefault("email_intro", journal.email_intro if journal else "")
    if journal:
        from_email = _sender(journal.email_sender_name or journal.name)
    else:
        from_email = settings.DEFAULT_FROM_EMAIL
    txt = render_to_string(f"emails/{template_base}.txt", context)
    html = render_to_string(f"emails/{template_base}.html", context)
    msg = EmailMultiAlternatives(
        subject, txt, from_email, [to], reply_to=[reply_to] if reply_to else None
    )
    msg.attach_alternative(html, "text/html")
    msg.send()


def send_access_request(access_request) -> None:
    """Transmet une demande d'accès ; « Répondre » écrit directement à la personne."""
    send_template_email(
        to=settings.ACCESS_REQUEST_EMAIL,
        subject=f"Demande d'accès : {access_request.project_name}",
        template_base="access_request",
        context={"journal_name": "Edito", "access_request": access_request},
        reply_to=access_request.email,
    )


def send_member_invitation(*, user, journal, inviter_name: str, activation_url: str) -> None:
    send_template_email(
        to=user.email,
        subject=f"Invitation à rejoindre l'équipe — {journal.name}",
        template_base="member_invitation",
        context={
            "journal_name": journal.name,
            "journal": journal,
            "member_name": user.get_full_name() or user.email,
            "inviter_name": inviter_name,
            "activation_url": activation_url,
        },
    )


def send_member_added(*, user, journal, inviter_name: str, dashboard_url: str) -> None:
    send_template_email(
        to=user.email,
        subject=f"Vous faites maintenant partie de l'équipe — {journal.name}",
        template_base="member_added",
        context={
            "journal_name": journal.name,
            "journal": journal,
            "member_name": user.get_full_name() or user.email,
            "inviter_name": inviter_name,
            "dashboard_url": dashboard_url,
        },
    )


def send_reviewer_invitation(
    email: str, reviewer_name: str, journal_name: str, activation_url: str
) -> None:
    send_template_email(
        to=email,
        subject=f"Invitation à rejoindre l'équipe de relecture — {journal_name}",
        template_base="invitation",
        context={
            "journal_name": journal_name,
            "reviewer_name": reviewer_name,
            "email": email,
            "activation_url": activation_url,
        },
    )


def send_reviewer_added(
    email: str, reviewer_name: str, journal_name: str, profile_url: str, *, journal=None
) -> None:
    try:
        send_template_email(
            to=email,
            subject=f"Vous avez été ajouté·e comme relecteur·ice — {journal_name}",
            template_base="reviewer_added",
            context={
                "journal_name": journal_name,
                "reviewer_name": reviewer_name,
                "profile_url": profile_url,
                "journal": journal,
            },
            journal=journal,
        )
    except Exception:
        logger.exception("send_reviewer_added failed for %s", email)


def reviewer_dashboard_url() -> str:
    return settings.SITE_URL + reverse("accounts:reviewer_dashboard")


def _reviewer_url(reviewer) -> str:
    """Reviewer portal for pure reviewers; profile page for editor-reviewers."""
    if reviewer.user_id and not reviewer.user.is_reviewer:
        return settings.SITE_URL + reverse("accounts:profile")
    return reviewer_dashboard_url()


def _reviewer_access(reviewer) -> dict:
    """Le lien de l'e-mail. Sans compte ouvert, il mène au choix du mot de passe.

    Ce lien ouvre le compte : il ne va que dans l'e-mail, jamais à l'écran de la rédaction."""
    reviewer.ensure_account()
    if not reviewer.needs_activation:
        return {"dashboard_url": _reviewer_url(reviewer)}
    path = reverse(
        "accounts:reviewer_activate", kwargs={"token": make_invitation_token(reviewer.user)}
    )
    return {"dashboard_url": settings.SITE_URL + path, "needs_activation": True}


def _article_url(review) -> str:
    article = review.article
    issue = article.issue
    return settings.SITE_URL + reverse(
        "articles:detail",
        kwargs={"slug": issue.journal.slug, "issue_id": issue.pk, "article_id": article.pk},
    )


def send_email_change(*, to: str, name: str, confirm_url: str) -> None:
    """Le changement d'adresse n'a lieu qu'une fois ce lien ouvert."""
    send_template_email(
        to=to,
        subject="Confirmez votre nouvelle adresse e-mail — Edito",
        template_base="email_change",
        context={"journal_name": "Edito", "name": name, "confirm_url": confirm_url},
    )


def send_email_changed(*, to: str, name: str, new_email: str) -> None:
    """Prévient l'ancienne adresse. Le changement est déjà fait : un échec ne l'annule pas."""
    try:
        send_template_email(
            to=to,
            subject="Votre adresse de connexion a changé — Edito",
            template_base="email_changed",
            context={
                "journal_name": "Edito",
                "name": name,
                "new_email": new_email,
                "contact_email": settings.SITE_CONTACT_EMAIL,
            },
        )
    except Exception:
        logger.exception("send_email_changed failed for %s", to)


def send_review_assigned(review) -> bool:
    """Envoie la demande de relecture et indique si l'e-mail est bien parti."""
    reviewer = review.reviewer
    if not reviewer or not reviewer.email:
        return False
    journal = review.article.issue.journal
    access = _reviewer_access(reviewer)
    try:
        send_template_email(
            to=reviewer.email,
            subject=f"Nouvelle relecture à effectuer — {journal.name}",
            template_base="review_assigned",
            context={
                "reviewer_name": review.reviewer_name_snapshot,
                "journal_name": journal.name,
                "article_title": review.article.title,
                "deadline": review.deadline.strftime("%d/%m/%Y"),
                **access,
            },
            journal=journal,
        )
    except Exception:
        logger.exception("send_review_assigned failed for review %s", review.pk)
        return False
    return True


def send_review_received_reviewer(review) -> None:
    reviewer = review.reviewer
    if not reviewer or not reviewer.email:
        return
    journal = review.article.issue.journal
    try:
        send_template_email(
            to=reviewer.email,
            subject=f"Relecture bien reçue — {journal.name}",
            template_base="review_received_reviewer",
            context={
                "reviewer_name": review.reviewer_name_snapshot,
                "journal_name": journal.name,
                "article_title": review.article.title,
            },
            journal=journal,
        )
    except Exception:
        logger.exception("send_review_received_reviewer failed for review %s", review.pk)


def review_reminder_mail(review) -> dict:
    """Sujet, modèle et contexte de la relance, pour l'envoi comme pour l'aperçu."""
    journal = review.article.issue.journal
    deadline = review.deadline.strftime("%d/%m/%Y")
    return {
        "subject": f"Rappel : relecture attendue pour le {deadline} — {journal.name}",
        "template_base": "review_reminder",
        "context": {
            "reviewer_name": review.reviewer_name_snapshot,
            "journal_name": journal.name,
            "article_title": review.article.title,
            "deadline": deadline,
            "dashboard_url": _reviewer_url(review.reviewer) if review.reviewer else "",
        },
    }


def review_reminder_message(review) -> str:
    """Le texte proposé à la rédaction, qui peut le retoucher avant l'envoi."""
    context = review_reminder_mail(review)["context"]
    return render_to_string("emails/_review_reminder_message.txt", context).strip()


def send_review_reminder(review, *, subject="", message="") -> bool:
    """Envoie la relance et indique si l'e-mail est bien parti.

    subject et message remplacent ceux d'Edito ; le lien de dépôt est toujours ajouté."""
    reviewer = review.reviewer
    if not reviewer or not reviewer.email:
        return False
    mail = review_reminder_mail(review)
    mail["context"] |= {"message": message, **_reviewer_access(reviewer)}
    if subject:
        mail["subject"] = subject
    try:
        send_template_email(
            to=reviewer.email,
            journal=review.article.issue.journal,
            **mail,
        )
    except Exception:
        logger.exception("send_review_reminder failed for review %s", review.pk)
        return False
    return True


def _send_to_journal_editors(review, subject, template_base) -> None:
    from apps.journals.models import Membership

    journal = review.article.issue.journal
    review_url = _article_url(review)
    members = Membership.objects.filter(journal=journal).select_related("user")
    for membership in members:
        user = membership.user
        if not user.email:
            continue
        try:
            send_template_email(
                to=user.email,
                subject=subject,
                template_base=template_base,
                context={
                    "recipient_name": user.get_full_name() or user.email,
                    "article_title": review.article.title,
                    "reviewer_name": review.reviewer_name_snapshot,
                    "review_url": review_url,
                },
                journal=journal,
            )
        except Exception:
            logger.exception("%s failed for user %s review %s", template_base, user.pk, review.pk)


def send_review_received_editors(review) -> None:
    _send_to_journal_editors(
        review,
        subject=f"Relecture déposée — {review.article.title}",
        template_base="review_received_editors",
    )


def send_review_resubmitted_editors(review) -> None:
    _send_to_journal_editors(
        review,
        subject=f"Relecture mise à jour — {review.article.title}",
        template_base="review_resubmitted_editors",
    )
