"""Traductions de HostDeck (français = langue source, anglais = traduction).

La langue est choisie au démarrage à partir des préférences utilisateur
(``auto`` suit la locale du système). ``_()`` lit la traduction à chaque appel,
ce qui permet de changer de langue sans relancer le processus.
"""

from __future__ import annotations

import gettext
import os
from pathlib import Path

from hostdeck import GETTEXT_DOMAIN

SUPPORTED_LANGUAGES = ("fr", "en")
LANGUAGE_NAMES = {"fr": "Français", "en": "English"}

_current: gettext.NullTranslations = gettext.NullTranslations()
_language: str = "fr"


def locale_dir() -> Path:
    """Dossier des fichiers .mo : variable d'env, arborescence source, ou /usr/share/locale."""
    override = os.environ.get("HOSTDECK_LOCALE_DIR")
    if override:
        return Path(override)
    local = Path(__file__).resolve().parent / "locale"
    if local.is_dir():
        return local
    return Path("/usr/share/locale")


def normalize_language(value: str | None) -> str:
    """Transforme ``fr_FR.UTF-8`` en ``fr`` ; retourne ``fr`` par défaut."""
    if not value:
        return "fr"
    code = value.split(".")[0].split("@")[0].split("_")[0].strip().lower()
    return code if code in SUPPORTED_LANGUAGES else "fr"


def system_language(env: dict[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    for key in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        value = env.get(key)
        if value:
            return normalize_language(value)
    return "fr"


def install(language: str | None = None) -> str:
    """Installe la traduction demandée (``auto`` ou ``None`` suit le système)."""
    global _current, _language
    if language in (None, "auto"):
        _language = system_language()
    else:
        _language = normalize_language(language)
    try:
        _current = gettext.translation(
            GETTEXT_DOMAIN,
            localedir=str(locale_dir()),
            languages=[_language],
            fallback=False,
        )
    except OSError:
        _current = gettext.NullTranslations()
    return _language


def current_language() -> str:
    return _language


def _(message: str) -> str:
    """Traduit un texte (français → langue active)."""
    return _current.gettext(message)


def N_(message: str) -> str:
    """Marque un texte à traduire plus tard (non traduit immédiatement)."""
    return message
