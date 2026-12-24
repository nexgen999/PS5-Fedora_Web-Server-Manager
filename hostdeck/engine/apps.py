"""Applications web (étape 7) : WordPress et h5ai.

Ce module ne dépend ni de GTK ni de l'assistant : il valide les paramètres,
génère les secrets et les fichiers de configuration, et prépare les données
affichées par la page Applications. Le même rendu sert à l'aperçu et à
l'assistant.
"""

from __future__ import annotations

import html
import json
import re
import secrets
import string
from datetime import datetime
from pathlib import Path

from hostdeck.core.paths import Paths
from hostdeck.engine.databases import DEFAULT_CHARSET
from hostdeck.engine.sites import SiteValidationError, validate_name as validate_site_name

WORDPRESS_URL = "https://wordpress.org/latest.tar.gz"
WORDPRESS_ARCHIVE_NAME = "wordpress"
H5AI_API_URL = "https://api.github.com/repos/lrsjng/h5ai/releases/latest"
H5AI_FALLBACK_VERSION = "0.30.0"
H5AI_FALLBACK_URL = (
    f"https://github.com/lrsjng/h5ai/releases/download/v{H5AI_FALLBACK_VERSION}/"
    f"h5ai-{H5AI_FALLBACK_VERSION}.zip"
)
H5AI_VIEW_MODES = ("details", "grid", "icons")
DEFAULT_H5AI_FOLDER = "files"
DEFAULT_H5AI_VIEW = "details"
DEFAULT_ADMIN_USER = "admin"
APPS_META_MARKER = "hostdeck-apps"
MAX_TEXT = 120
FOLDER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}$")
TITLE_RE = re.compile(r"^[^<>&\"'\\\x00-\x1f]{1,120}$")

SALT_KEYS = (
    "AUTH_KEY",
    "SECURE_AUTH_KEY",
    "LOGGED_IN_KEY",
    "NONCE_KEY",
    "AUTH_SALT",
    "SECURE_AUTH_SALT",
    "LOGGED_IN_SALT",
    "NONCE_SALT",
)

# Entrées minimales attendues dans l'archive officielle WordPress.
WORDPRESS_REQUIRED = (
    "wordpress/wp-config-sample.php",
    "wordpress/wp-settings.php",
    "wordpress/index.php",
    "wordpress/wp-includes/version.php",
)
# Entrées minimales attendues dans l'archive h5ai.
H5AI_REQUIRED = (
    "_h5ai/public/index.php",
)

CATALOG = (
    {
        "id": "wordpress",
        "name": "WordPress",
        "url": WORDPRESS_URL,
    },
    {
        "id": "h5ai",
        "name": "h5ai",
        "url": H5AI_API_URL,
    },
)


class AppValidationError(ValueError):
    """Paramètre d'application refusé ; le message est lisible par l'utilisateur."""


# -- validation -------------------------------------------------------------


def _site_name(value: object) -> str:
    try:
        return validate_site_name(value)
    except SiteValidationError as exc:
        raise AppValidationError(str(exc)) from exc


def validate_folder(value: object) -> str:
    if value in (None, ""):
        return DEFAULT_H5AI_FOLDER
    if not isinstance(value, str):
        raise AppValidationError("Nom de dossier invalide.")
    folder = value.strip().lower()
    if not folder or not FOLDER_RE.match(folder):
        raise AppValidationError(
            "Nom de dossier invalide : lettres minuscules, chiffres, « _ » et « - » "
            "(31 caractères au plus, commence par une lettre ou un chiffre)."
        )
    return folder


def validate_title(value: object, default: str) -> str:
    if value in (None, ""):
        return default
    if not isinstance(value, str):
        raise AppValidationError("Titre invalide.")
    title = value.strip()
    if not title or len(title) > MAX_TEXT or not TITLE_RE.match(title):
        raise AppValidationError(
            "Titre invalide : 120 caractères au plus, sans « < », « > », « & », guillemet ni barre oblique inverse."
        )
    return title


def validate_email(value: object, default: str) -> str:
    if value in (None, ""):
        return default
    if not isinstance(value, str):
        raise AppValidationError("Adresse e-mail invalide.")
    email = value.strip()
    if not email or len(email) > 120 or not EMAIL_RE.match(email):
        raise AppValidationError("Adresse e-mail invalide.")
    return email


def validate_view_mode(value: object) -> str:
    if value in (None, ""):
        return DEFAULT_H5AI_VIEW
    if not isinstance(value, str) or value not in H5AI_VIEW_MODES:
        raise AppValidationError("Mode d'affichage h5ai invalide.")
    return value


def normalize_wordpress(params: dict) -> dict:
    """Valide les paramètres d'installation WordPress (sans effet de bord)."""
    site = _site_name(params.get("site"))
    allow_overwrite = params.get("allow_overwrite", False)
    if not isinstance(allow_overwrite, bool):
        raise AppValidationError("Paramètre d'écrasement invalide.")
    create = params.get("create", False)
    if not isinstance(create, bool):
        raise AppValidationError("Paramètre de création de site invalide.")
    raw_title = params.get("title")
    raw_email = params.get("admin_email")
    if raw_title not in (None, "") and not isinstance(raw_title, str):
        raise AppValidationError("Titre invalide.")
    if raw_email not in (None, "") and not isinstance(raw_email, str):
        raise AppValidationError("Adresse e-mail invalide.")
    return {
        "app": "wordpress",
        "site": site,
        "create": create,
        "title": validate_title(raw_title, ""),
        "admin_email": validate_email(raw_email, ""),
        "admin_user": DEFAULT_ADMIN_USER,
        "allow_overwrite": allow_overwrite,
    }


def normalize_h5ai(params: dict) -> dict:
    """Valide les paramètres d'installation h5ai (sans effet de bord)."""
    site = _site_name(params.get("site"))
    allow_overwrite = params.get("allow_overwrite", False)
    if not isinstance(allow_overwrite, bool):
        raise AppValidationError("Paramètre d'écrasement invalide.")
    writable = params.get("writable", False)
    if not isinstance(writable, bool):
        raise AppValidationError("Paramètre d'écriture invalide.")
    create = params.get("create", False)
    if not isinstance(create, bool):
        raise AppValidationError("Paramètre de création de site invalide.")
    raw_title = params.get("title")
    if raw_title not in (None, "") and not isinstance(raw_title, str):
        raise AppValidationError("Titre invalide.")
    folder = validate_folder(params.get("folder"))
    return {
        "app": "h5ai",
        "site": site,
        "create": create,
        "folder": folder,
        "title": validate_title(raw_title, ""),
        "view": validate_view_mode(params.get("view")),
        "writable": writable,
        "allow_overwrite": allow_overwrite,
    }


# -- génération des secrets et du contenu WordPress -------------------------


def _random_token(length: int, alphabet: str) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(length))


def generate_salts() -> dict[str, str]:
    """Clés de sécurité WordPress : 8 chaînes aléatoires sans guillemet ni antislash."""
    alphabet = string.ascii_letters + string.digits
    return {key: _random_token(64, alphabet) for key in SALT_KEYS}


def generate_table_prefix() -> str:
    """Préfixe de table aléatoire au format ``wp_xxxxxx_``."""
    alphabet = string.ascii_lowercase + string.digits
    return "wp_" + _random_token(6, alphabet) + "_"


def generate_admin_password(length: int = 24) -> str:
    """Mot de passe administrateur aléatoire (lettres et chiffres)."""
    alphabet = string.ascii_letters + string.digits
    while True:
        candidate = _random_token(max(16, length), alphabet)
        if candidate[0].isalpha() and any(c.isdigit() for c in candidate) and any(c.isalpha() for c in candidate):
            return candidate


def php_quote(value: str) -> str:
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


def render_wp_config(
    *,
    database: str,
    user: str,
    password: str,
    table_prefix: str,
    salts: dict[str, str],
    site_url: str = "",
) -> str:
    """Contenu de ``wp-config.php`` avec base, préfixe aléatoire et clés de sécurité."""
    lines = [
        "<?php",
        "// Généré par HostDeck — configuration WordPress",
        f"define('DB_NAME', {php_quote(database)});",
        f"define('DB_USER', {php_quote(user)});",
        f"define('DB_PASSWORD', {php_quote(password)});",
        "define('DB_HOST', 'localhost');",
        f"define('DB_CHARSET', '{DEFAULT_CHARSET}');",
        "define('DB_COLLATE', '');",
        "",
    ]
    for key in SALT_KEYS:
        lines.append(f"define('{key}', {php_quote(salts.get(key, ''))});")
    lines += [
        "",
        f"$table_prefix = {php_quote(table_prefix)};",
        "",
        "define('WP_DEBUG', false);",
        "define('WP_DEBUG_DISPLAY', false);",
        "define('DISALLOW_FILE_EDIT', true);",
        "define('FS_METHOD', 'direct');",
    ]
    if site_url:
        lines += [
            f"define('WP_HOME', {php_quote(site_url.rstrip('/'))});",
            f"define('WP_SITEURL', {php_quote(site_url.rstrip('/'))});",
        ]
    lines += [
        "",
        "if (!defined('ABSPATH')) {",
        "    define('ABSPATH', __DIR__ . '/');",
        "}",
        "require_once ABSPATH . 'wp-settings.php';",
        "",
    ]
    return "\n".join(lines)


def render_install_script(
    *,
    docroot: str,
    host: str,
    title: str,
    admin_user: str,
    admin_password: str,
    admin_email: str,
) -> str:
    """Script PHP temporaire (0600) qui crée les tables et le compte admin via PHP CLI."""
    return (
        "<?php\n"
        "// Généré par HostDeck — installation silencieuse de WordPress (fichier temporaire)\n"
        "define('WP_INSTALLING', true);\n"
        f"$_SERVER['HTTP_HOST'] = {php_quote(host)};\n"
        f"$_SERVER['SERVER_NAME'] = {php_quote(host)};\n"
        "$_SERVER['REQUEST_URI'] = '/';\n"
        "$_SERVER['SERVER_PORT'] = '80';\n"
        f"chdir({php_quote(docroot)});\n"
        "require_once getcwd() . '/wp-load.php';\n"
        "require_once ABSPATH . 'wp-admin/includes/upgrade.php';\n"
        "if (!is_blog_installed()) {\n"
        f"    $result = wp_install({php_quote(title)}, {php_quote(admin_user)}, {php_quote(admin_email)}, true, '', {php_quote(admin_password)});\n"
        "    if (is_wp_error($result)) {\n"
        "        fwrite(STDERR, $result->get_error_message() . \"\\n\");\n"
        "        exit(1);\n"
        "    }\n"
        "}\n"
        "exit(0);\n"
    )


def parse_wp_version(version_php: str) -> str:
    match = re.search(r"\$wp_version\s*=\s*'([^']+)'", version_php or "")
    return match.group(1) if match else ""


# -- h5ai -------------------------------------------------------------------


def parse_h5ai_release(text: str) -> tuple[str, str]:
    """Extrait (version, URL zip) de la réponse JSON de l'API GitHub releases."""
    try:
        data = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return H5AI_FALLBACK_VERSION, H5AI_FALLBACK_URL
    if not isinstance(data, dict):
        return H5AI_FALLBACK_VERSION, H5AI_FALLBACK_URL
    tag = data.get("tag_name")
    version = tag.lstrip("vV") if isinstance(tag, str) else ""
    if not re.match(r"^\d+\.\d+\.\d+$", version):
        return H5AI_FALLBACK_VERSION, H5AI_FALLBACK_URL
    url = ""
    assets = data.get("assets")
    if isinstance(assets, list):
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = asset.get("name")
            candidate = asset.get("browser_download_url")
            if isinstance(name, str) and name.endswith(".zip") and isinstance(candidate, str) and candidate.startswith("https://"):
                url = candidate
                break
    if not url:
        url = f"https://github.com/lrsjng/h5ai/releases/download/v{version}/h5ai-{version}.zip"
    return version, url


def _strip_jsonc(text: str) -> str:
    """Retire les commentaires /* */ et // d'un fichier JSON5 (options h5ai)."""
    out: list[str] = []
    i = 0
    length = len(text)
    in_string = False
    while i < length:
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < length:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < length and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = length if end == -1 else end + 2
            continue
        if ch == "/" and i + 1 < length and text[i + 1] == "/":
            end = text.find("\n", i + 2)
            i = length if end == -1 else end
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def apply_h5ai_options(text: str | None, *, view_mode: str) -> str:
    """Configuration minimale h5ai : mode d'affichage et masquage du dossier _h5ai."""
    options: dict = {}
    if text:
        try:
            parsed = json.loads(_strip_jsonc(text))
            if isinstance(parsed, dict):
                options = parsed
        except json.JSONDecodeError:
            options = {}
    view = options.get("view")
    if not isinstance(view, dict):
        view = {}
    view["modes"] = [view_mode]
    hidden = view.get("hidden")
    if not isinstance(hidden, list):
        hidden = ["^\\\\.", "^_h5ai"]
    else:
        hidden = [str(item) for item in hidden]
    if "^_h5ai" not in hidden:
        hidden.append("^_h5ai")
    view["hidden"] = hidden
    options["view"] = view
    return json.dumps(options, ensure_ascii=False, indent=4) + "\n"


def apply_h5ai_title(page_html: str, title: str) -> str:
    """Remplace le <title> de la page h5ai par le titre choisi."""
    safe = html.escape(title, quote=True)
    return re.sub(
        r"<title>.*?</title>",
        f"<title>{safe}</title>",
        page_html,
        count=1,
        flags=re.IGNORECASE | re.DOTALL,
    )


def render_h5ai_index() -> str:
    """Petit index PHP qui lance h5ai depuis le dossier choisi."""
    return (
        "<?php\n"
        "// Généré par HostDeck — lance h5ai\n"
        "chdir(__DIR__);\n"
        "require __DIR__ . '/_h5ai/public/index.php';\n"
    )


# -- métadonnées ------------------------------------------------------------


def meta_file(paths: Paths) -> Path:
    return Path(paths.etc) / "apps" / "apps.json"


def apps_secrets_dir(paths: Paths) -> Path:
    return Path(paths.etc) / "secrets"


def wordpress_secret_file(paths: Paths, site: str) -> Path:
    return apps_secrets_dir(paths) / f"wp-{validate_site_name(site)}.txt"


def render_wordpress_secret(
    *,
    site: str,
    admin_user: str,
    admin_password: str,
    admin_url: str,
    database: str,
    db_user: str,
    db_password: str,
    table_prefix: str,
    created_at: str,
) -> str:
    return (
        "# Généré par HostDeck — accès WordPress\n"
        f"# Créé : {created_at}\n"
        f"Site : {site}\n"
        f"Administration : {admin_url}\n"
        f"Utilisateur admin : {admin_user}\n"
        f"Mot de passe admin : {admin_password}\n"
        f"Base : {database}\n"
        f"Utilisateur base : {db_user}\n"
        f"Mot de passe base : {db_password}\n"
        f"Préfixe de tables : {table_prefix}\n"
    )


def normalize_apps(raw: object) -> list[dict]:
    items: list[dict] = []
    if not isinstance(raw, dict):
        return items
    entries = raw.get("apps")
    if not isinstance(entries, list):
        return items
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        app = entry.get("app")
        site = entry.get("site")
        if app not in ("wordpress", "h5ai") or not isinstance(site, str):
            continue
        try:
            site = validate_site_name(site)
        except SiteValidationError:
            continue
        clean: dict = {
            "app": app,
            "site": site,
            "url": str(entry.get("url") or ""),
            "created_at": str(entry.get("created_at") or ""),
            "warnings": [str(w) for w in entry.get("warnings", [])] if isinstance(entry.get("warnings"), list) else [],
        }
        if app == "wordpress":
            clean.update(
                {
                    "path": str(entry.get("path") or ""),
                    "admin_url": str(entry.get("admin_url") or ""),
                    "admin_user": str(entry.get("admin_user") or DEFAULT_ADMIN_USER),
                    "database": str(entry.get("database") or ""),
                    "db_user": str(entry.get("db_user") or ""),
                    "table_prefix": str(entry.get("table_prefix") or ""),
                    "secret_path": str(entry.get("secret_path") or ""),
                    "version": str(entry.get("version") or ""),
                    "admin_created": bool(entry.get("admin_created")),
                }
            )
        else:
            clean.update(
                {
                    "path": str(entry.get("path") or ""),
                    "folder": str(entry.get("folder") or DEFAULT_H5AI_FOLDER),
                    "version": str(entry.get("version") or ""),
                    "view": str(entry.get("view") or DEFAULT_H5AI_VIEW),
                    "writable": bool(entry.get("writable")),
                }
            )
        items.append(clean)
    return items


def load_apps(paths: Paths) -> tuple[list[dict], bool]:
    try:
        raw = json.loads(meta_file(paths).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], True
    except (OSError, json.JSONDecodeError):
        return [], False
    if isinstance(raw, dict) and raw.get("hostdeck_apps") != APPS_META_MARKER:
        return [], False
    return normalize_apps(raw), True


def render_apps(records: list[dict]) -> str:
    return (
        json.dumps(
            {"hostdeck_apps": APPS_META_MARKER, "apps": records},
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


# -- lecture pour l'interface ----------------------------------------------

DEFAULT_FIREWALL = {"installed": False, "running": False, "http": None, "https": None}


def collect_apps(paths: Paths, runner) -> dict:
    """Interroge l'assistant et systemd pour la page Applications. Ne lève jamais."""
    warnings: list[str] = []
    result = runner.call("apps.list")
    if result.ok:
        apps = result.data.get("apps", [])
        sites = result.data.get("sites", [])
        databases = result.data.get("databases", [])
        php_versions = result.data.get("php_versions", {})
        readable = bool(result.data.get("readable", True))
        if not readable:
            warnings.append("apps_unreadable")
    else:
        apps = []
        sites = []
        databases = []
        php_versions = {}
        warnings.append("apps_list_failed")
    status = runner.call("systemd.status", {"units": ["httpd", "nginx", "php-fpm"]})
    systemd_available = bool(status.data.get("systemd")) if status.ok else False
    units = status.data.get("units", {}) if status.ok else {}
    if not status.ok:
        warnings.append("systemd_status_failed")
    return {
        "apps": apps,
        "sites": sites,
        "databases": databases,
        "catalog": [dict(item) for item in CATALOG],
        "php_versions": php_versions,
        "systemd": systemd_available,
        "units": units,
        "warnings": warnings,
    }


def demo_apps(paths=None) -> dict:
    """Données d'exemple de la page Applications (mode démo)."""
    from hostdeck.engine.demo import DEMO_WARNING

    apps = [
        {
            "app": "wordpress",
            "site": "blog",
            "url": "https://blog.example.org/",
            "admin_url": "https://blog.example.org/wp-admin/",
            "admin_user": "admin",
            "database": "blog",
            "db_user": "blog_user",
            "table_prefix": "wp_a1b2c3_",
            "secret_path": "/etc/hostdeck/secrets/wp-blog.txt",
            "version": "6.9",
            "admin_created": True,
            "path": "/srv/www/hostdeck/blog",
            "created_at": "2026-12-24T02:05:00+01:00",
            "warnings": [],
        },
        {
            "app": "h5ai",
            "site": "blog",
            "folder": "files",
            "path": "/srv/www/hostdeck/blog/files",
            "url": "https://blog.example.org/files/",
            "version": "0.30.0",
            "view": "details",
            "writable": False,
            "created_at": "2026-12-24T02:10:00+01:00",
            "warnings": [],
        },
    ]
    sites = [
        {
            "name": "blog",
            "domains": ["blog.example.org"],
            "docroot": "/srv/www/hostdeck/blog",
            "server": "apache",
            "php": "8.5",
            "php_pool": "site",
            "redirect_https": True,
            "cert": "selfsigned",
            "enabled": True,
            "conf_path": "/etc/httpd/conf.d/hostdeck-blog.conf",
            "conf_exists": True,
        }
    ]
    databases = [
        {
            "database": "blog",
            "user": "blog_user",
            "charset": DEFAULT_CHARSET,
            "created_at": "2026-12-24T02:04:00+01:00",
            "site": "blog",
        }
    ]
    units = {
        "httpd": {"installed": True, "active": "active", "enabled": "enabled", "load": "loaded"},
        "nginx": {"installed": False, "active": None, "enabled": None, "load": "not-found"},
        "php-fpm": {"installed": True, "active": "active", "enabled": "enabled", "load": "loaded"},
    }
    return {
        "apps": apps,
        "sites": sites,
        "databases": databases,
        "catalog": [dict(item) for item in CATALOG],
        "php_versions": {"8.3": False, "8.4": False, "8.5": True, "8.6": False},
        "systemd": True,
        "units": units,
        "warnings": [DEMO_WARNING],
    }
