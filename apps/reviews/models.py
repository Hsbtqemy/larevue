from django.db import models
from django.utils import timezone

from apps.core.models import BaseModel
from apps.core.storage import VersionedUploadTo


class ReviewRequest(BaseModel):
    class State(models.TextChoices):
        ASSIGNED = "assigned", "Désignée"
        SENT = "sent", "Envoyée"
        RECEIVED = "received", "Reçue"
        DECLINED = "declined", "Refusée"

    # Posé par apps.reviews.visibility pour la personne connectée, jamais enregistré.
    is_hidden = False

    ACTIVE_STATES = {State.ASSIGNED, State.SENT}
    DUE_SOON_DAYS = 7

    class Verdict(models.TextChoices):
        FAVORABLE = "favorable", "Favorable"
        NEEDS_REVISION = "needs_revision", "Révision requise"
        UNFAVORABLE = "unfavorable", "Défavorable"

    article = models.ForeignKey(
        "articles.Article",
        on_delete=models.CASCADE,
        related_name="review_requests",
        verbose_name="Article",
    )
    article_version = models.ForeignKey(
        "articles.ArticleVersion",
        on_delete=models.PROTECT,
        verbose_name="Version relue",
    )
    reviewer = models.ForeignKey(
        "contacts.Contact",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Relecteur·ice",
    )
    reviewer_name_snapshot = models.CharField(
        max_length=200, verbose_name="Nom du relecteur·ice (snapshot)"
    )
    deadline = models.DateField(verbose_name="Date limite")
    state = models.CharField(
        max_length=20,
        choices=State.choices,
        default=State.ASSIGNED,
        verbose_name="État",
    )
    sent_at = models.DateTimeField(blank=True, null=True, verbose_name="Envoyée le")
    received_file = models.FileField(
        upload_to=VersionedUploadTo("reviews/files"),
        blank=True,
        null=True,
        verbose_name="Fichier de relecture",
    )
    received_at = models.DateTimeField(blank=True, null=True, verbose_name="Reçue le")
    reminder_sent_at = models.DateTimeField(blank=True, null=True, verbose_name="Rappel envoyé le")
    verdict = models.CharField(
        max_length=20,
        choices=Verdict.choices,
        blank=True,
        verbose_name="Verdict",
    )
    anonymous_file = models.FileField(
        upload_to=VersionedUploadTo("reviews/anonymous"),
        blank=True,
        null=True,
        verbose_name="Fichier anonymisé",
    )
    reviewer_comment = models.TextField(blank=True, verbose_name="Commentaire pour la rédaction")
    internal_notes = models.TextField(blank=True, verbose_name="Notes internes")
    # Posé à la clôture sur les demandes restées sans réponse, et au lancement d'un nouveau
    # tour sur les avis du tour précédent : plus rien n'est attendu ni modifiable.
    locked_at = models.DateTimeField(blank=True, null=True, verbose_name="Verrouillée le")

    class Meta:
        verbose_name = "Demande de relecture"
        verbose_name_plural = "Demandes de relecture"
        ordering = ["deadline"]

    def __str__(self):
        return f"Relecture de « {self.article} » par {self.reviewer_name_snapshot}"

    def get_badge_tone(self) -> str:
        from apps.core.display import REVIEW_STATE_TONES
        return REVIEW_STATE_TONES.get(self.state, "neutral")

    @property
    def is_open(self) -> bool:
        """On attend encore quelque chose : l'envoi de l'article, ou l'avis."""
        return (
            self.state in self.ACTIVE_STATES
            and self.locked_at is None
            and self.article.issue.state not in self.article.issue.ARCHIVED_STATES
        )

    @property
    def is_overdue(self) -> bool:
        return (
            self.state == self.State.SENT
            and self.locked_at is None
            and self.deadline < timezone.localdate()
        )

    @property
    def days_late(self) -> int:
        return (timezone.localdate() - self.deadline).days if self.is_overdue else 0

    @property
    def due_soon_label(self) -> str:
        """« Plus que 3 jours » à l'approche de la date limite, vide sinon."""
        days_left = (self.deadline - timezone.localdate()).days
        if self.state != self.State.SENT or not 0 <= days_left < self.DUE_SOON_DAYS:
            return ""
        if days_left == 0:
            return "Dernier jour"
        return "Plus qu'un jour" if days_left == 1 else f"Plus que {days_left} jours"

    @property
    def can_be_replaced(self) -> bool:
        """Le relecteur peut remplacer son dépôt tant que la relecture n'est pas close."""
        return (
            self.state == self.State.RECEIVED
            and self.locked_at is None
            and self.article.state in self.article.REVIEW_OPEN_STATES
            and self.article.issue.state not in self.article.issue.ARCHIVED_STATES
        )
