"""Emplacements de fichiers de HostDeck.

Les chemins système (configuration, journal système) sont root-only.
Les chemins utilisateur (journal local, préférences) restent dans ~/.local
et ~/.config. Chaque chemin peut être dévié par variable d'environnement
pour les tests ou un lancement depuis les sources.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

SITES_DEFAULT_ROOT = Path("/srv/www/hostdeck")


def _xdg(env: dict[str, str], variable: str, default: str, home: Path) -> Path:
    value = env.get(variable)
    return Path(value) if value else home / default


@dataclass(frozen=True)
class Paths:
    etc: Path
    log: Path
    state: Path
    config: Path

    @classmethod
    def default(
        cls,
        env: dict[str, str] | None = None,
        home: Path | str | None = None,
    ) -> "Paths":
        env = dict(os.environ) if env is None else env
        home_path = Path(env.get("HOME") or str(Path.home())) if home is None else Path(home)
        etc = Path(env["HOSTDECK_ETC_DIR"]) if env.get("HOSTDECK_ETC_DIR") else Path("/etc/hostdeck")
        log = Path(env["HOSTDECK_LOG_DIR"]) if env.get("HOSTDECK_LOG_DIR") else Path("/var/log/hostdeck")
        state = (
            Path(env["HOSTDECK_STATE_DIR"])
            if env.get("HOSTDECK_STATE_DIR")
            else _xdg(env, "XDG_STATE_HOME", ".local/state", home_path) / "hostdeck"
        )
        config = (
            Path(env["HOSTDECK_CONFIG_DIR"])
            if env.get("HOSTDECK_CONFIG_DIR")
            else _xdg(env, "XDG_CONFIG_HOME", ".config", home_path) / "hostdeck"
        )
        return cls(etc=etc, log=log, state=state, config=config)

    @property
    def journal_system(self) -> Path:
        return self.log / "commands.jsonl"

    @property
    def journal_user(self) -> Path:
        return self.state / "commands.jsonl"

    @property
    def backups_dir(self) -> Path:
        return self.etc / "backups"

    @property
    def sites_dir(self) -> Path:
        return self.etc / "sites"

    @property
    def exports_dir(self) -> Path:
        return self.state / "exports"

    @property
    def preferences_file(self) -> Path:
        return self.config / "preferences.ini"
