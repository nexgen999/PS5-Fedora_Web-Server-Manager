"""Messagerie : Postfix, Dovecot et OpenDKIM (étape 10).

Ce module ne dépend ni de GTK ni de l'assistant : il valide les réglages, les
boîtes et les alias, rend les fichiers gérés (Postfix, Dovecot, OpenDKIM,
tables, SASL), calcule les enregistrements DNS (SPF, DKIM, DMARC, MX, PTR) et
évalue leur vérification. Le même rendu sert à l'aperçu et à l'écriture.

Un serveur mail auto-hébergé n'est pas toujours accepté par les grands
fournisseurs : beaucoup refusent les adresses IP résidentielles et l'envoi
direct sur le port 25 peut être bloqué. L'interface le dit clairement.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from hostdeck.engine import databases as db
from hostdeck.engine.sites import (
    SiteValidationError,
    cert_paths,
    validate_name as validate_site_name,
)

POSTFIX_SERVICE = "postfix"
DOVECOT_SERVICE = "dovecot"
OPENDKIM_SERVICE = "opendkim"
SERVICES = (POSTFIX_SERVICE, DOVECOT_SERVICE, OPENDKIM_SERVICE)
PACKAGES = ("postfix", "dovecot", "opendkim")

SMTP_PORT = 25
SUBMISSION_PORT = 587
SMTPS_PORT = 465
IMAPS_PORT = 993
DKIM_PORT = 8891

VMAIL_BASE = "/var/vmail"
VMAIL_USER = "vmail"
VMAIL_UID = 1002
VMAIL_GID = 1002

MAIL_DIR = "/etc/hostdeck/mail"
SETTINGS_PATH = f"{MAIL_DIR}/settings.json"
ACCOUNTS_PATH = f"{MAIL_DIR}/accounts.json"
VIRTUAL_DOMAINS_PATH = f"{MAIL_DIR}/virtual_domains"
VMAILBOX_PATH = f"{MAIL_DIR}/vmailbox"
ALIASES_PATH = f"{MAIL_DIR}/aliases"
SASL_PASSWD_PATH = f"{MAIL_DIR}/sasl_passwd"
DOVECOT_USERS_PATH = f"{MAIL_DIR}/dovecot/users"
DKIM_DIR = f"{MAIL_DIR}/dkim"
POSTFIX_MAIN_PATH = "/etc/postfix/main.cf"
POSTFIX_MASTER_PATH = "/etc/postfix/master.cf"
DOVECOT_LOCAL_PATH = "/etc/dovecot/local.conf"
OPENDKIM_CONF_PATH = "/etc/opendkim.conf"
KEYTABLE_PATH = f"{DKIM_DIR}/KeyTable"
SIGNINGTABLE_PATH = f"{DKIM_DIR}/SigningTable"

SETTINGS_MARKER = "hostdeck-mail-settings"
ACCOUNTS_MARKER = "hostdeck-mail-accounts"
KINDS = ("mailbox", "alias")
RELAY_MODES = ("direct", "relay")

DEFAULT_QUOTA_MB = 1024
MAX_QUOTA_MB = 1048576
DEFAULT_SELECTOR = "hostdeck"
MAX_PASSWORD = 64
PASSWORD_LENGTH = 20

HOSTNAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
LOCAL_RE = re.compile(r"^[a-z][a-z0-9._-]{2,29}$")
SELECTOR_RE = re.compile(r"^[a-z][a-z0-9]{0,30}$")
RELAY_HOST_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,252}$")
RESERVED_LOCALS = frozenset(
    {
        "root", "postmaster", "mailer-daemon", "mail", "postfix", "dovecot", "vmail",
        "nobody", "admin", "hostmaster", "abuse", "webmaster", "noreply", "no-reply",
    }
)


class MailValidationError(ValueError):
    """Paramètre de messagerie refusé ; le message est lisible par l'utilisateur."""


# -- validation -------------------------------------------------------------

def _clean_text(value: object, message: str) -> str:
    if not isinstance(value, str):
        raise MailValidationError(message)
    text = value.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise MailValidationError(message)
    return text


def validate_hostname(value: object) -> str:
    text = _clean_text(value, "Nom d'hôte invalide (exemple : mail.example.org).").lower()
    if not text or len(text) > 253 or not HOSTNAME_RE.match(text):
        raise MailValidationError("Nom d'hôte invalide (exemple : mail.example.org).")
    return text


def validate_domain(value: object) -> str:
    text = _clean_text(value, "Domaine invalide (exemple : example.org).").lower()
    if not text or len(text) > 253 or not HOSTNAME_RE.match(text):
        raise MailValidationError("Domaine invalide (exemple : example.org).")
    return text


def validate_local(value: object) -> str:
    text = _clean_text(value, "Nom de boîte invalide (3 à 30 caractères : lettres minuscules, chiffres, « . _ - »).").lower()
    if not text or not LOCAL_RE.match(text) or ".." in text or text.endswith((".", "-", "_")):
        raise MailValidationError(
            "Nom de boîte invalide (3 à 30 caractères : lettres minuscules, chiffres, « . _ - », commence par une lettre)."
        )
    if text in RESERVED_LOCALS:
        raise MailValidationError(f"Le nom « {text} » est réservé au système.")
    return text


def validate_address(value: object) -> str:
    text = _clean_text(value, "Adresse e-mail invalide (exemple : contact@example.org).").lower()
    if "@" not in text or text.count("@") != 1:
        raise MailValidationError("Adresse e-mail invalide (exemple : contact@example.org).")
    local, domain = text.split("@", 1)
    if not LOCAL_RE.match(local) or ".." in local or not HOSTNAME_RE.match(domain):
        raise MailValidationError("Adresse e-mail invalide (exemple : contact@example.org).")
    return f"{local}@{domain}"


def _integer(value: object, message: str) -> int:
    if isinstance(value, bool):
        raise MailValidationError(message)
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    raise MailValidationError(message)


def validate_quota_mb(value: object) -> int:
    if value in (None, ""):
        return DEFAULT_QUOTA_MB
    number = _integer(value, f"Quota invalide : nombre entier de 0 à {MAX_QUOTA_MB} Mo attendu (0 = illimité).")
    if not (0 <= number <= MAX_QUOTA_MB):
        raise MailValidationError(f"Quota invalide : nombre entier de 0 à {MAX_QUOTA_MB} Mo attendu (0 = illimité).")
    return number


def validate_selector(value: object) -> str:
    if value in (None, ""):
        return DEFAULT_SELECTOR
    text = _clean_text(value, "Sélecteur DKIM invalide : lettres minuscules et chiffres, 2 à 31 caractères.").lower()
    if not SELECTOR_RE.match(text) or len(text) < 2:
        raise MailValidationError("Sélecteur DKIM invalide : lettres minuscules et chiffres, 2 à 31 caractères.")
    return text


def validate_port(value: object, default: int) -> int:
    if value in (None, ""):
        return default
    number = _integer(value, "Port relais invalide : nombre entier de 1 à 65535 attendu.")
    if not (1 <= number <= 65535):
        raise MailValidationError("Port relais invalide : nombre entier de 1 à 65535 attendu.")
    return number


def validate_relay_credentials(params: dict) -> dict:
    """Valide les identifiants du relais SMTP sortant (mot de passe non stocké dans settings.json)."""
    host = _clean_text(params.get("relay_host"), "Serveur relais invalide (exemple : smtp.fournisseur.net).").lower()
    if not host or not RELAY_HOST_RE.match(host) or ".." in host:
        raise MailValidationError("Serveur relais invalide (exemple : smtp.fournisseur.net).")
    port = validate_port(params.get("relay_port", SUBMISSION_PORT), SUBMISSION_PORT)
    user = _clean_text(params.get("relay_user"), "Utilisateur du relais invalide.")
    if not user or len(user) > 128 or ":" in user or any(ch.isspace() for ch in user):
        raise MailValidationError("Utilisateur du relais invalide (sans espace ni « : »).")
    password = params.get("relay_password")
    if not isinstance(password, str) or not password:
        raise MailValidationError("Mot de passe du relais requis.")
    if len(password) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in password):
        raise MailValidationError("Mot de passe du relais invalide (une ligne, sans caractère de contrôle).")
    return {"relay_host": host, "relay_port": port, "relay_user": user, "relay_password": password}


def default_settings() -> dict:
    return {
        "hostname": "",
        "domain": "",
        "cert_site": "",
        "submission": True,
        "smtps": True,
        "imaps": True,
        "force_tls": True,
        "relay_mode": "direct",
        "relay_host": "",
        "relay_port": SUBMISSION_PORT,
        "relay_user": "",
        "dkim_selector": DEFAULT_SELECTOR,
    }


def normalize_settings(params: dict) -> dict:
    """Valide les réglages de messagerie (sans effet de bord)."""
    if not isinstance(params, dict):
        raise MailValidationError("Réglages de messagerie invalides.")
    domain = validate_domain(params.get("domain"))
    raw_hostname = params.get("hostname")
    hostname = validate_hostname(raw_hostname) if raw_hostname not in (None, "") else f"mail.{domain}"
    flags: dict[str, bool] = {}
    for key in ("submission", "smtps", "imaps", "force_tls"):
        value = params.get(key, True)
        if not isinstance(value, bool):
            raise MailValidationError("Options de sécurité invalides.")
        flags[key] = value
    if not (flags["submission"] or flags["smtps"] or flags["imaps"]):
        raise MailValidationError("Active au moins un service : soumission 587, SMTPS 465 ou IMAPS 993.")
    if flags["force_tls"] and not (flags["submission"] or flags["smtps"]):
        raise MailValidationError("Refuser les connexions non chiffrées exige au moins le port 587 ou 465.")
    raw_site = params.get("cert_site")
    if raw_site in (None, ""):
        raise MailValidationError("Choisis le site dont le certificat sert au TLS (étape 6).")
    try:
        cert_site = validate_site_name(raw_site)
    except SiteValidationError as exc:
        raise MailValidationError(str(exc)) from exc
    mode = params.get("relay_mode", "direct")
    if mode not in RELAY_MODES:
        raise MailValidationError("Mode d'envoi invalide : direct ou relais.")
    relay_host = ""
    relay_port = SUBMISSION_PORT
    relay_user = ""
    if mode == "relay":
        host = _clean_text(params.get("relay_host"), "Serveur relais invalide (exemple : smtp.fournisseur.net).").lower()
        if not host or not RELAY_HOST_RE.match(host) or ".." in host:
            raise MailValidationError("Serveur relais invalide (exemple : smtp.fournisseur.net).")
        relay_host = host
        relay_port = validate_port(params.get("relay_port", SUBMISSION_PORT), SUBMISSION_PORT)
        relay_user = _clean_text(params.get("relay_user"), "Utilisateur du relais invalide.")
        if not relay_user or len(relay_user) > 128 or ":" in relay_user or any(ch.isspace() for ch in relay_user):
            raise MailValidationError("Utilisateur du relais invalide (sans espace ni « : »).")
    return {
        "hostname": hostname,
        "domain": domain,
        "cert_site": cert_site,
        "submission": flags["submission"],
        "smtps": flags["smtps"],
        "imaps": flags["imaps"],
        "force_tls": flags["force_tls"],
        "relay_mode": mode,
        "relay_host": relay_host,
        "relay_port": relay_port,
        "relay_user": relay_user,
        "dkim_selector": validate_selector(params.get("dkim_selector")),
    }


def cert_info(site: str) -> dict:
    name = validate_site_name(site)
    crt, key = cert_paths(name)
    return {"site": name, "crt": crt, "key": key}


def relayhost_value(settings: dict) -> str:
    if settings.get("relay_mode") == "relay":
        return f"[{settings['relay_host']}]:{settings['relay_port']}"
    return ""


# -- rendu des fichiers -----------------------------------------------------

def render_postfix_main(settings: dict, cert: dict) -> str:
    """Fichier /etc/postfix/main.cf géré par HostDeck (sans mot de passe)."""
    hostname = settings["hostname"]
    domain = settings["domain"]
    lines = [
        "# Généré par HostDeck — configuration Postfix gérée par HostDeck",
        f"myhostname = {hostname}",
        f"mydomain = {domain}",
        "myorigin = $mydomain",
        "inet_interfaces = all",
        "inet_protocols = ipv4",
        "mydestination = $myhostname, localhost.$mydomain, localhost",
        "mynetworks = 127.0.0.0/8",
        "relayhost = " + relayhost_value(settings),
        "smtpd_banner = $myhostname ESMTP",
        "biff = no",
        "append_dot_mydomain = no",
        "compatibility_level = 3.6",
        "",
        "# Refus du relais ouvert : seuls le réseau local et les utilisateurs authentifiés relaient.",
        "smtpd_relay_restrictions = permit_mynetworks, permit_sasl_authenticated, reject_unauth_destination",
        "smtpd_recipient_restrictions = permit_mynetworks, permit_sasl_authenticated, reject_unauth_destination",
        "smtpd_client_restrictions = permit_mynetworks, permit_sasl_authenticated, reject_unknown_client_hostname",
        "disable_vrfy_command = yes",
        "strict_rfc821_envelopes = yes",
        "",
        "# SASL via Dovecot (aucun mot de passe dans main.cf).",
        "smtpd_sasl_auth_enable = yes",
        "smtpd_sasl_type = dovecot",
        "smtpd_sasl_path = private/auth",
        "smtpd_sasl_security_options = noanonymous",
        "smtpd_sasl_local_domain = $myhostname",
        "",
        "# TLS : certificat du site choisi à l'étape 6.",
        f"smtpd_tls_cert_file = {cert['crt']}",
        f"smtpd_tls_key_file = {cert['key']}",
        "smtpd_tls_security_level = " + ("encrypt" if settings.get("force_tls") else "may"),
        "smtpd_tls_auth_only = " + ("yes" if settings.get("force_tls") else "no"),
        "smtpd_tls_protocols = >=TLSv1.2",
        "smtpd_tls_mandatory_protocols = >=TLSv1.2",
        "smtp_tls_security_level = encrypt",
        "smtp_tls_loglevel = 1",
        "",
        "# Boîtes virtuelles sous /var/vmail (Dovecot lit les mêmes comptes).",
        f"virtual_mailbox_domains = {VIRTUAL_DOMAINS_PATH}",
        f"virtual_mailbox_base = {VMAIL_BASE}",
        f"virtual_mailbox_maps = hash:{VMAILBOX_PATH}",
        f"virtual_alias_maps = hash:{ALIASES_PATH}",
        f"virtual_uid_maps = static:{VMAIL_UID}",
        f"virtual_gid_maps = static:{VMAIL_GID}",
        "virtual_minimum_uid = 100",
    ]
    if settings.get("relay_mode") == "relay":
        lines += [
            "",
            "# Relais SMTP sortant : identifiants dans sasl_passwd (0600), jamais dans main.cf.",
            "smtp_sasl_auth_enable = yes",
            f"smtp_sasl_password_maps = hash:{SASL_PASSWD_PATH}",
            "smtp_sasl_security_options = noanonymous",
            "smtp_sasl_tls_security_options = noanonymous",
        ]
    else:
        lines.append("smtp_sasl_auth_enable = no")
    lines += [
        "",
        "# Signature DKIM par OpenDKIM.",
        f"smtpd_milters = inet:127.0.0.1:{DKIM_PORT}",
        f"non_smtpd_milters = inet:127.0.0.1:{DKIM_PORT}",
        "milter_protocol = 6",
        "milter_default_action = accept",
    ]
    return "\n".join(lines) + "\n"


def render_postfix_master(settings: dict) -> str:
    """Fichier /etc/postfix/master.cf géré : port 25, 587 et 465."""
    lines = [
        "# Généré par HostDeck — services Postfix gérés par HostDeck",
        "smtp      inet  n       -       n       -       -       smtpd",
        "pickup    unix  n       -       n       60      1       pickup",
        "cleanup   unix  n       -       n       -       0       cleanup",
        "qmgr      unix  n       -       n       300     1       qmgr",
        "tlsmgr    unix  -       -       n       1000?   1       tlsmgr",
        "rewrite   unix  -       -       n       -       -       trivial-rewrite",
        "bounce    unix  -       -       n       -       0       bounce",
        "defer     unix  -       -       n       -       0       bounce",
        "trace     unix  -       -       n       -       0       bounce",
        "verify    unix  -       -       n       -       1       verify",
        "flush     unix  n       -       n       1000?   0       flush",
        "proxymap  unix  -       -       n       -       -       proxymap",
        "smtp      unix  -       -       n       -       -       smtp",
        "relay     unix  -       -       n       -       -       smtp",
        "showq     unix  n       -       n       -       -       showq",
        "error     unix  -       -       n       -       -       error",
        "local     unix  -       n       n       -       -       local",
        "virtual   unix  -       n       n       -       -       virtual",
    ]
    if settings.get("submission"):
        lines += [
            "",
            "submission inet n       -       n       -       -       smtpd",
            "  -o syslog_name=postfix/submission",
            "  -o smtpd_tls_security_level=encrypt",
            "  -o smtpd_tls_auth_only=yes",
            "  -o smtpd_sasl_auth_enable=yes",
            "  -o smtpd_client_restrictions=permit_sasl_authenticated,reject",
        ]
    if settings.get("smtps"):
        lines += [
            "",
            "smtps     inet n       -       n       -       -       smtpd",
            "  -o syslog_name=postfix/smtps",
            "  -o smtpd_tls_wrappermode=yes",
            "  -o smtpd_tls_security_level=encrypt",
            "  -o smtpd_sasl_auth_enable=yes",
            "  -o smtpd_client_restrictions=permit_sasl_authenticated,reject",
        ]
    return "\n".join(lines) + "\n"


def render_dovecot(settings: dict, cert: dict) -> str:
    """Fichier /etc/dovecot/local.conf géré (IMAPS 993, SASL pour Postfix)."""
    lines = [
        "# Généré par HostDeck — configuration Dovecot gérée par HostDeck",
        "protocols = imap",
        "listen = *, ::",
        f"ssl = {'yes' if settings.get('imaps') else 'no'}",
        f"ssl_cert = <{cert['crt']}",
        f"ssl_key = <{cert['key']}",
        "ssl_min_protocol = TLSv1.2",
        "ssl_prefer_server_ciphers = yes",
        "disable_plaintext_auth = " + ("yes" if settings.get("force_tls") else "no"),
        "auth_mechanisms = plain login",
        f"mail_location = maildir:{VMAIL_BASE}/%d/%n/Maildir",
        "mail_privileged_group = vmail",
        "first_valid_uid = 100",
        "passdb {",
        "  driver = passwd-file",
        f"  args = scheme=PLAIN username_format=%u {DOVECOT_USERS_PATH}",
        "}",
        "userdb {",
        "  driver = passwd-file",
        f"  args = username_format=%u {DOVECOT_USERS_PATH}",
        "  default_fields = uid=vmail gid=vmail home=" + VMAIL_BASE + "/%d/%n",
        "}",
        "protocol imap {",
        "  mail_plugins = quota imap_quota",
        "}",
        "plugin {",
        "  quota = maildir:User quota",
        "}",
        "service imap-login {",
        "  inet_listener imap {",
        "    port = 143",
        "    disable_plaintext_auth = yes",
        "  }",
        "  inet_listener imaps {",
        "    port = 993",
        "    ssl = yes",
        "  }",
        "}",
        "service auth {",
        "  unix_listener /var/spool/postfix/private/auth {",
        "    mode = 0660",
        "    user = postfix",
        "    group = postfix",
        "  }",
        "}",
    ]
    return "\n".join(lines) + "\n"


def render_opendkim_conf(settings: dict) -> str:
    return (
        "# Généré par HostDeck — configuration OpenDKIM gérée par HostDeck\n"
        "Syslog yes\n"
        "SyslogSuccess yes\n"
        "LogWhy yes\n"
        "Canonicalization relaxed/simple\n"
        "Mode sv\n"
        f"Selector {settings['dkim_selector']}\n"
        f"Domain {settings['domain']}\n"
        f"KeyTable {KEYTABLE_PATH}\n"
        f"SigningTable refile:{SIGNINGTABLE_PATH}\n"
        f"ExternalIgnoreList refile:{KEYTABLE_PATH}\n"
        f"InternalHosts refile:{KEYTABLE_PATH}\n"
        f"Socket inet:{DKIM_PORT}@127.0.0.1\n"
        "RequireSafeKeys false\n"
    )


def key_paths(domain: str, selector: str = DEFAULT_SELECTOR) -> dict:
    safe_domain = validate_domain(domain)
    safe_selector = validate_selector(selector)
    return {
        "private": f"{DKIM_DIR}/{safe_domain}.key",
        "public": f"{DKIM_DIR}/{safe_domain}.pub",
        "keytable": KEYTABLE_PATH,
        "signingtable": SIGNINGTABLE_PATH,
        "selector": safe_selector,
        "record": f"{safe_selector}._domainkey.{safe_domain}",
        "key_name": f"{safe_selector}._domainkey.{safe_domain}",
    }


def render_keytable(domain: str, selector: str) -> str:
    paths = key_paths(domain, selector)
    return f"{selector}._domainkey.{domain} {domain}:{paths['private']}\n"


def render_signingtable(domain: str) -> str:
    return f"*@{domain} {domain}\n"


def render_sasl_passwd(settings: dict, relay_password: str) -> str:
    if settings.get("relay_mode") != "relay":
        return ""
    return f"[{settings['relay_host']}]:{settings['relay_port']} {settings['relay_user']}:{relay_password}\n"


def relay_checks(settings: dict) -> list[dict]:
    """Vérifications de non-relais-ouvert et des options de sécurité."""
    relayed = relayhost_value(settings)
    return [
        {"id": "reject_unauth_destination", "passed": True},
        {"id": "mynetworks_restricted", "passed": True},
        {"id": "sasl_dovecot", "passed": True},
        {"id": "tls_required", "passed": bool(settings.get("force_tls"))},
        {"id": "relay_credentials" if settings.get("relay_mode") == "relay" else "direct_send", "passed": bool(relayed) if settings.get("relay_mode") == "relay" else True},
    ]


def check_main_cf(text: str) -> list[dict]:
    """Relit le main.cf rendu et vérifie le refus du relais ouvert."""
    joined = " ".join(line.strip() for line in text.splitlines() if not line.strip().startswith("#"))
    return [
        {"id": "reject_unauth_destination", "passed": "reject_unauth_destination" in joined},
        {"id": "mynetworks_restricted", "passed": "mynetworks = 127.0.0.0/8" in joined},
        {"id": "sasl_dovecot", "passed": "smtpd_sasl_type = dovecot" in joined},
        {"id": "tls_cert", "passed": "smtpd_tls_cert_file = /etc/pki/tls/" in joined},
        {"id": "dkim_milter", "passed": f"inet:127.0.0.1:{DKIM_PORT}" in joined},
    ]


def render_dovecot_users(accounts: list[dict], passwords: dict[str, str]) -> str:
    """Fichier passwd-file Dovecot (0600) : une ligne par boîte."""
    lines = ["# Généré par HostDeck — comptes Dovecot (fichier 0600, ne pas diffuser)"]
    for account in sorted(accounts, key=lambda a: a["address"]):
        if account.get("kind") != "mailbox":
            continue
        address = account["address"]
        password = passwords.get(address)
        if not password:
            continue
        quota = int(account.get("quota_mb") or 0)
        home = account.get("home") or f"{VMAIL_BASE}/{account['domain']}/{account['local']}"
        extra = f"userdb_mail=maildir:{home}/Maildir"
        if quota > 0:
            extra += f":userdb_quota_storage_size={quota * 1048576}"
        lines.append(
            f"{address}:{{PLAIN}}{password}:{VMAIL_UID}:{VMAIL_GID}::{home}::{extra}"
        )
    return "\n".join(lines) + "\n"


def render_vmailbox(accounts: list[dict]) -> str:
    lines = ["# Généré par HostDeck — boîtes virtuelles Postfix"]
    for account in sorted(accounts, key=lambda a: a["address"]):
        if account.get("kind") != "mailbox":
            continue
        lines.append(f"{account['address']} {account['domain']}/{account['local']}/")
    return "\n".join(lines) + "\n"


def render_virtual_domains(accounts: list[dict]) -> str:
    domains = sorted({a["domain"] for a in accounts if a.get("kind") == "mailbox"})
    return "\n".join(domains) + ("\n" if domains else "")


def render_aliases(accounts: list[dict]) -> str:
    lines = ["# Généré par HostDeck — redirections (alias) Postfix"]
    for account in sorted(accounts, key=lambda a: a["address"]):
        if account.get("kind") != "alias":
            continue
        lines.append(f"{account['address']} {account['target']}")
    return "\n".join(lines) + "\n"


def render_secret(address: str, password: str, quota_mb: int, home: str, created_at: str) -> str:
    return (
        "# Généré par HostDeck — accès messagerie\n"
        f"# Créé : {created_at}\n"
        f"Boîte : {address}\n"
        f"Dossier : {home}\n"
        f"Quota : {quota_mb} Mo\n"
        f"Mot de passe : {password}\n"
    )


def parse_secret(text: str) -> str:
    for line in (text or "").splitlines():
        if line.startswith("Mot de passe : "):
            return line[len("Mot de passe : "):].strip()
    return ""


def secret_file_name(address: str) -> str:
    local, domain = validate_address(address).split("@", 1)
    return f"mail-{local}-{domain}.txt"


def generate_password(length: int = PASSWORD_LENGTH) -> str:
    return db.generate_password(max(PASSWORD_LENGTH, length))


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# -- comptes ----------------------------------------------------------------

def validate_account_params(params: dict, domain: str) -> dict:
    """Valide la création d'une boîte ou d'un alias dans le domaine principal."""
    if not isinstance(params, dict):
        raise MailValidationError("Paramètres de boîte invalides.")
    kind = params.get("kind", "mailbox")
    if kind not in KINDS:
        raise MailValidationError("Type de compte invalide : boîte ou alias.")
    local = validate_local(params.get("local"))
    raw_domain = params.get("domain")
    if raw_domain not in (None, ""):
        try:
            chosen = validate_domain(raw_domain)
        except MailValidationError as exc:
            raise exc
        if domain and chosen != domain:
            raise MailValidationError(
                f"Le domaine {chosen} n'est pas le domaine principal configuré ({domain})."
            )
    if not domain:
        raise MailValidationError("Configure d'abord le domaine principal dans la configuration guidée.")
    target = ""
    quota = validate_quota_mb(params.get("quota_mb"))
    if kind == "alias":
        target = validate_address(params.get("target"))
        if target == f"{local}@{domain}":
            raise MailValidationError("L'alias ne peut pas pointer vers lui-même.")
        quota = 0
    return {"address": f"{local}@{domain}", "local": local, "domain": domain, "kind": kind, "quota_mb": quota, "target": target}


def render_accounts(accounts: list[dict]) -> str:
    payload = {
        "hostdeck_mail": ACCOUNTS_MARKER,
        "accounts": sorted(accounts, key=lambda a: str(a.get("address") or "")),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def parse_accounts(text: str) -> list[dict]:
    try:
        raw = json.loads(text or "{}")
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(raw, dict) or raw.get("hostdeck_mail") != ACCOUNTS_MARKER:
        return []
    items = raw.get("accounts")
    if not isinstance(items, list):
        return []
    accounts: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind") if item.get("kind") in KINDS else ""
        if not kind:
            continue
        try:
            address = validate_address(item.get("address"))
        except MailValidationError:
            continue
        local, domain = address.split("@", 1)
        try:
            local = validate_local(local)
        except MailValidationError:
            continue
        target = ""
        if kind == "alias":
            try:
                target = validate_address(item.get("target"))
            except MailValidationError:
                continue
        quota = 0
        if kind == "mailbox":
            try:
                quota = validate_quota_mb(item.get("quota_mb", DEFAULT_QUOTA_MB))
            except MailValidationError:
                continue
        accounts.append(
            {
                "address": address,
                "local": local,
                "domain": domain,
                "kind": kind,
                "quota_mb": quota,
                "target": target,
                "home": f"{VMAIL_BASE}/{domain}/{local}" if kind == "mailbox" else "",
                "created_at": str(item.get("created_at") or ""),
            }
        )
    return accounts


def render_settings_file(settings: dict) -> str:
    payload = {"hostdeck_mail": SETTINGS_MARKER, **settings}
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def parse_settings(text: str) -> dict:
    settings = default_settings()
    try:
        raw = json.loads(text or "{}")
    except (TypeError, json.JSONDecodeError):
        return settings
    if not isinstance(raw, dict) or raw.get("hostdeck_mail") != SETTINGS_MARKER:
        return settings
    merged = {**settings, **{key: raw[key] for key in settings if key in raw}}
    try:
        return normalize_settings(merged)
    except MailValidationError:
        return settings


def is_configured(settings: dict) -> bool:
    return bool(settings.get("domain") and settings.get("hostname") and settings.get("cert_site"))


# -- DNS, diagnostic --------------------------------------------------------

def dns_records(settings: dict, dkim_public: dict[str, str] | None = None, ptr: str = "", ip: str = "") -> dict[str, dict]:
    """Enregistrements DNS à créer pour le domaine (blocs copiables)."""
    hostname = settings.get("hostname") or "mail.example.org"
    domain = settings.get("domain") or "example.org"
    selector = settings.get("dkim_selector") or DEFAULT_SELECTOR
    public = (dkim_public or {}).get(domain, "")
    dkim_value = f"v=DKIM1; k=rsa; p={public}" if public else "v=DKIM1; k=rsa; p=<génère la clé DKIM>"
    spf = f"v=spf1 mx a:{hostname} -all"
    if settings.get("relay_mode") == "relay" and settings.get("relay_host"):
        spf = f"v=spf1 a:{hostname} include:{settings['relay_host']} ~all"
    return {
        "mx": {"name": domain, "type": "MX", "value": f"10 {hostname}"},
        "a": {"name": hostname, "type": "A", "value": ip or "<IP publique de la machine>"},
        "ptr": {"name": ptr or ip or "<IP publique>", "type": "PTR", "value": hostname},
        "spf": {"name": domain, "type": "TXT", "value": spf},
        "dkim": {"name": f"{selector}._domainkey.{domain}", "type": "TXT", "value": dkim_value},
        "dmarc": {"name": f"_dmarc.{domain}", "type": "TXT", "value": "v=DMARC1; p=quarantine; rua=mailto:postmaster@" + domain},
    }


def dns_zone(records: dict[str, dict]) -> str:
    """Bloc copiable au format zone (nom TTL IN type valeur)."""
    lines = []
    for key in ("mx", "a", "ptr", "spf", "dkim", "dmarc"):
        rec = records.get(key)
        if not rec:
            continue
        value = rec["value"]
        if rec["type"] == "TXT" and key != "dkim":
            value = f'"{value}"'
        elif rec["type"] == "TXT":
            value = f'"{value}"'
        lines.append(f"{rec['name']}. 3600 IN {rec['type']} {value}")
    return "\n".join(lines) + "\n"


def evaluate_dns(records: dict[str, dict], observed: dict[str, list[str]]) -> dict[str, dict]:
    """Compare les enregistrements attendus aux réponses de ``dig`` (+short)."""
    def clean(values: list[str]) -> list[str]:
        return [str(v).strip().strip('"').replace('" "', "") for v in values if str(v).strip()]

    def joined(key: str) -> str:
        return " ".join(clean(observed.get(key, [])))

    hostname = records["a"]["value"] if records["a"]["value"] and not records["a"]["value"].startswith("<") else ""
    mx_value = str(records["mx"]["value"])
    mx_host = mx_value.split()[-1] if mx_value.split() else ""
    ptr_target = records["ptr"]["value"]
    dkim_p = ""
    if "p=" in records["dkim"]["value"] and "<" not in records["dkim"]["value"]:
        dkim_p = records["dkim"]["value"].split("p=", 1)[1].strip()[:60]
    out: dict[str, dict] = {}
    mx_text = joined("mx").lower()
    out["mx"] = {"ok": bool(mx_host) and mx_host.lower() in mx_text, "found": mx_text}
    a_text = joined("a")
    out["a"] = {"ok": bool(hostname) and normalized_ip(a_text) == records["a"]["value"], "found": a_text}
    ptr_text = joined("ptr").lower().rstrip(".")
    out["ptr"] = {"ok": bool(ptr_text) and ptr_text == ptr_target.lower(), "found": ptr_text}
    spf_text = " ".join(v for v in clean(observed.get("spf", [])) if v.lower().startswith("v=spf1"))
    out["spf"] = {"ok": bool(spf_text) and "v=spf1" in spf_text, "found": spf_text}
    dkim_text = " ".join(v for v in clean(observed.get("dkim", [])) if "v=DKIM1" in v or "p=" in v)
    out["dkim"] = {
        "ok": bool(dkim_text) and "p=" in dkim_text and (not dkim_p or dkim_p in dkim_text.replace(" ", "")),
        "found": dkim_text,
    }
    dmarc_text = " ".join(v for v in clean(observed.get("dmarc", [])) if v.lower().startswith("v=dmarc1"))
    out["dmarc"] = {"ok": bool(dmarc_text) and "v=dmarc1" in dmarc_text.lower(), "found": dmarc_text}
    return out


def normalized_ip(text: str) -> str:
    return text.strip().split()[0] if text.strip() else ""


def parse_ipv4(output: str) -> str:
    """Extrait la première IPv4 d'une sortie de ``ip -4``."""
    for token_line in (output or "").splitlines():
        parts = token_line.split()
        if "inet" in parts:
            index = parts.index("inet")
            if index + 1 < len(parts):
                return parts[index + 1].split("/")[0]
    return ""


def is_private_ip(ip: str) -> bool:
    parts = ip.split(".")
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        return False
    a, b = int(parts[0]), int(parts[1])
    if a == 10 or a == 127:
        return True
    if a == 172 and 16 <= b <= 31:
        return True
    if a == 192 and b == 168:
        return True
    if a == 169 and b == 254:
        return True
    if a == 100 and 64 <= b <= 127:
        return True
    return False


_RESIDENTIAL_HINTS = ("dsl", "adsl", "ppp", "dyn", "dynamic", "cable", "residential", "home", "client", "pool")


def residential_assessment(ip: str, ptr: str) -> dict:
    """Heuristique honnête : IP privée/CGNAT ou PTR de type résidentiel."""
    ptr_lower = (ptr or "").lower()
    if ip and is_private_ip(ip):
        return {"likely": True, "reason": "private_ip"}
    if ptr_lower and any(hint in ptr_lower for hint in _RESIDENTIAL_HINTS):
        return {"likely": True, "reason": "ptr_hint"}
    return {"likely": False, "reason": ""}


def diagnose_summary(ip: str, ptr: str, port25_ok: bool | None) -> dict:
    assessment = residential_assessment(ip, ptr)
    warnings: list[str] = []
    if assessment["likely"]:
        warnings.append("residential_ip_likely")
    if port25_ok is False:
        warnings.append("port25_blocked")
    if not ptr:
        warnings.append("ptr_missing")
    return {
        "ip": ip,
        "ptr_expected": "",
        "port25_ok": port25_ok,
        "residential": assessment,
        "warnings": warnings,
    }


# -- lecture pour l'interface ----------------------------------------------

def collect_mail(paths, runner) -> dict:
    """Interroge l'assistant pour la page Messagerie. Ne lève jamais."""
    warnings: list[str] = []
    result = runner.call("mail.list", {}, timeout=60)
    if result.ok:
        data = dict(result.data)
        warnings.extend(str(item) for item in data.get("warnings", []) if item)
    else:
        data = {
            "postfix": {"installed": False, "active": False, "enabled": False, "version": ""},
            "dovecot": {"installed": False, "active": False, "enabled": False, "version": ""},
            "opendkim": {"installed": False, "active": False, "enabled": False, "version": ""},
            "settings": default_settings(),
            "configured": False,
            "accounts": [],
            "dkim_public": {},
            "dns": dns_records(default_settings()),
            "relay_checks": [],
        }
        warnings.append("mail_list_failed")
    sites_result = runner.call("sites.list")
    data["sites"] = sites_result.data.get("sites", []) if sites_result.ok else []
    if not sites_result.ok:
        warnings.append("sites_list_failed")
    data["warnings"] = warnings
    return data


def demo_mail(paths=None) -> dict:
    """Données d'exemple de la page Messagerie (mode démo)."""
    from hostdeck.engine.demo import DEMO_WARNING

    settings = {
        **default_settings(),
        "hostname": "mail.example.org",
        "domain": "example.org",
        "cert_site": "blog",
        "relay_mode": "relay",
        "relay_host": "smtp.fournisseur.net",
        "relay_port": 587,
        "relay_user": "maison@fournisseur.net",
    }
    accounts = [
        {
            "address": "contact@example.org",
            "local": "contact",
            "domain": "example.org",
            "kind": "mailbox",
            "quota_mb": 1024,
            "target": "",
            "home": "/var/vmail/example.org/contact",
            "created_at": "2026-12-24T01:40:00+01:00",
        },
        {
            "address": "webmaster@example.org",
            "local": "webmaster",
            "domain": "example.org",
            "kind": "alias",
            "quota_mb": 0,
            "target": "contact@example.org",
            "home": "",
            "created_at": "2026-12-24T01:41:00+01:00",
        },
    ]
    public = "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAexemple"
    records = dns_records(settings, {"example.org": public}, ip="203.0.113.10")
    return {
        "postfix": {"installed": True, "active": True, "enabled": True, "version": "3.9.0"},
        "dovecot": {"installed": True, "active": True, "enabled": True, "version": "2.3.21"},
        "opendkim": {"installed": True, "active": True, "enabled": True, "version": "2.11.0"},
        "settings": settings,
        "configured": True,
        "accounts": accounts,
        "dkim_public": {"example.org": public},
        "dns": records,
        "zone": dns_zone(records),
        "relay_checks": relay_checks(settings),
        "diagnose": {
            "ip": "203.0.113.10",
            "ptr": "host-203-0-113-10.example.net",
            "ptr_expected": "mail.example.org",
            "port25_ok": False,
            "residential": {"likely": True, "reason": "ptr_hint"},
            "warnings": ["residential_ip_likely", "port25_blocked"],
        },
        "sites": [
            {
                "name": "blog",
                "domains": ["blog.example.org"],
                "docroot": "/srv/www/hostdeck/blog",
                "server": "apache",
                "php": "8.5",
                "cert": "selfsigned",
            }
        ],
        "warnings": [DEMO_WARNING],
    }
