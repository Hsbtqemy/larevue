from django import forms

from apps.core.files import validate_document, validate_text_file
from apps.journals.models import Journal, JournalDocument


class JournalEditForm(forms.ModelForm):
    class Meta:
        model = Journal
        fields = [
            "name", "palette", "description",
            "directors", "publisher", "issn_print", "issn_online",
            "periodicity", "founded_year", "website",
            "email_sender_name", "email_intro",
            "reviewer_guidelines", "reviewer_guidelines_file",
            "auto_reminder_days", "second_reminder_days",
        ]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "reviewer_guidelines": forms.Textarea(attrs={"rows": 6}),
            "email_intro": forms.Textarea(attrs={"rows": 3}),
        }

    def clean_reviewer_guidelines_file(self):
        file = self.cleaned_data["reviewer_guidelines_file"]
        if "reviewer_guidelines_file" in self.changed_data and file:
            validate_text_file(file)
        return file

    def clean(self):
        cleaned = super().clean()
        first = cleaned.get("auto_reminder_days")
        second = cleaned.get("second_reminder_days")
        if second is None or "auto_reminder_days" in self.errors:
            return cleaned
        if first is None:
            self.add_error("second_reminder_days", "Renseignez d'abord le premier rappel.")
        elif second >= first:
            self.add_error(
                "second_reminder_days",
                "Le second rappel doit être plus proche de la deadline que le premier.",
            )
        return cleaned


class PersonalProjectCreateForm(forms.ModelForm):
    """Création en libre-service d'un projet ponctuel (livre, actes de colloque).

    Volontairement dépourvu des champs institutionnels d'une revue périodique
    (ISSN, périodicité, éditeur...) — non pertinents pour un projet à numéro unique.
    """

    class Meta:
        model = Journal
        fields = ["name", "description"]
        labels = {
            "name": "Titre du projet",
        }
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }


class JournalDocumentForm(forms.ModelForm):
    class Meta:
        model = JournalDocument
        fields = ["name", "description", "file"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def clean_file(self):
        f = self.cleaned_data.get("file")
        if f:
            validate_document(f)
        return f
