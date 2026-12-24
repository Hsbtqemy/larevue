import os
from datetime import datetime, timedelta

from django.apps import apps
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone

from apps.articles.models import Article
from apps.contacts.models import Contact
from apps.issues.models import Issue
from apps.journals.models import Journal
from apps.public.models import AccessRequest
from apps.reviews.models import ReviewRequest

# Durées annoncées dans la page « Données personnelles » : modifier les deux ensemble.
DELETED_DAYS = 30
ACCESS_REQUEST_DAYS = 365

# Les seuls dossiers que la commande nettoie.
UPLOAD_DIRS = (
    "articles/versions",
    "issue_documents",
    "issues/covers",
    "issues/final_pdfs",
    "journal_documents",
    "journals/logos",
    "reviews/anonymous",
    "reviews/files",
)


class Command(BaseCommand):
    help = (
        "Efface pour de bon ce qui a été supprimé dans Edito il y a plus de 30 jours, "
        "les fichiers qui ne servent plus et les demandes d'accès de plus d'un an."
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
            counts = self._purge_rows(deleted_before, now - timedelta(days=ACCESS_REQUEST_DAYS))
            files = self._unused_files(deleted_before)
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
    def _unused_files(modified_before):
        """Fichiers qu'aucune fiche ne cite. Un dépôt récent est gardé : sa fiche s'enregistre peut-être."""
        used = set()
        for model in apps.get_models():
            for field in model._meta.concrete_fields:
                if isinstance(field, models.FileField):
                    used.update(model._base_manager.values_list(field.name, flat=True))

        unused = []
        for folder in UPLOAD_DIRS:
            for directory, _, names in os.walk(default_storage.path(folder)):
                for name in names:
                    path = os.path.join(directory, name)
                    relative = os.path.relpath(path, default_storage.location).replace(os.sep, "/")
                    modified = datetime.fromtimestamp(os.path.getmtime(path), tz=modified_before.tzinfo)
                    if relative not in used and modified < modified_before:
                        unused.append(relative)
        return sorted(unused)
