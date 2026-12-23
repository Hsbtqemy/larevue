from django.db import models


class AccessRequest(models.Model):
    class Kind(models.TextChoices):
        JOURNAL = "journal", "Une revue"
        BOOK = "book", "Un livre collectif"
        PROCEEDINGS = "proceedings", "Des actes de colloque"
        OTHER = "other", "Autre chose"

    name = models.CharField(max_length=150, verbose_name="Votre nom")
    email = models.EmailField(verbose_name="Votre adresse e-mail")
    kind = models.CharField(
        max_length=20, choices=Kind.choices, default=Kind.JOURNAL, verbose_name="Vous préparez"
    )
    project_name = models.CharField(
        max_length=200, verbose_name="Nom de la revue ou du projet"
    )
    message = models.TextField(max_length=3000, verbose_name="Quelques mots sur votre équipe")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Reçue le")
    handled = models.BooleanField(default=False, verbose_name="Traitée")

    class Meta:
        verbose_name = "Demande d'accès"
        verbose_name_plural = "Demandes d'accès"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.project_name} ({self.name})"
