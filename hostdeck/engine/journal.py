"""Journal des commandes.

Deux fichiers JSONL (une ligne JSON par action) :
- /var/log/hostdeck/commands.jsonl : actions privilégiées, écrites par l'assistant root ;
- ~/.local/state/hostdeck/commands.jsonl : actions locales, écrites par l'application.

Les valeurs sensibles (mot de passe, jeton, clé…) ne sont jamais écrites en clair.
"""

from __future__ import annotations

import getpass
import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from hostdeck.core.paths import Paths

SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "apikey",
    "api_key",
    "private_key",
    "mot_de_passe",
)
DEFAULT_LIMIT = 200

# Rotation : un journal au-delà de 1 Mo est renommé journal.1, journal.2…
# (5 fichiers conservés). Voir la section Journal du README.
MAX_JOURNAL_BYTES = 1024 * 1024
ROTATE_KEEP = 5


def action_scope(action: str) -> str:
    """Portée d'une action : le préfixe avant le point (``systemd``, ``sites``, ``mail``…)."""
    prefix = str(action or "").split(".", 1)[0].strip()
    return prefix or "autre"


def format_size(size: int | float | None) -> str:
    """Taille lisible (octets, Ko ou Mo)."""
    if size is None:
        return "—"
    value = float(max(0, size))
    if value < 1024:
        return f"{int(value)} o"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f} Ko"
    return f"{value / (1024 * 1024):.2f} Mo"


def rotate_journal(path: Path, max_bytes: int = MAX_JOURNAL_BYTES, keep: int = ROTATE_KEEP) -> list[Path]:
    """Fait tourner un journal trop volumineux ; retourne les fichiers renommés."""
    try:
        if path.stat().st_size <= max_bytes:
            return []
    except OSError:
        return []
    rotated: list[Path] = []
    try:
        oldest = path.with_name(f"{path.name}.{keep}")
        if oldest.exists():
            oldest.unlink()
        for index in range(keep - 1, 0, -1):
            source = path.with_name(f"{path.name}.{index}")
            if source.exists():
                source.rename(path.with_name(f"{path.name}.{index + 1}"))
                rotated.append(source)
        path.rename(path.with_name(f"{path.name}.1"))
        rotated.append(path)
    except OSError:
        return rotated
    return rotated


def entry_to_text(entry: "JournalEntry") -> str:
    """Une entrée du journal en une ligne de texte lisible (export .txt)."""
    status = "OK" if entry.ok else "ECHEC"
    origin = "root" if entry.privileged else "utilisateur"
    code = "" if entry.exit_code is None else f" code={entry.exit_code}"
    duration = "" if entry.duration_ms is None else f" {entry.duration_ms}ms"
    parts = [
        entry.ts,
        status,
        entry.action,
        f"scope={action_scope(entry.action)}",
        f"user={entry.user or '-'}",
        origin + code + duration,
    ]
    line = " | ".join(parts) + " | " + (entry.command or "-")
    if entry.error:
        line += " | erreur: " + entry.error.replace("\n", " ")
    return line


def sanitize_params(value: Any) -> Any:
    """Remplace la valeur des champs sensibles par ``***``."""
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for key, item in value.items():
            if any(part in str(key).lower() for part in SENSITIVE_KEY_PARTS):
                clean[str(key)] = "***"
            else:
                clean[str(key)] = sanitize_params(item)
        return clean
    if isinstance(value, (list, tuple)):
        return [sanitize_params(item) for item in value]
    return value


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass
class JournalEntry:
    ts: str = field(default_factory=now_iso)
    user: str = ""
    action: str = ""
    params: dict = field(default_factory=dict)
    command: str = ""
    exit_code: int | None = None
    duration_ms: int | None = None
    ok: bool = True
    privileged: bool = False
    error: str | None = None

    def to_dict(self) -> dict:
        return {
            "ts": self.ts,
            "user": self.user,
            "action": self.action,
            "params": sanitize_params(self.params),
            "command": self.command,
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "ok": self.ok,
            "privileged": self.privileged,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "JournalEntry":
        if not isinstance(data, dict):
            raise ValueError("entrée de journal invalide")
        ts = data.get("ts")
        action = data.get("action")
        if not isinstance(ts, str) or not isinstance(action, str) or not action:
            raise ValueError("entrée de journal incomplète")
        params = data.get("params")
        exit_code = data.get("exit_code")
        duration_ms = data.get("duration_ms")
        error = data.get("error")
        return cls(
            ts=ts,
            user=str(data.get("user") or ""),
            action=action,
            params=params if isinstance(params, dict) else {},
            command=str(data.get("command") or ""),
            exit_code=exit_code if isinstance(exit_code, int) else None,
            duration_ms=duration_ms if isinstance(duration_ms, int) else None,
            ok=bool(data.get("ok", False)),
            privileged=bool(data.get("privileged", False)),
            error=error if isinstance(error, str) and error else None,
        )


class Journal:
    def __init__(self, paths: Paths, user: str | None = None) -> None:
        self.paths = paths
        self.user = user or _current_user()
        self.warnings: list[str] = []

    # -- écriture ---------------------------------------------------------
    def append(self, entry: JournalEntry, *, privileged: bool = False) -> Path | None:
        """Ajoute une entrée au journal système (privilégié) ou utilisateur."""
        entry.privileged = privileged
        if not entry.user:
            entry.user = self.user
        target = self.paths.journal_system if privileged else self.paths.journal_user
        line = json.dumps(entry.to_dict(), ensure_ascii=False) + "\n"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            rotate_journal(target)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
            return target
        except OSError:
            if privileged:
                raise
            return None

    # -- lecture ----------------------------------------------------------
    def read(self, limit: int = DEFAULT_LIMIT) -> list[JournalEntry]:
        """Lit les deux journaux, fusionne, trie du plus récent au plus ancien."""
        self.warnings = []
        entries: list[JournalEntry] = []
        for path, privileged in ((self.paths.journal_system, True), (self.paths.journal_user, False)):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as handle:
                    for line in handle:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            entry = JournalEntry.from_dict(json.loads(line))
                        except (ValueError, json.JSONDecodeError):
                            continue
                        entry.privileged = privileged
                        entries.append(entry)
            except FileNotFoundError:
                continue
            except PermissionError:
                if privileged:
                    self.warnings.append("system_log_unreadable")
            except OSError:
                if privileged:
                    self.warnings.append("system_log_unreadable")
        entries.sort(key=lambda item: item.ts, reverse=True)
        return entries[: max(0, limit)]

    def export_text(
        self, entries: list[JournalEntry] | None = None, destination: Path | None = None
    ) -> Path:
        """Écrit le journal (ou les entrées filtrées) dans un fichier .txt horodaté."""
        if destination is None:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            destination = self.paths.exports_dir / f"journal-{stamp}.txt"
        selected = list(reversed(entries)) if entries is not None else list(reversed(self.read(limit=100000)))
        destination.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "# HostDeck — journal des commandes",
            f"# Exporté le {now_iso()}",
            f"# {len(selected)} entrées",
            "",
        ]
        lines.extend(entry_to_text(item) for item in selected)
        destination.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return destination

    def export(self, destination: Path | None = None) -> Path:
        """Écrit tout le journal lisible dans un fichier JSON et retourne son chemin."""
        if destination is None:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            destination = self.paths.exports_dir / f"journal-{stamp}.json"
        entries = list(reversed(self.read(limit=100000)))
        payload = {
            "application": "HostDeck",
            "exported_at": now_iso(),
            "entries": [entry.to_dict() for entry in entries],
        }
        destination.parent.mkdir(parents=True, exist_ok=True)
        with open(destination, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        return destination


def _current_user() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return "inconnu"
