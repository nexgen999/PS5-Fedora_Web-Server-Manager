"""Sites web : validation, rendu des hôtes virtuels Apache/nginx et pools PHP-FPM.

Ce module ne dépend ni de GTK ni de l'assistant : il fabrique les fichiers de
configuration à partir d'un site décrit par un simple dictionnaire. Le même
rendu sert à l'aperçu dans l'interface et à l'écriture par l'assistant.
"""

from __future__ import annotations

import json
import posixpath
import re
from pathlib import Path

from hostdeck.core.paths import SITES_DEFAULT_ROOT, Paths
from hostdeck.engine import php as php_mod
from hostdeck.engine.php import (
    DEFAULT_PHP,
    DEFAULT_SETTINGS,
    PHP_CHOICES,
    PHP_VERSIONS,
    php_spec,
)
from hostdeck.engine.webserver import WEB_SERVER_IDS, WEB_SERVERS, WEB_UNITS

GENERATED_VHOST_HEADER = "# Généré par HostDeck"
GENERATED_POOL_HEADER = "; Généré par HostDeck"
GENERATED_META_MARKER = "hostdeck-site"

# PHP 8.5 est le PHP système de Fedora ; 8.3, 8.4 et 8.6 viennent de Remi.
PHP_85 = "8.5"


def php_packages(version: str) -> tuple[str, ...]:
    spec = php_spec(version)
    packages = list(spec["base_packages"])
    for extension in php_mod.DEFAULT_EXTENSIONS:
        packages.append(php_mod.extension_package(version, extension))
    return tuple(packages)


PHP_PACKAGES: dict[str, tuple[str, ...]] = {
    version: php_packages(version) for version in PHP_VERSIONS
}
PHP_FPM_UNIT = "php-fpm"
POOL_CHOICES = ("site", "shared")
CERT_CHOICES = ("none", "selfsigned", "letsencrypt")
SHARED_POOL_SOCKET = "/run/php-fpm/hostdeck-shared.sock"
SITE_POOL_SOCKET_DIR = "/run/php-fpm"

MAX_DOMAINS = 50
MAX_PROXIES = 32
SELINUX_CONTENT_TYPE = "httpd_sys_content_t"

NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$")
DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$"
)
DOCROOT_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")
PROXY_PATH_RE = re.compile(r"^/[A-Za-z0-9._~/-]+$")
PROXY_HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$")
PROXY_TARGET_RE = re.compile(r"^(https?)://([^/]+)(/.*)?$")
RESERVED_PREFIXES = (
    "/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/boot",
    "/dev",
    "/proc",
    "/sys",
    "/run",
    "/root",
    "/var/lib",
    "/var/log",
    "/var/run",
)


class SiteValidationError(ValueError):
    """Valeur de site refusée ; le message est lisible par l'utilisateur."""


def validate_name(value: object) -> str:
    if not isinstance(value, str):
        raise SiteValidationError("Nom de site invalide.")
    name = value.strip().lower()
    if not name or len(name) > 32 or not NAME_RE.match(name):
        raise SiteValidationError(
            "Nom de site invalide : lettres minuscules, chiffres et tirets (32 caractères au plus)."
        )
    return name


def normalize_domains(value: object) -> list[str]:
    if isinstance(value, str):
        parts = value.replace("\n", ",").split(",")
    elif isinstance(value, (list, tuple)):
        parts = [str(item) for item in value]
    else:
        raise SiteValidationError("Au moins un domaine est requis.")
    domains: list[str] = []
    for raw in parts:
        domain = raw.strip().lower().rstrip(".")
        if not domain:
            continue
        if not DOMAIN_RE.match(domain):
            raise SiteValidationError(f"Domaine invalide : {raw.strip() or '(vide)'}.")
        if domain not in domains:
            domains.append(domain)
    if not domains:
        raise SiteValidationError("Au moins un domaine est requis.")
    if len(domains) > MAX_DOMAINS:
        raise SiteValidationError(f"Trop de domaines (maximum {MAX_DOMAINS}).")
    return domains


def validate_docroot(value: object, name: str) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return str(SITES_DEFAULT_ROOT / name)
    if not isinstance(value, str):
        raise SiteValidationError("Dossier racine invalide.")
    raw = value.strip()
    if "\0" in raw or not raw.startswith("/"):
        raise SiteValidationError("Le dossier racine doit être un chemin absolu.")
    if ".." in raw.split("/"):
        raise SiteValidationError("Le dossier racine ne doit pas contenir « .. ».")
    if not DOCROOT_RE.match(raw):
        raise SiteValidationError(
            "Le dossier racine ne doit contenir que des lettres, chiffres, « . », « _ », « - » et « / »."
        )
    path = posixpath.normpath(raw)
    if path == "/" or path == str(SITES_DEFAULT_ROOT):
        raise SiteValidationError("Dossier racine trop général.")
    for prefix in RESERVED_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            raise SiteValidationError(f"Dossier racine interdit : {prefix} est réservé au système.")
    if len(path) > 255:
        raise SiteValidationError("Dossier racine trop long.")
    return path


# -- emplacements proxy ----------------------------------------------------


def normalize_proxy_location(value: object) -> dict:
    """Valide un emplacement proxy : préfixe, cible http/https, WebSocket."""
    if not isinstance(value, dict):
        raise SiteValidationError("Emplacement proxy invalide.")
    raw_path = value.get("path")
    if not isinstance(raw_path, str):
        raise SiteValidationError("Chemin de l'emplacement proxy invalide.")
    path = raw_path.strip()
    if not path.startswith("/"):
        path = "/" + path
    if path != "/":
        path = path.rstrip("/")
    if path == "/":
        raise SiteValidationError("Le chemin « / » est réservé au site lui-même.")
    if len(path) > 200 or ".." in path.split("/") or not PROXY_PATH_RE.match(path):
        raise SiteValidationError(
            "Chemin proxy invalide : « / » suivi de lettres, chiffres, « . _ ~ - » et « / » (sans « .. »)."
        )
    raw_target = value.get("target")
    if not isinstance(raw_target, str) or not raw_target.strip():
        raise SiteValidationError("Cible proxy requise (exemple : http://127.0.0.1:8080).")
    target = raw_target.strip()
    if len(target) > 300:
        raise SiteValidationError("Cible proxy trop longue.")
    match = PROXY_TARGET_RE.match(target)
    if not match:
        raise SiteValidationError("Cible proxy invalide : utilise http://hôte:port ou https://hôte:port.")
    scheme, authority, target_path = match.group(1), match.group(2), match.group(3) or ""
    if "@" in authority:
        raise SiteValidationError("La cible proxy ne doit pas contenir d'identifiants.")
    host = authority
    port_text = ""
    if authority.startswith("["):
        raise SiteValidationError("Adresse IPv6 non prise en charge dans la cible proxy.")
    if ":" in authority:
        host, port_text = authority.rsplit(":", 1)
    if not host or len(host) > 253 or not PROXY_HOST_RE.match(host):
        raise SiteValidationError("Hôte de la cible proxy invalide.")
    if port_text:
        if not port_text.isdigit() or not (1 <= int(port_text) <= 65535):
            raise SiteValidationError("Port de la cible proxy invalide (1 à 65535).")
    if target_path:
        if any(ch.isspace() or ord(ch) < 32 or ch in "\"'<>\\;" for ch in target_path):
            raise SiteValidationError("Chemin de la cible proxy invalide.")
        if ".." in target_path.split("/"):
            raise SiteValidationError("Le chemin de la cible proxy ne doit pas contenir « .. ».")
        target_path = posixpath.normpath(target_path)
        if target_path == "/" or target_path == ".":
            target_path = ""
        elif not target_path.startswith("/"):
            target_path = "/" + target_path
    websocket = value.get("websocket", True)
    if not isinstance(websocket, bool):
        raise SiteValidationError("Paramètre WebSocket invalide.")
    normalized_target = f"{scheme}://{host.lower()}"
    if port_text:
        normalized_target += f":{int(port_text)}"
    normalized_target += target_path
    return {"path": path, "target": normalized_target, "websocket": websocket}


def normalize_proxies(value: object) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise SiteValidationError("Liste des emplacements proxy invalide.")
    out: list[dict] = []
    seen: set[str] = set()
    for item in value:
        loc = normalize_proxy_location(item)
        if loc["path"] in seen:
            raise SiteValidationError(f"Emplacement proxy en double : {loc['path']}")
        seen.add(loc["path"])
        out.append(loc)
    if len(out) > MAX_PROXIES:
        raise SiteValidationError(f"Trop d'emplacements proxy (maximum {MAX_PROXIES}).")
    return out


def parse_proxy_target(target: str) -> dict:
    """Décompose une cible déjà validée : {scheme, authority, target_path}."""
    match = PROXY_TARGET_RE.match(target or "")
    if not match:
        return {"scheme": "http", "authority": "127.0.0.1", "target_path": ""}
    return {
        "scheme": match.group(1),
        "authority": match.group(2),
        "target_path": match.group(3) or "",
    }


def normalize_site(params: dict) -> dict:
    """Valide et normalise la description d'un site (sans effet de bord)."""
    name = validate_name(params.get("name"))
    domains = normalize_domains(params.get("domains"))
    docroot = validate_docroot(params.get("docroot"), name)
    server = params.get("server")
    if server not in WEB_SERVER_IDS:
        raise SiteValidationError("Serveur web invalide.")
    php = params.get("php", "none")
    if php in (None, "", "none"):
        php = "none"
    if php not in PHP_CHOICES:
        raise SiteValidationError("Version de PHP invalide.")
    php_pool = params.get("php_pool", "site")
    if php_pool not in POOL_CHOICES:
        raise SiteValidationError("Type de pool PHP invalide.")
    cert = params.get("cert", "none")
    if cert not in CERT_CHOICES:
        raise SiteValidationError("Type de certificat invalide.")
    redirect_value = params.get("redirect_https", False)
    if not isinstance(redirect_value, bool):
        raise SiteValidationError("Paramètre de redirection invalide.")
    if redirect_value and cert == "none":
        raise SiteValidationError(
            "La redirection HTTP vers HTTPS demande un certificat (auto-signé au minimum)."
        )
    enabled_value = params.get("enabled", True)
    if not isinstance(enabled_value, bool):
        raise SiteValidationError("Paramètre d'activation invalide.")
    return {
        "name": name,
        "domains": domains,
        "docroot": docroot,
        "server": server,
        "php": php,
        "php_pool": php_pool,
        "redirect_https": redirect_value,
        "cert": cert,
        "enabled": enabled_value,
    }


# -- emplacements ----------------------------------------------------------


def vhost_paths(name: str) -> dict[str, dict[str, str]]:
    """Chemins des fichiers de conf (actif et désactivé) pour chaque serveur."""
    return {
        "apache": {
            "enabled": f"/etc/httpd/conf.d/hostdeck-{name}.conf",
            "disabled": f"/etc/httpd/conf.d/hostdeck-{name}.conf.disabled",
        },
        "nginx": {
            "enabled": f"/etc/nginx/conf.d/hostdeck-{name}.conf",
            "disabled": f"/etc/nginx/conf.d/hostdeck-{name}.conf.disabled",
        },
    }


def pool_file(name: str = "", shared: bool = False, version: str = DEFAULT_PHP) -> str:
    spec = php_spec(version)
    if shared:
        return f"{spec['pool_dir']}/hostdeck-shared.conf"
    return f"{spec['pool_dir']}/hostdeck-{name}.conf"


def meta_name(name: str) -> str:
    return f"{name}.json"


def site_socket(site: dict) -> str:
    version = str(site.get("php") or "none")
    if version == "none":
        return ""
    spec = php_spec(version)
    if site.get("php_pool") == "shared":
        return f"{spec['socket_dir']}/hostdeck-shared.sock"
    return f"{spec['socket_dir']}/hostdeck-{site['name']}.sock"


def cert_paths(name: str) -> tuple[str, str]:
    return (
        f"/etc/pki/tls/certs/hostdeck-{name}.crt",
        f"/etc/pki/tls/private/hostdeck-{name}.key",
    )


def meta_path(paths: Paths, name: str) -> Path:
    return paths.sites_dir / meta_name(name)


def selinux_fcontext_pattern(docroot: str) -> str:
    return f"{docroot}(/.*)?"


# -- rendu des fichiers ----------------------------------------------------


def _summary_line(site: dict) -> str:
    server_label = WEB_SERVERS[site["server"]]["short"]
    php_label = "aucun" if site["php"] == "none" else f"PHP {site['php']} (pool {site['php_pool']})"
    if site["cert"] == "selfsigned":
        https_label = "auto-signé"
    elif site["cert"] == "letsencrypt":
        https_label = "Let's Encrypt"
    else:
        https_label = "aucun"
    return (
        f"{GENERATED_VHOST_HEADER}\n"
        f"# Site : {site['name']} — serveur : {server_label} — PHP : {php_label} — HTTPS : {https_label}\n"
    )


def _apache_php_block(site: dict) -> str:
    if site["php"] == "none":
        return ""
    socket = site_socket(site)
    return (
        "    <FilesMatch \"\\.php$\">\n"
        f"        SetHandler \"proxy:unix:{socket}|fcgi://localhost\"\n"
        "    </FilesMatch>\n"
    )


def _apache_proxy_block(site: dict) -> str:
    proxies = site.get("proxies") or []
    if not proxies:
        return ""
    lines = ["    ProxyPreserveHost On", ""]
    for loc in proxies:
        parts = parse_proxy_target(loc["target"])
        base = f"{parts['scheme']}://{parts['authority']}"
        backend = base + (parts["target_path"] or loc["path"])
        suffix = " upgrade=websocket" if loc.get("websocket") else ""
        lines.append(f'    ProxyPass "{loc["path"]}" "{backend}" retry=0{suffix}')
        lines.append(f'    ProxyPassReverse "{loc["path"]}" "{backend}"')
        lines.append(f'    <Location "{loc["path"]}">')
        lines.append('        RequestHeader set X-Forwarded-For "expr=%{REMOTE_ADDR}"')
        lines.append('        RequestHeader set X-Forwarded-Proto "expr=%{REQUEST_SCHEME}"')
        if loc.get("websocket"):
            lines.append('        RequestHeader set Upgrade "expr=%{HTTP:Upgrade}"')
            lines.append('        RequestHeader set Connection "expr=%{HTTP:Connection}"')
        lines.append("    </Location>")
        lines.append("")
    return "\n".join(lines)


def _apache_body(site: dict) -> str:
    lines = [
        f"    ServerName {site['domains'][0]}",
    ]
    if len(site["domains"]) > 1:
        lines.append("    ServerAlias " + " ".join(site["domains"][1:]))
    lines += [
        f"    DocumentRoot \"{site['docroot']}\"",
        "",
        f"    <Directory \"{site['docroot']}\">",
        "        Options -Indexes +FollowSymLinks",
        "        AllowOverride All",
        "        Require all granted",
        "    </Directory>",
        "",
    ]
    lines.append(_apache_proxy_block(site))
    lines.append(_apache_php_block(site))
    return "\n".join(line for line in lines if line is not None).rstrip() + "\n"


def render_apache_vhost(site: dict) -> str:
    out = [_summary_line(site)]
    out.append("<VirtualHost *:80>\n")
    if site["cert"] != "none" and site["redirect_https"]:
        out.append(
            f"    Redirect permanent / https://{site['domains'][0]}/\n"
        )
    out.append(_apache_body(site))
    out.append("</VirtualHost>\n")

    if site["cert"] != "none":
        cert_file, key_file = cert_paths(site["name"])
        out.append("\n<VirtualHost *:443>\n")
        out.append(_apache_body(site))
        out.append("    SSLEngine on\n")
        out.append(f"    SSLCertificateFile {cert_file}\n")
        out.append(f"    SSLCertificateKeyFile {key_file}\n")
        out.append("</VirtualHost>\n")
    return "".join(out)


def _nginx_php_block(site: dict) -> str:
    if site["php"] == "none":
        return ""
    socket = site_socket(site)
    return (
        "    location ~ \\.php$ {\n"
        "        try_files $uri =404;\n"
        f"        fastcgi_pass unix:{socket};\n"
        "        include fastcgi_params;\n"
        "        fastcgi_param SCRIPT_FILENAME $document_root$fastcgi_script_name;\n"
        "        fastcgi_param PATH_INFO $fastcgi_path_info;\n"
        "    }\n"
    )


def _nginx_proxy_blocks(site: dict) -> str:
    proxies = site.get("proxies") or []
    if not proxies:
        return ""
    lines: list[str] = []
    for loc in proxies:
        parts = parse_proxy_target(loc["target"])
        base = f"{parts['scheme']}://{parts['authority']}"
        pass_target = base + (parts["target_path"] if parts["target_path"] else "")
        lines.append(f"    location {loc['path']} {{")
        lines.append(f"        proxy_pass {pass_target};")
        lines.append("        proxy_http_version 1.1;")
        lines.append("        proxy_set_header Host $host;")
        lines.append("        proxy_set_header X-Real-IP $remote_addr;")
        lines.append("        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;")
        lines.append("        proxy_set_header X-Forwarded-Proto $scheme;")
        if loc.get("websocket"):
            lines.append("        proxy_set_header Upgrade $http_upgrade;")
            lines.append('        proxy_set_header Connection "upgrade";')
        lines.append("    }")
        lines.append("")
    return "\n".join(lines)


def _nginx_server(site: dict, *, ssl: bool, redirect: bool) -> str:
    listen = "    listen 443 ssl;\n    listen [::]:443 ssl;\n" if ssl else "    listen 80;\n    listen [::]:80;\n"
    lines = ["server {", listen.rstrip("\n")]
    lines.append("    server_name " + " ".join(site["domains"]) + ";")
    if ssl:
        cert_file, key_file = cert_paths(site["name"])
        lines.append(f"    ssl_certificate {cert_file};")
        lines.append(f"    ssl_certificate_key {key_file};")
    if redirect:
        lines.append("    return 301 https://$host$request_uri;")
        lines.append("}")
        return "\n".join(lines) + "\n"
    lines += [
        f"    root {site['docroot']};",
        "    index index.php index.html index.htm;",
        "",
        "    location / {",
        "        try_files $uri $uri/ =404;",
        "    }",
        "",
    ]
    proxy_block = _nginx_proxy_blocks(site)
    if proxy_block:
        lines.append(proxy_block.rstrip("\n"))
        lines.append("")
    php_block = _nginx_php_block(site)
    if php_block:
        lines.append(php_block.rstrip("\n"))
        lines.append("")
    lines += [
        "    location ~ /\\.(?!well-known) {",
        "        deny all;",
        "    }",
        "}",
    ]
    return "\n".join(lines) + "\n"


def render_nginx_vhost(site: dict) -> str:
    out = [_summary_line(site)]
    has_https = site["cert"] != "none"
    redirect = has_https and site["redirect_https"]
    out.append(_nginx_server(site, ssl=False, redirect=redirect))
    if has_https:
        out.append("\n")
        out.append(_nginx_server(site, ssl=True, redirect=False))
    return "".join(out)


def render_vhost(site: dict) -> str:
    if site["server"] == "apache":
        return render_apache_vhost(site)
    return render_nginx_vhost(site)


def render_pool(site: dict, *, shared: bool = False, tuning: dict | None = None) -> str:
    """Pool PHP-FPM : un par site (socket dédié) ou un pool partagé.

    ``tuning`` vient des réglages de la version PHP choisie (nombre de
    processus, memory_limit). Sans lui, les valeurs par défaut petites servent.
    """
    server = site["server"]
    version = str(site.get("php") or DEFAULT_PHP)
    spec = php_spec(version)
    tuning = tuning if isinstance(tuning, dict) else {}
    max_children = tuning.get("max_children", php_mod.DEFAULT_MAX_CHILDREN)
    if not isinstance(max_children, int) or isinstance(max_children, bool) or not (1 <= max_children <= php_mod.MAX_CHILDREN_LIMIT):
        max_children = php_mod.DEFAULT_MAX_CHILDREN
    settings = tuning.get("settings") if isinstance(tuning.get("settings"), dict) else {}
    memory_limit = str(settings.get("memory_limit") or DEFAULT_SETTINGS["memory_limit"])
    sizes = php_mod.pool_sizes(max_children)
    log_dir = spec["log_dir"]
    if shared:
        pool_name = "hostdeck-shared"
        socket = f"{spec['socket_dir']}/hostdeck-shared.sock"
        label = f"pool partagé (PHP {version})"
        error_log = f"{log_dir}/hostdeck-shared-error.log"
    else:
        pool_name = f"hostdeck-{site['name']}"
        socket = f"{spec['socket_dir']}/hostdeck-{site['name']}.sock"
        label = f"site {site['name']} (PHP {version})"
        error_log = f"{log_dir}/hostdeck-{site['name']}-error.log"
    lines = [
        GENERATED_POOL_HEADER,
        f"; Pool PHP-FPM : {label}",
        f"[{pool_name}]",
        "user = apache",
        "group = apache",
        f"listen = {socket}",
        "listen.owner = apache",
        "listen.group = apache",
        "listen.mode = 0660",
    ]
    if server == "nginx":
        lines.append("listen.acl_users = apache,nginx")
    lines += [
        "pm = dynamic",
        f"pm.max_children = {sizes['max_children']}",
        f"pm.start_servers = {sizes['start_servers']}",
        f"pm.min_spare_servers = {sizes['min_spare_servers']}",
        f"pm.max_spare_servers = {sizes['max_spare_servers']}",
        f"php_admin_value[error_log] = {error_log}",
        "php_admin_flag[log_errors] = on",
        "catch_workers_output = yes",
        "security.limit_extensions = .php",
        f"php_admin_value[memory_limit] = {memory_limit}",
        "",
    ]
    return "\n".join(lines)


def has_generated_header(text: str, *, pool: bool = False) -> bool:
    header = GENERATED_POOL_HEADER if pool else GENERATED_VHOST_HEADER
    first = (text or "").splitlines()[0].strip() if (text or "").strip() else ""
    return first == header


def render_meta(site: dict) -> str:
    payload = {"hostdeck_site": GENERATED_META_MARKER, **site}
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def site_url(site: dict) -> str:
    scheme = "https" if site.get("cert") != "none" else "http"
    domain = site["domains"][0]
    if scheme == "http" and site.get("redirect_https"):
        scheme = "https"
    return f"{scheme}://{domain}/"


# -- lecture pour l'interface ----------------------------------------------


DEFAULT_FIREWALL = {"installed": False, "running": False, "http": None, "https": None}


def collect_sites(paths: Paths, runner) -> dict:
    """Interroge l'assistant et systemd pour la page Sites. Ne lève jamais."""
    warnings: list[str] = []
    list_result = runner.call("sites.list")
    if list_result.ok:
        sites = list_result.data.get("sites", [])
        php_installed = bool(list_result.data.get("php85_installed"))
        readable = bool(list_result.data.get("readable", True))
        if not readable:
            warnings.append("sites_unreadable")
    else:
        sites = []
        php_installed = False
        warnings.append("sites_list_failed")

    status_result = runner.call(
        "systemd.status", {"units": ["httpd", "nginx", PHP_FPM_UNIT]}
    )
    systemd_available = bool(status_result.data.get("systemd")) if status_result.ok else False
    units = status_result.data.get("units", {}) if status_result.ok else {}
    if not status_result.ok:
        warnings.append("systemd_status_failed")
    active: list[str] = []
    for server_id in WEB_SERVER_IDS:
        unit = WEB_SERVERS[server_id]["unit"]
        state = units.get(unit) or {}
        if state.get("installed") and state.get("active") == "active":
            active.append(server_id)
    php_state = units.get(PHP_FPM_UNIT) or {}
    return {
        "sites": sites,
        "systemd": systemd_available,
        "units": units,
        "active": active,
        "php85_installed": php_installed,
        "php_fpm_active": bool(php_state.get("active") == "active"),
        "warnings": warnings,
    }
