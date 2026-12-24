"""Icônes de services (dashboardicons.com) et icône de l'application.

Les icônes sont des fichiers SVG déposés dans ``data/icons/services/``
(sources) ou ``/usr/share/hostdeck/icons/services/`` (paquet installé).
L'icône principale du projet est ``data/org.nexgen999.HostDeck.png``
(Synology Webstation, dashboardicons.com).
"""

from __future__ import annotations

import os
from pathlib import Path

from hostdeck import APP_ID

_here = Path(__file__).resolve()
_SOURCE_DATA = _here.parents[2] / "data"  # hostdeck/ui/icons.py -> racine du dépôt


def data_dirs() -> list[Path]:
    """Dossiers de données, du plus prioritaire au moins prioritaire."""
    candidates: list[Path] = []
    env = os.environ.get("HOSTDECK_DATA_DIR")
    if env:
        candidates.append(Path(env))
    candidates.append(_SOURCE_DATA)
    candidates.append(Path("/usr/share/hostdeck"))
    return [item for item in candidates if item.is_dir()]


def service_icon_path(name: str) -> Path | None:
    """Chemin de l'icône SVG d'un service (``apache``, ``nginx``…), ou ``None``."""
    if not name:
        return None
    filename = name if name.endswith(".svg") else f"{name}.svg"
    for base in data_dirs():
        candidate = base / "icons" / "services" / filename
        if candidate.is_file():
            return candidate
    return None


def app_icon_path() -> Path | None:
    """Chemin de l'icône principale du projet (PNG Synology Webstation)."""
    for base in data_dirs():
        candidate = base / f"{APP_ID}.png"
        if candidate.is_file():
            return candidate
    return None
