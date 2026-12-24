from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.core.mail import send_review_reminder
from apps.issues.models import Issue
from apps.reviews.models import ReviewRequest


class Command(BaseCommand):
    help = "Envoie les rappels automatiques aux relecteurs dont la deadline approche."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Affiche les rappels qui seraient envoyés sans les envoyer.",
        )

    @staticmethod
    def _is_due(review, today):
        journal = review.article.issue.journal
        delays = [journal.auto_reminder_days]
        if journal.second_reminder_days is not None:
            delays.append(journal.second_reminder_days)

        # Dernière date de rappel atteinte : on rattrape un envoi manqué ou échoué,
        # sans jamais envoyer les deux rappels d'un coup.
        reached = [
            target for days in delays
            if (target := review.deadline - timedelta(days=days)) <= today
        ]
        if not reached:
            return False
        target_date = max(reached)

        # Demande envoyée à la date prévue ou après : le relecteur vient d'être sollicité.
        if review.sent_at and timezone.localdate(review.sent_at) >= target_date:
            return False
        if review.reminder_sent_at is None:
            return True
        # Avec un seul rappel réglé, tout rappel déjà envoyé (même à la main) suffit.
        return len(delays) > 1 and timezone.localdate(review.reminder_sent_at) < target_date

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        today = timezone.localdate()
        sent = 0
        failed = 0

        candidates = (
            ReviewRequest.objects.filter(
                state=ReviewRequest.State.SENT,
                locked_at__isnull=True,
                deadline__gte=today,
                reviewer__isnull=False,
                article__deleted_at__isnull=True,
                article__issue__deleted_at__isnull=True,
                article__issue__journal__deleted_at__isnull=True,
                article__issue__journal__auto_reminder_days__isnull=False,
            )
            .exclude(reviewer__email="")
            .exclude(article__issue__state__in=Issue.ARCHIVED_STATES)
            .select_related("reviewer__user", "article__issue__journal")
        )

        for review in candidates:
            if not self._is_due(review, today):
                continue
            if dry_run:
                self.stdout.write(
                    f"[dry-run] Rappel → {review.reviewer.email} "
                    f"(deadline : {review.deadline:%d/%m/%Y}, article : {review.article.title})"
                )
            else:
                if not send_review_reminder(review):
                    failed += 1
                    self.stderr.write(f"  Échec du rappel : {review}")
                    continue
                review.reminder_sent_at = timezone.now()
                review.save(update_fields=["reminder_sent_at"])
                self.stdout.write(f"  Rappel envoyé : {review}")
            sent += 1

        label = "qui seraient envoyés" if dry_run else "envoyé(s)"
        self.stdout.write(self.style.SUCCESS(f"{sent} rappel(s) {label}."))
        if failed:
            raise CommandError(f"{failed} rappel(s) en échec, nouvel essai au prochain passage.")
