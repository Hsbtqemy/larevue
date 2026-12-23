"""Les fichiers terminés d'un numéro, rangés comme son sommaire, dans un ZIP."""

import os
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field

from django.db.models.fields.files import FieldFile
from django.utils import timezone
from django.utils.text import slugify

from apps.articles.models import Article
from apps.issues.progress import latest_version


@dataclass
class IssueFiles:
    # (chemin dans le ZIP, fichier)
    entries: list[tuple[str, FieldFile]] = field(default_factory=list)
    included: list[Article] = field(default_factory=list)
    # Articles pas encore validés, ou validés sans fichier déposé.
    left_out: list[Article] = field(default_factory=list)


def issue_file_stem(issue) -> str:
    return slugify(f"{issue.journal.name} {issue.number}") or "numero"


def _folder_name(title) -> str:
    """Titre de section utilisable comme nom de dossier, y compris sous Windows."""
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', " ", title)
    return " ".join(name.split())[:60].strip(" .") or "Section"


def issue_files(issue, articles, sections) -> IssueFiles:
    """Ce que contient le ZIP. `articles` et `sections` sont dans l'ordre du sommaire.

    Les numéros suivent le sommaire complet : un article pas encore validé laisse
    un trou, et les autres gardent le même nom d'un export à l'autre.
    """
    files = IssueFiles()
    groups = [(section.pk, f"{i} - {_folder_name(section.title)}/") for i, section in enumerate(sections, 1)]
    groups.append((None, "Hors section/" if sections else ""))

    for section_id, folder in groups:
        in_group = [article for article in articles if article.section_id == section_id]
        for position, article in enumerate(in_group, 1):
            version = latest_version(article)
            if article.state != Article.State.VALIDATED or not version:
                files.left_out.append(article)
                continue
            files.included.append(article)
            files.entries.append((f"{folder}{position:02d}-{version.download_name}", version.file))

    if issue.final_pdf:
        files.entries.append((f"{issue_file_stem(issue)}.pdf", issue.final_pdf))
    if issue.cover_image:
        extension = os.path.splitext(issue.cover_image.name)[1].lower()
        files.entries.append((f"image-du-numero{extension}", issue.cover_image))
    return files


def build_zip(entries, root):
    """Écrit le ZIP dans un fichier temporaire, effacé à sa fermeture.

    Sans compression : les Word, les PDF et les images sont déjà compressés.
    """
    output = tempfile.TemporaryFile()
    now = timezone.localtime().timetuple()[:6]
    try:
        with zipfile.ZipFile(output, "w", zipfile.ZIP_STORED) as archive:
            for path, field_file in entries:
                info = zipfile.ZipInfo(f"{root}/{path}", date_time=now)
                with field_file.storage.open(field_file.name, "rb") as source, archive.open(info, "w") as target:
                    shutil.copyfileobj(source, target)
    except BaseException:
        output.close()
        raise
    output.seek(0)
    return output
