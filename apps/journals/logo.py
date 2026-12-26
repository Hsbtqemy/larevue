"""Préparation du logo d'une revue."""

import uuid
from io import BytesIO

from django import forms
from django.core.files.base import ContentFile
from PIL import Image, ImageOps

MAX_LOGO_MB = 5
# Le logo s'affiche en petit sur toutes les pages : inutile d'y servir l'image d'origine.
LOGO_SIZE = (800, 400)


def prepare_logo(file):
    """Vérifie l'image reçue et la renvoie en PNG, réduite si elle est grande."""
    if file.size > MAX_LOGO_MB * 1024 * 1024:
        raise forms.ValidationError(f"L'image dépasse la taille maximale autorisée ({MAX_LOGO_MB} Mo).")
    try:
        forms.ImageField().clean(file)
        file.seek(0)
        with Image.open(file) as image:
            logo = ImageOps.exif_transpose(image).convert("RGBA")
    except (forms.ValidationError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise forms.ValidationError("Cette image n'a pas pu être lue. Déposez un PNG ou un JPG.") from None
    logo.thumbnail(LOGO_SIZE, Image.Resampling.LANCZOS)
    output = BytesIO()
    logo.save(output, "PNG")
    return ContentFile(output.getvalue(), name=f"{uuid.uuid4().hex}.png")
