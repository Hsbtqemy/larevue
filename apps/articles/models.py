import os

from django.conf import settings
from django.db import models
from django.db.models import Max
from django.utils import timezone
from django.utils.text import slugify
from django_fsm import FSMField, transition

from apps.core.models import BaseModel, TimestampedModel
from apps.core.storage import VersionedUploadTo


class Article(BaseModel):
    class State(models.TextChoices):
        PENDING = "pending", "En attente"
        RECEIVED = "received", "Reçu"
        IN_REVIEW = "in_review", "En relecture"
        REVIEWS_RECEIVED = "reviews_received", "Relectures reçues"
        IN_AUTHOR_REVISION = "in_author_revision", "En révision auteur"
        REVISED = "revised", "Révisé"
        VALIDATED = "validated", "Validé"

    # Tant que l'équipe n'a pas cliqué sur « Clore la relecture ».
    REVIEW_OPEN_STATES = frozenset({State.RECEIVED, State.IN_REVIEW})

    class Type(models.TextChoices):
        ARTICLE = "article", "Article"
        INTRODUCTION = "introduction", "Introduction"
        SUMMARY = "summary", "Résumé"
        REVIEW = "review", "Recension"
        INTERVIEW = "interview", "Entretien"
        OTHER = "other", "Autre"

    issue = models.ForeignKey(
        "issues.Issue",
        on_delete=models.CASCADE,
        related_name="articles",
        verbose_name="Numéro",
    )
    title = models.CharField(max_length=500, verbose_name="Titre")
    author = models.ForeignKey(
        "contacts.Contact",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="authored_articles",
        verbose_name="Auteur·ice",
    )
    author_name_override = models.CharField(
        max_length=200,
        blank=True,
        verbose_name="Nom affiché (forçage)",
        help_text="Laissez vide pour utiliser le nom du contact.",
    )
    article_type = models.CharField(
        max_length=20,
        choices=Type.choices,
        default=Type.ARTICLE,
        verbose_name="Type",
    )
    # Les avis sont cachés à la personne connectée (apps.reviews.visibility), jamais enregistré.
    reviews_hidden = False

    abstract = models.TextField(blank=True, verbose_name="Résumé")
    section = models.ForeignKey(
        "issues.Section",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="articles",
        verbose_name="Section",
    )
    order = models.PositiveIntegerField(default=0, verbose_name="Ordre dans le numéro")
    state = FSMField(
        default=State.PENDING,
        choices=State.choices,
        protected=True,
        verbose_name="État",
    )

    # Posé par « Demander des corrections » : la version suivante est attendue.
    corrected_version = models.PositiveIntegerField(
        default=0, editable=False, verbose_name="Dernière version renvoyée en correction"
    )

    class Meta:
        verbose_name = "Article"
        verbose_name_plural = "Articles"
        ordering = ["order", "created_at"]

    def __str__(self):
        return self.title

    def get_badge_tone(self) -> str:
        from apps.core.display import ARTICLE_TONES
        return ARTICLE_TONES.get(self.state, "neutral")

    @property
    def displayed_author_name(self) -> str:
        if self.author_name_override:
            return self.author_name_override
        return self.author.full_name if self.author else ""

    @classmethod
    def next_order(cls, issue):
        last = issue.articles.aggregate(Max("order"))["order__max"]
        return (last or 0) + 1

    # ------------------------------------------------------------------ #
    # Transitions FSM                                                      #
    # ------------------------------------------------------------------ #

    @transition(field=state, source=State.PENDING, target=State.RECEIVED)
    def mark_received(self):
        pass

    # Source multiple : même méthode pour le 1er et les tours suivants.
    @transition(field=state, source=[State.RECEIVED, State.REVISED], target=State.IN_REVIEW)
    def send_to_review(self):
        if self.state == self.State.REVISED:
            # Nouveau tour : les relecteurs ne peuvent plus modifier les avis du tour précédent.
            self.review_requests.filter(state="received", locked_at__isnull=True).update(
                locked_at=timezone.now()
            )
            # Une demande déjà partie sur la dernière version appartient au nouveau tour.
            self._close_awaited_reviews(
                article_version__version_number__lt=self._latest_version_number()
            )

    @transition(field=state, source=State.IN_REVIEW, target=State.RECEIVED)
    def cancel_review(self):
        """Annule l'envoi en relecture en cas d'erreur de saisie."""
        pass

    def _latest_version_number(self) -> int:
        return self.versions.aggregate(Max("version_number"))["version_number__max"] or 0

    def _close_awaited_reviews(self, **filters):
        """Les relecteurs qui n'ont pas répondu ne sont plus attendus ni relancés."""
        self.review_requests.filter(state="sent", locked_at__isnull=True, **filters).update(
            locked_at=timezone.now()
        )

    def _has_review_to_read(self):
        """L'envoi aux relecteurs ne passe pas l'article en relecture : un avis reçu suffit."""
        return self.state == self.State.IN_REVIEW or any(
            r.state == "received" and r.locked_at is None for r in self.review_requests.all()
        )

    @transition(
        field=state,
        source=[State.RECEIVED, State.IN_REVIEW],
        target=State.REVIEWS_RECEIVED,
        conditions=[_has_review_to_read],
    )
    def mark_reviews_received(self):
        self._close_awaited_reviews()

    @transition(field=state, source=State.REVIEWS_RECEIVED, target=State.IN_AUTHOR_REVISION)
    def send_to_author(self):
        pass

    # Validation directe si toutes les relectures sont favorables sans révision.
    @transition(
        field=state,
        source=[State.REVIEWS_RECEIVED, State.REVISED],
        target=State.VALIDATED,
    )
    def validate(self):
        self._close_awaited_reviews()

    @transition(field=state, source=State.IN_AUTHOR_REVISION, target=State.REVISED)
    def mark_as_revised(self):
        pass

    # Nouvelles corrections sans relecture externe (rare mais prévu).
    @transition(field=state, source=State.REVISED, target=State.IN_AUTHOR_REVISION)
    def request_more_revision(self):
        self.corrected_version = self._latest_version_number()


class ArticleVersion(TimestampedModel):
    # Pas de soft delete : les versions sont un historique immuable.
    article = models.ForeignKey(
        Article,
        on_delete=models.CASCADE,
        related_name="versions",
        verbose_name="Article",
    )
    version_number = models.PositiveIntegerField(verbose_name="Numéro de version")
    file = models.FileField(upload_to=VersionedUploadTo("articles/versions"), verbose_name="Fichier")
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Déposé par",
    )
    comment = models.TextField(blank=True, verbose_name="Commentaire")

    class Meta:
        verbose_name = "Version d'article"
        verbose_name_plural = "Versions d'article"
        ordering = ["version_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["article", "version_number"], name="unique_article_version"
            )
        ]

    def __str__(self):
        return f"{self.article} — v{self.version_number}"

    @property
    def download_name(self) -> str:
        """Le fichier est rangé sous un nom illisible : on le rend reconnaissable."""
        name = slugify(self.article.title)[:60].strip("-") or "article"
        extension = os.path.splitext(self.file.name)[1]
        return f"{name}-v{self.version_number}{extension}"

    def save(self, *args, **kwargs):
        if not self.pk:
            # Auto-incrémente en prenant la dernière version existante pour cet article.
            last = (
                ArticleVersion.objects.filter(article=self.article)
                .order_by("-version_number")
                .values_list("version_number", flat=True)
                .first()
            )
            self.version_number = (last or 0) + 1
        super().save(*args, **kwargs)


class InternalNote(TimestampedModel):
    article = models.ForeignKey(
        Article,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="internal_notes",
        verbose_name="Article",
    )
    issue = models.ForeignKey(
        "issues.Issue",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="internal_notes",
        verbose_name="Numéro",
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Auteur·ice",
    )
    content = models.TextField(verbose_name="Contenu")
    is_automatic = models.BooleanField(
        default=False,
        verbose_name="Note automatique",
        help_text="Cochée si générée par le système (changement d'état, de titre, etc.).",
    )

    class Meta:
        verbose_name = "Note interne"
        verbose_name_plural = "Notes internes"
        ordering = ["created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(article__isnull=False, issue__isnull=True)
                    | models.Q(article__isnull=True, issue__isnull=False)
                ),
                name="internalnote_article_xor_issue",
            ),
        ]

    def __str__(self):
        prefix = "[auto] " if self.is_automatic else ""
        subject = self.article or self.issue
        return f"{prefix}Note sur « {subject} »"
