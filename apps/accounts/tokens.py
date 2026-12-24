from django.contrib.auth import get_user_model
from django.core import signing

_SALT = "reviewer-invitation-v2"
_MAX_AGE = 7 * 24 * 3600  # 7 jours

_EMAIL_CHANGE_SALT = "email-change-v1"
_EMAIL_CHANGE_MAX_AGE = 24 * 3600


def make_invitation_token(user) -> str:
    # L'adresse invitée fait partie du lien : la corriger rend l'ancien lien inutilisable.
    return signing.dumps([user.pk, user.email], salt=_SALT)


def load_invitation_token(token: str, *, accept_expired=False):
    """Le compte invité, ou None si le lien n'est plus valable pour son adresse actuelle."""
    try:
        pk, email = signing.loads(token, salt=_SALT, max_age=None if accept_expired else _MAX_AGE)
    except signing.BadSignature:
        return None
    return get_user_model().objects.filter(pk=pk, email=email).first()


def make_email_change_token(user, new_email: str) -> str:
    # L'adresse actuelle rend le lien inutilisable après un premier changement.
    return signing.dumps([user.pk, user.email, new_email], salt=_EMAIL_CHANGE_SALT)


def load_email_change_token(token: str, user) -> str | None:
    """La nouvelle adresse, si ce lien est encore valable pour ce compte."""
    try:
        pk, old_email, new_email = signing.loads(
            token, salt=_EMAIL_CHANGE_SALT, max_age=_EMAIL_CHANGE_MAX_AGE
        )
    except signing.BadSignature:
        return None
    return new_email if (pk, old_email) == (user.pk, user.email) else None
