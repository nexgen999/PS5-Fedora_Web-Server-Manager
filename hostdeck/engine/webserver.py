"""Serveur web (Apache / nginx) : constantes et collecte pour la page Serveur web.

Ce module ne dépend ni de GTK ni de l'assistant : il décrit les deux serveurs
et rassemble l'état (unités systemd, ports du pare-feu, sauvegardes).
"""

from __future__ import annotations

from hostdeck.core.paths import Paths

# Paquets Fedora installés pour chaque serveur et emplacement de l'unité systemd.
WEB_SERVERS: dict[str, dict] = {
    "apache": {
        "id": "apache",
        "label": "Apache (httpd)",
        "short": "Apache",
        "unit": "httpd",
        "binary": "httpd",
        "path": "/usr/sbin/httpd",
        "packages": ("httpd", "mod_ssl"),
    },
    "nginx": {
        "id": "nginx",
        "label": "nginx",
        "short": "nginx",
        "unit": "nginx",
        "binary": "nginx",
        "path": "/usr/sbin/nginx",
        "packages": ("nginx",),
    },
}
WEB_SERVER_IDS = ("apache", "nginx")
WEB_UNITS = ("httpd", "nginx", "firewalld")


def active_servers(units: dict) -> list[str]:
    """Retourne les serveurs web actuellement actifs (liste vide, un ou deux)."""
    active: list[str] = []
    for server_id in WEB_SERVER_IDS:
        unit = WEB_SERVERS[server_id]["unit"]
        state = units.get(unit) or {}
        if state.get("installed") and state.get("active") == "active":
            active.append(server_id)
    return active


def default_firewall_state() -> dict:
    return {"installed": False, "running": False, "http": None, "https": None}


def collect_webserver(paths: Paths, runner) -> dict:
    """Interroge systemd, le pare-feu et les sauvegardes. Ne lève jamais."""
    warnings: list[str] = []

    status_result = runner.call("systemd.status", {"units": list(WEB_UNITS)})
    systemd_available = bool(status_result.data.get("systemd")) if status_result.ok else False
    units = status_result.data.get("units", {}) if status_result.ok else {}
    if not status_result.ok:
        warnings.append("systemd_status_failed")

    firewall_result = runner.call("firewall.web_status")
    if firewall_result.ok:
        firewall = {**default_firewall_state(), **firewall_result.data}
    else:
        firewall = {**default_firewall_state(), "readable": False}

    backups_result = runner.call("backup.list", {"limit": 3})
    backups = backups_result.data.get("backups", []) if backups_result.ok else []
    if backups_result.ok and backups_result.data.get("readable") is False:
        warnings.append("backups_unreadable")

    return {
        "systemd": systemd_available,
        "units": units,
        "active": active_servers(units),
        "firewall": firewall,
        "backups": backups,
        "warnings": warnings,
    }
