"""Préférences utilisateur (fichier INI dans ~/.config/hostdeck)."""

from __future__ import annotations

import configparser
from dataclasses import dataclass

from hostdeck.core.paths import Paths

DEFAULT_WIDTH = 1160
DEFAULT_HEIGHT = 760
MIN_WIDTH = 800
MIN_HEIGHT = 520


@dataclass
class Preferences:
    language: str = "auto"
    last_page: str = "dashboard"
    width: int = DEFAULT_WIDTH
    height: int = DEFAULT_HEIGHT

    @classmethod
    def load(cls, paths: Paths) -> "Preferences":
        prefs = cls()
        parser = configparser.ConfigParser()
        try:
            parser.read(paths.preferences_file, encoding="utf-8")
        except (OSError, configparser.Error):
            return prefs
        if parser.has_section("ui"):
            section = parser["ui"]
            language = section.get("language", "auto").strip().lower()
            prefs.language = language if language in ("auto", "fr", "en") else "auto"
            prefs.last_page = section.get("last_page", "dashboard").strip() or "dashboard"
            prefs.width = _bounded_int(section.get("width"), DEFAULT_WIDTH, MIN_WIDTH, 3840)
            prefs.height = _bounded_int(section.get("height"), DEFAULT_HEIGHT, MIN_HEIGHT, 2160)
        return prefs

    def save(self, paths: Paths) -> None:
        parser = configparser.ConfigParser()
        parser["ui"] = {
            "language": self.language,
            "last_page": self.last_page,
            "width": str(self.width),
            "height": str(self.height),
        }
        try:
            paths.config.mkdir(parents=True, exist_ok=True)
            with open(paths.preferences_file, "w", encoding="utf-8") as handle:
                parser.write(handle)
        except OSError:
            # Les préférences ne sont pas critiques : on continue sans les sauver.
            pass


def _bounded_int(value: str | None, default: int, low: int, high: int) -> int:
    try:
        number = int(str(value))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))
