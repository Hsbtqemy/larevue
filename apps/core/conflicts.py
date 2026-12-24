"""Deux personnes modifient la même fiche : la seconde est prévenue au lieu d'écraser la première."""

import hashlib

from django.forms.models import model_to_dict

CONFLICT_MESSAGE = (
    "Cette fiche a changé depuis que vous l'avez ouverte. Rien n'est enregistré : "
    "copiez ce que vous avez saisi, puis rechargez la page."
)


def fingerprint(instance, fields) -> str:
    """L'empreinte des champs du formulaire, à placer dans son champ caché « seen »."""
    values = model_to_dict(instance, fields)
    return hashlib.sha256(repr(sorted(values.items())).encode()).hexdigest()[:16]


def has_conflict(request, instance, fields) -> bool:
    """À appeler avant de lier le formulaire, qui modifie l'instance."""
    seen = request.POST.get("seen")
    return bool(seen) and seen != fingerprint(instance, fields)
