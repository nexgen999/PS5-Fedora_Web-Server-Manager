"""PHP multi-versions : spécifications, réglages, pools et estimation de RAM.

PHP 8.5 est le PHP système de Fedora (paquets ``php-*``, unité ``php-fpm``).
Les versions 8.3, 8.4 et 8.6 viennent des paquets parallèles Remi
(``php83-php-*``, ``php84-php-*``, ``php86-php-*``) installés dans
``/opt/remi/phpXX`` avec leur propre unité ``phpXX-php-fpm`` : ils n'écrasent
jamais le PHP système.
"""

from __future__ import annotations

import json
import re

from hostdeck.core.paths import Paths

SYSTEM_PHP = "8.5"
PHP_VERSIONS = ("8.3", "8.4", "8.5", "8.6")
PARALLEL_VERSIONS = ("8.3", "8.4", "8.6")
PHP_CHOICES = ("none",) + PHP_VERSIONS
DEFAULT_PHP = SYSTEM_PHP

# Extensions utiles proposées pour chaque version (nom court -> paquet).
EXTENSIONS = ("mbstring", "xml", "gd", "mysqlnd", "opcache", "curl", "zip", "intl", "bcmath")
DEFAULT_EXTENSIONS = ("mbstring", "xml", "gd", "mysqlnd", "opcache", "curl", "zip", "intl", "bcmath")

DEFAULT_SETTINGS: dict[str, str] = {
    "memory_limit": "128M",
    "upload_max_filesize": "16M",
    "post_max_size": "16M",
    "max_execution_time": "60",
    "max_input_time": "60",
}
SIZE_SETTINGS = ("memory_limit", "upload_max_filesize", "post_max_size")
TIME_SETTINGS = ("max_execution_time", "max_input_time")
SIZE_RE = re.compile(r"^[1-9][0-9]{0,4}[KMG]$")
# Valeur par défaut petite : la machine cible a 12/14 Go et tourne sur CPU.
DEFAULT_MAX_CHILDREN = 2
MAX_CHILDREN_LIMIT = 32
RAM_ESTIMATE_NOTE_PERCENT = 80


class PhpValidationError(ValueError):
    """Réglage PHP refusé ; le message est lisible par l'utilisateur."""


def php_spec(version: str) -> dict:
    """Description technique d'une version de PHP (chemins, unité, paquets)."""
    if version not in PHP_VERSIONS:
        raise PhpValidationError(f"Version de PHP inconnue : {version}.")
    if version == SYSTEM_PHP:
        return {
            "version": version,
            "prefix": None,
            "parallel": False,
            "label": "PHP 8.5 (Fedora)",
            "cli": "php",
            "fpm": "php-fpm",
            "fpm_path": "/usr/sbin/php-fpm",
            "unit": "php-fpm",
            "base_packages": ("php-cli", "php-fpm"),
            "ini_dir": "/etc/php.d",
            "ini_dropin": "/etc/php.d/99-hostdeck.ini",
            "pool_dir": "/etc/php-fpm.d",
            "socket_dir": "/run/php-fpm",
            "log_dir": "/var/log/php-fpm",
        }
    prefix = "php" + version.replace(".", "")
    return {
        "version": version,
        "prefix": prefix,
        "parallel": True,
        "label": f"PHP {version} (Remi, à côté)",
        "cli": prefix,
        "fpm": f"{prefix}-php-fpm",
        "fpm_path": f"/opt/remi/{prefix}/root/usr/sbin/php-fpm",
        "unit": f"{prefix}-php-fpm",
        "base_packages": (f"{prefix}-php-cli", f"{prefix}-php-fpm"),
        "ini_dir": f"/etc/opt/remi/{prefix}/php.d",
        "ini_dropin": f"/etc/opt/remi/{prefix}/php.d/99-hostdeck.ini",
        "pool_dir": f"/etc/opt/remi/{prefix}/php-fpm.d",
        "socket_dir": f"/var/opt/remi/{prefix}/run/php-fpm",
        "log_dir": f"/var/opt/remi/{prefix}/log/php-fpm",
    }


def extension_package(version: str, extension: str) -> str:
    spec = php_spec(version)
    if extension not in EXTENSIONS:
        raise PhpValidationError(f"Extension PHP inconnue : {extension}.")
    if spec["parallel"]:
        return f"{spec['prefix']}-php-{extension}"
    return f"php-{extension}"


def php_units() -> list[str]:
    return [php_spec(version)["unit"] for version in PHP_VERSIONS]


def validate_extensions(value: object) -> list[str]:
    if isinstance(value, (list, tuple)):
        items = [str(item) for item in value]
    else:
        raise PhpValidationError("Liste d'extensions invalide.")
    clean: list[str] = []
    for item in items:
        if item not in EXTENSIONS:
            raise PhpValidationError(f"Extension PHP inconnue : {item}.")
        if item not in clean:
            clean.append(item)
    return clean


def validate_settings(params: dict) -> dict[str, str]:
    """Valide memory_limit, tailles et délais ; complète avec les valeurs par défaut."""
    if not isinstance(params, dict):
        raise PhpValidationError("Réglages PHP invalides.")
    clean: dict[str, str] = {}
    for key, default in DEFAULT_SETTINGS.items():
        raw = params.get(key, default)
        if isinstance(raw, bool) or raw is None:
            raise PhpValidationError(f"Valeur invalide pour {key}.")
        value = str(raw).strip()
        if key in SIZE_SETTINGS:
            if not SIZE_RE.match(value):
                raise PhpValidationError(
                    f"{key} invalide : un nombre suivi de K, M ou G (exemple 128M)."
                )
            number = int(re.match(r"^[0-9]+", value).group(0))
            if key == "memory_limit" and (number < 8 or number > 4096):
                raise PhpValidationError("memory_limit doit être compris entre 8M et 4096M.")
            if key != "memory_limit" and (number < 1 or number > 8192):
                raise PhpValidationError(f"{key} est hors limites.")
        else:
            if not re.match(r"^[0-9]{1,4}$", value):
                raise PhpValidationError(f"{key} invalide : un nombre de secondes entier.")
            seconds = int(value)
            if not (1 <= seconds <= 3600):
                raise PhpValidationError(f"{key} doit être compris entre 1 et 3600 secondes.")
            value = str(seconds)
        clean[key] = value
    return clean


def parse_size_mb(value: str, *, default: float = 128.0) -> float:
    """Convertit ``128M``, ``1G`` ou ``512K`` en mégaoctets."""
    match = re.match(r"^([0-9]+)([KMG]?)$", str(value).strip().upper())
    if not match:
        return default
    number = float(match.group(1))
    unit = match.group(2)
    if unit == "G":
        return number * 1024.0
    if unit == "K":
        return number / 1024.0
    return number


def validate_max_children(value: object) -> int:
    if isinstance(value, bool):
        raise PhpValidationError("Nombre de processus invalide.")
    if value is None or value == "":
        return DEFAULT_MAX_CHILDREN
    try:
        children = int(value)
    except (TypeError, ValueError) as exc:
        raise PhpValidationError("Nombre de processus invalide.") from exc
    if not (1 <= children <= MAX_CHILDREN_LIMIT):
        raise PhpValidationError(
            f"max_children doit être compris entre 1 et {MAX_CHILDREN_LIMIT}."
        )
    return children


def pool_sizes(max_children: int) -> dict[str, int]:
    """Valeurs pm.* dérivées de max_children, toujours cohérentes."""
    children = max(1, int(max_children))
    return {
        "max_children": children,
        "start_servers": max(1, min(children, children // 4 or 1)),
        "min_spare_servers": max(1, min(children, children // 4 or 1)),
        "max_spare_servers": max(1, min(children, max(2, children // 2))),
    }


def estimate_pool_mb(max_children: int, settings: dict) -> float:
    """Estimation de RAM : processus × memory_limit (majorée de 20 % pour les buffers)."""
    per_process = parse_size_mb(settings.get("memory_limit", DEFAULT_SETTINGS["memory_limit"]))
    return round(max(1, int(max_children)) * per_process * 1.2, 1)


def format_mb(value: float) -> str:
    if value >= 1024:
        return f"{value / 1024:.1f} Go".replace(".", ",")
    return f"{int(round(value))} Mo"


def render_ini(version: str, settings: dict) -> str:
    """Fichier déposé dans php.d : réglages HostDeck pour cette version."""
    lines = [
        "; Généré par HostDeck",
        f"; Réglages PHP {version} : HostDeck remplace ce fichier à chaque enregistrement.",
    ]
    for key in DEFAULT_SETTINGS:
        lines.append(f"{key} = {settings[key]}")
    return "\n".join(lines) + "\n"


def has_generated_header(text: str) -> bool:
    lines = (text or "").strip().splitlines()
    return bool(lines) and lines[0].strip() == "; Généré par HostDeck"


def meta_path(paths: Paths, version: str) -> str:
    return str(paths.etc / "php" / f"{version}.json")


def default_tuning(version: str) -> dict:
    return {
        "version": version,
        "settings": dict(DEFAULT_SETTINGS),
        "extensions": list(DEFAULT_EXTENSIONS),
        "max_children": DEFAULT_MAX_CHILDREN,
    }


def normalize_tuning(version: str, raw: dict | None) -> dict:
    """Relit les réglages stockés ; toute valeur invalide retombe sur le défaut."""
    tuning = default_tuning(version)
    if not isinstance(raw, dict):
        return tuning
    try:
        tuning["settings"] = validate_settings(raw.get("settings") or {})
    except PhpValidationError:
        pass
    try:
        tuning["extensions"] = validate_extensions(raw.get("extensions") or list(DEFAULT_EXTENSIONS))
    except PhpValidationError:
        pass
    try:
        tuning["max_children"] = validate_max_children(raw.get("max_children"))
    except PhpValidationError:
        pass
    return tuning


def load_stored_tuning(paths: Paths, version: str) -> dict:
    """Relit les réglages enregistrés pour une version (défauts si absents)."""
    from pathlib import Path

    try:
        raw = json.loads((Path(paths.etc) / "php" / f"{version}.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raw = None
    return normalize_tuning(version, raw)


def collect_php(paths: Paths, runner) -> dict:
    """Interroge l'assistant et systemd pour la page PHP. Ne lève jamais."""
    warnings: list[str] = []
    result = runner.call("php.list")
    if result.ok:
        versions_data = result.data.get("versions", [])
        selinux = result.data.get("selinux")
    else:
        versions_data = []
        selinux = None
        warnings.append("php_list_failed")
    status = runner.call("systemd.status", {"units": php_units()})
    systemd_available = bool(status.data.get("systemd")) if status.ok else False
    units = status.data.get("units", {}) if status.ok else {}
    if not status.ok:
        warnings.append("systemd_status_failed")
    if not systemd_available:
        warnings.append("systemd_unavailable")
    return {
        "versions": versions_data,
        "systemd": systemd_available,
        "units": units,
        "selinux": selinux,
        "warnings": warnings,
    }


def demo_php(paths=None) -> dict:
    """Données d'exemple de la page PHP (mode démo)."""
    from hostdeck.engine.demo import DEMO_WARNING

    versions = []
    installed = {"8.3": False, "8.4": True, "8.5": True, "8.6": False}
    active = {"8.4": "active", "8.5": "active"}
    for version in PHP_VERSIONS:
        spec = php_spec(version)
        tuning = default_tuning(version)
        versions.append(
            {
                "version": version,
                "label": spec["label"],
                "parallel": spec["parallel"],
                "installed": installed[version],
                "unit": spec["unit"],
                "binary": spec["fpm_path"],
                "cli": spec["cli"],
                "ini_dropin": spec["ini_dropin"],
                "pool_dir": spec["pool_dir"],
                "socket_dir": spec["socket_dir"],
                "settings": tuning["settings"],
                "extensions": tuning["extensions"],
                "max_children": tuning["max_children"],
                "estimate_mb": estimate_pool_mb(tuning["max_children"], tuning["settings"]),
                "packages": [spec["base_packages"][0], spec["base_packages"][1]]
                + [extension_package(version, ext) for ext in DEFAULT_EXTENSIONS],
            }
        )
    units = {}
    for version in PHP_VERSIONS:
        spec = php_spec(version)
        units[spec["unit"]] = {
            "installed": installed[version],
            "active": active.get(version, "inactive") if installed[version] else None,
            "enabled": "enabled" if installed[version] else None,
            "load": "loaded" if installed[version] else "not-found",
        }
    return {
        "versions": versions,
        "systemd": True,
        "units": units,
        "selinux": "disabled",
        "warnings": [DEMO_WARNING],
    }
