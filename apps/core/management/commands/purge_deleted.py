import os
from datetime import timedelta

from django.apps import apps
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone

from apps.articles.models import Article
from apps.contacts.models import Contact
from apps.core.models import DELETED_DAYS, UnusedFile
from apps.issues.models import Issue
from apps.journals.models import Journal
from apps.public.models import AccessRequest
from apps.reviews.models import ReviewRequest

# Durée annoncée dans la page « Données personnelles » : modifier les deux ensemble.
ACCESS_REQUEST_DAYS = 365

# Les seuls dossiers que la commande nettoie.
UPLOAD_DIRS = (
    "articles/versions",
    "issue_documents",
    "issues/covers",
    "issues/final_pdfs",
    "journal_documents",
    "journals/guidelines",
    "journals/logos",
    "reviews/anonymous",
    "reviews/files",
)


class Command(BaseCommand):
    help = (
        "Efface pour de bon ce qui a été supprimé dans Edito il y a plus de 30 jours, "
        "les fichiers inutilisés depuis 30 jours et les demandes d'accès de plus d'un an."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Affiche ce qui serait effacé sans rien effacer.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        now = timezone.now()
        deleted_before = now - timedelta(days=DELETED_DAYS)

        # L'effacement d'une simulation est annulé : elle compte ainsi exactement les mêmes fichiers.
        with transaction.atomic():
            used_before = self._used_files()
            counts = self._purge_rows(deleted_before, now - timedelta(days=ACCESS_REQUEST_DAYS))
            files, waiting = self._unused_files(used_before, now, deleted_before)
            if dry_run:
                transaction.set_rollback(True)

        if not dry_run:
            for name in files:
                default_storage.delete(name)

        verb = "seraient effacés" if dry_run else "effacés"
        for label, count in counts.items():
            self.stdout.write(f"{label} : {count}")
        self.stdout.write(f"Fichiers inutilisés : {len(files)}")
        if options["verbosity"] > 1:
            for name in files:
                self.stdout.write(f"  {name}")
        self.stdout.write(f"Fichiers inutilisés depuis moins de {DELETED_DAYS} jours, gardés : {waiting}")
        self.stdout.write(f"{sum(counts.values()) + len(files)} élément(s) {verb}.")

    @staticmethod
    def _purge_rows(deleted_before, requested_before):
        old = Q(deleted_at__lt=deleted_before)
        # Les relectures d'abord : elles protègent les versions d'article. Le contenu d'une revue
        # ou d'un numéro supprimé part avec lui.
        steps = (
            ("Relectures", ReviewRequest.all_objects.filter(
                old
                | Q(article__deleted_at__lt=deleted_before)
                | Q(article__issue__deleted_at__lt=deleted_before)
                | Q(article__issue__journal__deleted_at__lt=deleted_before)
            )),
            ("Articles", Article.all_objects.filter(
                old
                | Q(issue__deleted_at__lt=deleted_before)
                | Q(issue__journal__deleted_at__lt=deleted_before)
            )),
            ("Numéros", Issue.all_objects.filter(old | Q(journal__deleted_at__lt=deleted_before))),
            # L'auteur d'un article encore présent est gardé.
            ("Contacts", Contact.all_objects.filter(
                old | Q(journal__deleted_at__lt=deleted_before), authored_articles__isnull=True
            )),
            ("Revues et projets", Journal.all_objects.filter(old)),
            ("Demandes d'accès", AccessRequest.objects.filter(created_at__lt=requested_before)),
        )
        counts = {}
        for label, queryset in steps:
            counts[label] = queryset.count()
            queryset.delete()
        return counts

    @staticmethod
    def _used_files():
        used = set()
        for model in apps.get_models():
            for field in model._meta.concrete_fields:
                if isinstance(field, models.FileField):
                    used.update(model._base_manager.values_list(field.name, flat=True))
        return used

    def _unused_files(self, used_before, now, noticed_before):
        """Les fichiers à effacer, et le nombre de ceux qui attendent encore.

        Un fichier remplacé est gardé 30 jours à partir du premier passage qui le trouve inutilisé.
        Ceux des fiches que ce passage vient d'effacer ont déjà attendu : ils partent avec elles.
        """
        used = self._used_files()
        unused = self._stored_files() - used
        UnusedFile.objects.exclude(name__in=unused).delete()
        UnusedFile.objects.bulk_create(
            [UnusedFile(name=name, noticed_at=now) for name in sorted(unused)], ignore_conflicts=True
        )
        expired = UnusedFile.objects.filter(
            Q(noticed_at__lt=noticed_before) | Q(name__in=unused & used_before)
        )
        files = sorted(expired.values_list("name", flat=True))
        expired.delete()
        return files, len(unused) - len(files)

    @staticmethod
    def _stored_files():
        stored = set()
        for folder in UPLOAD_DIRS:
            for directory, _, names in os.walk(default_storage.path(folder)):
                for name in names:
                    relative = os.path.relpath(os.path.join(directory, name), default_storage.location)
                    stored.add(relative.replace(os.sep, "/"))
        return stored
