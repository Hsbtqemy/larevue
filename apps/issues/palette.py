"""Couleur d'un numéro : prise dans la gamme de sa revue, proche de son image,
et différente de celle des numéros voisins."""

import colorsys
import logging

from django.core.cache import cache
from django.db.models import F
from PIL import Image

logger = logging.getLogger(__name__)

# Gamme de la revue → clé → teinte d'image qui l'appelle, de 0 à 1. Les couleurs elles-mêmes sont dans edito.css,
# sous la classe « tint-<gamme>-<clé> ». Une gamme sans teintes ne suit pas les images.
PALETTES = {
    "atelier": {"brick": 0.035, "slate": 0.567, "olive": 0.206, "ochre": 0.108, "prune": 0.915},
    "rivage": {"sea": 0.590, "sand": 0.113, "lagoon": 0.487, "iris": 0.690, "sky": 0.530},
    "jardin": {"peony": 0.940, "pine": 0.408, "iris": 0.710, "moss": 0.189, "clay": 0.047},
    "affiche": {
        "orange": 0.050, "cobalt": 0.616, "yellow": 0.125, "emerald": 0.460, "magenta": 0.900,
    },
    "encre": dict.fromkeys("12345"),
}
CACHE_SECONDS = 30 * 24 * 3600


def _hue_distance(a, b):
    gap = abs(a - b)
    return min(gap, 1 - gap)


def _colors_from_image(file, hues) -> list[str]:
    """Clés présentes dans l'image, la plus forte d'abord. Vide pour une image sans couleur."""
    with file.open("rb") as handle, Image.open(handle) as image:
        image.draft("RGB", (128, 128))
        pixels = image.convert("RGB").resize((48, 48)).tobytes()

    votes = dict.fromkeys(hues, 0.0)
    for i in range(0, len(pixels), 3):
        hue, saturation, value = colorsys.rgb_to_hsv(*(c / 255 for c in pixels[i : i + 3]))
        if saturation > 0.35 and value > 0.15:
            nearest = min(hues, key=lambda key: _hue_distance(hue, hues[key]))
            votes[nearest] += saturation * value
    floor = 0.15 * sum(votes.values())
    ranked = sorted(votes, key=votes.get, reverse=True)
    return [key for key in ranked if votes[key] and votes[key] >= floor]


def _image_colors(file, palette) -> list[str]:
    hues = PALETTES[palette]
    if None in hues.values():
        return []
    cache_key = f"issue-colors:{palette}:{file.name}"
    colors = cache.get(cache_key)
    if colors is None:
        try:
            colors = _colors_from_image(file, hues)
        except Exception:
            # Fichier absent ou illisible : la page doit s'afficher quand même.
            logger.warning("Couleur illisible pour %s", file.name, exc_info=True)
            colors = []
        cache.set(cache_key, colors, CACHE_SECONDS)
    return colors


def journal_colors(journal) -> dict[int, str]:
    """Couleur de chaque numéro de la revue, archives comprises.

    Un numéro qui a une image prend la couleur de l'image. Les autres évitent les couleurs
    des numéros voisins. Les numéros archivés comptent aussi : une couleur ne change donc
    pas quand un autre numéro paraît.
    """
    issues = list(
        journal.issues.order_by(F("sort_order").asc(nulls_last=True), "pk").only(
            "journal", "state", "cover_image"
        )
    )
    keys = list(PALETTES[journal.palette])
    chosen = [
        next(iter(_image_colors(i.cover_image, journal.palette)), "") if i.cover_image else ""
        for i in issues
    ]
    for index, color in enumerate(chosen):
        if color:
            continue
        # Du plus proche au plus lointain ; on garde toujours au moins une couleur libre.
        free = keys[index % len(keys) :] + keys[: index % len(keys)]
        for gap in range(1, len(keys)):
            for near in (index - gap, index + gap):
                if 0 <= near < len(chosen) and chosen[near] in free and len(free) > 1:
                    free.remove(chosen[near])
        chosen[index] = free[0]
    return {
        issue.pk: f"{journal.palette}-{color}"
        for issue, color in zip(issues, chosen, strict=True)
    }


def assign_colors(journal, issues) -> None:
    """Pose `issue.color` sur chaque numéro."""
    colors = journal_colors(journal)
    for issue in issues:
        issue.color = colors.get(issue.pk) or f"{journal.palette}-{next(iter(PALETTES[journal.palette]))}"
