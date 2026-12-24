"""Mise à jour automatique de HostDeck depuis GitHub.

Au lancement, HostDeck compare sa révision locale (``git rev-parse HEAD`` ou
fichier ``REVISION``) à la dernière révision de la branche ``main`` sur GitHub.
Si elle a changé, l'archive de la branche est téléchargée, extraite et copiée
sur l'installation, puis le programme se relance tout seul.

Toutes les erreurs réseau ou d'écriture sont ignorées : hors ligne, ou dans
une installation système non modifiable (paquet RPM), HostDeck démarre
normalement.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

GITHUB_REPO = "nexgen999/PS5-Fedora_Web-Server-Manager"
UPDATE_BRANCH = "main"
API_COMMIT_URL = f"https://api.github.com/repos/{GITHUB_REPO}/commits/{UPDATE_BRANCH}"
TARBALL_URL = f"https://codeload.github.com/{GITHUB_REPO}/tar.gz/refs/heads/{UPDATE_BRANCH}"
REVISION_FILE = "REVISION"
TIMEOUT = 6
DOWNLOAD_TIMEOUT = 60
SKIP_ENV = "HOSTDECK_JUST_UPDATED"
USER_AGENT = "HostDeck-updater"


def install_root() -> Path:
    """Dossier qui contient le paquet ``hostdeck`` (dépôt cloné ou installé)."""
    return Path(__file__).resolve().parent.parent


def read_local_revision(root: Path) -> str | None:
    """Révision locale : fichier ``REVISION`` en priorité, sinon HEAD de git."""
    marker = root / REVISION_FILE
    try:
        if marker.is_file():
            value = marker.read_text(encoding="utf-8").strip()
            if value:
                return value
    except OSError:
        pass
    if (root / ".git").exists() and shutil.which("git"):
        try:
            result = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0:
                value = result.stdout.strip()
                if value:
                    return value
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def write_revision(root: Path, revision: str) -> None:
    (root / REVISION_FILE).write_text(revision.strip() + "\n", encoding="utf-8")


def can_update(root: Path) -> bool:
    """Vrai si le dossier d'installation est modifiable (dépôt cloné, pas /usr)."""
    if not (root / "hostdeck" / "__init__.py").is_file():
        return False
    probe = root / ".hostdeck-write-test"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _request(url: str) -> urllib.request.Request:
    return urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})


def fetch_json(url: str, *, opener=urllib.request.urlopen) -> dict:
    with opener(_request(url), timeout=TIMEOUT) as response:
        data = json.loads(response.read().decode("utf-8"))
    return data if isinstance(data, dict) else {}


def remote_revision(*, opener=urllib.request.urlopen) -> str | None:
    """Dernière révision de ``main`` sur GitHub, ou ``None`` si illisible."""
    try:
        data = fetch_json(API_COMMIT_URL, opener=opener)
    except Exception:
        return None
    sha = data.get("sha")
    return sha if isinstance(sha, str) and sha else None


def update_available(root: Path, *, opener=urllib.request.urlopen) -> str | None:
    """Retourne la révision distante si elle diffère de la révision locale."""
    remote = remote_revision(opener=opener)
    if not remote:
        return None
    if remote == read_local_revision(root):
        return None
    return remote


def _safe_extract(archive: Path, destination: Path) -> None:
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            name = member.name.replace("\\", "/")
            if name.startswith("/") or ".." in Path(name).parts:
                raise ValueError("chemin refusé dans l'archive")
            if member.issym() or member.islnk():
                raise ValueError("lien refusé dans l'archive")
        if "filter" in tarfile.TarFile.extractall.__code__.co_varnames:
            tar.extractall(destination, filter="data")
        else:  # Python sans filtre d'extraction
            tar.extractall(destination)


def apply_update(root: Path, revision: str, *, opener=urllib.request.urlopen, tarball_url: str = TARBALL_URL) -> bool:
    """Télécharge l'archive de ``main``, l'extrait et l'applique sur ``root``."""
    if not can_update(root):
        return False
    try:
        with tempfile.TemporaryDirectory(prefix="hostdeck-update-") as tmp:
            archive = Path(tmp) / "hostdeck.tar.gz"
            request = urllib.request.Request(tarball_url, headers={"User-Agent": USER_AGENT})
            with opener(request, timeout=DOWNLOAD_TIMEOUT) as response:
                archive.write_bytes(response.read())
            extract_dir = Path(tmp) / "src"
            extract_dir.mkdir()
            _safe_extract(archive, extract_dir)
            roots = [item for item in extract_dir.iterdir() if item.is_dir()]
            if len(roots) != 1:
                return False
            source = roots[0]
            if not (source / "hostdeck" / "__init__.py").is_file():
                return False
            for item in source.iterdir():
                if item.name in {".git", REVISION_FILE, "__pycache__"}:
                    continue
                target = root / item.name
                if item.is_dir():
                    shutil.copytree(item, target, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, target)
            for pattern in ("bin/*", "tools/*.sh", "tools/compile_mo.py"):
                for script in root.glob(pattern):
                    if script.is_file():
                        try:
                            script.chmod(script.stat().st_mode | 0o755)
                        except OSError:
                            pass
            write_revision(root, revision)
            return True
    except Exception:
        return False


def relaunch(argv: list[str]) -> None:
    """Relance HostDeck avec les mêmes arguments (ne revient pas en cas de succès)."""
    os.environ[SKIP_ENV] = "1"
    os.execv(sys.executable, [sys.executable, "-m", "hostdeck", *argv])


def auto_update(argv: list[str]) -> bool:
    """Vérifie et applique une mise à jour au lancement, puis relance.

    Retourne ``False`` si aucune mise à jour n'a été appliquée (hors ligne,
    déjà à jour, installation non modifiable, ``--no-update``…).
    """
    if os.environ.get(SKIP_ENV) == "1" or "--no-update" in argv:
        return False
    root = install_root()
    if not can_update(root):
        return False
    revision = update_available(root)
    if not revision:
        return False
    if not apply_update(root, revision):
        return False
    print(f"HostDeck mis à jour (révision {revision[:7]}), redémarrage…", flush=True)
    relaunch(argv)
    return True
