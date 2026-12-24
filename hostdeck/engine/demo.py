"""Données d'exemple pour le mode démo (``hostdeck --demo``).

Ces données servent uniquement à prévisualiser l'interface sans système
Fedora réel. Elles ne sont jamais présentées comme un état réel : un bandeau
« Mode démo » est affiché et aucune commande n'est exécutée.
"""

from __future__ import annotations

from hostdeck.engine.journal import JournalEntry

DEMO_WARNING = "demo"


def demo_dashboard_journal() -> list[JournalEntry]:
    entries = demo_journal_entries()
    return entries[:3]


def demo_journal_entries() -> list[JournalEntry]:
    return [
        JournalEntry(
            ts="2026-12-24T00:52:07+01:00",
            user="nexgen",
            action="systemd.control",
            params={"verb": "restart", "unit": "httpd"},
            command="systemctl restart httpd",
            exit_code=0,
            duration_ms=1420,
            ok=True,
            privileged=True,
        ),
        JournalEntry(
            ts="2026-12-24T00:48:31+01:00",
            user="nexgen",
            action="systemd.control",
            params={"verb": "start", "unit": "mariadb"},
            command="systemctl start mariadb",
            exit_code=0,
            duration_ms=860,
            ok=True,
            privileged=True,
        ),
        JournalEntry(
            ts="2026-12-24T00:41:12+01:00",
            user="nexgen",
            action="systemd.control",
            params={"verb": "start", "unit": "php84-php-fpm"},
            command="systemctl start php84-php-fpm",
            exit_code=0,
            duration_ms=310,
            ok=True,
            privileged=True,
        ),
        JournalEntry(
            ts="2026-12-24T00:39:55+01:00",
            user="nexgen",
            action="systemd.control",
            params={"verb": "restart", "unit": "php84-php-fpm"},
            command="systemctl restart php84-php-fpm",
            exit_code=1,
            duration_ms=240,
            ok=False,
            privileged=True,
            error="Job for php84-php-fpm.service failed because the control process exited with error code.",
        ),
        JournalEntry(
            ts="2026-12-24T00:31:20+01:00",
            user="nexgen",
            action="systemd.status",
            params={"units": ["httpd", "nginx", "mariadb"]},
            command="systemctl show httpd nginx mariadb --property=...",
            exit_code=0,
            duration_ms=42,
            ok=True,
            privileged=False,
        ),
        JournalEntry(
            ts="2026-12-24T00:30:02+01:00",
            user="nexgen",
            action="system.info",
            params={},
            command="lecture de /etc/os-release, /proc/meminfo, SELinux",
            exit_code=0,
            duration_ms=3,
            ok=True,
            privileged=False,
        ),
    ]


def demo_dashboard(paths=None) -> dict:
    system = {
        "distro": "Fedora Linux 45 (Workstation Edition)",
        "distro_id": "fedora",
        "kernel": "6.17.7-300.fc45.x86_64",
        "arch": "x86_64",
        "hostname": "ps5-fedora",
        "mem_total_kb": 14680064,
        "mem_available_kb": 9646899,
        "selinux": "enforcing",
        "systemd": True,
        "firewalld": True,
        "pkexec_path": "/usr/bin/pkexec",
        "helper_path": "/usr/libexec/hostdeck/hostdeck-helper",
        "helper_installed": True,
    }
    services = [
        {"id": "apache", "label": "Apache (httpd)", "unit": "httpd", "installed": True, "active": "active", "enabled": "enabled"},
        {"id": "nginx", "label": "nginx", "unit": "nginx", "installed": True, "active": "inactive", "enabled": "disabled"},
        {"id": "php85", "label": "PHP-FPM 8.5", "unit": "php-fpm", "installed": True, "active": "active", "enabled": "enabled"},
        {"id": "php84", "label": "PHP-FPM 8.4 (Remi)", "unit": "php84-php-fpm", "installed": True, "active": "active", "enabled": "enabled"},
        {"id": "mariadb", "label": "MariaDB", "unit": "mariadb", "installed": True, "active": "active", "enabled": "enabled"},
    ]
    return {
        "system": system,
        "systemd": True,
        "services": services,
        "entries": demo_dashboard_journal(),
        "warnings": [DEMO_WARNING],
    }


def demo_webserver(paths=None) -> dict:
    return {
        "systemd": True,
        "units": {
            "httpd": {"installed": True, "active": "active", "enabled": "enabled", "load": "loaded"},
            "nginx": {"installed": True, "active": "inactive", "enabled": "disabled", "load": "loaded"},
            "firewalld": {"installed": True, "active": "active", "enabled": "enabled", "load": "loaded"},
        },
        "active": ["apache"],
        "firewall": {"installed": True, "running": True, "http": True, "https": False},
        "backups": [
            {
                "name": "webserver-20261223-221045",
                "scope": "webserver",
                "created_at": "2026-12-23T22:10:45+01:00",
                "items": ["etc/httpd/conf/httpd.conf", "etc/httpd/conf.d", "etc/nginx/nginx.conf", "etc/nginx/conf.d"],
            }
        ],
        "warnings": [DEMO_WARNING],
    }


def demo_sites(paths=None) -> dict:
    sites = [
        {
            "name": "blog",
            "domains": ["blog.example.org", "www.blog.example.org"],
            "docroot": "/srv/www/hostdeck/blog",
            "server": "apache",
            "php": "8.5",
            "php_pool": "site",
            "redirect_https": True,
            "cert": "selfsigned",
            "enabled": True,
            "conf_path": "/etc/httpd/conf.d/hostdeck-blog.conf",
            "conf_exists": True,
            "pool_path": "/etc/php-fpm.d/hostdeck-blog.conf",
            "pool_exists": True,
            "socket": "/run/php-fpm/hostdeck-blog.sock",
            "meta_path": "/etc/hostdeck/sites/blog.json",
        },
        {
            "name": "boutique",
            "domains": ["boutique.example.org"],
            "docroot": "/srv/www/hostdeck/boutique",
            "server": "apache",
            "php": "none",
            "php_pool": "site",
            "redirect_https": False,
            "cert": "none",
            "enabled": False,
            "conf_path": "/etc/httpd/conf.d/hostdeck-boutique.conf.disabled",
            "conf_exists": True,
            "meta_path": "/etc/hostdeck/sites/boutique.json",
        },
    ]
    return {
        "sites": sites,
        "systemd": True,
        "units": {
            "httpd": {"installed": True, "active": "active", "enabled": "enabled", "load": "loaded"},
            "nginx": {"installed": True, "active": "inactive", "enabled": "disabled", "load": "loaded"},
            "php-fpm": {"installed": True, "active": "active", "enabled": "enabled", "load": "loaded"},
        },
        "active": ["apache"],
        "php85_installed": True,
        "php_fpm_active": True,
        "php_versions": {"8.3": False, "8.4": True, "8.5": True, "8.6": False},
        "selinux": "disabled",
        "warnings": [DEMO_WARNING],
    }
