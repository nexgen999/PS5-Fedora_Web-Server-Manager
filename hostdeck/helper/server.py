"""Exécution contrôlée des actions de l'assistant.

Aucune commande n'est passée par un shell : chaque action construit une liste
d'arguments à partir de valeurs validées. L'assistant refuse une action
privilégiée s'il n'est pas root.
"""

from __future__ import annotations

import json
import os
import pwd
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from hostdeck.core.paths import Paths
from hostdeck.engine import system as system_mod
from hostdeck.engine.journal import Journal, JournalEntry, now_iso
from hostdeck.engine.webserver import WEB_SERVER_IDS, WEB_SERVERS
from hostdeck.helper.actions import (
    ACTIONS,
    BACKUP_SOURCES,
    FIREWALL_SERVICES,
    HELPER_DEFAULT_PATH,
    MAX_BACKUPS_PER_SCOPE,
    MAX_UNITS_PER_CALL,
    SERVICE_VERBS,
    UNIT_WHITELIST,
)


class ActionError(Exception):
    """Erreur connue, renvoyée à l'application avec un code stable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    duration_ms: int


def run_command(argv: list[str], timeout: int = 60, input_text: str | None = None) -> CommandResult:
    start = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return CommandResult(
            returncode=proc.returncode,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
            duration_ms=int((time.monotonic() - start) * 1000),
        )
    except FileNotFoundError:
        return CommandResult(127, "", f"Commande introuvable : {argv[0]}", int((time.monotonic() - start) * 1000))
    except subprocess.TimeoutExpired:
        return CommandResult(124, "", "Délai d'attente dépassé.", int((time.monotonic() - start) * 1000))
    except OSError as exc:
        return CommandResult(126, "", str(exc), int((time.monotonic() - start) * 1000))


def helper_path() -> str:
    return os.environ.get("HOSTDECK_HELPER_PATH", HELPER_DEFAULT_PATH)


def execute(
    action: str,
    params: dict | None = None,
    *,
    paths: Paths | None = None,
    is_root: bool | None = None,
    journal: Journal | None = None,
    run=run_command,
    root: Path = Path("/"),
    which=shutil.which,
    root_user: str | None = None,
) -> dict:
    """Exécute une action autorisée et retourne ses données."""
    paths = paths or Paths.default()
    params = {} if params is None else params
    if not isinstance(params, dict):
        raise ActionError("invalid_params", "Paramètres invalides.")
    spec = ACTIONS.get(action)
    if spec is None:
        raise ActionError("unknown_action", f"Action inconnue : {action}")
    if is_root is None:
        is_root = os.geteuid() == 0
    if spec.needs_root and not is_root:
        raise ActionError("root_required", "Droits administrateur requis.")

    context = {
        "paths": paths,
        "journal": journal,
        "run": run,
        "root": root,
        "which": which,
        "root_user": root_user,
    }
    if action == "system.info":
        return _system_info(paths, run, root, which)
    if action == "systemd.status":
        return _systemd_status(params, root, which, run)
    if action == "systemd.control":
        return _systemd_control(params, paths, journal, run, root, root_user)
    if action == "webserver.test":
        return _webserver_test(params, **context)
    if action == "webserver.install":
        return _webserver_install(params, **context)
    if action == "webserver.switch":
        return _webserver_switch(params, **context)
    if action == "firewall.web_status":
        return _firewall_web_status(which, run)
    if action == "firewall.open_web":
        return _firewall_open_web(paths, journal, run, which, root_user)
    if action == "backup.list":
        return _backup_list(params, paths)
    if action == "backup.create":
        return _backup_create(params, paths, root)
    if action.startswith("sites.") or action.startswith("proxy.") or action in ("site.test", "php85.install", "selinux.fcontext"):
        from hostdeck.helper import sites_actions

        return sites_actions.dispatch(action, params, context)
    if action.startswith("ddns.") or action.startswith("cert."):
        from hostdeck.helper import domain_actions

        return domain_actions.dispatch(action, params, context)
    if action.startswith("php."):
        from hostdeck.helper import php_actions

        return php_actions.dispatch(action, params, context)
    if action.startswith("db."):
        from hostdeck.helper import db_actions

        return db_actions.dispatch(action, params, context)
    if action.startswith("apps."):
        from hostdeck.helper import app_actions

        return app_actions.dispatch(action, params, context)
    if action.startswith("containers."):
        from hostdeck.helper import container_actions

        return container_actions.dispatch(action, params, context)
    if action.startswith("ftp.") or action.startswith("sftp."):
        from hostdeck.helper import ftp_actions

        return ftp_actions.dispatch(action, params, context)
    if action.startswith("mail."):
        from hostdeck.helper import mail_actions

        return mail_actions.dispatch(action, params, context)
    raise ActionError("unknown_action", f"Action inconnue : {action}")  # pragma: no cover


# -- utilitaires -----------------------------------------------------------


def _log_action(
    context: dict,
    *,
    action: str,
    params: dict,
    command: str,
    ok: bool,
    exit_code: int | None,
    duration_ms: int | None,
    error: str | None = None,
) -> None:
    """Écrit une entrée dans le journal système (jamais bloquant)."""
    entry = JournalEntry(
        ts=now_iso(),
        user=context.get("root_user") or _log_user(),
        action=action,
        params=params,
        command=command,
        exit_code=exit_code,
        duration_ms=duration_ms,
        ok=ok,
        privileged=True,
        error=None if ok else (error or None),
    )
    log = context.get("journal") or Journal(context["paths"])
    try:
        log.append(entry, privileged=True)
    except OSError:
        pass


def _first_line(text: str, limit: int = 500) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


# -- actions de lecture ----------------------------------------------------


def _system_info(paths: Paths, run, root: Path, which) -> dict:
    info = system_mod.read_system_info(root)
    info["firewalld"] = system_mod.detect_firewalld(
        which=which, run=lambda argv: run(argv, timeout=5)
    )
    info["pkexec_path"] = which("pkexec")
    info["helper_path"] = helper_path()
    info["helper_installed"] = Path(info["helper_path"]).exists()
    return info


def _validate_units(params: dict) -> list[str]:
    units = params.get("units")
    if not isinstance(units, list) or not units or len(units) > MAX_UNITS_PER_CALL:
        raise ActionError("invalid_params", "Liste d'unités invalide.")
    clean: list[str] = []
    for unit in units:
        if not isinstance(unit, str) or unit not in UNIT_WHITELIST:
            raise ActionError("unit_not_allowed", "Unité systemd non autorisée.")
        if unit not in clean:
            clean.append(unit)
    return clean


def _unknown_units(units: list[str], which) -> dict:
    return {
        unit: {
            "installed": which(UNIT_WHITELIST[unit]) is not None,
            "active": None,
            "enabled": None,
            "load": None,
        }
        for unit in units
    }


def _systemd_status(params: dict, root: Path, which, run) -> dict:
    units = _validate_units(params)
    if not system_mod.systemd_running(root):
        return {"systemd": False, "units": _unknown_units(units, which)}
    result = run(
        [
            "systemctl",
            "show",
            *units,
            "--property=Id,LoadState,ActiveState,SubState,UnitFileState",
            "--no-pager",
        ],
        timeout=15,
    )
    if result.returncode != 0:
        return {"systemd": False, "units": _unknown_units(units, which)}
    parsed: dict[str, dict[str, str]] = {}
    current: dict[str, str] = {}
    for line in result.stdout.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key == "Id":
            if current:
                _store_parsed(parsed, current)
            current = {"Id": value}
        else:
            current[key] = value
    if current:
        _store_parsed(parsed, current)

    out: dict[str, dict] = {}
    for unit in units:
        item = parsed.get(unit)
        if item is None:
            out[unit] = _unknown_units([unit], which)[unit]
            continue
        load = item.get("LoadState") or ""
        installed = load not in ("not-found", "")
        out[unit] = {
            "installed": installed,
            "active": item.get("ActiveState") if installed else None,
            "enabled": item.get("UnitFileState") if installed else None,
            "load": load or None,
        }
    return {"systemd": True, "units": out}


def _store_parsed(parsed: dict[str, dict[str, str]], block: dict[str, str]) -> None:
    unit_id = block.get("Id", "")
    name = unit_id[:-8] if unit_id.endswith(".service") else unit_id
    if name:
        parsed[name] = block


def _firewall_cmd(which) -> str | None:
    found = which("firewall-cmd")
    if found:
        return found
    default = "/usr/bin/firewall-cmd"
    return default if Path(default).is_file() else None


def _firewall_web_status(which, run) -> dict:
    cmd = _firewall_cmd(which)
    if cmd is None:
        return {"installed": False, "running": False, "http": None, "https": None}
    state = run([cmd, "--state"], timeout=10)
    running = state.returncode == 0 and state.stdout.strip() == "running"
    if not running:
        return {"installed": True, "running": False, "http": None, "https": None}
    result: dict = {"installed": True, "running": True}
    for service in FIREWALL_SERVICES:
        res = run([cmd, "--permanent", f"--query-service={service}"], timeout=10)
        if res.returncode == 0:
            result[service] = True
        elif res.returncode == 1:
            result[service] = False
        else:
            result[service] = None
    return result


def _backup_list(params: dict, paths: Paths) -> dict:
    limit = params.get("limit", 5)
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 50):
        raise ActionError("invalid_params", "Limite de sauvegardes invalide.")
    try:
        entries = list(paths.backups_dir.iterdir())
    except FileNotFoundError:
        return {"backups": [], "readable": True}
    except OSError:
        return {"backups": [], "readable": False}
    backups: list[dict] = []
    for entry in entries:
        if not entry.is_dir():
            continue
        manifest = entry / "manifest.json"
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        items = data.get("items")
        backups.append(
            {
                "name": entry.name,
                "scope": str(data.get("scope") or entry.name.split("-")[0]),
                "created_at": str(data.get("created_at") or ""),
                "items": items if isinstance(items, list) else [],
            }
        )
    backups.sort(key=lambda item: item["name"], reverse=True)
    return {"backups": backups[:limit], "readable": True}


# -- systemd.control -------------------------------------------------------


def _systemd_control(
    params: dict,
    paths: Paths,
    journal: Journal | None,
    run,
    root: Path,
    root_user: str | None,
) -> dict:
    verb = params.get("verb")
    unit = params.get("unit")
    if verb not in SERVICE_VERBS:
        raise ActionError("invalid_verb", "Verbe d'action invalide.")
    if not isinstance(unit, str) or unit not in UNIT_WHITELIST:
        raise ActionError("unit_not_allowed", "Unité systemd non autorisée.")
    command = f"systemctl {verb} {unit}"
    if not system_mod.systemd_running(root):
        raise ActionError("systemd_unavailable", "systemd n'est pas actif sur cette machine.")
    result = run(["systemctl", verb, unit], timeout=90)
    ok = result.returncode == 0
    context = {"paths": paths, "journal": journal, "root_user": root_user}
    _log_action(
        context,
        action="systemd.control",
        params={"verb": verb, "unit": unit},
        command=command,
        ok=ok,
        exit_code=result.returncode,
        duration_ms=result.duration_ms,
        error=None if ok else _first_line(result.stderr.strip() or f"Code de sortie {result.returncode}"),
    )
    if not ok:
        raise ActionError(
            "command_failed",
            result.stderr.strip() or f"La commande a échoué (code {result.returncode}).",
        )
    return {"verb": verb, "unit": unit, "exit_code": result.returncode}


# -- serveur web -----------------------------------------------------------


def _server_spec(server_id) -> dict:
    if not isinstance(server_id, str) or server_id not in WEB_SERVER_IDS:
        raise ActionError("invalid_params", "Serveur web invalide.")
    return WEB_SERVERS[server_id]


def _server_binary(spec: dict, which) -> str | None:
    found = which(spec["binary"])
    if found:
        return found
    return spec["path"] if Path(spec["path"]).is_file() else None


def _config_test(spec: dict, binary: str, run) -> tuple[CommandResult, str, bool]:
    result = run([binary, "-t"], timeout=30)
    output = "\n".join(part for part in (result.stdout.strip(), result.stderr.strip()) if part).strip()
    return result, output, result.returncode == 0


def _is_active(unit: str, run) -> bool:
    res = run(["systemctl", "is-active", unit], timeout=15)
    return res.returncode == 0 and res.stdout.strip() == "active"


def _is_enabled(unit: str, run) -> bool:
    res = run(["systemctl", "is-enabled", unit], timeout=15)
    return res.returncode == 0 and res.stdout.strip() in ("enabled", "enabled-runtime")


def _webserver_test(params: dict, **context) -> dict:
    spec = _server_spec(params.get("server"))
    which, run = context["which"], context["run"]
    binary = _server_binary(spec, which)
    if binary is None:
        raise ActionError("not_installed", f"{spec['label']} n'est pas installé.")
    result, output, passed = _config_test(spec, binary, run)
    _log_action(
        context,
        action="webserver.test",
        params={"server": spec["id"]},
        command=f"{binary} -t",
        ok=passed,
        exit_code=result.returncode,
        duration_ms=result.duration_ms,
        error=None if passed else _first_line(output or f"Code de sortie {result.returncode}"),
    )
    return {"server": spec["id"], "passed": passed, "exit_code": result.returncode, "output": output}


def _webserver_install(params: dict, **context) -> dict:
    spec = _server_spec(params.get("server"))
    other = WEB_SERVERS["nginx" if spec["id"] == "apache" else "apache"]
    which, run = context["which"], context["run"]
    dnf = which("dnf") or which("dnf5")
    if dnf is None:
        raise ActionError("install_failed", "dnf est introuvable sur cette machine.")
    packages = list(spec["packages"])
    base_command = f"dnf install -y {' '.join(packages)}"
    install = run([dnf, "install", "-y", *packages], timeout=900)
    if install.returncode != 0:
        detail = install.stderr.strip() or install.stdout.strip() or f"Code de sortie {install.returncode}"
        _log_action(
            context,
            action="webserver.install",
            params={"server": spec["id"]},
            command=base_command,
            ok=False,
            exit_code=install.returncode,
            duration_ms=install.duration_ms,
            error=_first_line(detail),
        )
        raise ActionError("install_failed", detail)

    binary = _server_binary(spec, which)
    if binary is None:
        _log_action(
            context,
            action="webserver.install",
            params={"server": spec["id"]},
            command=base_command,
            ok=False,
            exit_code=127,
            duration_ms=install.duration_ms,
            error=f"binaire {spec['binary']} introuvable après installation",
        )
        raise ActionError("install_failed", f"Le binaire {spec['binary']} est introuvable après l'installation.")

    test_result, test_output, passed = _config_test(spec, binary, run)
    if not passed:
        detail = test_output or f"Code de sortie {test_result.returncode}"
        _log_action(
            context,
            action="webserver.install",
            params={"server": spec["id"]},
            command=base_command,
            ok=False,
            exit_code=test_result.returncode,
            duration_ms=install.duration_ms + test_result.duration_ms,
            error=_first_line(detail),
        )
        raise ActionError("config_test_failed", detail)

    started = False
    note: str | None = None
    command = base_command
    total_ms = install.duration_ms + test_result.duration_ms

    if _is_active(other["unit"], run) or _is_enabled(other["unit"], run):
        note = "other_active"
    else:
        command = f"{base_command} && systemctl enable --now {spec['unit']}"
        start = run(["systemctl", "enable", "--now", spec["unit"]], timeout=120)
        total_ms += start.duration_ms
        if start.returncode != 0:
            run(["systemctl", "disable", "--now", spec["unit"]], timeout=60)
            detail = start.stderr.strip() or f"Code de sortie {start.returncode}"
            _log_action(
                context,
                action="webserver.install",
                params={"server": spec["id"]},
                command=command,
                ok=False,
                exit_code=start.returncode,
                duration_ms=total_ms,
                error=_first_line(detail),
            )
            raise ActionError(
                "start_failed",
                f"Les paquets sont installés, mais {spec['short']} n'a pas démarré : {detail}",
            )
        started = True

    _log_action(
        context,
        action="webserver.install",
        params={"server": spec["id"], "started": started},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=total_ms,
    )
    return {
        "server": spec["id"],
        "packages": packages,
        "started": started,
        "note": note,
        "test_output": test_output,
    }


def _webserver_switch(params: dict, **context) -> dict:
    src = _server_spec(params.get("from"))
    dst = _server_spec(params.get("to"))
    if src["id"] == dst["id"]:
        raise ActionError("invalid_params", "Le serveur source et le serveur cible sont identiques.")
    which, run, root = context["which"], context["run"], context["root"]
    dst_binary = _server_binary(dst, which)
    if dst_binary is None:
        raise ActionError("not_installed", f"{dst['label']} n'est pas installé.")
    src_installed = _server_binary(src, which) is not None

    if src_installed:
        command = f"systemctl disable --now {src['unit']}; systemctl enable --now {dst['unit']}"
    else:
        command = f"systemctl enable --now {dst['unit']}"
    log_params = {"from": src["id"], "to": dst["id"]}

    # 1) Test de la configuration cible avant tout changement.
    test_result, test_output, passed = _config_test(dst, dst_binary, run)
    if not passed:
        detail = test_output or f"Code de sortie {test_result.returncode}"
        _log_action(
            context,
            action="webserver.switch",
            params=log_params,
            command=f"{dst_binary} -t",
            ok=False,
            exit_code=test_result.returncode,
            duration_ms=test_result.duration_ms,
            error=_first_line(detail),
        )
        raise ActionError(
            "config_test_failed",
            f"{dst['short']} n'a pas passé le test de configuration : {detail}",
        )

    # 2) Sauvegarde de la configuration avant modification.
    try:
        backup = _backup_create({"scope": "webserver"}, context["paths"], root)
    except ActionError as exc:
        _log_action(
            context,
            action="webserver.switch",
            params=log_params,
            command="sauvegarde de la configuration",
            ok=False,
            exit_code=1,
            duration_ms=test_result.duration_ms,
            error=_first_line(exc.message),
        )
        raise ActionError("backup_failed", exc.message) from exc
    total_ms = test_result.duration_ms
    log_params = {**log_params, "backup": backup["backup"]}

    # 3) État de la source pour pouvoir revenir en arrière.
    if src_installed:
        src_active = _is_active(src["unit"], run)
        src_enabled = _is_enabled(src["unit"], run)
    else:
        src_active, src_enabled = False, False

    # 4) Arrêt de la source.
    if src_installed:
        stop = run(["systemctl", "disable", "--now", src["unit"]], timeout=120)
        total_ms += stop.duration_ms
        if stop.returncode != 0:
            detail = stop.stderr.strip() or f"Code de sortie {stop.returncode}"
            _log_action(
                context,
                action="webserver.switch",
                params=log_params,
                command=command,
                ok=False,
                exit_code=stop.returncode,
                duration_ms=total_ms,
                error=_first_line(detail),
            )
            raise ActionError(
                "stop_failed",
                f"Impossible d'arrêter {src['short']} : {detail}. Aucun changement n'a été fait.",
            )

    # 5) Démarrage de la cible ; en cas d'échec, remise en état de la source.
    start = run(["systemctl", "enable", "--now", dst["unit"]], timeout=120)
    total_ms += start.duration_ms
    if start.returncode != 0:
        detail = start.stderr.strip() or f"Code de sortie {start.returncode}"
        run(["systemctl", "disable", "--now", dst["unit"]], timeout=60)
        notes: list[str] = []
        if src_active:
            rollback = run(["systemctl", "enable", "--now", src["unit"]], timeout=120)
            if rollback.returncode == 0:
                notes.append(f"{src['short']} a été remis en service.")
            else:
                notes.append(
                    f"La remise en service de {src['short']} a échoué "
                    f"({rollback.stderr.strip() or rollback.returncode})."
                )
        elif src_enabled:
            rollback = run(["systemctl", "enable", src["unit"]], timeout=60)
            if rollback.returncode == 0:
                notes.append(f"{src['short']} est de nouveau activé au démarrage.")
            else:
                notes.append(f"La réactivation de {src['short']} a échoué.")
        else:
            notes.append(f"{src['short']} était arrêté avant la bascule ; il reste arrêté.")
        message = f"{dst['short']} n'a pas démarré : {detail}. " + " ".join(notes)
        _log_action(
            context,
            action="webserver.switch",
            params=log_params,
            command=command,
            ok=False,
            exit_code=start.returncode,
            duration_ms=total_ms,
            error=_first_line(message),
        )
        raise ActionError("switch_failed", message)

    _log_action(
        context,
        action="webserver.switch",
        params=log_params,
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=total_ms,
    )
    return {
        "from": src["id"],
        "to": dst["id"],
        "backup": backup["backup"],
        "test_output": test_output,
    }


# -- pare-feu --------------------------------------------------------------


def _firewall_open_web(
    paths: Paths,
    journal: Journal | None,
    run,
    which,
    root_user: str | None,
) -> dict:
    cmd = _firewall_cmd(which)
    if cmd is None:
        raise ActionError("firewalld_unavailable", "firewalld (firewall-cmd) n'est pas installé.")
    state = run([cmd, "--state"], timeout=10)
    if not (state.returncode == 0 and state.stdout.strip() == "running"):
        detail = state.stderr.strip() or state.stdout.strip()
        raise ActionError(
            "firewalld_unavailable",
            "firewalld n'est pas actif." + (f" {detail}" if detail else ""),
        )
    command = (
        "firewall-cmd --permanent --add-service http; "
        "firewall-cmd --permanent --add-service https; "
        "firewall-cmd --reload"
    )
    context = {"paths": paths, "journal": journal, "root_user": root_user}
    total_ms = state.duration_ms
    for service in FIREWALL_SERVICES:
        res = run([cmd, "--permanent", f"--add-service={service}"], timeout=20)
        total_ms += res.duration_ms
        if res.returncode != 0:
            detail = res.stderr.strip() or f"Code de sortie {res.returncode}"
            _log_action(
                context,
                action="firewall.open_web",
                params={"services": list(FIREWALL_SERVICES)},
                command=command,
                ok=False,
                exit_code=res.returncode,
                duration_ms=total_ms,
                error=_first_line(detail),
            )
            raise ActionError("command_failed", f"Ajout du service {service} impossible : {detail}")
    reload_result = run([cmd, "--reload"], timeout=30)
    total_ms += reload_result.duration_ms
    if reload_result.returncode != 0:
        detail = reload_result.stderr.strip() or f"Code de sortie {reload_result.returncode}"
        _log_action(
            context,
            action="firewall.open_web",
            params={"services": list(FIREWALL_SERVICES)},
            command=command,
            ok=False,
            exit_code=reload_result.returncode,
            duration_ms=total_ms,
            error=_first_line(detail),
        )
        raise ActionError("command_failed", f"Rechargement de firewalld impossible : {detail}")
    _log_action(
        context,
        action="firewall.open_web",
        params={"services": list(FIREWALL_SERVICES)},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=total_ms,
    )
    return {"services": list(FIREWALL_SERVICES)}


# -- sauvegardes -----------------------------------------------------------


def _backup_create(params: dict, paths: Paths, root: Path) -> dict:
    scope = params.get("scope", "webserver")
    if not isinstance(scope, str) or scope not in BACKUP_SOURCES:
        raise ActionError("invalid_params", "Type de sauvegarde inconnu.")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base_name = f"{scope}-{stamp}"
    target = paths.backups_dir / base_name
    suffix = 1
    while target.exists():
        target = paths.backups_dir / f"{base_name}-{suffix}"
        suffix += 1
    items: list[str] = []
    try:
        target.mkdir(parents=True, exist_ok=False)
        for relative in BACKUP_SOURCES[scope]:
            source = root / relative
            if not source.exists():
                continue
            dest = target / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, dest, symlinks=True, dirs_exist_ok=True)
            else:
                shutil.copy2(source, dest)
            items.append(relative)
        manifest = {
            "name": target.name,
            "scope": scope,
            "created_at": now_iso(),
            "items": items,
        }
        (target / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        shutil.rmtree(target, ignore_errors=True)
        raise ActionError("backup_failed", f"La sauvegarde a échoué : {exc}") from exc
    _prune_backups(paths.backups_dir, scope)
    return {"backup": target.name, "path": str(target), "items": items}


def _prune_backups(backups_dir: Path, scope: str) -> None:
    try:
        candidates = sorted(
            (entry for entry in backups_dir.iterdir() if entry.is_dir() and entry.name.startswith(f"{scope}-")),
            key=lambda entry: entry.name,
        )
    except OSError:
        return
    while len(candidates) > MAX_BACKUPS_PER_SCOPE:
        oldest = candidates.pop(0)
        shutil.rmtree(oldest, ignore_errors=True)


def _log_user() -> str:
    uid_text = os.environ.get("PKEXEC_UID", "")
    if uid_text.isdigit():
        try:
            return pwd.getpwuid(int(uid_text)).pw_name
        except KeyError:
            pass
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return "root"
