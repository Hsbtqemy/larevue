import io
import logging
import subprocess
import sys
from pathlib import Path

from django.core import mail
from django.core.management import call_command
from django.test import RequestFactory
from django.urls import resolve, reverse

from apps.core.alerts import MAX_PER_HOUR, AlertHandler

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/serveur/edito-tache.sh"


def _emit(handler, error=None):
    path = reverse("accounts:reviewer_activate", kwargs={"token": "jeton-prive"})
    request = RequestFactory().post(path, {"password": "tres-prive"})
    request.resolver_match = resolve(path)
    try:
        raise error or ValueError("cassé")
    except Exception:
        record = logging.LogRecord("django.request", logging.ERROR, "", 0, "x", None, sys.exc_info())
    record.request = request
    handler.emit(record)


class TestAlertHandler:
    def test_message_has_no_private_data(self, settings):
        _emit(AlertHandler())
        message = mail.outbox[0]
        assert message.to == [settings.ALERT_EMAIL]
        assert "ValueError" in message.subject
        assert "cassé" in message.body
        assert "prive" not in message.body

    def test_same_error_is_sent_once(self):
        handler = AlertHandler()
        _emit(handler)
        _emit(handler)
        _emit(handler, KeyError("autre"))
        assert len(mail.outbox) == 2

    def test_total_is_limited(self):
        handler = AlertHandler()
        for n in range(MAX_PER_HOUR + 5):
            _emit(handler, type(f"Erreur{n}", (Exception,), {})())
        assert len(mail.outbox) == MAX_PER_HOUR

    def test_response_without_exception(self):
        record = logging.LogRecord("django.request", logging.ERROR, "", 0, "x", None, None)
        record.status_code = 502
        AlertHandler().emit(record)
        assert "502" in mail.outbox[0].subject


def test_command_sends_standard_input(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("la base ne répond pas"))
    call_command("send_alert", "Échec : Sauvegarde")
    assert mail.outbox[0].subject == "[Edito] Échec : Sauvegarde"
    assert "ne répond pas" in mail.outbox[0].body


class TestScheduledTask:
    def _run(self, tmp_path, *command):
        journal = tmp_path / "logs/tache.log"
        env = {
            "PATH": "/usr/bin:/bin", "EDITO_PYTHON": sys.executable, "SECRET_KEY": "x",
            "DJANGO_SETTINGS_MODULE": "config.settings.development",
        }
        result = subprocess.run([SCRIPT, "Essai", journal, *command], env=env, timeout=60)
        return result.returncode, journal.read_text()

    def test_success_is_only_logged(self, tmp_path):
        code, log = self._run(tmp_path, "echo", "fini")
        assert code == 0
        assert "fini" in log
        assert "Subject:" not in log

    def test_failure_sends_the_output(self, tmp_path):
        # En développement, l'e-mail s'écrit dans la sortie de la commande, donc dans le journal.
        code, log = self._run(tmp_path, "bash", "-o", "pipefail", "-c", "ls /absent | cat")
        assert code != 0
        assert "Subject:" in log
