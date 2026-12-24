"""Collecte des données du tableau de bord (lecture seule)."""

from __future__ import annotations

from hostdeck.core.paths import Paths
from hostdeck.engine.journal import Journal

# Services suivis sur le tableau de bord. Les libellés sont techniques
# (noms de produits) et ne sont pas traduits.
SERVICE_DEFS: list[dict[str, str]] = [
    {"id": "apache", "label": "Apache (httpd)", "unit": "httpd"},
    {"id": "nginx", "label": "nginx", "unit": "nginx"},
    {"id": "php85", "label": "PHP-FPM 8.5", "unit": "php-fpm"},
    {"id": "php84", "label": "PHP-FPM 8.4 (Remi)", "unit": "php84-php-fpm"},
    {"id": "php83", "label": "PHP-FPM 8.3 (Remi)", "unit": "php83-php-fpm"},
    {"id": "php86", "label": "PHP-FPM 8.6 (Remi)", "unit": "php86-php-fpm"},
    {"id": "mariadb", "label": "MariaDB", "unit": "mariadb"},
    {"id": "postfix", "label": "Postfix", "unit": "postfix"},
    {"id": "dovecot", "label": "Dovecot", "unit": "dovecot"},
    {"id": "vsftpd", "label": "vsftpd", "unit": "vsftpd"},
]

ACTIVE_VISIBLE_STATES = ("active", "activating", "reloading", "failed", "deactivating")


def collect_dashboard(paths: Paths, runner, journal: Journal | None = None) -> dict:
    """Interroge le système et le journal. Ne lève pas : retourne aussi les avertissements."""
    journal = journal or Journal(paths)
    warnings: list[str] = []

    info_result = runner.call("system.info")
    system = info_result.data if info_result.ok else {}
    if not info_result.ok:
        warnings.append("system_info_failed")

    status_result = runner.call("systemd.status", {"units": [item["unit"] for item in SERVICE_DEFS]})
    systemd_available = bool(status_result.data.get("systemd")) if status_result.ok else False
    units = status_result.data.get("units", {}) if status_result.ok else {}
    if not status_result.ok:
        warnings.append("systemd_status_failed")

    services: list[dict] = []
    for definition in SERVICE_DEFS:
        state = units.get(definition["unit"], {})
        if state.get("installed") or state.get("active") in ACTIVE_VISIBLE_STATES:
            services.append(
                {
                    **definition,
                    "installed": bool(state.get("installed")),
                    "active": state.get("active"),
                    "enabled": state.get("enabled"),
                }
            )

    entries = journal.read(limit=3)
    warnings.extend(journal.warnings)

    return {
        "system": system,
        "systemd": systemd_available,
        "services": services,
        "entries": entries,
        "warnings": warnings,
    }
