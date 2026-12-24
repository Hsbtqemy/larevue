import datetime

from django import forms

from apps.articles.models import Article
from apps.core.files import validate_text_file
from apps.issues.models import Issue
from apps.reviews.models import ReviewRequest


class ArticleEditForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # La section n'est proposée que si le numéro en a : sans le champ, on n'y touche pas.
        if "section" in self.data:
            self.fields["section"].queryset = self.instance.issue.sections.all()
        else:
            del self.fields["section"]

    class Meta:
        model = Article
        fields = ["title", "article_type", "section"]


class ArticleCreateForm(forms.ModelForm):
    file = forms.FileField(label="Fichier", required=False, validators=[validate_text_file])

    def __init__(self, *args, journal=None, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name == "file":
                continue
            if hasattr(field.widget, "attrs"):
                field.widget.attrs.setdefault("class", "text-input")

    class Meta:
        model = Article
        fields = ["title", "article_type", "abstract"]
        widgets = {"abstract": forms.Textarea(attrs={"rows": 4})}


class ArticleCreateWithIssueForm(ArticleCreateForm):
    issue = forms.ModelChoiceField(
        queryset=Issue.objects.none(),
        label="Numéro",
        empty_label="— Choisir un numéro —",
    )

    def __init__(self, *args, journal=None, **kwargs):
        super().__init__(*args, journal=journal, **kwargs)
        if journal is not None:
            self.fields["issue"].queryset = journal.issues.filter(
                state__in=Issue.ACTIVE_STATES
            ).order_by("-number")
        self.fields["issue"].widget.attrs.setdefault("class", "text-input")


class ArticleVersionUploadForm(forms.Form):
    file = forms.FileField(
        label="Fichier",
        validators=[validate_text_file],
        error_messages={"empty": "Le fichier est vide."},
    )
    comment = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 3}),
        required=False,
        label="Commentaire",
    )


class ReviewRequestCreateForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["deadline"].widget = forms.DateInput(attrs={"type": "date"})
        self.fields["deadline"].initial = datetime.date.today() + datetime.timedelta(days=28)

    class Meta:
        model = ReviewRequest
        fields = ["deadline"]


class ReviewRequestReceiveForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["verdict"].required = True
        self.fields["received_file"].required = False
        self.fields["received_file"].validators.append(validate_text_file)
        self.fields["internal_notes"].required = False

    class Meta:
        model = ReviewRequest
        fields = ["verdict", "received_file", "internal_notes"]
        widgets = {"internal_notes": forms.Textarea(attrs={"rows": 3})}


class AnonymousFileForm(forms.Form):
    anonymous_file = forms.FileField(
        validators=[validate_text_file],
        error_messages={"required": "Aucun fichier fourni.", "empty": "Le fichier est vide."},
    )
