import os
import secrets

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse

MAX_UPLOAD_MB = 25


def generate_temp_password() -> str:
    """Return a random URL-safe password (~24 chars). Strong enough for a temporary credential."""
    return secrets.token_urlsafe(18)


def actor_name(user):
    return user.get_full_name() or user.email


def create_audit_note(*, issue=None, article=None, author, message):
    from apps.articles.models import InternalNote  # avoid circular import
    InternalNote.objects.create(
        issue=issue,
        article=article,
        author=author,
        content=message,
        is_automatic=True,
    )

try:
    import weasyprint
except OSError:
    weasyprint = None


def file_response(field_file, filename=None):
    filename = filename or os.path.basename(field_file.name)
    return FileResponse(field_file.open("rb"), as_attachment=True, filename=filename)


def guidelines_response(journal):
    """Le fichier de consignes d'une revue, sous un nom que le relecteur reconnaît."""
    file = journal.reviewer_guidelines_file
    if not file:
        raise Http404
    return file_response(file, filename=f"consignes-{journal.slug}{os.path.splitext(file.name)[1]}")


def html_or_pdf_response(html: str, *, filename: str) -> HttpResponse:
    if weasyprint is not None:
        pdf = weasyprint.HTML(string=html, base_url=f"{settings.BASE_DIR}/static/").write_pdf()
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response
    return HttpResponse(html, content_type="text/html")


def csv_text(value: str) -> str:
    """Un texte saisi qui commence comme une formule reste du texte dans un tableur."""
    return f"'{value}" if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value
