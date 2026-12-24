import sys

from django.core.management.base import BaseCommand, CommandError

from apps.core.alerts import send_alert


class Command(BaseCommand):
    help = "Envoie une alerte à l'administrateur. Le message est lu sur l'entrée standard."

    def add_arguments(self, parser):
        parser.add_argument("subject", help="Objet de l'e-mail")

    def handle(self, *args, **options):
        try:
            send_alert(options["subject"], sys.stdin.read() or "(aucun détail)")
        except Exception as exc:
            raise CommandError(f"Alerte non envoyée : {exc}") from exc
