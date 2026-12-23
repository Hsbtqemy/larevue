from django import forms

from apps.public.models import AccessRequest


class AccessRequestForm(forms.ModelForm):
    # Piège à robots : masqué à l'écran, il doit rester vide.
    website = forms.CharField(required=False)

    class Meta:
        model = AccessRequest
        fields = ["name", "email", "kind", "project_name", "message"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Pas de choix vide : le premier type est présélectionné.
        self.fields["kind"].choices = AccessRequest.Kind.choices
