"""Actions de l'assistant pour les domaines (étape 6).

- DDNS : configuration changeip.com ou URL personnalisée, secret en 0600 sous
  /etc/hostdeck/secrets/, test de l'IP publiée, mise à jour manuelle et service
  automatique par unité systemd + minuteur de 5 minutes.
- Certificats : installation de certbot et de ses greffons, obtention Let's
  Encrypt en mode --webroot avec le dossier .well-known du site, renouvellement
  et vérification du minuteur certbot-renew.

Aucune commande ne passe par un shell. Les mots de passe ne sont jamais écrits
dans le journal ni renvoyés à l'application.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from hostdeck.engine import domains as dom
from hostdeck.engine import system as system_mod
from hostdeck.engine.sites import SiteValidationError, cert_paths, validate_name
from hostdeck.engine.webserver import WEB_SERVERS
from hostdeck.helper import sites_actions
from hostdeck.helper.server import (
    ActionError,
    _backup_create,
    _first_line,
    _is_active,
    _is_enabled,
    _log_action,
    _server_binary,
)

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,}$")


def dispatch(action: str, params: dict, context: dict) -> dict:
    if action == "ddns.list":
        return _ddns_list(context)
    if action == "ddns.save":
        return _ddns_save(params, context)
    if action == "ddns.check":
        return _ddns_check(params, context)
    if action == "ddns.update":
        return _ddns_update(params, context)
    if action == "ddns.enable":
        return _ddns_enable(context)
    if action == "ddns.disable":
        return _ddns_disable(context)
    if action == "cert.list":
        return _cert_list(params, context)
    if action == "cert.install":
        return _cert_install(context)
    if action == "cert.issue":
        return _cert_issue(params, context)
    if action == "cert.renew":
        return _cert_renew(context)
    raise ActionError("unknown_action", f"Action inconnue : {action}")  # pragma: no cover


# -- utilitaires -----------------------------------------------------------


def _ctx(context: dict) -> dict:
    return {
        "paths": context["paths"],
        "journal": context.get("journal"),
        "root_user": context.get("root_user"),
    }


def _full(root: Path, absolute: str) -> Path:
    return root / absolute.lstrip("/")


def _atomic_write(path: Path, data: str | bytes, mode: int = 0o644) -> None:
    import os
    import tempfile

    payload = data.encode("utf-8") if isinstance(data, str) else data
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


def _log_failure(context: dict, action: str, params: dict, command: str, code: str, error: str, duration_ms: int | None = None) -> None:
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


def _curl_binary(which) -> str | None:
    found = which("curl")
    if found:
        return found
    return "/usr/bin/curl" if Path("/usr/bin/curl").is_file() else None


def _read_secret(paths) -> str:
    file = dom.ddns_secret_file(paths)
    try:
        text = file.read_text(encoding="utf-8")
    except OSError:
        return ""
    return text.splitlines()[0] if text.splitlines() else ""


def _stored_ddns(context: dict) -> tuple[dict, str]:
    paths = context["paths"]
    config = dom.read_ddns_config(paths)
    if config is None:
        raise ActionError("not_configured", "DDNS n'est pas configuré : enregistre d'abord le fournisseur, le nom d'hôte et le mot de passe.")
    password = _read_secret(paths)
    if not password:
        raise ActionError("not_configured", "Le secret DDNS est absent : enregistre de nouveau la configuration avec le mot de passe.")
    return config, password


# -- ddns.list -------------------------------------------------------------


def _ddns_list(context: dict) -> dict:
    paths = context["paths"]
    root = context["root"]
    config = dom.read_ddns_config(paths)
    secret = _read_secret(paths)
    unit_file = _full(root, dom.DDNS_SERVICE_PATH)
    timer_file = _full(root, dom.DDNS_TIMER_PATH)
    clean_config = None
    if config is not None:
        clean_config = {
            "provider": str(config.get("provider") or "changeip"),
            "hostname": str(config.get("hostname") or ""),
            "username": str(config.get("username") or ""),
            "interface": str(config.get("interface") or ""),
            "url_template": str(config.get("url_template") or ""),
            "check_url": str(config.get("check_url") or ""),
        }
    return {
        "configured": config is not None and bool(secret),
        "config": clean_config,
        "has_secret": bool(secret),
        "unit_installed": unit_file.is_file(),
        "timer_installed": timer_file.is_file(),
        "secret_path": str(dom.ddns_secret_file(paths)),
        "providers": list(dom.DDNS_PROVIDERS),
        "interval_minutes": dom.DDNS_INTERVAL_MINUTES,
    }


# -- ddns.save -------------------------------------------------------------


def _ddns_save(params: dict, context: dict) -> dict:
    paths = context["paths"]
    action = "ddns.save"
    try:
        config = dom.normalize_ddns(params)
    except dom.DomainValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    existing = _read_secret(paths)
    try:
        password = dom.validate_password(params.get("password"), required=not bool(existing))
    except dom.DomainValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    if not password:
        password = existing
    config_file = dom.ddns_config_file(paths)
    secret_file = dom.ddns_secret_file(paths)
    log_params = {
        "provider": config["provider"],
        "hostname": config["hostname"],
        "username": config["username"],
        "interface": config["interface"],
        "custom": config["provider"] == "custom",
    }
    try:
        backup = _backup_create({"scope": "domains"}, paths, context["root"])
    except ActionError as exc:
        _log_failure(context, action, log_params, "sauvegarde de la configuration DDNS", "backup_failed", exc.message)
        raise ActionError("backup_failed", exc.message) from exc
    commands = [f"écriture de {config_file} (0644)", f"écriture de {secret_file} (0600)"]
    try:
        secret_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            import os

            os.chmod(secret_file.parent, 0o700)
        except OSError:
            pass
        _atomic_write(config_file, dom.render_ddns_config(config), 0o644)
        _atomic_write(secret_file, password + "\n", 0o600)
    except OSError as exc:
        _log_failure(context, action, log_params, "; ".join(commands), "write_failed", str(exc))
        raise ActionError("write_failed", f"Enregistrement du DDNS impossible : {exc}") from exc
    _log_action(
        _ctx(context),
        action=action,
        params={**log_params, "backup": backup["backup"]},
        command="; ".join(commands),
        ok=True,
        exit_code=0,
        duration_ms=None,
    )
    return {
        "configured": True,
        "config": {k: v for k, v in config.items() if k != "hostdeck_ddns"},
        "has_secret": True,
        "secret_path": str(secret_file),
    }


# -- ddns.check ------------------------------------------------------------


def _ddns_check(params: dict, context: dict) -> dict:
    paths = context["paths"]
    run = context["run"]
    which = context["which"]
    action = "ddns.check"
    config, password = _stored_ddns(context)
    log_params = {"provider": config.get("provider"), "hostname": config.get("hostname")}
    ip, error = dom.local_ip(str(config.get("interface") or ""), run, which)
    if error:
        _log_failure(context, action, log_params, "lecture de l'IP locale", "ip_failed", error)
        raise ActionError("ip_failed", error)
    url = dom.build_check_url(config, password)
    if not url:
        raise ActionError(
            "no_check_url",
            "Aucune URL de vérification n'est définie pour ce mode : renseigne le champ « URL de vérification » et enregistre la configuration.",
        )
    curl_bin = _curl_binary(which)
    if curl_bin is None:
        raise ActionError("not_installed", "curl est introuvable : installe le paquet curl pour tester le DDNS.")
    auth_user = str(config.get("username") or "") if config.get("provider") == "changeip" else ""
    auth_pass = password if config.get("provider") == "changeip" else ""
    stdin_text = dom.curl_request_config(url, auth_user, auth_pass)
    result = run([curl_bin, *dom.curl_args()], timeout=30, input_text=stdin_text)
    output = (result.stdout or "").strip()
    if result.returncode != 0 and not output:
        detail = (result.stderr or "").strip() or f"code {result.returncode}"
        message = f"Impossible de lire l'IP publiée chez le fournisseur : {detail}. Vérifie la connexion, le DNS et DNSSEC."
        _log_failure(context, action, log_params, "curl <URL de vérification>", "check_failed", message, result.duration_ms)
        raise ActionError("check_failed", message)
    remote = dom.parse_ipv4(output)
    if not remote:
        detail = output or (result.stderr or "").strip() or "réponse vide"
        message = f"Le fournisseur n'a pas renvoyé d'adresse IP lisible : {_first_line(detail)}"
        _log_failure(context, action, log_params, "curl <URL de vérification>", "check_failed", message, result.duration_ms)
        raise ActionError("check_failed", message)
    status = dom.compare_ips(ip, remote)
    _log_action(
        _ctx(context),
        action=action,
        params={**log_params, "local_ip": ip, "remote_ip": remote, "status": status},
        command="curl <URL de vérification>",
        ok=True,
        exit_code=0,
        duration_ms=result.duration_ms,
    )
    return {
        "provider": config.get("provider"),
        "hostname": config.get("hostname"),
        "local_ip": ip,
        "remote_ip": remote,
        "status": status,
        "up_to_date": status == "up_to_date",
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


# -- ddns.update -----------------------------------------------------------


def _ddns_update(params: dict, context: dict) -> dict:
    run = context["run"]
    which = context["which"]
    action = "ddns.update"
    config, password = _stored_ddns(context)
    provider = str(config.get("provider") or "changeip")
    log_params = {"provider": provider, "hostname": config.get("hostname")}
    ip, error = dom.local_ip(str(config.get("interface") or ""), run, which)
    if error:
        _log_failure(context, action, log_params, "lecture de l'IP locale", "ip_failed", error)
        raise ActionError("ip_failed", error)
    url = dom.build_update_url(config, ip, password)
    curl_bin = _curl_binary(which)
    if curl_bin is None:
        raise ActionError("not_installed", "curl est introuvable : installe le paquet curl pour mettre à jour le DDNS.")
    auth_user = str(config.get("username") or "") if provider == "changeip" else ""
    auth_pass = password if provider == "changeip" else ""
    stdin_text = dom.curl_request_config(url, auth_user, auth_pass)
    command = f"curl --silent --show-error --max-time 20 <requête DDNS {provider}>"
    result = run([curl_bin, *dom.curl_args()], timeout=30, input_text=stdin_text)
    output = (result.stdout or "").strip() or (result.stderr or "").strip()
    parsed = dom.parse_update_response(provider, result.returncode, output)
    if not parsed["ok"]:
        _log_failure(context, action, {**log_params, "ip": ip}, command, parsed["code"], parsed["message"], result.duration_ms)
        raise ActionError(parsed["code"], parsed["message"])
    _log_action(
        _ctx(context),
        action=action,
        params={**log_params, "ip": ip, "status": parsed["status"]},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=result.duration_ms,
    )
    return {
        "provider": provider,
        "hostname": config.get("hostname"),
        "ip": ip,
        "published_ip": parsed["ip"],
        "status": parsed["status"],
        "code": parsed["code"],
        "message": parsed["message"],
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


# -- ddns.enable / ddns.disable -------------------------------------------


def _ddns_enable(context: dict) -> dict:
    paths = context["paths"]
    root = context["root"]
    run = context["run"]
    action = "ddns.enable"
    config, _password = _stored_ddns(context)
    log_params = {"provider": config.get("provider"), "hostname": config.get("hostname")}
    if not system_mod.systemd_running(root):
        raise ActionError("systemd_unavailable", "systemd n'est pas actif sur cette machine.")
    service_file = _full(root, dom.DDNS_SERVICE_PATH)
    timer_file = _full(root, dom.DDNS_TIMER_PATH)
    command = f"systemctl daemon-reload; systemctl enable --now {dom.DDNS_TIMER_UNIT}"
    try:
        _atomic_write(service_file, dom.render_ddns_service(), 0o644)
        _atomic_write(timer_file, dom.render_ddns_timer(), 0o644)
    except OSError as exc:
        _log_failure(context, action, log_params, command, "write_failed", str(exc))
        raise ActionError("write_failed", f"Écriture des unités systemd impossible : {exc}") from exc
    reload_res = run(["systemctl", "daemon-reload"], timeout=30)
    enable_res = run(["systemctl", "enable", "--now", dom.DDNS_TIMER_UNIT], timeout=60)
    if reload_res.returncode != 0 or enable_res.returncode != 0:
        detail = (enable_res.stderr or enable_res.stdout or reload_res.stderr or "").strip() or f"code {enable_res.returncode or reload_res.returncode}"
        for file in (service_file, timer_file):
            try:
                file.unlink(missing_ok=True)
            except OSError:
                pass
        run(["systemctl", "daemon-reload"], timeout=30)
        _log_failure(context, action, log_params, command, "start_failed", detail, enable_res.duration_ms)
        raise ActionError("start_failed", f"Activation du minuteur DDNS impossible : {detail}")
    active = _is_active(dom.DDNS_TIMER_UNIT, run)
    enabled = _is_enabled(dom.DDNS_TIMER_UNIT, run)
    _log_action(
        _ctx(context),
        action=action,
        params={**log_params, "active": active, "enabled": enabled},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=enable_res.duration_ms,
    )
    return {
        "enabled": True,
        "timer": dom.DDNS_TIMER_UNIT,
        "service": dom.DDNS_SERVICE_UNIT,
        "active": active,
        "unit_file_enabled": enabled,
        "interval_minutes": dom.DDNS_INTERVAL_MINUTES,
        "warnings": [] if active else ["timer_inactive"],
    }


def _ddns_disable(context: dict) -> dict:
    root = context["root"]
    run = context["run"]
    action = "ddns.disable"
    if not system_mod.systemd_running(root):
        raise ActionError("systemd_unavailable", "systemd n'est pas actif sur cette machine.")
    service_file = _full(root, dom.DDNS_SERVICE_PATH)
    timer_file = _full(root, dom.DDNS_TIMER_PATH)
    command = f"systemctl disable --now {dom.DDNS_TIMER_UNIT}; suppression des unités"
    result = run(["systemctl", "disable", "--now", dom.DDNS_TIMER_UNIT], timeout=60)
    for file in (service_file, timer_file):
        try:
            file.unlink(missing_ok=True)
        except OSError:
            pass
    run(["systemctl", "daemon-reload"], timeout=30)
    if result.returncode != 0 and (result.stderr or "").strip():
        detail = (result.stderr or "").strip() or f"code {result.returncode}"
        _log_failure(context, action, {}, command, "stop_failed", detail, result.duration_ms)
        raise ActionError("stop_failed", f"Désactivation du minuteur DDNS impossible : {detail}")
    _log_action(_ctx(context), action=action, params={}, command=command, ok=True, exit_code=0, duration_ms=result.duration_ms)
    return {"enabled": False, "timer": dom.DDNS_TIMER_UNIT, "service": dom.DDNS_SERVICE_UNIT}


# -- cert.list -------------------------------------------------------------


def _openssl_binary(which) -> str | None:
    found = which("openssl")
    if found:
        return found
    return "/usr/bin/openssl" if Path("/usr/bin/openssl").is_file() else None


def _site_meta_entries(paths) -> list[dict]:
    out: list[dict] = []
    try:
        entries = sorted(paths.sites_dir.glob("*.json"))
    except OSError:
        return out
    for entry in entries:
        try:
            data = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict) or data.get("hostdeck_site") != "hostdeck-site":
            continue
        name = data.get("name")
        if isinstance(name, str) and name:
            out.append(data)
    return out


def _cert_list(params: dict, context: dict) -> dict:
    paths = context["paths"]
    root = context["root"]
    run = context["run"]
    which = context["which"]
    openssl = _openssl_binary(which)
    certbot = which("certbot") is not None
    sites: list[dict] = []
    now = datetime.now(timezone.utc)
    for data in _site_meta_entries(paths):
        name = str(data.get("name") or "")
        cert_kind = str(data.get("cert") or "none")
        crt_rel, key_rel = cert_paths(name)
        crt_file = _full(root, crt_rel)
        has_cert = crt_file.is_file()
        info = {"valid": False, "expires_at": "", "days_left": None, "expired": False}
        if has_cert and openssl is not None:
            res = run([openssl, "x509", "-enddate", "-noout", "-in", str(crt_file)], timeout=10)
            if res.returncode == 0:
                info = dom.cert_expiry_info(res.stdout, now)
        domains = data.get("domains")
        live_crt, _live_key = dom.le_live_paths(name)
        sites.append(
            {
                "name": name,
                "domains": [str(d) for d in domains] if isinstance(domains, list) else [],
                "server": str(data.get("server") or ""),
                "enabled": bool(data.get("enabled", True)),
                "cert": cert_kind,
                "has_cert": has_cert,
                "valid": bool(info.get("valid")),
                "expires_at": info.get("expires_at") or "",
                "days_left": info.get("days_left"),
                "expired": bool(info.get("expired")),
                "renew_due": cert_kind == "letsencrypt" and (not info.get("valid") or (info.get("days_left") is not None and info["days_left"] <= 30)),
                "live_exists": _full(root, live_crt).is_file(),
            }
        )
    return {
        "sites": sites,
        "certbot_installed": certbot,
        "openssl_available": openssl is not None,
        "renew_timer": dom.CERT_RENEW_TIMER,
    }


# -- cert.install ----------------------------------------------------------


def _cert_install(context: dict) -> dict:
    root = context["root"]
    run = context["run"]
    which = context["which"]
    action = "cert.install"
    dnf = which("dnf") or which("dnf5")
    if dnf is None:
        raise ActionError("install_failed", "dnf est introuvable sur cette machine.")
    packages = list(dom.CERTBOT_PACKAGES)
    install_cmd = f"dnf install -y {' '.join(packages)}"
    params = {"packages": packages}
    result = run([dnf, "install", "-y", *packages], timeout=900)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip() or f"code {result.returncode}"
        _log_failure(context, action, params, install_cmd, "install_failed", detail, result.duration_ms)
        raise ActionError("install_failed", detail)
    certbot = which("certbot")
    if certbot is None and Path("/usr/bin/certbot").is_file():
        certbot = "/usr/bin/certbot"
    if certbot is None:
        message = "Le binaire certbot est introuvable après l'installation."
        _log_failure(context, action, params, install_cmd, "install_failed", message, result.duration_ms)
        raise ActionError("install_failed", message)
    warning: list[str] = []
    timer_enabled = False
    timer_active = False
    command = install_cmd
    if system_mod.systemd_running(root):
        enabled_res = run(["systemctl", "is-enabled", dom.CERT_RENEW_TIMER], timeout=15)
        timer_enabled = enabled_res.returncode == 0 and enabled_res.stdout.strip() in ("enabled", "static", "indirect")
        if not timer_enabled:
            enable_res = run(["systemctl", "enable", "--now", dom.CERT_RENEW_TIMER], timeout=60)
            command = f"{install_cmd}; systemctl enable --now {dom.CERT_RENEW_TIMER}"
            if enable_res.returncode == 0:
                timer_enabled = True
            else:
                warning.append("renew_timer_failed")
        timer_active = _is_active(dom.CERT_RENEW_TIMER, run)
        if not timer_active:
            warning.append("renew_timer_inactive")
    else:
        warning.append("systemd_unavailable")
    _log_action(
        _ctx(context),
        action=action,
        params={**params, "timer_enabled": timer_enabled, "timer_active": timer_active},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=result.duration_ms,
    )
    return {
        "packages": packages,
        "certbot_installed": True,
        "timer": dom.CERT_RENEW_TIMER,
        "timer_enabled": timer_enabled,
        "timer_active": timer_active,
        "warnings": warning,
    }


# -- cert.issue ------------------------------------------------------------


def _copy_le_cert(root: Path, name: str) -> tuple[Path, Path]:
    live_crt, live_key = dom.le_live_paths(name)
    src_crt = _full(root, live_crt)
    src_key = _full(root, live_key)
    if not src_crt.is_file() or not src_key.is_file():
        raise ActionError(
            "certbot_failed",
            f"Certificat introuvable après certbot : {live_crt} ou {live_key} manquant.",
        )
    crt_rel, key_rel = cert_paths(name)
    dst_crt = _full(root, crt_rel)
    dst_key = _full(root, key_rel)
    try:
        _atomic_write(dst_crt, src_crt.read_bytes(), 0o644)
        _atomic_write(dst_key, src_key.read_bytes(), 0o600)
    except OSError as exc:
        raise ActionError("write_failed", f"Copie du certificat Let's Encrypt impossible : {exc}") from exc
    return dst_crt, dst_key


def _cert_issue(params: dict, context: dict) -> dict:
    paths = context["paths"]
    root = context["root"]
    run = context["run"]
    which = context["which"]
    action = "cert.issue"
    try:
        name = validate_name(params.get("name"))
    except SiteValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    email = params.get("email")
    if email is None:
        email = ""
    if not isinstance(email, str) or (email.strip() and not EMAIL_RE.match(email.strip())):
        raise ActionError("invalid_params", "Adresse e-mail invalide (ou vide).")
    email = email.strip()
    meta = sites_actions._read_meta(paths, name)
    server = meta.get("server") if meta.get("server") in WEB_SERVERS else "apache"
    spec = WEB_SERVERS[server]
    log_params = {"name": name, "server": server}
    domains = meta.get("domains")
    if not isinstance(domains, list) or not domains:
        raise ActionError("invalid_params", "Le site n'a aucun domaine.")
    domains = [str(d) for d in domains]
    if not meta.get("enabled", True):
        raise ActionError("site_disabled", "Le site est désactivé : active-le avant de demander un certificat Let's Encrypt.")
    binary = _server_binary(spec, which)
    if binary is None:
        raise ActionError("not_installed", f"{spec['label']} n'est pas installé.")
    certbot = which("certbot")
    if certbot is None and Path("/usr/bin/certbot").is_file():
        certbot = "/usr/bin/certbot"
    if certbot is None:
        raise ActionError("certbot_missing", "certbot n'est pas installé : installe-le depuis la page Accès et domaines.")
    if not _is_active(spec["unit"], run):
        message = (
            f"{spec['short']} n'est pas actif : le port 80 doit être joignable depuis Internet pour la vérification "
            "Let's Encrypt (http-01). Démarre le serveur web puis réessaie."
        )
        _log_failure(context, action, log_params, "vérification du port 80", "port80_blocked", message)
        raise ActionError("port80_blocked", message)
    ss = which("ss")
    if ss is not None:
        ss_res = run([ss, "-H", "-ltn"], timeout=10)
        if ss_res.returncode == 0 and (ss_res.stdout or "").strip():
            if not re.search(r"[:.]80\s", ss_res.stdout or ""):
                message = (
                    "Aucune écoute sur le port 80 : le port 80 est probablement bloqué (pare-feu, box/routeur) "
                    "ou aucun hôte virtuel n'écoute sur ce port. Ouvre le port 80 puis réessaie."
                )
                _log_failure(context, action, log_params, "vérification du port 80", "port80_blocked", message)
                raise ActionError("port80_blocked", message)
    getent = which("getent")
    if getent is not None:
        dns_res = run([getent, "ahosts", domains[0]], timeout=10)
        if dns_res.returncode != 0 or not (dns_res.stdout or "").strip():
            message = (
                f"Le domaine {domains[0]} ne se résout pas en adresse IP. Cause probable : DNS ou DNSSEC "
                "(enregistrement A/AAAA absent ou incorrect, DNSSEC mal configuré, DDNS non mis à jour). "
                "Corrige le DNS puis réessaie."
            )
            _log_failure(context, action, log_params, f"getent ahosts {domains[0]}", "dns_failed", message, dns_res.duration_ms)
            raise ActionError("dns_failed", message)
    docroot = str(meta.get("docroot") or "")
    if not docroot.startswith("/"):
        raise ActionError("invalid_params", "Dossier racine du site invalide.")
    docroot_full = _full(root, docroot)
    try:
        acme_dir = docroot_full / dom.ACME_CHALLENGE_DIR
        acme_dir.mkdir(parents=True, exist_ok=True)
        import os

        os.chmod(acme_dir, 0o755)
    except OSError as exc:
        raise ActionError("write_failed", f"Création du dossier .well-known impossible : {exc}") from exc
    restorecon = which("restorecon")
    if restorecon is not None and system_mod.selinux_state(root) is not None:
        run([restorecon, "-R", str(docroot_full / ".well-known")], timeout=60)
    certbot_args = [
        certbot,
        "certonly",
        "--webroot",
        "--webroot-path",
        str(docroot_full),
        "--cert-name",
        f"hostdeck-{name}",
        "--non-interactive",
        "--agree-tos",
        "--keep-until-expiring",
    ]
    if email:
        certbot_args += ["--email", email]
    else:
        certbot_args += ["--register-unsafely-without-email"]
    for domain in domains:
        certbot_args += ["-d", domain]
    readable = (
        f"certbot certonly --webroot --webroot-path {docroot} --cert-name hostdeck-{name} "
        "--non-interactive --agree-tos --keep-until-expiring "
        + (f"--email {email} " if email else "--register-unsafely-without-email ")
        + " ".join(f"-d {d}" for d in domains)
    )
    res = run(certbot_args, timeout=600)
    if res.returncode != 0:
        output = "\n".join(part for part in ((res.stderr or "").strip(), (res.stdout or "").strip()) if part).strip()
        code, hint = dom.classify_certbot_failure(output)
        detail = _first_line(output, 400)
        message = f"{hint} Détail : {detail}" if detail else hint
        _log_failure(context, action, log_params, readable, code, message, res.duration_ms)
        raise ActionError(code, message)
    dst_crt, _dst_key = _copy_le_cert(root, name)
    merged = {
        "name": name,
        "domains": domains,
        "docroot": docroot,
        "server": server,
        "php": meta.get("php", "none"),
        "php_pool": meta.get("php_pool", "site"),
        "redirect_https": bool(meta.get("redirect_https", False)),
        "cert": "letsencrypt",
        "enabled": bool(meta.get("enabled", True)),
        "proxies": meta.get("proxies") if isinstance(meta.get("proxies"), list) else [],
    }
    applied = sites_actions._sites_apply(merged, context, action="cert.issue")
    openssl = _openssl_binary(which)
    info = {"valid": False, "expires_at": "", "days_left": None, "expired": False}
    if openssl is not None:
        expiry = run([openssl, "x509", "-enddate", "-noout", "-in", str(dst_crt)], timeout=10)
        if expiry.returncode == 0:
            info = dom.cert_expiry_info(expiry.stdout)
    return {
        **applied,
        "cert": "letsencrypt",
        "certbot_output": _first_line(res.stdout or "", 300),
        "expires_at": info.get("expires_at") or "",
        "days_left": info.get("days_left"),
        "expired": bool(info.get("expired")),
    }


# -- cert.renew ------------------------------------------------------------


def _cert_renew(context: dict) -> dict:
    paths = context["paths"]
    root = context["root"]
    run = context["run"]
    which = context["which"]
    action = "cert.renew"
    certbot = which("certbot")
    if certbot is None and Path("/usr/bin/certbot").is_file():
        certbot = "/usr/bin/certbot"
    if certbot is None:
        raise ActionError("certbot_missing", "certbot n'est pas installé : installe-le depuis la page Accès et domaines.")
    command = "certbot renew --non-interactive"
    res = run([certbot, "renew", "--non-interactive"], timeout=900)
    if res.returncode != 0:
        output = "\n".join(part for part in ((res.stderr or "").strip(), (res.stdout or "").strip()) if part).strip()
        code, hint = dom.classify_certbot_failure(output)
        detail = _first_line(output, 400)
        message = f"{hint} Détail : {detail}" if detail else hint
        _log_failure(context, action, {}, command, code, message, res.duration_ms)
        raise ActionError(code, message)
    renewed: list[str] = []
    servers: set[str] = set()
    for data in _site_meta_entries(paths):
        if data.get("cert") != "letsencrypt":
            continue
        name = str(data.get("name") or "")
        if not name:
            continue
        live_crt, live_key = dom.le_live_paths(name)
        if not _full(root, live_crt).is_file() or not _full(root, live_key).is_file():
            continue
        try:
            _copy_le_cert(root, name)
        except ActionError:
            continue
        renewed.append(name)
        server = data.get("server")
        if server in WEB_SERVERS:
            servers.add(str(server))
    reloaded: list[str] = []
    warnings: list[str] = []
    for server in sorted(servers):
        spec = WEB_SERVERS[server]
        if _is_active(spec["unit"], run):
            reload_res = run(["systemctl", "reload", spec["unit"]], timeout=60)
            if reload_res.returncode == 0:
                reloaded.append(spec["unit"])
            else:
                warnings.append("reload_failed")
        else:
            warnings.append("server_inactive")
    openssl = _openssl_binary(which)
    expires: dict[str, dict] = {}
    for name in renewed:
        crt_rel, _key_rel = cert_paths(name)
        info = {"valid": False, "expires_at": "", "days_left": None, "expired": False}
        if openssl is not None:
            expiry = run([openssl, "x509", "-enddate", "-noout", "-in", str(_full(root, crt_rel))], timeout=10)
            if expiry.returncode == 0:
                info = dom.cert_expiry_info(expiry.stdout)
        expires[name] = info
    _log_action(
        _ctx(context),
        action=action,
        params={"renewed": renewed, "reloaded": reloaded},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=res.duration_ms,
    )
    return {
        "renewed": renewed,
        "reloaded": reloaded,
        "expires": expires,
        "output": _first_line(res.stdout or "", 400),
        "warnings": warnings,
    }
