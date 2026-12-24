"""Actions de l'assistant pour FTP et SFTP (étape 9).

Toutes les commandes sont des listes d'arguments (jamais de shell). Les mots de
passe générés passent uniquement par l'entrée standard de ``chpasswd`` et ne
sont jamais inscrits dans le journal. Cycle commun : validation → sauvegarde →
écriture atomique → test (``sshd -t`` pour SFTP) → rechargement → annulation si
échec → journal. Le reste de ``sshd_config`` n'est jamais modifié : seuls le
fichier ``/etc/ssh/sshd_config.d/hostdeck-sftp.conf`` et le dossier
``/etc/hostdeck/ftp/`` sont écrits.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from hostdeck.engine import ftp as ftp_eng
from hostdeck.engine import system as system_mod
from hostdeck.engine.databases import generate_password, secrets_dir
from hostdeck.engine.ftp import (
    FtpValidationError,
    normalize_settings,
    validate_site_for_account,
)
from hostdeck.engine.sites import GENERATED_META_MARKER, SiteValidationError, cert_paths, validate_name
from hostdeck.helper.server import ActionError, _backup_create, _first_line, _log_action

VSFTPD_FALLBACK = "/usr/sbin/vsftpd"
PROFTPD_FALLBACK = "/usr/sbin/proftpd"
SSHD_FALLBACK = "/usr/sbin/sshd"
USERADD_FALLBACK = "/usr/sbin/useradd"
USERDEL_FALLBACK = "/usr/sbin/userdel"
USERMOD_FALLBACK = "/usr/sbin/usermod"
CHPASSWD_FALLBACK = "/usr/sbin/chpasswd"
CHMOD_FALLBACK = "/usr/bin/chmod"
FIREWALL_FALLBACK = "/usr/bin/firewall-cmd"


def dispatch(action: str, params: dict, context: dict) -> dict:
    if action == "ftp.list":
        return _list(context)
    if action == "ftp.install":
        return _install(context)
    if action == "ftp.configure":
        return _configure(params, context)
    if action == "ftp.account.create":
        return _account_create(params, context, "ftp")
    if action == "sftp.account.create":
        return _account_create(params, context, "sftp")
    if action == "ftp.account.password":
        return _account_password(params, context)
    if action == "ftp.account.remove":
        return _account_remove(params, context)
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


def _snapshot(paths: list[Path]) -> dict[Path, str | None]:
    return {path: _read_text(path) for path in paths}


def _restore(snapshot: dict[Path, str | None]) -> None:
    for path, content in snapshot.items():
        try:
            if content is None:
                if path.exists():
                    path.unlink()
            else:
                _atomic_write(path, content, 0o644)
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
        backup = _backup_create({"scope": "ftp"}, context["paths"], context["root"])
    except ActionError as exc:
        _log_failure(context, action, log_params, "sauvegarde de la configuration FTP", exc.message)
        raise ActionError("backup_failed", exc.message) from exc
    return str(backup["backup"])


# -- fichiers gérés --------------------------------------------------------


def ftp_dir(paths) -> Path:
    return Path(paths.etc) / "ftp"


def config_file(paths) -> Path:
    return ftp_dir(paths) / "vsftpd.conf"


def banner_file(paths) -> Path:
    return ftp_dir(paths) / "banner.txt"


def userlist_file(paths) -> Path:
    return ftp_dir(paths) / "users.txt"


def users_config_dir(paths) -> Path:
    return ftp_dir(paths) / "users"


def settings_file(paths) -> Path:
    return ftp_dir(paths) / "settings.json"


def accounts_file(paths) -> Path:
    return ftp_dir(paths) / "accounts.json"


def sftp_config_file(context: dict) -> Path:
    return _full(context["root"], ftp_eng.SFTP_CONFIG_PATH)


def dropin_file(context: dict) -> Path:
    return _full(context["root"], ftp_eng.DROPIN_PATH)


def secret_file(paths, login: str) -> Path:
    return secrets_dir(paths) / ftp_eng.secret_file_name(login)


def load_settings(paths) -> dict:
    text = _read_text(settings_file(paths))
    if text is None:
        return ftp_eng.default_settings()
    return ftp_eng.parse_settings(text)


def load_accounts(paths) -> list[dict]:
    return ftp_eng.parse_accounts(_read_text(accounts_file(paths)) or "")


def _write_account_files(paths, accounts: list[dict]) -> None:
    _atomic_write(accounts_file(paths), ftp_eng.render_accounts(accounts), 0o644)
    _atomic_write(userlist_file(paths), ftp_eng.render_userlist([a["login"] for a in accounts if a["kind"] == "ftp"]), 0o644)
    directory = users_config_dir(paths)
    directory.mkdir(parents=True, exist_ok=True)
    wanted = {a["login"]: a for a in accounts if a["kind"] == "ftp"}
    for existing in directory.iterdir():
        if existing.is_file() and existing.name not in wanted:
            try:
                existing.unlink()
            except OSError:
                pass
    for login, account in wanted.items():
        _atomic_write(directory / login, ftp_eng.render_user_config(bool(account.get("writable"))), 0o644)


def _unit_active(run, unit: str) -> bool:
    res = run(["systemctl", "is-active", unit], timeout=15)
    return res.returncode == 0 and res.stdout.strip() == "active"


def _unit_enabled(run, unit: str) -> bool:
    res = run(["systemctl", "is-enabled", unit], timeout=15)
    return res.returncode == 0 and res.stdout.strip() in ("enabled", "enabled-runtime")


def _site_for(paths, root: Path, name: object) -> dict:
    try:
        site_name = validate_name(name)
    except SiteValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    meta = Path(paths.sites_dir) / f"{site_name}.json"
    text = _read_text(meta)
    if text is None:
        raise ActionError("unknown_site", f"Site inconnu : {site_name}")
    import json

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ActionError("unknown_site", f"Site inconnu : {site_name}") from exc
    if not isinstance(data, dict) or data.get("hostdeck_site") != GENERATED_META_MARKER or data.get("name") != site_name:
        raise ActionError("unknown_site", f"Site inconnu : {site_name}")
    try:
        docroot = ftp_eng.validate_docroot(data.get("docroot"), site_name)
    except SiteValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    crt_rel, _key_rel = cert_paths(site_name)
    return {
        "name": site_name,
        "docroot": docroot,
        "cert": str(data.get("cert") or "none"),
        "has_cert": _full(root, crt_rel).is_file(),
    }


def _certificate(context: dict, site_name: str) -> dict:
    site = _site_for(context["paths"], context["root"], site_name)
    info = ftp_eng.cert_info(site["name"])
    root = context["root"]
    if not _full(root, info["crt"]).is_file() or not _full(root, info["key"]).is_file():
        raise ActionError(
            "cert_missing",
            f"Aucun certificat n'existe pour le site {site['name']} : crée-le depuis la page Sites ou choisis un autre site.",
        )
    return info


# -- lecture ----------------------------------------------------------------


def _list(context: dict) -> dict:
    paths = context["paths"]
    which = context["which"]
    run = context["run"]
    vsftpd = _binary(which, "vsftpd", VSFTPD_FALLBACK)
    proftpd = _binary(which, "proftpd", PROFTPD_FALLBACK)
    sshd = _binary(which, "sshd", SSHD_FALLBACK)
    data: dict = {
        "installed": vsftpd is not None,
        "alt_installed": proftpd is not None and vsftpd is None,
        "version": "",
        "active": False,
        "enabled": False,
        "sshd": {"installed": sshd is not None, "active": False, "enabled": False},
        "settings": load_settings(paths),
        "accounts": [],
        "warnings": [],
    }
    if vsftpd is not None:
        version = run([vsftpd, "-v"], timeout=10)
        text = " ".join(part for part in ((version.stdout or "").strip(), (version.stderr or "").strip()) if part)
        if text:
            data["version"] = _first_line(text, 200)
        data["active"] = _unit_active(run, ftp_eng.SERVICE)
        data["enabled"] = _unit_enabled(run, ftp_eng.SERVICE)
    if sshd is not None:
        data["sshd"]["active"] = _unit_active(run, "sshd")
        data["sshd"]["enabled"] = _unit_enabled(run, "sshd")
    for account in load_accounts(paths):
        exists = run(["id", "-u", account["login"]], timeout=10).returncode == 0
        data["accounts"].append({**account, "exists": exists})
    return data


# -- installation -----------------------------------------------------------


def _install(context: dict) -> dict:
    action = "ftp.install"
    paths = context["paths"]
    which = context["which"]
    run = context["run"]
    root = context["root"]
    dnf = which("dnf") or which("dnf5")
    vsftpd = _binary(which, "vsftpd", VSFTPD_FALLBACK)
    command = "dnf install -y vsftpd && systemctl enable --now vsftpd"
    log_params = {"packages": list(ftp_eng.PACKAGES), "backup": ""}
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name
    total_ms = 0
    if vsftpd is None:
        if dnf is None:
            message = "dnf est introuvable sur cette machine."
            _log_failure(context, action, log_params, command, message)
            raise ActionError("install_failed", message)
        install = run([dnf, "install", "-y", *ftp_eng.PACKAGES], timeout=600)
        total_ms += install.duration_ms
        if install.returncode != 0:
            detail = install.stderr.strip() or install.stdout.strip() or f"Code de sortie {install.returncode}"
            _log_failure(context, action, log_params, command, detail, total_ms)
            raise ActionError("install_failed", detail)
        vsftpd = _binary(which, "vsftpd", VSFTPD_FALLBACK)
        if vsftpd is None:
            probe = run([VSFTPD_FALLBACK, "-v"], timeout=15)
            total_ms += probe.duration_ms
            if probe.returncode == 0:
                vsftpd = VSFTPD_FALLBACK
        if vsftpd is None:
            message = "vsftpd est introuvable après l'installation."
            _log_failure(context, action, log_params, command, message, total_ms)
            raise ActionError("install_failed", message)
    version_result = run([vsftpd, "-v"], timeout=15)
    total_ms += version_result.duration_ms
    if version_result.returncode != 0:
        detail = version_result.stderr.strip() or version_result.stdout.strip() or "vsftpd -v a échoué"
        _log_failure(context, action, log_params, command, detail, total_ms)
        raise ActionError("install_failed", f"vsftpd n'est pas utilisable après l'installation : {_first_line(detail)}")
    version = _first_line(" ".join(p for p in (version_result.stdout.strip(), version_result.stderr.strip()) if p), 200)

    settings = load_settings(paths)
    cert = None
    if settings.get("tls") and settings.get("cert_site"):
        try:
            cert = _certificate(context, settings["cert_site"])
        except ActionError:
            cert = None
    _atomic_write(config_file(paths), ftp_eng.render_vsftpd_config(settings, cert), 0o644)
    _atomic_write(banner_file(paths), ftp_eng.render_banner(settings["banner"]), 0o644)
    _atomic_write(settings_file(paths), ftp_eng.render_settings_file(settings), 0o644)
    _atomic_write(dropin_file(context), ftp_eng.render_dropin(), 0o644)
    _write_account_files(paths, load_accounts(paths))

    daemon = run(["systemctl", "daemon-reload"], timeout=60)
    total_ms += daemon.duration_ms
    start = run(["systemctl", "enable", "--now", ftp_eng.SERVICE], timeout=120)
    total_ms += start.duration_ms
    if start.returncode != 0 or not _unit_active(run, ftp_eng.SERVICE):
        run(["systemctl", "disable", "--now", ftp_eng.SERVICE], timeout=60)
        detail = start.stderr.strip() or f"Code de sortie {start.returncode}"
        _log_failure(context, action, log_params, command, detail, total_ms)
        raise ActionError("start_failed", f"vsftpd est installé, mais n'a pas démarré : {_first_line(detail)}")
    _log_action(
        _ctx(context),
        action=action,
        params=log_params,
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=total_ms,
    )
    return {"packages": list(ftp_eng.PACKAGES), "version": version, "active": True, "backup": backup_name}


# -- configuration ----------------------------------------------------------


def _apply_firewall(context: dict, settings: dict) -> dict:
    which = context["which"]
    run = context["run"]
    cmd = _binary(which, "firewall-cmd", FIREWALL_FALLBACK)
    if cmd is None:
        return {"available": False, "opened": False}
    state = run([cmd, "--state"], timeout=10)
    if not (state.returncode == 0 and state.stdout.strip() == "running"):
        return {"available": False, "opened": False}
    spec = f"{ftp_eng.passive_port_spec(settings)}/tcp"
    add = run([cmd, "--permanent", f"--add-port={spec}"], timeout=20)
    if add.returncode != 0:
        detail = add.stderr.strip() or f"Code de sortie {add.returncode}"
        raise ActionError("command_failed", f"Ouverture des ports passifs impossible : {_first_line(detail)}")
    reload_result = run([cmd, "--reload"], timeout=30)
    if reload_result.returncode != 0:
        detail = reload_result.stderr.strip() or f"Code de sortie {reload_result.returncode}"
        raise ActionError("command_failed", f"Rechargement de firewalld impossible : {_first_line(detail)}")
    return {"available": True, "opened": True, "port": spec}


def _configure(params: dict, context: dict) -> dict:
    action = "ftp.configure"
    paths = context["paths"]
    which = context["which"]
    run = context["run"]
    try:
        clean = normalize_settings(params)
    except FtpValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    vsftpd = _binary(which, "vsftpd", VSFTPD_FALLBACK)
    if vsftpd is None:
        raise ActionError("not_installed", "vsftpd n'est pas installé. Installe-le depuis la page FTP.")
    cert = _certificate(context, clean["cert_site"]) if clean["tls"] else None
    command = (
        "écriture de /etc/hostdeck/ftp/vsftpd.conf, banner.txt, settings.json, "
        "users/ et /etc/systemd/system/vsftpd.service.d/hostdeck.conf"
    )
    log_params = {
        "tls": clean["tls"],
        "force_tls": clean["force_tls"],
        "cert_site": clean["cert_site"],
        "passive_min": clean["passive_min"],
        "passive_max": clean["passive_max"],
        "max_per_ip": clean["max_per_ip"],
        "max_rate_kb": clean["max_rate_kb"],
        "backup": "",
    }
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name
    snapshot = _snapshot(
        [
            config_file(paths),
            banner_file(paths),
            settings_file(paths),
            dropin_file(context),
            userlist_file(paths),
        ]
    )
    was_active = _unit_active(run, ftp_eng.SERVICE)
    try:
        _atomic_write(config_file(paths), ftp_eng.render_vsftpd_config(clean, cert), 0o644)
        _atomic_write(banner_file(paths), ftp_eng.render_banner(clean["banner"]), 0o644)
        _atomic_write(settings_file(paths), ftp_eng.render_settings_file(clean), 0o644)
        _atomic_write(dropin_file(context), ftp_eng.render_dropin(), 0o644)
        firewall = _apply_firewall(context, clean)
        if was_active:
            run(["systemctl", "daemon-reload"], timeout=60)
            restart = run(["systemctl", "restart", ftp_eng.SERVICE], timeout=90)
            if restart.returncode != 0 or not _unit_active(run, ftp_eng.SERVICE):
                detail = restart.stderr.strip() or f"Code de sortie {restart.returncode}"
                raise ActionError("reload_failed", f"vsftpd n'a pas redémarré avec la nouvelle configuration : {_first_line(detail)}")
    except ActionError as exc:
        _restore(snapshot)
        if was_active:
            run(["systemctl", "daemon-reload"], timeout=60)
            run(["systemctl", "restart", ftp_eng.SERVICE], timeout=90)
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
        "reloaded": was_active,
        "firewall": firewall,
        "cert": cert,
    }


# -- comptes ----------------------------------------------------------------


def _login_exists(run, login: str) -> bool:
    return run(["id", "-u", login], timeout=10).returncode == 0


def _create_user(context: dict, login: str, docroot: str, comment: str) -> None:
    which = context["which"]
    useradd = _binary(which, "useradd", USERADD_FALLBACK)
    if useradd is None:
        raise ActionError("command_failed", "useradd est introuvable sur cette machine.")
    res = context["run"](
        [useradd, "--no-create-home", "--home-dir", docroot, "--shell", ftp_eng.NOLOGIN_SHELL, "--comment", comment, login],
        timeout=60,
    )
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"Code de sortie {res.returncode}"
        raise ActionError("command_failed", f"Création du compte {login} impossible : {_first_line(detail)}")


def _set_password(context: dict, login: str, password: str) -> None:
    which = context["which"]
    chpasswd = _binary(which, "chpasswd", CHPASSWD_FALLBACK)
    if chpasswd is None:
        raise ActionError("command_failed", "chpasswd est introuvable sur cette machine.")
    res = context["run"]([chpasswd], timeout=30, input_text=f"{login}:{password}\n")
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"Code de sortie {res.returncode}"
        raise ActionError("command_failed", f"Définition du mot de passe impossible pour {login} : {_first_line(detail)}")


def _delete_user(context: dict, login: str) -> None:
    which = context["which"]
    userdel = _binary(which, "userdel", USERDEL_FALLBACK)
    if userdel is None:
        raise ActionError("command_failed", "userdel est introuvable sur cette machine.")
    res = context["run"]([userdel, login], timeout=60)
    if res.returncode != 0 and _login_exists(context["run"], login):
        detail = res.stderr.strip() or f"Code de sortie {res.returncode}"
        raise ActionError("command_failed", f"Suppression du compte {login} impossible : {_first_line(detail)}")


def _grant_write(context: dict, login: str, docroot: str) -> None:
    which = context["which"]
    run = context["run"]
    usermod = _binary(which, "usermod", USERMOD_FALLBACK)
    chmod = _binary(which, "chmod", CHMOD_FALLBACK)
    if usermod is None or chmod is None:
        raise ActionError("command_failed", "usermod ou chmod est introuvable sur cette machine.")
    res = run([usermod, "-aG", ftp_eng.SFTP_GROUP, login], timeout=30)
    if res.returncode != 0:
        detail = res.stderr.strip() or f"Code de sortie {res.returncode}"
        raise ActionError("command_failed", f"Ajout de {login} au groupe {ftp_eng.SFTP_GROUP} impossible : {_first_line(detail)}")
    res = run([chmod, "-R", "g+rwX", docroot], timeout=60)
    if res.returncode != 0:
        detail = res.stderr.strip() or f"Code de sortie {res.returncode}"
        raise ActionError("command_failed", f"Ajustement des droits du dossier {docroot} impossible : {_first_line(detail)}")


def _reload_sshd(context: dict, snapshot: dict, login: str, action: str, log_params: dict, command: str) -> None:
    """Teste sshd puis recharge ; annule le fichier et le compte si échec."""
    run = context["run"]
    sshd = _binary(context["which"], "sshd", SSHD_FALLBACK)
    test = run([sshd, "-t"], timeout=30)
    if test.returncode != 0:
        detail = test.stderr.strip() or test.stdout.strip() or f"Code de sortie {test.returncode}"
        _restore(snapshot)
        _delete_user(context, login)
        _log_failure(context, action, log_params, command, detail)
        raise ActionError("config_test_failed", f"sshd -t a échoué, le compte {login} a été annulé : {_first_line(detail)}")
    reload_result = run(["systemctl", "reload", "sshd"], timeout=60)
    if reload_result.returncode != 0:
        detail = reload_result.stderr.strip() or f"Code de sortie {reload_result.returncode}"
        _restore(snapshot)
        _delete_user(context, login)
        run(["systemctl", "reload", "sshd"], timeout=60)
        _log_failure(context, action, log_params, command, detail)
        raise ActionError("reload_failed", f"Rechargement de sshd impossible, le compte {login} a été annulé : {_first_line(detail)}")


def _account_create(params: dict, context: dict, kind: str) -> dict:
    action = "ftp.account.create" if kind == "ftp" else "sftp.account.create"
    paths = context["paths"]
    which = context["which"]
    run = context["run"]
    try:
        clean = validate_site_for_account(params)
    except FtpValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    login = clean["login"]
    if _binary(which, "vsftpd", VSFTPD_FALLBACK) is None and kind == "ftp":
        raise ActionError("not_installed", "vsftpd n'est pas installé. Installe-le depuis la page FTP.")
    if _binary(which, "sshd", SSHD_FALLBACK) is None and kind == "sftp":
        raise ActionError("sshd_unavailable", "sshd n'est pas installé : SFTP est indisponible.")
    if any(account["login"] == login for account in load_accounts(paths)) or _login_exists(run, login):
        message = f"Le compte {login} existe déjà."
        _log_failure(context, action, {"login": login, "site": clean["site"], "backup": ""}, "useradd", message)
        raise ActionError("account_exists", message)
    site = _site_for(paths, context["root"], clean["site"])
    docroot = site["docroot"]
    writable = clean["writable"]
    password = generate_password()
    created_at = ftp_eng.now_iso()
    account = {
        "login": login,
        "kind": kind,
        "site": site["name"],
        "docroot": docroot,
        "writable": writable,
        "created_at": created_at,
    }
    parts = [
        f"useradd --no-create-home --home-dir {docroot} --shell {ftp_eng.NOLOGIN_SHELL} {login}",
        "chpasswd (mot de passe généré sur l'entrée standard)",
    ]
    if writable:
        parts += [f"usermod -aG {ftp_eng.SFTP_GROUP} {login}", f"chmod -R g+rwX {docroot}"]
    if kind == "sftp":
        parts += [f"écriture de {ftp_eng.SFTP_CONFIG_PATH} (internal-sftp, chroot)", "sshd -t", "systemctl reload sshd"]
    else:
        parts += ["écriture de /etc/hostdeck/ftp/users.txt et users/<compte> (chroot obligatoire, sans shell)", "systemctl restart vsftpd"]
    command = " ; ".join(parts)
    log_params = {"login": login, "kind": kind, "site": site["name"], "writable": writable, "backup": ""}
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name

    accounts = load_accounts(paths)
    changed_paths = [accounts_file(paths), userlist_file(paths)]
    if kind == "sftp":
        changed_paths.append(sftp_config_file(context))
    else:
        changed_paths.append(users_config_dir(paths) / login)
    snapshot = _snapshot(changed_paths)
    was_active = _unit_active(run, ftp_eng.SERVICE) if kind == "ftp" else False
    try:
        _create_user(context, login, docroot, "HostDeck FTP" if kind == "ftp" else "HostDeck SFTP")
    except ActionError as exc:
        _log_failure(context, action, log_params, command, exc.message)
        raise
    try:
        _set_password(context, login, password)
        if not _login_exists(run, login):
            raise ActionError("verify_failed", f"Le compte {login} est introuvable après sa création ; elle a été annulée.")
        if writable:
            _grant_write(context, login, docroot)
        updated = [*accounts, account]
        _write_account_files(paths, updated)
        if kind == "sftp":
            _atomic_write(sftp_config_file(context), ftp_eng.render_sftp_config(updated), 0o644)
        if kind == "ftp" and was_active:
            restart = run(["systemctl", "restart", ftp_eng.SERVICE], timeout=90)
            if restart.returncode != 0 or not _unit_active(run, ftp_eng.SERVICE):
                detail = restart.stderr.strip() or f"Code de sortie {restart.returncode}"
                raise ActionError("reload_failed", f"vsftpd n'a pas redémarré : {_first_line(detail)}")
    except ActionError as exc:
        _restore(snapshot)
        _delete_user(context, login)
        if kind == "ftp" and was_active:
            run(["systemctl", "restart", ftp_eng.SERVICE], timeout=90)
        _log_failure(context, action, log_params, command, exc.message)
        raise
    if kind == "sftp":
        _reload_sshd(context, snapshot, login, action, log_params, command)
    secret_path = secret_file(paths, login)
    _atomic_write(secret_path, ftp_eng.render_secret(login, kind, site["name"], docroot, password, created_at), 0o600)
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
        "login": login,
        "kind": kind,
        "site": site["name"],
        "docroot": docroot,
        "writable": writable,
        "password": password,
        "secret_path": str(secret_path),
        "backup": backup_name,
        "command": command,
    }


def _account_password(params: dict, context: dict) -> dict:
    action = "ftp.account.password"
    paths = context["paths"]
    try:
        login = ftp_eng.validate_login(params.get("login"))
    except FtpValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    accounts = load_accounts(paths)
    account = next((item for item in accounts if item["login"] == login), None)
    if account is None:
        raise ActionError("unknown_account", f"Compte inconnu : {login}")
    command = "chpasswd (nouveau mot de passe généré sur l'entrée standard)"
    log_params = {"login": login, "kind": account["kind"], "backup": ""}
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name
    password = generate_password()
    created_at = ftp_eng.now_iso()
    try:
        _set_password(context, login, password)
    except ActionError as exc:
        _log_failure(context, action, log_params, command, exc.message)
        raise
    secret_path = secret_file(paths, login)
    _atomic_write(secret_path, ftp_eng.render_secret(login, account["kind"], account["site"], account["docroot"], password, created_at), 0o600)
    _log_action(
        _ctx(context),
        action=action,
        params=log_params,
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=0,
    )
    return {"login": login, "password": password, "secret_path": str(secret_path), "backup": backup_name}


def _account_remove(params: dict, context: dict) -> dict:
    action = "ftp.account.remove"
    paths = context["paths"]
    run = context["run"]
    try:
        login = ftp_eng.validate_login(params.get("login"))
    except FtpValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    accounts = load_accounts(paths)
    account = next((item for item in accounts if item["login"] == login), None)
    if account is None:
        raise ActionError("unknown_account", f"Compte inconnu : {login}")
    kind = account["kind"]
    command = f"userdel {login} ; mise à jour de la configuration {'sshd (sshd -t, reload)' if kind == 'sftp' else 'vsftpd (restart)'}"
    log_params = {"login": login, "kind": kind, "site": account["site"], "backup": ""}
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name
    remaining = [item for item in accounts if item["login"] != login]
    changed_paths = [accounts_file(paths), userlist_file(paths)]
    if kind == "sftp":
        changed_paths.append(sftp_config_file(context))
    else:
        changed_paths.append(users_config_dir(paths) / login)
    snapshot = _snapshot(changed_paths)
    was_active = _unit_active(run, ftp_eng.SERVICE) if kind == "ftp" else False

    # 1) Mise à jour de la configuration puis test/rechargement avant de supprimer le compte.
    try:
        if kind == "sftp":
            _atomic_write(sftp_config_file(context), ftp_eng.render_sftp_config(remaining), 0o644)
            sshd = _binary(context["which"], "sshd", SSHD_FALLBACK)
            test = run([sshd, "-t"], timeout=30)
            if test.returncode != 0:
                detail = test.stderr.strip() or test.stdout.strip() or f"Code de sortie {test.returncode}"
                raise ActionError("config_test_failed", f"sshd -t a échoué, le compte {login} n'a pas été supprimé : {_first_line(detail)}")
            reload_result = run(["systemctl", "reload", "sshd"], timeout=60)
            if reload_result.returncode != 0:
                detail = reload_result.stderr.strip() or f"Code de sortie {reload_result.returncode}"
                raise ActionError("reload_failed", f"Rechargement de sshd impossible, le compte {login} n'a pas été supprimé : {_first_line(detail)}")
        else:
            _write_account_files(paths, remaining)
            if was_active:
                restart = run(["systemctl", "restart", ftp_eng.SERVICE], timeout=90)
                if restart.returncode != 0 or not _unit_active(run, ftp_eng.SERVICE):
                    detail = restart.stderr.strip() or f"Code de sortie {restart.returncode}"
                    raise ActionError("reload_failed", f"vsftpd n'a pas redémarré, le compte {login} n'a pas été supprimé : {_first_line(detail)}")
    except ActionError as exc:
        _restore(snapshot)
        if kind == "ftp" and was_active:
            run(["systemctl", "restart", ftp_eng.SERVICE], timeout=90)
        _log_failure(context, action, log_params, command, exc.message)
        raise

    # 2) Suppression du compte système (sans toucher au dossier du site) et du secret.
    try:
        _delete_user(context, login)
    except ActionError as exc:
        _restore(snapshot)
        if kind == "ftp" and was_active:
            run(["systemctl", "restart", ftp_eng.SERVICE], timeout=90)
        if kind == "sftp":
            run(["systemctl", "reload", "sshd"], timeout=60)
        _log_failure(context, action, log_params, command, exc.message)
        raise
    if _login_exists(run, login):
        if kind == "ftp":
            _write_account_files(paths, accounts)
        else:
            _atomic_write(sftp_config_file(context), ftp_eng.render_sftp_config(accounts), 0o644)
            run(["systemctl", "reload", "sshd"], timeout=60)
        message = f"Le compte {login} existe toujours après sa suppression."
        _log_failure(context, action, log_params, command, message)
        raise ActionError("verify_failed", message)
    try:
        secret_file(paths, login).unlink()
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
    return {"login": login, "kind": kind, "site": account["site"], "removed": True, "backup": backup_name, "docroot": account["docroot"]}
