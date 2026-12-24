"""FTP et SFTP (étape 9).

Ce module ne dépend ni de GTK ni de l'assistant : il valide les comptes et les
réglages, rend la configuration vsftpd, la bannière, les réglages par compte
et le fichier ``sshd_config.d/hostdeck-sftp.conf`` (comptes SFTP limités au
dossier du site avec ``internal-sftp``). Le même rendu sert à l'aperçu dans
l'interface et à l'écriture par l'assistant. Aucun mot de passe n'est journalisé.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from hostdeck.engine import databases as db
from hostdeck.engine.sites import (
    SiteValidationError,
    cert_paths,
    validate_docroot,
    validate_name as validate_site_name,
)

SERVICE = "vsftpd"
ALT_SERVICE = "proftpd"
PACKAGES = ("vsftpd",)
FTP_PORT = 21
SFTP_PORT = 22
NOLOGIN_SHELL = "/sbin/nologin"
KINDS = ("ftp", "sftp")
SFTP_GROUP = "apache"

DEFAULT_PASSIVE_MIN = 40000
DEFAULT_PASSIVE_MAX = 40100
MAX_PASSIVE_SPAN = 1000
DEFAULT_MAX_PER_IP = 4
MAX_PER_IP_LIMIT = 50
MAX_RATE_KB = 1000000
MAX_BANNER = 200
DEFAULT_BANNER = "Bienvenue sur le serveur FTP HostDeck."
PASSWORD_LENGTH = 20
ACCOUNTS_MARKER = "hostdeck-ftp-accounts"
SETTINGS_MARKER = "hostdeck-ftp-settings"

FTP_CONFIG_PATH = "/etc/hostdeck/ftp/vsftpd.conf"
BANNER_PATH = "/etc/hostdeck/ftp/banner.txt"
USERLIST_PATH = "/etc/hostdeck/ftp/users.txt"
USER_CONFIG_DIR = "/etc/hostdeck/ftp/users"
SETTINGS_PATH = "/etc/hostdeck/ftp/settings.json"
ACCOUNTS_PATH = "/etc/hostdeck/ftp/accounts.json"
DROPIN_PATH = "/etc/systemd/system/vsftpd.service.d/hostdeck.conf"
SFTP_CONFIG_PATH = "/etc/ssh/sshd_config.d/hostdeck-sftp.conf"

LOGIN_RE = re.compile(r"^[a-z][a-z0-9-]{2,30}$")
RESERVED_LOGINS = frozenset(
    {
        "root", "bin", "daemon", "adm", "lp", "sync", "shutdown", "halt", "mail",
        "operator", "games", "ftp", "nobody", "apache", "nginx", "sshd", "chrony",
        "dbus", "polkitd", "systemd", "tss", "avahi", "colord", "geoclue", "rtkit",
        "pipewire", "flatpak", "gdm", "hostdeck", "postfix", "dovecot", "vmail",
    }
)


class FtpValidationError(ValueError):
    """Paramètre FTP ou SFTP refusé ; le message est lisible par l'utilisateur."""


# -- validation -------------------------------------------------------------


def validate_login(value: object) -> str:
    if not isinstance(value, str):
        raise FtpValidationError("Nom de compte invalide.")
    login = value.strip()
    if not login or not LOGIN_RE.match(login):
        raise FtpValidationError(
            "Nom de compte invalide : lettres minuscules, chiffres et « - » "
            "(3 à 31 caractères, commence par une lettre)."
        )
    if login in RESERVED_LOGINS:
        raise FtpValidationError(f"Le nom « {login} » est réservé au système.")
    return login


def validate_kind(value: object) -> str:
    if value not in KINDS:
        raise FtpValidationError("Type de compte invalide : ftp ou sftp.")
    return str(value)


def _integer(value: object, message: str) -> int:
    if isinstance(value, bool):
        raise FtpValidationError(message)
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    raise FtpValidationError(message)


def validate_passive_range(minimum: object, maximum: object) -> tuple[int, int]:
    low = _integer(minimum, "Port passif minimal invalide : nombre entier de 1024 à 65535 attendu.")
    high = _integer(maximum, "Port passif maximal invalide : nombre entier de 1024 à 65535 attendu.")
    if not (1024 <= low <= 65535) or not (1024 <= high <= 65535):
        raise FtpValidationError("Plage de ports passifs invalide : ports de 1024 à 65535 attendus.")
    if low > high:
        raise FtpValidationError("Plage de ports passifs invalide : le minimum dépasse le maximum.")
    if high - low > MAX_PASSIVE_SPAN:
        raise FtpValidationError(f"Plage de ports passifs trop large (maximum {MAX_PASSIVE_SPAN} ports).")
    return low, high


def validate_banner(value: object) -> str:
    if value in (None, ""):
        return DEFAULT_BANNER
    if not isinstance(value, str):
        raise FtpValidationError("Bannière invalide.")
    text = value.strip()
    if not text:
        return DEFAULT_BANNER
    if len(text) > MAX_BANNER:
        raise FtpValidationError(f"Bannière trop longue (maximum {MAX_BANNER} caractères).")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise FtpValidationError("Bannière invalide : une seule ligne, sans caractère de contrôle.")
    return text


def validate_max_per_ip(value: object) -> int:
    if value in (None, ""):
        return DEFAULT_MAX_PER_IP
    number = _integer(value, f"Connexions par IP invalides : nombre entier de 1 à {MAX_PER_IP_LIMIT} attendu.")
    if not (1 <= number <= MAX_PER_IP_LIMIT):
        raise FtpValidationError(f"Connexions par IP invalides : nombre entier de 1 à {MAX_PER_IP_LIMIT} attendu.")
    return number


def validate_max_rate_kb(value: object) -> int:
    if value in (None, ""):
        return 0
    number = _integer(value, f"Débit maximal invalide : nombre entier de 0 à {MAX_RATE_KB} Ko/s attendu.")
    if not (0 <= number <= MAX_RATE_KB):
        raise FtpValidationError(f"Débit maximal invalide : nombre entier de 0 à {MAX_RATE_KB} Ko/s attendu.")
    return number


def default_settings() -> dict:
    return {
        "tls": False,
        "force_tls": False,
        "cert_site": "",
        "passive_min": DEFAULT_PASSIVE_MIN,
        "passive_max": DEFAULT_PASSIVE_MAX,
        "banner": DEFAULT_BANNER,
        "max_per_ip": DEFAULT_MAX_PER_IP,
        "max_rate_kb": 0,
    }


def normalize_settings(params: dict) -> dict:
    """Valide les réglages vsftpd (sans effet de bord)."""
    if not isinstance(params, dict):
        raise FtpValidationError("Réglages FTP invalides.")
    tls = params.get("tls", False)
    force_tls = params.get("force_tls", False)
    if not isinstance(tls, bool) or not isinstance(force_tls, bool):
        raise FtpValidationError("Options TLS invalides.")
    cert_site = ""
    if tls:
        raw_site = params.get("cert_site")
        if raw_site in (None, ""):
            raise FtpValidationError("Choisis le site dont le certificat sert au TLS explicite.")
        try:
            cert_site = validate_site_name(raw_site)
        except SiteValidationError as exc:
            raise FtpValidationError(str(exc)) from exc
    elif force_tls:
        raise FtpValidationError("Refuser les connexions non chiffrées exige le TLS explicite.")
    low, high = validate_passive_range(
        params.get("passive_min", DEFAULT_PASSIVE_MIN),
        params.get("passive_max", DEFAULT_PASSIVE_MAX),
    )
    return {
        "tls": tls,
        "force_tls": force_tls,
        "cert_site": cert_site,
        "passive_min": low,
        "passive_max": high,
        "banner": validate_banner(params.get("banner")),
        "max_per_ip": validate_max_per_ip(params.get("max_per_ip")),
        "max_rate_kb": validate_max_rate_kb(params.get("max_rate_kb")),
    }


def validate_writable(value: object) -> bool:
    if value is None:
        return False
    if not isinstance(value, bool):
        raise FtpValidationError("Option d'écriture invalide.")
    return value


def validate_site_for_account(params: dict) -> dict:
    """Valide le nom de compte, le site et l'option d'écriture."""
    if not isinstance(params, dict):
        raise FtpValidationError("Paramètres de compte invalides.")
    login = validate_login(params.get("login"))
    try:
        site = validate_site_name(params.get("site"))
    except SiteValidationError as exc:
        raise FtpValidationError(str(exc)) from exc
    return {"login": login, "site": site, "writable": validate_writable(params.get("writable"))}


def safe_docroot(value: object, site: str) -> str:
    try:
        return validate_docroot(value, site)
    except SiteValidationError as exc:
        raise FtpValidationError(str(exc)) from exc


# -- rendu des fichiers -----------------------------------------------------


def render_vsftpd_config(settings: dict, cert: dict | None = None) -> str:
    """Fichier vsftpd.conf géré par HostDeck (jamais de secret)."""
    lines = [
        "# Généré par HostDeck — configuration vsftpd gérée par HostDeck",
        "listen=YES",
        "listen_ipv6=NO",
        "anonymous_enable=NO",
        "local_enable=YES",
        "write_enable=YES",
        "local_umask=022",
        "dirmessage_enable=YES",
        "use_localtime=YES",
        "xferlog_enable=YES",
        "connect_from_port_20=YES",
        "chroot_local_user=YES",
        "allow_writeable_chroot=YES",
        "secure_chroot_dir=/var/run/vsftpd/empty",
        "pam_service_name=vsftpd",
        "userlist_enable=YES",
        "userlist_deny=NO",
        f"userlist_file={USERLIST_PATH}",
        f"user_config_dir={USER_CONFIG_DIR}",
        "pasv_enable=YES",
        f"pasv_min_port={settings['passive_min']}",
        f"pasv_max_port={settings['passive_max']}",
        f"banner_file={BANNER_PATH}",
        f"max_per_ip={settings['max_per_ip']}",
        f"local_max_rate={int(settings.get('max_rate_kb') or 0) * 1024}",
    ]
    if settings.get("tls"):
        lines += [
            "ssl_enable=YES",
            "ssl_tlsv1_2=YES",
            "ssl_tlsv1_3=YES",
            "ssl_sslv2=NO",
            "ssl_sslv3=NO",
        ]
        if cert:
            lines += [
                f"rsa_cert_file={cert['crt']}",
                f"rsa_private_key_file={cert['key']}",
            ]
        force = bool(settings.get("force_tls"))
        lines += [
            f"force_local_logins_ssl={'YES' if force else 'NO'}",
            f"force_local_data_ssl={'YES' if force else 'NO'}",
        ]
    else:
        lines.append("ssl_enable=NO")
    return "\n".join(lines) + "\n"


def render_banner(text: str) -> str:
    return (text.strip() or DEFAULT_BANNER) + "\n"


def render_user_config(writable: bool) -> str:
    """Réglage vsftpd par compte (user_config_dir) : écriture autorisée ou non."""
    return "# Généré par HostDeck\n" f"write_enable={'YES' if writable else 'NO'}\n"


def render_userlist(logins: list[str]) -> str:
    clean = sorted({login for login in logins if login})
    return ("\n".join(clean) + "\n") if clean else ""


def render_dropin() -> str:
    return (
        "# Généré par HostDeck — vsftpd démarre avec la configuration gérée\n"
        "[Service]\n"
        "ExecStart=\n"
        f"ExecStart=/usr/sbin/vsftpd {FTP_CONFIG_PATH}\n"
    )


def render_sftp_config(accounts: list[dict]) -> str:
    """Fichier sshd_config.d/hostdeck-sftp.conf : uniquement des blocs Match User.

    Le reste de ``sshd_config`` n'est jamais modifié ; le fichier est inclus par
    ``sshd_config`` (Fedora) et ne contient que les comptes SFTP gérés.
    """
    lines = [
        "# Généré par HostDeck — comptes SFTP (fichier géré, ne pas modifier à la main)",
        f"# Fichier : {SFTP_CONFIG_PATH}",
        "# Seuls les comptes listés ci-dessous sont concernés ; le reste de sshd_config n'est pas modifié.",
    ]
    entries = sorted((a for a in accounts if a.get("kind") == "sftp"), key=lambda a: str(a.get("login") or ""))
    if not entries:
        lines.append("# Aucun compte SFTP.")
        return "\n".join(lines) + "\n"
    for account in entries:
        lines += [
            f"Match User {account['login']}",
            f"    ChrootDirectory {account['docroot']}",
            "    ForceCommand internal-sftp",
            "    AllowTcpForwarding no",
            "    AllowAgentForwarding no",
            "    X11Forwarding no",
            "    PermitTunnel no",
            "    PasswordAuthentication yes",
        ]
    return "\n".join(lines) + "\n"


def render_accounts(accounts: list[dict]) -> str:
    payload = {
        "hostdeck_ftp": ACCOUNTS_MARKER,
        "accounts": sorted(accounts, key=lambda a: str(a.get("login") or "")),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def parse_accounts(text: str) -> list[dict]:
    try:
        raw = json.loads(text or "{}")
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(raw, dict) or raw.get("hostdeck_ftp") != ACCOUNTS_MARKER:
        return []
    items = raw.get("accounts")
    if not isinstance(items, list):
        return []
    accounts: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            login = validate_login(item.get("login"))
        except FtpValidationError:
            continue
        kind = item.get("kind") if item.get("kind") in KINDS else ""
        if not kind:
            continue
        try:
            docroot = safe_docroot(item.get("docroot"), str(item.get("site") or login))
        except FtpValidationError:
            continue
        accounts.append(
            {
                "login": login,
                "kind": kind,
                "site": str(item.get("site") or ""),
                "docroot": docroot,
                "writable": bool(item.get("writable", False)),
                "created_at": str(item.get("created_at") or ""),
            }
        )
    return accounts


def render_settings_file(settings: dict) -> str:
    payload = {"hostdeck_ftp": SETTINGS_MARKER, **settings}
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def parse_settings(text: str) -> dict:
    settings = default_settings()
    try:
        raw = json.loads(text or "{}")
    except (TypeError, json.JSONDecodeError):
        return settings
    if not isinstance(raw, dict) or raw.get("hostdeck_ftp") != SETTINGS_MARKER:
        return settings
    merged = {**settings, **{key: raw[key] for key in settings if key in raw}}
    try:
        return normalize_settings(merged)
    except FtpValidationError:
        return settings


def cert_info(site: str) -> dict:
    crt, key = cert_paths(validate_site_name(site))
    return {"site": validate_site_name(site), "crt": crt, "key": key}


def render_secret(login: str, kind: str, site: str, docroot: str, password: str, created_at: str) -> str:
    label = "FTP" if kind == "ftp" else "SFTP"
    return (
        f"# Généré par HostDeck — accès {label}\n"
        f"# Créé : {created_at}\n"
        f"Compte : {login}\n"
        f"Protocole : {label}\n"
        f"Site : {site}\n"
        f"Dossier : {docroot}\n"
        f"Mot de passe : {password}\n"
    )


def secret_file_name(login: str) -> str:
    return f"ftp-{validate_login(login)}.txt"


def generate_password(length: int = PASSWORD_LENGTH) -> str:
    return db.generate_password(max(PASSWORD_LENGTH, length))


def passive_port_spec(settings: dict) -> str:
    low, high = int(settings["passive_min"]), int(settings["passive_max"])
    return f"{low}-{high}"


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# -- lecture pour l'interface ----------------------------------------------


def collect_ftp(paths, runner) -> dict:
    """Interroge l'assistant pour la page FTP. Ne lève jamais."""
    warnings: list[str] = []
    result = runner.call("ftp.list", {}, timeout=60)
    if result.ok:
        data = dict(result.data)
        warnings.extend(str(item) for item in data.get("warnings", []) if item)
    else:
        data = {
            "installed": False,
            "alt_installed": False,
            "version": "",
            "active": False,
            "enabled": False,
            "sshd": {"installed": False, "active": False, "enabled": False},
            "settings": default_settings(),
            "accounts": [],
        }
        warnings.append("ftp_list_failed")
    sites_result = runner.call("sites.list")
    data["sites"] = sites_result.data.get("sites", []) if sites_result.ok else []
    if not sites_result.ok:
        warnings.append("sites_list_failed")
    data["warnings"] = warnings
    return data


def demo_ftp(paths=None) -> dict:
    """Données d'exemple de la page FTP (mode démo)."""
    from hostdeck.engine.demo import DEMO_WARNING

    accounts = [
        {
            "login": "blog-web",
            "kind": "ftp",
            "site": "blog",
            "docroot": "/srv/www/hostdeck/blog",
            "writable": True,
            "created_at": "2026-12-24T01:20:00+01:00",
            "exists": True,
        },
        {
            "login": "blog-lecture",
            "kind": "sftp",
            "site": "blog",
            "docroot": "/srv/www/hostdeck/blog",
            "writable": False,
            "created_at": "2026-12-24T01:25:00+01:00",
            "exists": True,
        },
    ]
    return {
        "installed": True,
        "alt_installed": False,
        "version": "vsftpd: version 3.0.5",
        "active": True,
        "enabled": True,
        "sshd": {"installed": True, "active": True, "enabled": True},
        "settings": {
            "tls": True,
            "force_tls": True,
            "cert_site": "blog",
            "passive_min": DEFAULT_PASSIVE_MIN,
            "passive_max": DEFAULT_PASSIVE_MAX,
            "banner": DEFAULT_BANNER,
            "max_per_ip": DEFAULT_MAX_PER_IP,
            "max_rate_kb": 512,
        },
        "accounts": accounts,
        "sites": [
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
                "proxies": [],
            }
        ],
        "warnings": [DEMO_WARNING],
    }
