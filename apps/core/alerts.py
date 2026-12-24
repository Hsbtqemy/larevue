"""Prévenir l'administrateur par e-mail : erreurs du site et tâches de nuit en échec."""

import logging
import time
import traceback

from django.conf import settings
from django.core.mail import send_mail

SAME_ERROR_PAUSE = 3600
MAX_PER_HOUR = 10


def send_alert(subject: str, message: str, *, fail_silently=False) -> None:
    send_mail(
        subject=" ".join(f"[Edito] {subject}".split())[:200],
        message=message,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[settings.ALERT_EMAIL],
        fail_silently=fail_silently,
    )


class AlertHandler(logging.Handler):
    """Un e-mail par page en erreur, sans adresse complète ni données envoyées.

    Les limites sont comptées en mémoire, dans chaque processus : elles doivent tenir
    même quand la base est en panne."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._sent = {}

    def _is_allowed(self, key) -> bool:
        now = time.monotonic()
        self._sent = {k: t for k, t in self._sent.items() if now - t < SAME_ERROR_PAUSE}
        if key in self._sent or len(self._sent) >= MAX_PER_HOUR:
            return False
        self._sent[key] = now
        return True

    def emit(self, record):
        try:
            request = getattr(record, "request", None)
            # Le modèle d'adresse, pas l'adresse : certaines contiennent un lien d'activation.
            match = getattr(request, "resolver_match", None)
            page = f"{request.method} /{match.route}" if match else "page inconnue"
            error = record.exc_info[1] if record.exc_info else None
            name = type(error).__name__ if error else f"code {getattr(record, 'status_code', 500)}"
            if not self._is_allowed((name, page)):
                return
            details = "".join(traceback.format_exception(error)) if error else ""
            send_alert(
                f"Erreur sur le site : {name}",
                f"Page : {page}\n\n{details}\n"
                "La même erreur n'est signalée qu'une fois par heure. "
                "Toutes les erreurs sont dans le journal d'Edito.",
                fail_silently=True,
            )
        except Exception:
            self.handleError(record)
