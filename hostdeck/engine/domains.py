"""Domaines : DDNS changeip.com ou URL personnalisée, certificats Let's Encrypt.

Ce module ne dépend ni de GTK ni de l'assistant : il valide la configuration
DDNS, construit les URL d'appel (sans shell), analyse les réponses des
fournisseurs, rend les unités systemd du service automatique et lit les dates
d'expiration des certificats. Les secrets ne sont jamais renvoyés ni journalisés.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from hostdeck.core.paths import Paths
from hostdeck.engine.sites import DOMAIN_RE

DDNS_PROVIDERS = ("changeip", "custom")
DDNS_PROVIDER_LABELS = {"changeip": "changeip.com", "custom": "URL personnalisée"}
DDNS_CONFIG_MARKER = "hostdeck-ddns"

DDNS_SERVICE_UNIT = "hostdeck-ddns.service"
DDNS_TIMER_UNIT = "hostdeck-ddns.timer"
DDNS_SERVICE_PATH = "/etc/systemd/system/hostdeck-ddns.service"
DDNS_TIMER_PATH = "/etc/systemd/system/hostdeck-ddns.timer"
HELPER_PATH = "/usr/libexec/hostdeck/hostdeck-helper"
DDNS_INTERVAL_MINUTES = 5

CHANGEIP_UPDATE_URL = "https://nic.changeip.com/nic/update?hostname={hostname}&myip={ip}"
CHANGEIP_CHECK_URL = "https://ip.changeip.com/"

CERTBOT_PACKAGES = ("certbot", "python3-certbot-nginx", "python3-certbot-apache")
CERT_RENEW_TIMER = "certbot-renew.timer"
CERT_RENEW_SERVICE = "certbot-renew.service"
LE_LIVE_DIR = "/etc/letsencrypt/live"
ACME_CHALLENGE_DIR = ".well-known/acme-challenge"
ACCESS_UNITS = (DDNS_TIMER_UNIT, DDNS_SERVICE_UNIT, CERT_RENEW_TIMER, CERT_RENEW_SERVICE)

INTERFACE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,15}$")
USERNAME_RE = re.compile(r"^[A-Za-z0-9._@+-]{1,100}$")
IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
PLACEHOLDERS = ("hostname", "ip", "username", "password", "interface")

# Codes de réponse documentés de changeip.com
CHANGEIP_ERRORS = {
    "badauth": ("auth_failed", "Identifiant ou mot de passe refusé par changeip.com."),
    "nohost": ("host_unknown", "Nom d'hôte inconnu chez changeip.com."),
    "abuse": ("abuse", "Compte bloqué par changeip.com (mises à jour trop fréquentes)."),
    "911": ("provider_error", "changeip.com a renvoyé une erreur temporaire (code 911)."),
    "dnserr": ("provider_error", "changeip.com signale une erreur DNS (code dnserr)."),
}


class DomainValidationError(ValueError):
    """Valeur DDNS ou certificat refusée ; le message est lisible par l'utilisateur."""


# -- emplacements ----------------------------------------------------------


def ddns_config_file(paths: Paths) -> Path:
    return paths.etc / "ddns" / "config.json"


def ddns_secret_file(paths: Paths) -> Path:
    return paths.etc / "secrets" / "ddns.txt"


# -- validation DDNS -------------------------------------------------------


def validate_hostname(value: object) -> str:
    if not isinstance(value, str):
        raise DomainValidationError("Nom d'hôte invalide.")
    host = value.strip().lower().rstrip(".")
    if not host or len(host) > 253 or not DOMAIN_RE.match(host):
        raise DomainValidationError(
            "Nom d'hôte invalide : lettres minuscules, chiffres, points et tirets (253 caractères au plus)."
        )
    return host


def validate_interface(value: object) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    if not isinstance(value, str):
        raise DomainValidationError("Interface réseau invalide.")
    name = value.strip()
    if not INTERFACE_RE.match(name):
        raise DomainValidationError(
            "Interface réseau invalide : lettres, chiffres, « . », « _ », « - » ou « : » (15 caractères au plus)."
        )
    return name


def validate_username(value: object, *, required: bool) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise DomainValidationError("Identifiant requis.")
        return ""
    if not isinstance(value, str):
        raise DomainValidationError("Identifiant invalide.")
    name = value.strip()
    if len(name) > 100 or not USERNAME_RE.match(name):
        raise DomainValidationError(
            "Identifiant invalide : lettres, chiffres, « . _ @ + - » (100 caractères au plus)."
        )
    return name


def validate_password(value: object, *, required: bool) -> str:
    if value is None or (isinstance(value, str) and value == ""):
        if required:
            raise DomainValidationError("Mot de passe requis.")
        return ""
    if not isinstance(value, str):
        raise DomainValidationError("Mot de passe invalide.")
    if len(value) > 200:
        raise DomainValidationError("Mot de passe trop long (200 caractères au plus).")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise DomainValidationError("Le mot de passe ne doit pas contenir de caractère de contrôle ni de retour à la ligne.")
    return value


def validate_url_template(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise DomainValidationError(f"{label} invalide.")
    raw = value.strip()
    if not raw:
        raise DomainValidationError(f"{label} requis.")
    if len(raw) > 1000:
        raise DomainValidationError(f"{label} trop long (1000 caractères au plus).")
    if not (raw.startswith("http://") or raw.startswith("https://")):
        raise DomainValidationError(f"{label} doit commencer par http:// ou https://.")
    if any(ch.isspace() or ord(ch) < 32 or ch in "\"'<>\\" for ch in raw):
        raise DomainValidationError(f"{label} ne doit contenir ni espace, ni guillemet, ni chevron, ni barre oblique inverse.")
    remainder = raw
    for name in PLACEHOLDERS:
        remainder = remainder.replace("{" + name + "}", "")
    if "{" in remainder or "}" in remainder:
        allowed = ", ".join("{" + name + "}" for name in PLACEHOLDERS)
        raise DomainValidationError(f"{label} : placeholders autorisés uniquement {allowed}.")
    return raw


def normalize_ddns(params: dict) -> dict:
    """Valide la configuration DDNS (sans le mot de passe)."""
    provider = params.get("provider")
    if provider not in DDNS_PROVIDERS:
        raise DomainValidationError("Fournisseur DDNS invalide.")
    hostname = validate_hostname(params.get("hostname"))
    interface = validate_interface(params.get("interface"))
    if provider == "changeip":
        username = validate_username(params.get("username"), required=True)
        url_template = ""
        check_url = ""
    else:
        username = validate_username(params.get("username"), required=False)
        url_template = validate_url_template(params.get("url_template"), "Modèle d'appel")
        raw_check = params.get("check_url")
        if raw_check is None or (isinstance(raw_check, str) and not raw_check.strip()):
            check_url = ""
        else:
            check_url = validate_url_template(raw_check, "URL de vérification")
    return {
        "hostdeck_ddns": DDNS_CONFIG_MARKER,
        "provider": provider,
        "hostname": hostname,
        "username": username,
        "interface": interface,
        "url_template": url_template,
        "check_url": check_url,
    }


def read_ddns_config(paths: Paths) -> dict | None:
    file = ddns_config_file(paths)
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("hostdeck_ddns") != DDNS_CONFIG_MARKER:
        return None
    return data


def render_ddns_config(config: dict) -> str:
    return json.dumps(config, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


# -- appels DDNS -----------------------------------------------------------


def _format_template(template: str, values: dict[str, str]) -> str:
    out = template
    for name in PLACEHOLDERS:
        out = out.replace("{" + name + "}", quote(str(values.get(name, "")), safe=""))
    return out


def build_update_url(config: dict, ip: str, password: str) -> str:
    values = {
        "hostname": config.get("hostname", ""),
        "ip": ip,
        "username": config.get("username", ""),
        "password": password,
        "interface": config.get("interface", "") or "auto",
    }
    if config.get("provider") == "changeip":
        return CHANGEIP_UPDATE_URL.format(
            hostname=quote(str(config.get("hostname", "")), safe=""),
            ip=quote(ip, safe=""),
        )
    return _format_template(str(config.get("url_template") or ""), values)


def build_check_url(config: dict, password: str) -> str:
    if config.get("provider") == "changeip":
        return CHANGEIP_CHECK_URL
    template = str(config.get("check_url") or "")
    if not template:
        return ""
    values = {
        "hostname": config.get("hostname", ""),
        "username": config.get("username", ""),
        "password": password,
        "interface": config.get("interface", "") or "auto",
    }
    return _format_template(template, values)


def _curl_quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def curl_request_config(url: str, username: str = "", password: str = "") -> str:
    """Contenu passé sur stdin de curl (-K -) : l'URL et les identifiants ne sont pas dans argv."""
    lines = [f'url = "{_curl_quote(url)}"']
    if username or password:
        lines.append(f'user = "{_curl_quote(username)}:{_curl_quote(password)}"')
    return "\n".join(lines) + "\n"


def curl_args() -> list[str]:
    return ["-K", "-", "--silent", "--show-error", "--max-time", "20"]


def parse_ipv4(text: str) -> str:
    match = IPV4_RE.search(text or "")
    if not match:
        return ""
    candidate = match.group(1)
    for part in candidate.split("."):
        if not part.isdigit() or not (0 <= int(part) <= 255):
            return ""
    return candidate


def parse_update_response(provider: str, returncode: int, output: str) -> dict:
    """Analyse la réponse du fournisseur. Retourne {ok, code, ip, status, message}."""
    text = (output or "").strip()
    lowered = text.lower()
    if returncode != 0 and not text:
        return {"ok": False, "code": "network_failed", "ip": "", "status": "error", "message": "Requête DDNS impossible (réseau ou curl)."}
    if provider == "changeip":
        tokens = lowered.split()
        head = tokens[0] if tokens else ""
        if head in ("good", "nochg"):
            ip = parse_ipv4(text)
            status = "updated" if head == "good" else "unchanged"
            return {"ok": True, "code": head, "ip": ip, "status": status, "message": text}
        if head in CHANGEIP_ERRORS:
            code, message = CHANGEIP_ERRORS[head]
            return {"ok": False, "code": code, "ip": "", "status": "error", "message": message}
        if returncode != 0:
            return {"ok": False, "code": "network_failed", "ip": "", "status": "error", "message": text or "Requête DDNS impossible."}
        return {"ok": False, "code": "provider_error", "ip": "", "status": "error", "message": text or "Réponse inattendue du fournisseur."}
    # URL personnalisée : code HTTP correct et réponse non vide.
    if returncode != 0:
        return {"ok": False, "code": "network_failed", "ip": "", "status": "error", "message": text or "Requête DDNS impossible."}
    return {"ok": True, "code": "good", "ip": parse_ipv4(text), "status": "updated", "message": text or "ok"}


def compare_ips(local: str, remote: str) -> str:
    if not local or not remote:
        return "unknown"
    return "up_to_date" if local == remote else "update_needed"


# -- lecture de l'IP locale ------------------------------------------------


def local_ip(interface: str, run, which) -> tuple[str, str]:
    """Retourne (ip, erreur). Utilise ``ip`` sans shell."""
    ip_bin = which("ip") or ("/usr/sbin/ip" if Path("/usr/sbin/ip").is_file() else None)
    if ip_bin is None:
        return "", "La commande ip est introuvable (paquet iproute)."
    if interface:
        args = [ip_bin, "-4", "-o", "addr", "show", "dev", interface]
    else:
        args = [ip_bin, "-4", "route", "get", "1.1.1.1"]
    result = run(args, timeout=10)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip() or f"code {result.returncode}"
        if interface:
            return "", f"Lecture de l'interface {interface} impossible : {detail}"
        return "", f"Détection de l'IP locale impossible : {detail}"
    if interface:
        match = re.search(r"\binet\s+(\d{1,3}(?:\.\d{1,3}){3})", result.stdout or "")
    else:
        match = re.search(r"\bsrc\s+(\d{1,3}(?:\.\d{1,3}){3})", result.stdout or "")
    ip = match.group(1) if match else ""
    if not ip:
        return "", "Aucune adresse IPv4 trouvée pour cette interface."
    return ip, ""


# -- unités systemd --------------------------------------------------------


def render_ddns_service() -> str:
    return (
        "[Unit]\n"
        "Description=HostDeck — mise à jour DDNS\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart={HELPER_PATH} ddns.update\n"
        "StandardInput=null\n"
    )


def render_ddns_timer() -> str:
    return (
        "[Unit]\n"
        "Description=HostDeck — mise à jour DDNS toutes les 5 minutes\n"
        "\n"
        "[Timer]\n"
        "OnBootSec=1min\n"
        f"OnUnitActiveSec={DDNS_INTERVAL_MINUTES}min\n"
        "AccuracySec=30s\n"
        "Persistent=true\n"
        f"Unit={DDNS_SERVICE_UNIT}\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


# -- certificats -----------------------------------------------------------


def parse_not_after(text: str) -> datetime | None:
    """Analyse la sortie de ``openssl x509 -enddate -noout`` (notAfter=...)."""
    raw = (text or "").strip()
    if raw.startswith("notAfter="):
        raw = raw[len("notAfter="):].strip()
    if not raw:
        return None
    for fmt in ("%b %d %H:%M:%S %Y %Z", "%b  %d %H:%M:%S %Y %Z"):
        try:
            moment = datetime.strptime(raw, fmt)
        except ValueError:
            continue
        return moment.replace(tzinfo=timezone.utc)
    return None


def cert_expiry_info(openssl_output: str, now: datetime | None = None) -> dict:
    """Retourne {valid, expires_at, days_left, expired} à partir de la sortie openssl."""
    moment = parse_not_after(openssl_output)
    if moment is None:
        return {"valid": False, "expires_at": "", "days_left": None, "expired": False}
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    seconds = (moment - now).total_seconds()
    days = int(seconds // 86400)
    return {
        "valid": True,
        "expires_at": moment.isoformat(),
        "days_left": days,
        "expired": days < 0,
    }


def format_days_left(days: int | None) -> str:
    if days is None:
        return "—"
    if days < 0:
        return f"expiré depuis {-days} j"
    if days == 0:
        return "expire aujourd'hui"
    return f"{days} j"


def classify_certbot_failure(output: str) -> tuple[str, str]:
    """Traduit un échec certbot en cause probable (code, message)."""
    lowered = (output or "").lower()
    dns_markers = (
        "dns problem",
        "nxdomain",
        "servfail",
        "dnserr",
        "no valid a record",
        "no valid ipv4",
        "caa record",
        "dnssec",
    )
    port_markers = (
        "timeout during connect",
        "connection refused",
        "connection reset",
        "failed to connect",
        "unauthorized",
        "invalid response",
        "some challenges have failed",
        "403",
    )
    if any(marker in lowered for marker in dns_markers):
        return (
            "dns_failed",
            "Cause probable : DNS ou DNSSEC. Vérifie que le domaine pointe vers l'IP publique de cette machine (enregistrement A/AAAA, DDNS) et que DNSSEC est correctement configuré.",
        )
    if any(marker in lowered for marker in port_markers):
        return (
            "port80_blocked",
            "Cause probable : le port 80 est bloqué ou redirigé. Let's Encrypt doit joindre http://<domaine>/.well-known/acme-challenge/ depuis Internet (pare-feu, box/routeur, redirection de port 80).",
        )
    return ("certbot_failed", "Consulte le détail ci-dessus.")


def le_live_paths(name: str) -> tuple[str, str]:
    base = f"{LE_LIVE_DIR}/hostdeck-{name}"
    return f"{base}/fullchain.pem", f"{base}/privkey.pem"


# -- lecture pour l'interface ----------------------------------------------


def collect_access(paths: Paths, runner) -> dict:
    """Interroge l'assistant pour la page Accès et domaines. Ne lève jamais."""
    warnings: list[str] = []
    ddns_result = runner.call("ddns.list")
    if ddns_result.ok:
        ddns = ddns_result.data
    else:
        ddns = {"configured": False, "config": None, "has_secret": False,
                "unit_installed": False, "timer_installed": False,
                "certbot_installed": False}
        warnings.append("ddns_list_failed")
    cert_result = runner.call("cert.list")
    if cert_result.ok:
        cert_data = cert_result.data
    else:
        cert_data = {"sites": [], "certbot_installed": False, "openssl_available": False}
        warnings.append("cert_list_failed")
    status_result = runner.call("systemd.status", {"units": list(ACCESS_UNITS)})
    if status_result.ok:
        systemd_available = bool(status_result.data.get("systemd"))
        units = status_result.data.get("units", {})
    else:
        systemd_available = False
        units = {}
        warnings.append("systemd_status_failed")
    return {
        "ddns": ddns,
        "ddns_configured": bool(ddns.get("configured")),
        "sites": cert_data.get("sites", []),
        "certbot_installed": bool(cert_data.get("certbot_installed")),
        "openssl_available": bool(cert_data.get("openssl_available")),
        "systemd": systemd_available,
        "units": units,
        "warnings": warnings,
    }


def demo_access(paths=None) -> dict:
    from hostdeck.engine.demo import DEMO_WARNING

    sites = [
        {
            "name": "blog",
            "domains": ["blog.example.org"],
            "server": "apache",
            "cert": "letsencrypt",
            "has_cert": True,
            "valid": True,
            "expires_at": "2027-03-04T12:00:00+00:00",
            "days_left": 70,
            "expired": False,
            "renew_due": False,
            "live_exists": True,
        },
        {
            "name": "boutique",
            "domains": ["boutique.example.org"],
            "server": "nginx",
            "cert": "selfsigned",
            "has_cert": True,
            "valid": True,
            "expires_at": "2029-03-28T12:00:00+00:00",
            "days_left": 824,
            "expired": False,
            "renew_due": False,
            "live_exists": False,
        },
    ]
    return {
        "ddns": {
            "configured": True,
            "config": {
                "provider": "changeip",
                "hostname": "maison.changeip.net",
                "username": "nexgen@example.org",
                "interface": "enp3s0",
                "url_template": "",
                "check_url": "",
            },
            "has_secret": True,
            "unit_installed": True,
            "timer_installed": True,
            "certbot_installed": True,
        },
        "ddns_configured": True,
        "sites": sites,
        "certbot_installed": True,
        "openssl_available": True,
        "systemd": True,
        "units": {
            DDNS_TIMER_UNIT: {"installed": True, "active": "active", "enabled": "enabled", "load": "loaded"},
            DDNS_SERVICE_UNIT: {"installed": True, "active": "inactive", "enabled": "static", "load": "loaded"},
            CERT_RENEW_TIMER: {"installed": True, "active": "active", "enabled": "enabled", "load": "loaded"},
            CERT_RENEW_SERVICE: {"installed": True, "active": "inactive", "enabled": "static", "load": "loaded"},
        },
        "warnings": [DEMO_WARNING],
    }


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def add_days(moment: datetime, days: int) -> datetime:
    return moment + timedelta(days=days)
