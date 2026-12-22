"""Couleur de fond d'un numéro à l'accueil : la teinte la plus proche de son image."""

import colorsys
import logging

from django.core.cache import cache
from PIL import Image

logger = logging.getLogger(__name__)

# Clé (classe CSS) → teinte, de 0 à 1. Les couleurs elles-mêmes sont dans todo.css.
PALETTE = {"brick": 0.035, "ochre": 0.108, "olive": 0.206, "slate": 0.567}
CACHE_SECONDS = 30 * 24 * 3600


def _hue_distance(a, b):
    gap = abs(a - b)
    return min(gap, 1 - gap)


def _color_from_image(file) -> str:
    """Retourne la clé dominante, ou une chaîne vide pour une image sans couleur."""
    with file.open("rb") as handle, Image.open(handle) as image:
        image.draft("RGB", (128, 128))
        pixels = image.convert("RGB").resize((48, 48)).tobytes()

    votes = dict.fromkeys(PALETTE, 0.0)
    for i in range(0, len(pixels), 3):
        hue, saturation, value = colorsys.rgb_to_hsv(*(c / 255 for c in pixels[i : i + 3]))
        if saturation > 0.35 and value > 0.15:
            nearest = min(PALETTE, key=lambda key: _hue_distance(hue, PALETTE[key]))
            votes[nearest] += saturation * value
    best = max(votes, key=votes.get)
    return best if votes[best] else ""


def _image_color(file) -> str:
    cache_key = f"issue-color:{file.name}"
    color = cache.get(cache_key)
    if color is None:
        try:
            color = _color_from_image(file)
        except Exception:
            # Fichier absent ou illisible : l'accueil doit s'afficher quand même.
            logger.warning("Couleur illisible pour %s", file.name, exc_info=True)
            color = ""
        cache.set(cache_key, color, CACHE_SECONDS)
    return color


def assign_colors(issues) -> None:
    """Pose `issue.color`. Sans image, évite de répéter la couleur du numéro précédent."""
    keys = list(PALETTE)
    previous = None
    for issue in issues:
        color = _image_color(issue.cover_image) if issue.cover_image else ""
        if not color:
            start = issue.pk % len(keys)
            color = next(k for k in keys[start:] + keys[:start] if k != previous)
        issue.color = previous = color
