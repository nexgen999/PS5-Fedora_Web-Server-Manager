"""Actions de l'assistant pour la messagerie (étape 10).

Postfix, Dovecot et OpenDKIM. Toutes les commandes sont des listes d'arguments
(jamais de shell). Les mots de passe (boîtes et relais SMTP) ne sont jamais
inscrits dans le journal : ils vont dans des fichiers 0600 et, pour les boîtes,
dans ``chpasswd``-libre ``users`` Dovecot (0600) construit depuis les secrets.
Cycle commun : validation → sauvegarde → écriture atomique → ``postfix check``
et ``doveconf -n`` → rechargement → annulation si échec → journal.
"""

from __future__ import annotations

import base64
import os
import shutil
import socket
import tempfile
from datetime import datetime
from pathlib import Path

from hostdeck.engine import mail as mail_eng
from hostdeck.engine.databases import secrets_dir
from hostdeck.engine.sites import GENERATED_META_MARKER, SiteValidationError, cert_paths, validate_name
from hostdeck.helper.server import ActionError, _backup_create, _first_line, _log_action

POSTFIX_FALLBACK = "/usr/sbin/postfix"
POSTCONF_FALLBACK = "/usr/sbin/postconf"
DOVECOT_FALLBACK = "/usr/sbin/dovecot"
DOVECONF_FALLBACK = "/usr/sbin/doveconf"
OPENDKIM_FALLBACK = "/usr/sbin/opendkim"
POSTMAP_FALLBACK = "/usr/bin/postmap"
OPENSSL_FALLBACK = "/usr/bin/openssl"
DIG_FALLBACK = "/usr/bin/dig"
IP_FALLBACK = "/usr/sbin/ip"

SERVICE_NAMES = {
    "postfix": mail_eng.POSTFIX_SERVICE,
    "dovecot": mail_eng.DOVECOT_SERVICE,
    "opendkim": mail_eng.OPENDKIM_SERVICE,
}


def dispatch(action: str, params: dict, context: dict) -> dict:
    if action == "mail.list":
        return _list(context)
    if action == "mail.diagnose":
        return _diagnose(context)
    if action == "mail.install":
        return _install(context)
    if action == "mail.configure":
        return _configure(params, context)
    if action == "mail.account.create":
        return _account_create(params, context)
    if action == "mail.account.password":
        return _account_password(params, context)
    if action == "mail.account.remove":
        return _account_remove(params, context)
    if action == "mail.dkim.generate":
        return _dkim_generate(params, context)
    if action == "mail.dns.verify":
        return _dns_verify(context)
    raise ActionError("unknown_action", f"Action inconnue : {action}")  # pragma: no cover


# -- utilitaires -----------------------------------------------------------

def _ctx(context: dict) -> dict:
    return {
        "paths": context["paths"],
        "journal": context.get("journal"),
        "root_user": context.get("root_user"),
    }


def _full(root: Path, absolute: str) -> Path:
    return Path(root) / absolute.lstrip("/")


def _binary(which, name: str, fallback: str) -> str | None:
    found = which(name)
    if found:
        return found
    return fallback if Path(fallback).is_file() else None


def _atomic_write(path: Path, data: str, mode: int = 0o644) -> None:
    payload = data.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".hostdeck-", dir=str(path.parent))
    try:
        try:
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(temp_name, mode)
        os.replace(temp_name, path)
    except OSError:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _snapshot(paths: list[Path]) -> dict[Path, tuple[str | None, int]]:
    snap: dict[Path, tuple[str | None, int]] = {}
    for path in paths:
        text = _read_text(path)
        try:
            mode = path.stat().st_mode & 0o777 if text is not None else 0o644
        except OSError:
            mode = 0o644
        snap[path] = (text, mode)
    return snap


def _restore(snapshot: dict[Path, tuple[str | None, int]]) -> None:
    for path, (content, mode) in snapshot.items():
        try:
            if content is None:
                if path.exists():
                    path.unlink()
            else:
                _atomic_write(path, content, mode)
        except OSError:
            pass


def _log_failure(context: dict, action: str, params: dict, command: str, error: str, duration_ms: int | None = None) -> None:
    _log_action(
        _ctx(context),
        action=action,
        params=params,
        command=command,
        ok=False,
        exit_code=1,
        duration_ms=duration_ms,
        error=_first_line(error),
    )


def _backup(context: dict, action: str, log_params: dict) -> str:
    try:
        backup = _backup_create({"scope": "mail"}, context["paths"], context["root"])
    except ActionError as exc:
        _log_failure(context, action, log_params, "sauvegarde de la configuration mail", exc.message)
        raise ActionError("backup_failed", exc.message) from exc
    return str(backup["backup"])


def _unit_active(run, unit: str) -> bool:
    res = run(["systemctl", "is-active", unit], timeout=15)
    return res.returncode == 0 and res.stdout.strip() == "active"


def _unit_enabled(run, unit: str) -> bool:
    res = run(["systemctl", "is-enabled", unit], timeout=15)
    return res.returncode == 0 and res.stdout.strip() in ("enabled", "enabled-runtime")


# -- chemins ---------------------------------------------------------------

def mail_dir(paths) -> Path:
    return Path(paths.etc) / "mail"


def settings_file(paths) -> Path:
    return mail_dir(paths) / "settings.json"


def accounts_file(paths) -> Path:
    return mail_dir(paths) / "accounts.json"


def secret_file(paths, address: str) -> Path:
    return secrets_dir(paths) / mail_eng.secret_file_name(address)


def _root_file(context: dict, absolute: str) -> Path:
    return _full(context["root"], absolute)


def load_settings(paths) -> dict:
    text = _read_text(settings_file(paths))
    if text is None:
        return mail_eng.default_settings()
    return mail_eng.parse_settings(text)


def load_accounts(paths) -> list[dict]:
    return mail_eng.parse_accounts(_read_text(accounts_file(paths)) or "")


def _dkim_publics(context: dict, domain: str) -> dict[str, str]:
    result: dict[str, str] = {}
    if not domain:
        return result
    text = _read_text(_root_file(context, f"{mail_eng.DKIM_DIR}/{domain}.pub"))
    if text and text.strip():
        result[domain] = "".join(text.split())
    return result


def _certificate(context: dict, site_name: object) -> dict:
    try:
        name = validate_name(site_name)
    except SiteValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    import json

    meta = Path(context["paths"].sites_dir) / f"{name}.json"
    text = _read_text(meta)
    if text is None:
        raise ActionError("unknown_site", f"Site inconnu : {name}")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ActionError("unknown_site", f"Site inconnu : {name}") from exc
    if not isinstance(data, dict) or data.get("hostdeck_site") != GENERATED_META_MARKER or data.get("name") != name:
        raise ActionError("unknown_site", f"Site inconnu : {name}")
    info = mail_eng.cert_info(name)
    root = context["root"]
    if not _full(root, info["crt"]).is_file() or not _full(root, info["key"]).is_file():
        raise ActionError(
            "cert_missing",
            f"Aucun certificat n'existe pour le site {name} : crée-le depuis la page Sites (ou Accès et domaines) puis réessaie.",
        )
    return info


def _passwords(paths, accounts: list[dict]) -> dict[str, str]:
    passwords: dict[str, str] = {}
    for account in accounts:
        if account.get("kind") != "mailbox":
            continue
        text = _read_text(secret_file(paths, account["address"]))
        password = mail_eng.parse_secret(text or "")
        if password:
            passwords[account["address"]] = password
    return passwords


def _postmap(context: dict, files: list[Path]) -> None:
    postmap = _binary(context["which"], "postmap", POSTMAP_FALLBACK)
    if postmap is None:
        raise ActionError("command_failed", "postmap est introuvable sur cette machine.")
    for path in files:
        res = context["run"]([postmap, str(path)], timeout=30)
        if res.returncode != 0:
            detail = res.stderr.strip() or res.stdout.strip() or f"Code de sortie {res.returncode}"
            raise ActionError("command_failed", f"postmap a échoué pour {path.name} : {_first_line(detail)}")


def _write_tables(context: dict, accounts: list[dict], *, users: bool = True) -> list[Path]:
    paths = context["paths"]
    root = context["root"]
    files = {
        "settings": settings_file(paths),
        "accounts": accounts_file(paths),
        "vmailbox": _full(root, mail_eng.VMAILBOX_PATH),
        "domains": _full(root, mail_eng.VIRTUAL_DOMAINS_PATH),
        "aliases": _full(root, mail_eng.ALIASES_PATH),
        "users": _full(root, mail_eng.DOVECOT_USERS_PATH),
    }
    _atomic_write(files["accounts"], mail_eng.render_accounts(accounts), 0o644)
    _atomic_write(files["vmailbox"], mail_eng.render_vmailbox(accounts), 0o644)
    _atomic_write(files["domains"], mail_eng.render_virtual_domains(accounts), 0o644)
    _atomic_write(files["aliases"], mail_eng.render_aliases(accounts), 0o644)
    if users:
        passwords = _passwords(paths, accounts)
        _atomic_write(files["users"], mail_eng.render_dovecot_users(accounts, passwords), 0o600)
    _postmap(context, [files["vmailbox"], files["aliases"]])
    return list(files.values())


def _reload_mail(context: dict, active: dict[str, bool], *, restart_dkim: bool = False) -> dict:
    run = context["run"]
    reloaded = {"postfix": False, "dovecot": False, "opendkim": False}
    if active.get("postfix"):
        res = run(["systemctl", "reload", mail_eng.POSTFIX_SERVICE], timeout=90)
        if res.returncode != 0:
            detail = res.stderr.strip() or f"Code de sortie {res.returncode}"
            raise ActionError("reload_failed", f"Postfix n'a pas rechargé : {_first_line(detail)}")
        reloaded["postfix"] = True
    if active.get("dovecot"):
        res = run(["systemctl", "reload", mail_eng.DOVECOT_SERVICE], timeout=90)
        if res.returncode != 0:
            detail = res.stderr.strip() or f"Code de sortie {res.returncode}"
            raise ActionError("reload_failed", f"Dovecot n'a pas rechargé : {_first_line(detail)}")
        reloaded["dovecot"] = True
    if active.get("opendkim"):
        verb = "restart" if restart_dkim else "reload"
        res = run(["systemctl", verb, mail_eng.OPENDKIM_SERVICE], timeout=90)
        if res.returncode != 0:
            detail = res.stderr.strip() or f"Code de sortie {res.returncode}"
            raise ActionError("reload_failed", f"OpenDKIM n'a pas redémarré : {_first_line(detail)}")
        reloaded["opendkim"] = True
    return reloaded


def _active_flags(run) -> dict[str, bool]:
    return {
        "postfix": _unit_active(run, mail_eng.POSTFIX_SERVICE),
        "dovecot": _unit_active(run, mail_eng.DOVECOT_SERVICE),
        "opendkim": _unit_active(run, mail_eng.OPENDKIM_SERVICE),
    }


def _restore_and_reload(context: dict, snapshot: dict, active: dict[str, bool]) -> None:
    _restore(snapshot)
    run = context["run"]
    if active.get("postfix"):
        run(["systemctl", "reload", mail_eng.POSTFIX_SERVICE], timeout=90)
    if active.get("dovecot"):
        run(["systemctl", "reload", mail_eng.DOVECOT_SERVICE], timeout=90)
    if active.get("opendkim"):
        run(["systemctl", "restart", mail_eng.OPENDKIM_SERVICE], timeout=90)


# -- lecture / diagnostic --------------------------------------------------

def _version(run, which, label: str, binary: str, fallback: str, argv: list[str]) -> tuple[bool, str]:
    found = _binary(which, binary, fallback)
    if found is None:
        return False, ""
    res = run([found, *argv], timeout=15)
    text = " ".join(part for part in ((res.stdout or "").strip(), (res.stderr or "").strip()) if part)
    if label == "postfix":
        for line in (res.stdout or "").splitlines():
            if "=" in line:
                text = line.split("=", 1)[1].strip()
                break
        if not text:
            text = (run([found, "-v"], timeout=15).stdout or "").strip()
    return True, _first_line(text, 200)


def _list(context: dict) -> dict:
    paths = context["paths"]
    which = context["which"]
    run = context["run"]
    data: dict = {}
    postfix_ok, postfix_ver = _version(run, which, "postfix", "postfix", POSTFIX_FALLBACK, ["-v"])
    postconf = _binary(which, "postconf", POSTCONF_FALLBACK)
    if postfix_ok and postconf is not None:
        conf = run([postconf, "mail_version"], timeout=15)
        if conf.returncode == 0 and "=" in conf.stdout:
            postfix_ver = _first_line(conf.stdout.split("=", 1)[1].strip(), 200)
    dovecot_ok, dovecot_ver = _version(run, which, "dovecot", "dovecot", DOVECOT_FALLBACK, ["--version"])
    dkim_ok, dkim_ver = _version(run, which, "opendkim", "opendkim", OPENDKIM_FALLBACK, ["-V"])
    for key, unit, installed, version in (
        ("postfix", mail_eng.POSTFIX_SERVICE, postfix_ok, postfix_ver),
        ("dovecot", mail_eng.DOVECOT_SERVICE, dovecot_ok, dovecot_ver),
        ("opendkim", mail_eng.OPENDKIM_SERVICE, dkim_ok, dkim_ver),
    ):
        data[key] = {
            "installed": installed,
            "active": _unit_active(run, unit) if installed else False,
            "enabled": _unit_enabled(run, unit) if installed else False,
            "version": version,
        }
    settings = load_settings(paths)
    accounts = load_accounts(paths)
    configured = mail_eng.is_configured(settings)
    dkim_public = _dkim_publics(context, settings["domain"]) if configured else {}
    records = mail_eng.dns_records(settings, dkim_public)
    checks: list[dict] = []
    if configured:
        try:
            cert = mail_eng.cert_info(settings["cert_site"])
            checks = mail_eng.check_main_cf(mail_eng.render_postfix_main(settings, cert))
        except Exception:
            checks = []
    data.update(
        {
            "settings": settings,
            "configured": configured,
            "accounts": accounts,
            "dkim_public": dkim_public,
            "dns": records,
            "zone": mail_eng.dns_zone(records),
            "relay_checks": checks,
            "warnings": [],
        }
    )
    return data


def _probe_port25(host: str = "gmail-smtp-in.l.google.com", port: int = 25, timeout: float = 3.0) -> bool:
    """Teste une connexion TCP sortante sur le port 25 (sans rien envoyer)."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _diagnose(context: dict) -> dict:
    which, run = context["which"], context["run"]
    settings = load_settings(context["paths"])
    ip_cmd = _binary(which, "ip", IP_FALLBACK)
    ip = ""
    if ip_cmd is not None:
        res = run([ip_cmd, "-4", "-o", "addr", "show", "scope", "global"], timeout=15)
        if res.returncode == 0:
            ip = mail_eng.parse_ipv4(res.stdout)
    if not ip:
        _log_failure(context, "mail.diagnose", {}, "ip -4", "IP locale introuvable")
        raise ActionError("ip_failed", "IP locale introuvable (commande ip -4).")
    dig = _binary(which, "dig", DIG_FALLBACK)
    ptr = ""
    if dig is not None:
        res = run([dig, "+short", "-x", ip], timeout=15)
        if res.returncode == 0:
            ptr = next((line.strip().rstrip(".") for line in res.stdout.splitlines() if line.strip()), "")
    try:
        port25_ok: bool | None = bool(_probe_port25())
    except Exception:
        port25_ok = None
    summary = mail_eng.diagnose_summary(ip, ptr, port25_ok)
    hostname = settings.get("hostname") or ""
    summary["ptr"] = ptr
    summary["ptr_expected"] = hostname
    summary["ptr_ok"] = bool(hostname and ptr.lower() == hostname.lower())
    _log_action(
        _ctx(context),
        action="mail.diagnose",
        params={"ip": ip},
        command="ip -4 ; dig +short -x ; test TCP 25 sortant",
        ok=True,
        exit_code=0,
        duration_ms=0,
    )
    return summary


# -- installation ----------------------------------------------------------

def _install(context: dict) -> dict:
    action = "mail.install"
    which, run = context["which"], context["run"]
    dnf = which("dnf") or which("dnf5")
    bins = {
        "postfix": _binary(which, "postfix", POSTFIX_FALLBACK),
        "dovecot": _binary(which, "dovecot", DOVECOT_FALLBACK),
        "opendkim": _binary(which, "opendkim", OPENDKIM_FALLBACK),
    }
    command = "dnf install -y postfix dovecot opendkim && systemctl enable --now postfix dovecot opendkim"
    log_params = {"packages": list(mail_eng.PACKAGES), "backup": ""}
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name
    total_ms = 0
    if any(value is None for value in bins.values()):
        if dnf is None:
            message = "dnf est introuvable sur cette machine."
            _log_failure(context, action, log_params, command, message)
            raise ActionError("install_failed", message)
        install = run([dnf, "install", "-y", *mail_eng.PACKAGES], timeout=900)
        total_ms += install.duration_ms
        if install.returncode != 0:
            detail = install.stderr.strip() or install.stdout.strip() or f"Code de sortie {install.returncode}"
            _log_failure(context, action, log_params, command, detail, total_ms)
            raise ActionError("install_failed", detail)
        probes = (
            ("postfix", POSTFIX_FALLBACK, ["-v"]),
            ("dovecot", DOVECOT_FALLBACK, ["--version"]),
            ("opendkim", OPENDKIM_FALLBACK, ["-V"]),
        )
        for key, fallback, probe_argv in probes:
            if bins[key] is not None:
                continue
            found = _binary(which, key, fallback)
            if found is None:
                probe = run([fallback, *probe_argv], timeout=15)
                total_ms += probe.duration_ms
                if probe.returncode == 0:
                    found = fallback
            bins[key] = found
        missing = [key for key, value in bins.items() if value is None]
        if missing:
            message = "Binaires introuvables après l'installation : " + ", ".join(missing)
            _log_failure(context, action, log_params, command, message, total_ms)
            raise ActionError("install_failed", message)
    versions: dict[str, str] = {}
    for key, fallback, argv in (
        ("postfix", POSTFIX_FALLBACK, ["-v"]),
        ("dovecot", DOVECOT_FALLBACK, ["--version"]),
        ("opendkim", OPENDKIM_FALLBACK, ["-V"]),
    ):
        res = run([bins[key] or fallback, *argv], timeout=15)
        total_ms += res.duration_ms
        if res.returncode != 0:
            detail = res.stderr.strip() or res.stdout.strip() or f"{key} -v a échoué"
            _log_failure(context, action, log_params, command, detail, total_ms)
            raise ActionError("install_failed", f"{key} n'est pas utilisable après l'installation : {_first_line(detail)}")
        versions[key] = _first_line(" ".join(p for p in (res.stdout.strip(), res.stderr.strip()) if p), 200)
    started: list[str] = []
    for unit in mail_eng.SERVICES:
        res = run(["systemctl", "enable", "--now", unit], timeout=180)
        total_ms += res.duration_ms
        if res.returncode != 0 or not _unit_active(run, unit):
            for started_unit in started:
                run(["systemctl", "disable", "--now", started_unit], timeout=60)
            if res.returncode == 0:
                run(["systemctl", "disable", "--now", unit], timeout=60)
            detail = res.stderr.strip() or f"Code de sortie {res.returncode}"
            _log_failure(context, action, log_params, command, detail, total_ms)
            raise ActionError("start_failed", f"Les paquets sont installés, mais {unit} n'a pas démarré : {_first_line(detail)}")
        started.append(unit)
    _log_action(
        _ctx(context),
        action=action,
        params=log_params,
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=total_ms,
    )
    return {"packages": list(mail_eng.PACKAGES), "versions": versions, "active": True, "backup": backup_name}


# -- configuration ---------------------------------------------------------

def _managed_paths(context: dict) -> list[Path]:
    root = context["root"]
    paths = context["paths"]
    return [
        settings_file(paths),
        accounts_file(paths),
        _full(root, mail_eng.POSTFIX_MAIN_PATH),
        _full(root, mail_eng.POSTFIX_MASTER_PATH),
        _full(root, mail_eng.DOVECOT_LOCAL_PATH),
        _full(root, mail_eng.OPENDKIM_CONF_PATH),
        _full(root, mail_eng.KEYTABLE_PATH),
        _full(root, mail_eng.SIGNINGTABLE_PATH),
        _full(root, mail_eng.VMAILBOX_PATH),
        _full(root, mail_eng.VIRTUAL_DOMAINS_PATH),
        _full(root, mail_eng.ALIASES_PATH),
        _full(root, mail_eng.DOVECOT_USERS_PATH),
        _full(root, mail_eng.SASL_PASSWD_PATH),
    ]


def _configure(params: dict, context: dict) -> dict:
    action = "mail.configure"
    paths, which, run, root = context["paths"], context["which"], context["run"], context["root"]
    try:
        clean = mail_eng.normalize_settings(params)
        credentials = mail_eng.validate_relay_credentials(params) if clean["relay_mode"] == "relay" else None
    except mail_eng.MailValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    if _binary(which, "postfix", POSTFIX_FALLBACK) is None:
        raise ActionError("not_installed", "Postfix n'est pas installé. Installe-le depuis la page Messagerie.")
    if _binary(which, "dovecot", DOVECOT_FALLBACK) is None:
        raise ActionError("not_installed", "Dovecot n'est pas installé. Installe-le depuis la page Messagerie.")
    cert = _certificate(context, clean["cert_site"])
    main_cf = mail_eng.render_postfix_main(clean, cert)
    master_cf = mail_eng.render_postfix_master(clean)
    dovecot_conf = mail_eng.render_dovecot(clean, cert)
    opendkim_conf = mail_eng.render_opendkim_conf(clean)
    keytable = mail_eng.render_keytable(clean["domain"], clean["dkim_selector"])
    signingtable = mail_eng.render_signingtable(clean["domain"])
    sasl = mail_eng.render_sasl_passwd(clean, credentials["relay_password"]) if credentials else ""
    command = (
        "écriture de /etc/postfix/main.cf, /etc/postfix/master.cf, /etc/dovecot/local.conf, "
        "/etc/opendkim.conf, tables DKIM et virtual_domains/vmailbox/aliases, postmap, postfix check, "
        "doveconf -n puis rechargement"
    )
    log_params = {
        "hostname": clean["hostname"],
        "domain": clean["domain"],
        "cert_site": clean["cert_site"],
        "submission": clean["submission"],
        "smtps": clean["smtps"],
        "imaps": clean["imaps"],
        "force_tls": clean["force_tls"],
        "relay_mode": clean["relay_mode"],
        "relay_host": clean["relay_host"],
        "relay_port": clean["relay_port"],
        "relay_user": clean["relay_user"],
        "dkim_selector": clean["dkim_selector"],
        "backup": "",
    }
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name
    active = _active_flags(run)
    snapshot = _snapshot(_managed_paths(context))
    accounts = load_accounts(paths)
    try:
        _atomic_write(settings_file(paths), mail_eng.render_settings_file(clean), 0o644)
        _atomic_write(_full(root, mail_eng.POSTFIX_MAIN_PATH), main_cf, 0o644)
        _atomic_write(_full(root, mail_eng.POSTFIX_MASTER_PATH), master_cf, 0o644)
        _atomic_write(_full(root, mail_eng.DOVECOT_LOCAL_PATH), dovecot_conf, 0o644)
        _atomic_write(_full(root, mail_eng.OPENDKIM_CONF_PATH), opendkim_conf, 0o644)
        _atomic_write(_full(root, mail_eng.KEYTABLE_PATH), keytable, 0o644)
        _atomic_write(_full(root, mail_eng.SIGNINGTABLE_PATH), signingtable, 0o644)
        sasl_path = _full(root, mail_eng.SASL_PASSWD_PATH)
        if clean["relay_mode"] == "relay":
            _atomic_write(sasl_path, sasl, 0o600)
        elif sasl_path.exists():
            sasl_path.unlink()
        _write_tables(context, accounts, users=False)
        _postmap(context, [sasl_path] if clean["relay_mode"] == "relay" else [])

        postfix_bin = _binary(which, "postfix", POSTFIX_FALLBACK)
        check = run([postfix_bin, "check"], timeout=60)
        if check.returncode != 0:
            detail = check.stderr.strip() or check.stdout.strip() or f"Code de sortie {check.returncode}"
            raise ActionError("config_test_failed", f"postfix check a échoué : {_first_line(detail)}")
        doveconf = _binary(which, "doveconf", DOVECONF_FALLBACK)
        if doveconf is None:
            raise ActionError("config_test_failed", "doveconf est introuvable sur cette machine.")
        dovecot_test = run([doveconf, "-n"], timeout=60)
        if dovecot_test.returncode != 0:
            detail = dovecot_test.stderr.strip() or dovecot_test.stdout.strip() or f"Code de sortie {dovecot_test.returncode}"
            raise ActionError("config_test_failed", f"doveconf -n a échoué : {_first_line(detail)}")
        reloaded = _reload_mail(context, active)
    except ActionError as exc:
        _restore_and_reload(context, snapshot, active)
        _log_failure(context, action, log_params, command, exc.message)
        raise
    _log_action(
        _ctx(context),
        action=action,
        params=log_params,
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=0,
    )
    return {
        "settings": clean,
        "command": command,
        "backup": backup_name,
        "reloaded": reloaded,
        "cert": cert,
        "relay_checks": mail_eng.check_main_cf(main_cf),
        "dns": mail_eng.dns_records(clean, _dkim_publics(context, clean["domain"])),
    }


# -- comptes ---------------------------------------------------------------

def _configured_settings(paths) -> dict:
    settings = load_settings(paths)
    if not mail_eng.is_configured(settings):
        raise ActionError("mail_not_configured", "Configure d'abord la messagerie (nom d'hôte, domaine, certificat).")
    return settings


def _account_create(params: dict, context: dict) -> dict:
    action = "mail.account.create"
    paths, which, run, root = context["paths"], context["which"], context["run"], context["root"]
    settings = _configured_settings(paths)
    try:
        clean = mail_eng.validate_account_params(params, settings["domain"])
    except mail_eng.MailValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    if _binary(which, "postfix", POSTFIX_FALLBACK) is None or _binary(which, "dovecot", DOVECOT_FALLBACK) is None:
        raise ActionError("not_installed", "Postfix et Dovecot doivent être installés.")
    accounts = load_accounts(paths)
    if any(item["address"] == clean["address"] for item in accounts):
        raise ActionError("account_exists", f"Le compte {clean['address']} existe déjà.")
    command = (
        f"création de la boîte {clean['address']} (mot de passe généré, fichier 0600)"
        if clean["kind"] == "mailbox"
        else f"ajout de l'alias {clean['address']} vers {clean['target']}"
    ) + " ; postmap ; rechargement"
    log_params = {"address": clean["address"], "kind": clean["kind"], "quota_mb": clean["quota_mb"], "backup": ""}
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name
    created_at = mail_eng.now_iso()
    home = f"{mail_eng.VMAIL_BASE}/{clean['domain']}/{clean['local']}" if clean["kind"] == "mailbox" else ""
    account = {
        "address": clean["address"],
        "local": clean["local"],
        "domain": clean["domain"],
        "kind": clean["kind"],
        "quota_mb": clean["quota_mb"],
        "target": clean["target"],
        "home": home,
        "created_at": created_at,
    }
    active = _active_flags(run)
    changed = _managed_paths(context)
    if clean["kind"] == "mailbox":
        changed.append(secret_file(paths, clean["address"]))
    snapshot = _snapshot(changed)
    password = mail_eng.generate_password() if clean["kind"] == "mailbox" else ""
    home_path = _full(root, home) if home else None
    dir_created = False
    try:
        if clean["kind"] == "mailbox" and home_path is not None:
            home_path.mkdir(parents=True, exist_ok=True)
            dir_created = True
            _atomic_write(
                secret_file(paths, clean["address"]),
                mail_eng.render_secret(clean["address"], password, clean["quota_mb"], home, created_at),
                0o600,
            )
        _write_tables(context, [*accounts, account], users=True)
        _reload_mail(context, active)
    except OSError as exc:
        _restore_and_reload(context, snapshot, active)
        if dir_created and home_path is not None:
            shutil.rmtree(home_path, ignore_errors=True)
        _log_failure(context, action, log_params, command, str(exc))
        raise ActionError("command_failed", f"Création de la boîte impossible : {exc}") from exc
    except ActionError as exc:
        _restore_and_reload(context, snapshot, active)
        if dir_created and home_path is not None:
            shutil.rmtree(home_path, ignore_errors=True)
        _log_failure(context, action, log_params, command, exc.message)
        raise
    _log_action(
        _ctx(context),
        action=action,
        params=log_params,
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=0,
    )
    result = {
        "address": clean["address"],
        "kind": clean["kind"],
        "quota_mb": clean["quota_mb"],
        "home": home,
        "target": clean["target"],
        "backup": backup_name,
        "command": command,
        "secret_path": str(secret_file(paths, clean["address"])) if clean["kind"] == "mailbox" else "",
    }
    if clean["kind"] == "mailbox":
        result["password"] = password
    return result


def _account_password(params: dict, context: dict) -> dict:
    action = "mail.account.password"
    paths, run = context["paths"], context["run"]
    raw = params.get("address")
    try:
        address = mail_eng.validate_address(raw)
    except mail_eng.MailValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    accounts = load_accounts(paths)
    account = next((item for item in accounts if item["address"] == address), None)
    if account is None:
        raise ActionError("unknown_account", f"Compte inconnu : {address}")
    if account["kind"] != "mailbox":
        raise ActionError("invalid_params", "Un alias n'a pas de mot de passe.")
    command = "nouveau mot de passe généré ; écriture du secret 0600 et du fichier Dovecot ; rechargement"
    log_params = {"address": address, "backup": ""}
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name
    password = mail_eng.generate_password()
    created_at = mail_eng.now_iso()
    active = _active_flags(run)
    secret = secret_file(paths, address)
    changed = _managed_paths(context) + [secret]
    snapshot = _snapshot(changed)
    try:
        _atomic_write(
            secret,
            mail_eng.render_secret(address, password, account["quota_mb"], account["home"], created_at),
            0o600,
        )
        _write_tables(context, accounts, users=True)
        _reload_mail(context, active)
    except ActionError as exc:
        _restore_and_reload(context, snapshot, active)
        _log_failure(context, action, log_params, command, exc.message)
        raise
    _log_action(
        _ctx(context),
        action=action,
        params=log_params,
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=0,
    )
    return {"address": address, "password": password, "secret_path": str(secret), "backup": backup_name}


def _account_remove(params: dict, context: dict) -> dict:
    action = "mail.account.remove"
    paths, run, root = context["paths"], context["run"], context["root"]
    raw = params.get("address")
    try:
        address = mail_eng.validate_address(raw)
    except mail_eng.MailValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    accounts = load_accounts(paths)
    account = next((item for item in accounts if item["address"] == address), None)
    if account is None:
        raise ActionError("unknown_account", f"Compte inconnu : {address}")
    command = f"suppression de {address} ; dossier mail sauvegardé ; tables et rechargement"
    log_params = {"address": address, "kind": account["kind"], "backup": ""}
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name
    remaining = [item for item in accounts if item["address"] != address]
    active = _active_flags(run)
    secret = secret_file(paths, address)
    changed = _managed_paths(context) + [secret]
    snapshot = _snapshot(changed)
    home_path = _full(root, account["home"]) if account["kind"] == "mailbox" and account.get("home") else None
    mailbox_backup = ""
    if home_path is not None and home_path.is_dir():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = Path(paths.backups_dir) / f"mailbox-{account['local']}-{account['domain']}-{stamp}"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(home_path, target / "maildir", symlinks=True, dirs_exist_ok=True)
            mailbox_backup = str(target)
        except OSError as exc:
            _log_failure(context, action, log_params, command, str(exc))
            raise ActionError("backup_failed", f"La sauvegarde du dossier mail a échoué : {exc}") from exc
    try:
        _write_tables(context, remaining, users=True)
        _reload_mail(context, active)
    except ActionError as exc:
        _restore_and_reload(context, snapshot, active)
        _log_failure(context, action, log_params, command, exc.message)
        raise
    if home_path is not None:
        shutil.rmtree(home_path, ignore_errors=True)
    try:
        secret.unlink()
    except OSError:
        pass
    _log_action(
        _ctx(context),
        action=action,
        params=log_params,
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=0,
    )
    return {
        "address": address,
        "kind": account["kind"],
        "removed": True,
        "home": account.get("home", ""),
        "mailbox_backup": mailbox_backup,
        "backup": backup_name,
    }


# -- DKIM et DNS -----------------------------------------------------------

def _pem_body(pem: str, label: str) -> str:
    lines = [line.strip() for line in pem.splitlines() if line.strip() and not line.strip().startswith("-----")]
    body = "".join(lines)
    if not body:
        raise ActionError("openssl_failed", f"Réponse openssl invalide ({label}).")
    try:
        base64.b64decode(body, validate=True)
    except Exception as exc:
        raise ActionError("openssl_failed", f"Réponse openssl invalide ({label}).") from exc
    return body


def _dkim_generate(params: dict, context: dict) -> dict:
    action = "mail.dkim.generate"
    paths, which, run, root = context["paths"], context["which"], context["run"], context["root"]
    settings = _configured_settings(paths)
    domain = params.get("domain") or settings["domain"]
    try:
        domain = mail_eng.validate_domain(domain)
        selector = mail_eng.validate_selector(params.get("selector") or settings["dkim_selector"])
    except mail_eng.MailValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    if domain != settings["domain"]:
        raise ActionError("invalid_params", f"Le domaine {domain} n'est pas le domaine principal configuré.")
    openssl = _binary(which, "openssl", OPENSSL_FALLBACK)
    if openssl is None:
        raise ActionError("openssl_failed", "openssl est introuvable sur cette machine.")
    command = f"openssl genrsa 2048 ; écriture de {domain}.key (0600) et {domain}.pub ; tables OpenDKIM"
    log_params = {"domain": domain, "selector": selector, "backup": ""}
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name
    key_paths = mail_eng.key_paths(domain, selector)
    priv_path = _full(root, key_paths["private"])
    pub_path = _full(root, key_paths["public"])
    active = _active_flags(run)
    changed = [
        priv_path,
        pub_path,
        _full(root, mail_eng.KEYTABLE_PATH),
        _full(root, mail_eng.SIGNINGTABLE_PATH),
        _full(root, mail_eng.OPENDKIM_CONF_PATH),
    ]
    snapshot = _snapshot(changed)
    try:
        generated = run([openssl, "genrsa", "2048"], timeout=60)
        priv_pem = generated.stdout or ""
        if generated.returncode != 0 or "PRIVATE KEY" not in priv_pem:
            detail = generated.stderr.strip() or f"Code de sortie {generated.returncode}"
            raise ActionError("openssl_failed", f"Génération de la clé DKIM impossible : {_first_line(detail)}")
        exported = run([openssl, "rsa", "-pubout"], timeout=60, input_text=priv_pem)
        pub_pem = exported.stdout or ""
        if exported.returncode != 0 or "PUBLIC KEY" not in pub_pem:
            detail = exported.stderr.strip() or f"Code de sortie {exported.returncode}"
            raise ActionError("openssl_failed", f"Extraction de la clé publique impossible : {_first_line(detail)}")
        public = _pem_body(pub_pem, "clé publique")
        _atomic_write(priv_path, priv_pem if priv_pem.endswith("\n") else priv_pem + "\n", 0o600)
        _atomic_write(pub_path, public + "\n", 0o644)
        _atomic_write(_full(root, mail_eng.KEYTABLE_PATH), mail_eng.render_keytable(domain, selector), 0o644)
        _atomic_write(_full(root, mail_eng.SIGNINGTABLE_PATH), mail_eng.render_signingtable(domain), 0o644)
        updated = {**settings, "dkim_selector": selector}
        _atomic_write(_full(root, mail_eng.OPENDKIM_CONF_PATH), mail_eng.render_opendkim_conf(updated), 0o644)
        _reload_mail(context, active, restart_dkim=True)
    except ActionError as exc:
        _restore_and_reload(context, snapshot, active)
        _log_failure(context, action, log_params, command, exc.message)
        raise
    _log_action(
        _ctx(context),
        action=action,
        params=log_params,
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=0,
    )
    records = mail_eng.dns_records(updated, {domain: public})
    return {
        "domain": domain,
        "selector": selector,
        "p": public,
        "key_path": key_paths["private"],
        "pub_path": key_paths["public"],
        "dns": records,
        "zone": mail_eng.dns_zone(records),
        "backup": backup_name,
    }


def _dns_verify(context: dict) -> dict:
    action = "mail.dns.verify"
    which, run, root = context["which"], context["run"], context["root"]
    paths = context["paths"]
    settings = _configured_settings(paths)
    dig = _binary(which, "dig", DIG_FALLBACK)
    if dig is None:
        raise ActionError("dig_unavailable", "dig est introuvable sur cette machine (paquet bind-utils).")
    ip_cmd = _binary(which, "ip", IP_FALLBACK)
    ip = ""
    if ip_cmd is not None:
        res = run([ip_cmd, "-4", "-o", "addr", "show", "scope", "global"], timeout=15)
        if res.returncode == 0:
            ip = mail_eng.parse_ipv4(res.stdout)
    public = _dkim_publics(context, settings["domain"])
    records = mail_eng.dns_records(settings, public, ip=ip)
    hostname = settings["hostname"]
    domain = settings["domain"]
    selector = settings["dkim_selector"]
    queries = {
        "mx": [dig, "+short", "MX", domain],
        "a": [dig, "+short", "A", hostname],
        "ptr": [dig, "+short", "-x", ip] if ip else [],
        "spf": [dig, "+short", "TXT", domain],
        "dkim": [dig, "+short", "TXT", f"{selector}._domainkey.{domain}"],
        "dmarc": [dig, "+short", "TXT", f"_dmarc.{domain}"],
    }
    observed: dict[str, list[str]] = {}
    command_parts: list[str] = []
    for key, argv in queries.items():
        if not argv:
            observed[key] = []
            continue
        command_parts.append(" ".join(argv))
        res = run(argv, timeout=20)
        observed[key] = [line.strip() for line in (res.stdout or "").splitlines() if line.strip()] if res.returncode == 0 else []
    checks = mail_eng.evaluate_dns(records, observed)
    all_ok = all(item["ok"] for item in checks.values())
    _log_action(
        _ctx(context),
        action=action,
        params={"domain": domain, "all_ok": all_ok},
        command=" ; ".join(command_parts),
        ok=all_ok,
        exit_code=0 if all_ok else 1,
        duration_ms=0,
        error=None if all_ok else "Enregistrements DNS incomplets",
    )
    return {"checks": checks, "dns": records, "zone": mail_eng.dns_zone(records), "all_ok": all_ok, "ip": ip}
