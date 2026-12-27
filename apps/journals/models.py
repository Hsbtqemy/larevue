import os
import uuid

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils.text import slugify

from apps.core.models import BaseModel, TimestampedModel
from apps.core.storage import VersionedUploadTo


def _journal_doc_upload_to(instance, filename):
    ext = os.path.splitext(filename)[1].lower()
    return f"journal_documents/{instance.journal_id}/{uuid.uuid4().hex}{ext}"


class Journal(BaseModel):
    class Palette(models.TextChoices):
        """Cinq couleurs accordées, que se partagent les numéros (voir apps/issues/palette.py)."""

        ATELIER = "atelier", "Atelier"
        RIVAGE = "rivage", "Rivage"
        JARDIN = "jardin", "Jardin"
        AFFICHE = "affiche", "Affiche"
        ENCRE = "encre", "Encre"

    class Kind(models.TextChoices):
        PERIODICAL = "periodical", "Revue périodique"
        STANDALONE = "standalone", "Projet ponctuel"

    name = models.CharField(max_length=200, unique=True, verbose_name="Nom")
    slug = models.SlugField(unique=True, verbose_name="Identifiant URL")
    kind = models.CharField(
        max_length=20,
        choices=Kind.choices,
        default=Kind.PERIODICAL,
        verbose_name="Type",
        help_text="Revue à numéros multiples, ou projet ponctuel (livre, actes).",
    )
    description = models.TextField(blank=True, verbose_name="Description")
    logo = models.ImageField(
        upload_to="journals/logos/", blank=True, null=True, verbose_name="Logo"
    )
    palette = models.CharField(
        max_length=20,
        choices=Palette.choices,
        default=Palette.ATELIER,
        verbose_name="Gamme de couleurs",
    )

    directors = models.CharField(
        max_length=500, blank=True, verbose_name="Direction de la revue",
        help_text="Noms des directeurs/directrices, séparés par des virgules.",
    )
    publisher = models.CharField(max_length=200, blank=True, verbose_name="Éditeur")
    issn_print = models.CharField(
        max_length=9, blank=True, verbose_name="ISSN papier",
        help_text="Format : XXXX-XXXX",
    )
    issn_online = models.CharField(
        max_length=9, blank=True, verbose_name="ISSN en ligne",
        help_text="Format : XXXX-XXXX",
    )
    periodicity = models.CharField(max_length=100, blank=True, verbose_name="Périodicité")
    founded_year = models.PositiveSmallIntegerField(
        null=True, blank=True, verbose_name="Année de fondation",
    )
    website = models.URLField(max_length=300, blank=True, verbose_name="Site web")
    email_sender_name = models.CharField(
        max_length=200,
        blank=True,
        verbose_name="Nom d'expéditeur email",
        help_text="Affiché dans le champ « De : » des emails. Si vide, le nom de la revue est utilisé.",
    )
    email_intro = models.TextField(
        blank=True,
        verbose_name="Introduction email",
        help_text="Paragraphe personnalisé inséré en tête de chaque email envoyé aux relecteurs.",
    )
    reviewer_guidelines = models.TextField(
        blank=True,
        verbose_name="Consignes de relecture",
        help_text="Affichées au relecteur sur la page où il dépose sa relecture.",
    )
    reviewer_guidelines_file = models.FileField(
        upload_to=VersionedUploadTo("journals/guidelines"),
        blank=True,
        verbose_name="Fichier de consignes",
    )
    auto_reminder_days = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        verbose_name="Rappel automatique (jours avant deadline)",
        help_text="Si renseigné, un rappel est envoyé automatiquement X jours avant la deadline. Laisser vide pour désactiver.",
    )
    second_reminder_days = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(90)],
        verbose_name="Second rappel automatique (jours avant deadline)",
        help_text="Facultatif. Doit être plus proche de la deadline que le premier rappel.",
    )

    class Meta:
        verbose_name = "Revue"
        verbose_name_plural = "Revues"
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = self._generate_unique_slug()
        super().save(*args, **kwargs)

    def _generate_unique_slug(self):
        max_length = self._meta.get_field("slug").max_length
        # Un titre sans lettre latine (cyrillique, grec…) ne donne rien : l'adresse ne peut pas être vide.
        base = slugify(self.name)[:max_length].strip("-_") or (
            "projet" if self.kind == self.Kind.STANDALONE else "revue"
        )
        slug = base
        suffix = 2
        while Journal.all_objects.exclude(pk=self.pk).filter(slug=slug).exists():
            slug = f"{base[: max_length - len(str(suffix)) - 1].rstrip('-')}-{suffix}"
            suffix += 1
        return slug

    @property
    def standalone_status(self):
        """Le numéro porteur d'un projet ponctuel (kind=STANDALONE), pour affichage
        de statut sans champ dédié. None si non pertinent (revue périodique) ou si
        le projet compte plusieurs numéros (statut ambigu — livre en plusieurs tomes)."""
        if self.kind != self.Kind.STANDALONE:
            return None
        issues = list(self.issues.all())
        if len(issues) != 1:
            return None
        return issues[0]

    @property
    def noun_the(self):
        """"le projet" ou "la revue" (complément d'objet direct)."""
        return "le projet" if self.kind == self.Kind.STANDALONE else "la revue"

    @property
    def noun_of(self):
        """"du projet" ou "de la revue" (complément du nom)."""
        return "du projet" if self.kind == self.Kind.STANDALONE else "de la revue"

    @property
    def noun_current(self):
        """"Projet courant" ou "Revue courante" (libellé de la sidebar)."""
        return "Projet courant" if self.kind == self.Kind.STANDALONE else "Revue courante"

    @staticmethod
    def split_by_kind(journals):
        """Partitionne une liste de Journal en (périodiques, projets personnels)."""
        periodicals = [j for j in journals if j.kind == Journal.Kind.PERIODICAL]
        standalones = [j for j in journals if j.kind == Journal.Kind.STANDALONE]
        return periodicals, standalones


class JournalDocument(models.Model):
    journal = models.ForeignKey(
        Journal,
        on_delete=models.CASCADE,
        related_name="documents",
    )
    name = models.CharField(max_length=200, verbose_name="Nom du document")
    description = models.TextField(
        blank=True,
        verbose_name="Description",
        help_text="Optionnel — pour préciser le contenu du document.",
    )
    file = models.FileField(
        upload_to=_journal_doc_upload_to,
        verbose_name="Fichier",
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Ajouté par",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True, verbose_name="Date d'ajout")

    class Meta:
        ordering = ["-uploaded_at"]
        verbose_name = "Document de la revue"
        verbose_name_plural = "Documents de la revue"

    def __str__(self):
        return self.name


@receiver(post_delete, sender=JournalDocument)
def _delete_journal_document_file(sender, instance, **kwargs):
    if instance.file:
        # Après la validation : une suppression annulée garde son fichier.
        storage, name = instance.file.storage, instance.file.name
        transaction.on_commit(lambda: storage.delete(name))


class Membership(TimestampedModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="memberships",
        verbose_name="Utilisateur·ice",
    )
    journal = models.ForeignKey(
        Journal,
        on_delete=models.CASCADE,
        related_name="memberships",
        verbose_name="Revue",
    )

    class Meta:
        verbose_name = "Membre"
        verbose_name_plural = "Membres"
        constraints = [
            models.UniqueConstraint(fields=["user", "journal"], name="unique_membership")
        ]

    def __str__(self):
        return f"{self.user} — {self.journal}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # Un membre n'est pas limité au portail des relecteurs ; il garde ses relectures.
        if self.user.is_reviewer:
            self.user.is_reviewer = False
            self.user.save(update_fields=["is_reviewer"])
