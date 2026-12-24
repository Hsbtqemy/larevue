"""Contrôle des fichiers déposés : type et taille."""

import os

from django import forms

from apps.core.utils import MAX_UPLOAD_MB

# Manuscrits, versions anonymisées et avis.
TEXT_EXTENSIONS = frozenset({".pdf", ".doc", ".docx", ".odt", ".rtf", ".tex", ".txt", ".md"})

# Documents d'une revue ou d'un numéro.
DOCUMENT_EXTENSIONS = TEXT_EXTENSIONS | {
    ".csv", ".ods", ".xls", ".xlsx",
    ".odp", ".ppt", ".pptx",
    ".gif", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp",
    ".ai", ".eps", ".idml", ".indd", ".psd",
    ".epub", ".zip",
}  # fmt: skip


def _check(file, extensions, allowed_words):
    if os.path.splitext(file.name)[1].lower() not in extensions:
        raise forms.ValidationError(f"Ce type de fichier n'est pas accepté. {allowed_words}")
    if file.size > MAX_UPLOAD_MB * 1024 * 1024:
        raise forms.ValidationError(
            f"Le fichier dépasse la taille maximale autorisée ({MAX_UPLOAD_MB} Mo)."
        )


def validate_text_file(file):
    _check(file, TEXT_EXTENSIONS, "Déposez un PDF, un Word, un OpenDocument, un RTF ou un fichier texte.")


def validate_document(file):
    _check(
        file,
        DOCUMENT_EXTENSIONS,
        "Déposez un texte, un tableur, une présentation, une image ou une archive ZIP.",
    )
