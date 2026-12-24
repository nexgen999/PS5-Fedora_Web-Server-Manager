"""Actions de l'assistant pour les conteneurs Podman (étape 8).

Toutes les commandes podman sont des listes d'arguments (jamais de shell).
Le mode rootless (par défaut) lance podman sous l'utilisateur de l'application
via ``runuser`` quand l'assistant est root ; le mode rootful ne s'active que
sur demande explicite. Cycle commun : validation → sauvegarde → exécution →
vérification → annulation si échec → journal.
"""

from __future__ import annotations

import json
import os
import pwd
from pathlib import Path

from hostdeck.engine import containers as ct
from hostdeck.engine import system as system_mod
from hostdeck.engine.containers import (
    ContainerValidationError,
    build_run_argv,
    image_in_use,
    normalize_container,
    parse_containers,
    parse_images,
    parse_pull_progress,
    parse_search_results,
    render_command,
    validate_container_name,
    validate_image,
    validate_mode,
    validate_search_term,
)
from hostdeck.helper.server import (
    ActionError,
    _backup_create,
    _first_line,
    _log_action,
)

PODMAN_FALLBACK = "/usr/bin/podman"
RUNUSER_FALLBACK = "/usr/bin/runuser"


def dispatch(action: str, params: dict, context: dict) -> dict:
    if action == "containers.list":
        return _containers_list(context)
    if action == "containers.install":
        return _install(params, context)
    if action == "containers.set_mode":
        return _set_mode(params, context)
    if action == "containers.search":
        return _search(params, context)
    if action == "containers.pull":
        return _pull(params, context)
    if action == "containers.create":
        return _create(params, context)
    if action == "containers.action":
        return _action(params, context)
    if action == "containers.logs":
        return _logs(params, context)
    if action == "containers.remove_image":
        return _remove_image(params, context)
    raise ActionError("unknown_action", f"Action inconnue : {action}")  # pragma: no cover


# -- utilitaires -----------------------------------------------------------


def _ctx(context: dict) -> dict:
    return {
        "paths": context["paths"],
        "journal": context.get("journal"),
        "root_user": context.get("root_user"),
    }


def _atomic_write(path: Path, data: str, mode: int = 0o644) -> None:
    import tempfile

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


def _log_failure(
    context: dict,
    action: str,
    params: dict,
    command: str,
    error: str,
    duration_ms: int | None = None,
) -> None:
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


def _binary(which, name: str, fallback: str) -> str | None:
    found = which(name)
    if found:
        return found
    return fallback if Path(fallback).is_file() else None


def _require_podman(which) -> str:
    podman = _binary(which, "podman", PODMAN_FALLBACK)
    if podman is None:
        raise ActionError("podman_unavailable", "Podman n'est pas installé. Installe-le depuis la page Conteneurs.")
    return podman


def config_file(paths) -> Path:
    return Path(paths.etc) / "containers" / "config.json"


def load_mode(paths) -> str:
    try:
        raw = json.loads(config_file(paths).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ct.DEFAULT_MODE
    if not isinstance(raw, dict) or raw.get("hostdeck_containers") != ct.META_MARKER:
        return ct.DEFAULT_MODE
    mode = raw.get("mode")
    return mode if mode in ct.CONTAINER_MODES else ct.DEFAULT_MODE


def render_config(mode: str) -> str:
    return (
        json.dumps(
            {"hostdeck_containers": ct.META_MARKER, "mode": mode},
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )


def podman_prefix(*, mode: str, euid: int, root_user: str | None, which, lookup=pwd.getpwnam) -> list[str]:
    """Préfixe d'exécution : runuser vers l'utilisateur en rootless, sinon rien."""
    if mode != "rootless" or euid != 0:
        return []
    if not root_user or root_user == "root":
        return []
    try:
        entry = lookup(root_user)
    except KeyError:
        return []
    if entry.pw_uid == 0:
        return []
    runuser = _binary(which, "runuser", RUNUSER_FALLBACK)
    if runuser is None:
        return []
    return [runuser, "-u", root_user, "--"]


def _podman_argv(context: dict, args: list[str], *, mode: str | None = None) -> list[str]:
    current_mode = mode or load_mode(context["paths"])
    prefix = podman_prefix(
        mode=current_mode,
        euid=os.geteuid(),
        root_user=context.get("root_user"),
        which=context["which"],
    )
    return [*prefix, "podman", *args]


def _run_podman(context: dict, args: list[str], *, timeout: int = 120, input_text: str | None = None, mode: str | None = None):
    return context["run"](_podman_argv(context, args, mode=mode), timeout=timeout, input_text=input_text)


def _backup(context: dict, action: str, log_params: dict) -> str:
    try:
        backup = _backup_create({"scope": "containers"}, context["paths"], context["root"])
    except ActionError as exc:
        _log_failure(context, action, log_params, "sauvegarde de la configuration des conteneurs", exc.message)
        raise ActionError("backup_failed", exc.message) from exc
    return str(backup["backup"])


# -- lecture ----------------------------------------------------------------


def _containers_list(context: dict) -> dict:
    paths = context["paths"]
    which = context["which"]
    mode = load_mode(paths)
    meminfo = system_mod.read_meminfo(context["root"])
    data: dict = {
        "installed": False,
        "version": "",
        "mode": mode,
        "containers": [],
        "images": [],
        "mem_total_kb": meminfo.get("MemTotal"),
        "mem_available_kb": meminfo.get("MemAvailable"),
        "warnings": [],
    }
    podman = _binary(which, "podman", PODMAN_FALLBACK)
    if podman is None:
        return data
    data["installed"] = True
    version = _run_podman(context, ["--version"], timeout=15, mode=mode)
    if version.returncode == 0:
        data["version"] = _first_line(version.stdout, 200)
    else:
        data["warnings"].append("podman_version_failed")
    ps = _run_podman(context, ["ps", "-a", "--size", "--format", "json"], timeout=30, mode=mode)
    if ps.returncode == 0:
        data["containers"] = parse_containers(ps.stdout)
    else:
        data["warnings"].append("containers_ps_failed")
    images = _run_podman(context, ["images", "--format", "json"], timeout=30, mode=mode)
    if images.returncode == 0:
        data["images"] = parse_images(images.stdout)
    else:
        data["warnings"].append("containers_images_failed")
    return data


def _search(params: dict, context: dict) -> dict:
    try:
        term = validate_search_term(params.get("term"))
    except ContainerValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    which = context["which"]
    if _binary(which, "podman", PODMAN_FALLBACK) is None:
        raise ActionError("podman_unavailable", "Podman n'est pas installé.")
    result = context["run"](
        ["podman", "search", "--limit", str(ct.SEARCH_LIMIT), "--format", "json", term],
        timeout=60,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"Code de sortie {result.returncode}"
        raise ActionError("command_failed", f"Recherche d'image impossible : {_first_line(detail)}")
    return {"term": term, "results": parse_search_results(result.stdout)}


# -- installation et mode ---------------------------------------------------


def _install(params: dict, context: dict) -> dict:
    action = "containers.install"
    which = context["which"]
    run = context["run"]
    docker = params.get("podman_docker", False)
    if not isinstance(docker, bool):
        raise ActionError("invalid_params", "Paramètre podman-docker invalide.")
    dnf = which("dnf") or which("dnf5")
    if dnf is None:
        raise ActionError("install_failed", "dnf est introuvable sur cette machine.")
    packages = list(ct.PACKAGES) + (list(ct.OPTIONAL_PACKAGES) if docker else [])
    command = "dnf install -y " + " ".join(packages)
    log_params = {"packages": packages, "backup": ""}
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name
    install = run([dnf, "install", "-y", *packages], timeout=900)
    if install.returncode != 0:
        detail = install.stderr.strip() or install.stdout.strip() or f"Code de sortie {install.returncode}"
        _log_failure(context, action, log_params, command, detail, install.duration_ms)
        raise ActionError("install_failed", detail)
    version_result = _run_podman(context, ["--version"], timeout=15, mode="rootful")
    if version_result.returncode != 0:
        detail = version_result.stderr.strip() or "podman introuvable après installation"
        _log_failure(context, action, log_params, command, detail, install.duration_ms + version_result.duration_ms)
        raise ActionError("install_failed", f"Podman n'est pas utilisable après l'installation : {detail}")
    version = _first_line(version_result.stdout, 200)
    _log_action(
        _ctx(context),
        action=action,
        params=log_params,
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=install.duration_ms + version_result.duration_ms,
    )
    return {
        "packages": packages,
        "version": version,
        "mode": load_mode(context["paths"]),
        "backup": backup_name,
    }


def _set_mode(params: dict, context: dict) -> dict:
    action = "containers.set_mode"
    paths = context["paths"]
    try:
        mode = validate_mode(params.get("mode"))
    except ContainerValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    previous = load_mode(paths)
    if mode == previous:
        return {"mode": mode, "previous": previous, "changed": False, "warning": ct.ROOTFUL_WARNING if mode == "rootful" else ""}
    log_params = {"mode": mode, "previous": previous, "backup": ""}
    command = f"écriture de /etc/hostdeck/containers/config.json (mode {mode})"
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name
    try:
        _atomic_write(config_file(paths), render_config(mode), 0o644)
        if load_mode(paths) != mode:
            raise ActionError("write_failed", "Le mode Podman n'a pas pu être enregistré.")
    except (ActionError, OSError) as exc:
        _atomic_write(config_file(paths), render_config(previous), 0o644)
        message = exc.message if isinstance(exc, ActionError) else str(exc)
        _log_failure(context, action, log_params, command, message)
        if isinstance(exc, ActionError):
            raise
        raise ActionError("write_failed", f"Écriture de la configuration impossible : {exc}") from exc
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
        "mode": mode,
        "previous": previous,
        "changed": True,
        "warning": ct.ROOTFUL_WARNING if mode == "rootful" else "",
        "backup": backup_name,
    }


# -- images -----------------------------------------------------------------


def _pull(params: dict, context: dict) -> dict:
    action = "containers.pull"
    try:
        image = validate_image(params.get("image"))
    except ContainerValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    _require_podman(context["which"])
    command = f"podman pull {image}"
    result = _run_podman(context, ["pull", image], timeout=900)
    progress = parse_pull_progress((result.stdout or "") + "\n" + (result.stderr or ""))
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"Code de sortie {result.returncode}"
        _log_failure(context, action, {"image": image, "steps": len(progress)}, command, detail, result.duration_ms)
        raise ActionError("pull_failed", f"Téléchargement de l'image {image} impossible : {_first_line(detail)}")
    _log_action(
        _ctx(context),
        action=action,
        params={"image": image, "steps": len(progress)},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=result.duration_ms,
    )
    return {"image": image, "progress": progress, "steps": len(progress), "command": command}


def _images_now(context: dict, *, mode: str):
    images = _run_podman(context, ["images", "--format", "json"], timeout=30, mode=mode)
    if images.returncode != 0:
        detail = images.stderr.strip() or f"Code de sortie {images.returncode}"
        raise ActionError("command_failed", f"Lecture des images impossible : {_first_line(detail)}")
    return parse_images(images.stdout)


def _containers_now(context: dict, *, mode: str):
    ps = _run_podman(context, ["ps", "-a", "--size", "--format", "json"], timeout=30, mode=mode)
    if ps.returncode != 0:
        detail = ps.stderr.strip() or f"Code de sortie {ps.returncode}"
        raise ActionError("command_failed", f"Lecture des conteneurs impossible : {_first_line(detail)}")
    return parse_containers(ps.stdout)


def _remove_image(params: dict, context: dict) -> dict:
    action = "containers.remove_image"
    try:
        image = validate_image(params.get("image"))
    except ContainerValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    _require_podman(context["which"])
    mode = load_mode(context["paths"])
    images = _images_now(context, mode=mode)
    target = next((item for item in images if ct.image_ref_matches(image, item.get("name", "")) or any(ct.image_ref_matches(image, tag) for tag in item.get("repo_tags", []))), None)
    if target is None:
        raise ActionError("unknown_image", f"Image inconnue : {image}")
    containers = _containers_now(context, mode=mode)
    if image_in_use(target, containers):
        users = sorted({c["name"] for c in containers if ct.image_ref_matches(image, c.get("image", "")) or (c.get("image_id") and target["id"].startswith(c["image_id"].removeprefix("sha256:")))})
        detail = ", ".join(users) if users else image
        message = f"Image utilisée par un conteneur ({detail}) : supprime d'abord ce conteneur."
        _log_failure(context, action, {"image": image}, f"podman rmi {image}", message)
        raise ActionError("image_in_use", message)
    command = f"podman rmi {image}"
    log_params = {"image": image, "backup": ""}
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name
    result = _run_podman(context, ["rmi", image], timeout=180)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"Code de sortie {result.returncode}"
        _log_failure(context, action, log_params, command, detail, result.duration_ms)
        raise ActionError("command_failed", f"Suppression de l'image impossible : {_first_line(detail)}")
    remaining = _images_now(context, mode=mode)
    still = next((item for item in remaining if item.get("id") == target.get("id")), None)
    if still is not None:
        message = "L'image est toujours présente après la suppression."
        _log_failure(context, action, log_params, command, message, result.duration_ms)
        raise ActionError("verify_failed", message)
    _log_action(
        _ctx(context),
        action=action,
        params=log_params,
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=result.duration_ms,
    )
    return {"image": image, "id": target.get("id", ""), "removed": True, "backup": backup_name}


# -- conteneurs -------------------------------------------------------------


def _create(params: dict, context: dict) -> dict:
    action = "containers.create"
    try:
        clean = normalize_container(params)
    except ContainerValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    _require_podman(context["which"])
    mode = load_mode(context["paths"])
    name = clean["name"]
    command = render_command(build_run_argv(clean, mask_secrets=True))
    log_params = {
        "name": name,
        "image": clean["image"],
        "ports": [f"{p['host']}:{p['container']}" for p in clean["ports"]],
        "volumes": [f"{v['host']}:{v['container']}" for v in clean["volumes"]],
        "env_keys": [item["key"] for item in clean["env"]],
        "backup": "",
    }
    for existing in _containers_now(context, mode=mode):
        if existing.get("name") == name:
            message = f"Un conteneur nommé {name} existe déjà. Choisis un autre nom ou supprime-le."
            _log_failure(context, action, log_params, command, message)
            raise ActionError("container_exists", message)
    backup_name = _backup(context, action, log_params)
    log_params["backup"] = backup_name
    result = _run_podman(context, build_run_argv(clean, mask_secrets=False)[1:], timeout=300)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"Code de sortie {result.returncode}"
        _run_podman(context, ["rm", "-f", name], timeout=120)
        _log_failure(context, action, log_params, command, detail, result.duration_ms)
        raise ActionError("command_failed", f"Création du conteneur impossible : {_first_line(detail)}")
    current = next((item for item in _containers_now(context, mode=mode) if item.get("name") == name), None)
    if current is None:
        _run_podman(context, ["rm", "-f", name], timeout=120)
        message = "Le conteneur est introuvable après sa création ; la création a été annulée."
        _log_failure(context, action, log_params, command, message, result.duration_ms)
        raise ActionError("verify_failed", message)
    _log_action(
        _ctx(context),
        action=action,
        params=log_params,
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=result.duration_ms,
    )
    return {
        "name": name,
        "id": current.get("id", ""),
        "image": clean["image"],
        "ports": clean["ports"],
        "command": command,
        "backup": backup_name,
        "container": current,
    }


def _inspect_state(context: dict, name: str, mode: str) -> str:
    result = _run_podman(
        context,
        ["container", "inspect", "--format", "{{.State.Status}}", name],
        timeout=30,
        mode=mode,
    )
    return result.stdout.strip().lower() if result.returncode == 0 else ""


def _action(params: dict, context: dict) -> dict:
    action = "containers.action"
    verb = params.get("verb")
    if verb not in ("start", "stop", "restart", "remove"):
        raise ActionError("invalid_params", "Action de conteneur invalide.")
    try:
        name = validate_container_name(params.get("name"))
    except ContainerValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    _require_podman(context["which"])
    mode = load_mode(context["paths"])
    exists = _run_podman(context, ["container", "exists", name], timeout=20, mode=mode)
    if exists.returncode != 0:
        raise ActionError("unknown_container", f"Conteneur inconnu : {name}")
    if verb == "remove":
        command_args = ["rm", "-f", name]
    else:
        command_args = [verb, name]
    command = render_command(["podman", *command_args])
    log_params = {"verb": verb, "name": name, "backup": ""}
    backup_name = ""
    if verb == "remove":
        backup_name = _backup(context, action, log_params)
        log_params["backup"] = backup_name
    result = _run_podman(context, command_args, timeout=120 if verb != "remove" else 180)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"Code de sortie {result.returncode}"
        _log_failure(context, action, log_params, command, detail, result.duration_ms)
        raise ActionError("command_failed", f"Action {verb} impossible sur {name} : {_first_line(detail)}")

    state = _inspect_state(context, name, mode)
    if verb == "remove":
        still_there = _run_podman(context, ["container", "exists", name], timeout=20, mode=mode)
        ok = still_there.returncode != 0
        message = "Le conteneur est toujours présent après sa suppression."
    else:
        expected = "running" if verb in ("start", "restart") else ("exited", "stopped")
        ok = state in expected
        message = f"État inattendu après {verb} : {state or 'inconnu'}."
    if not ok:
        if verb == "stop":
            _run_podman(context, ["start", name], timeout=120)
            message += " Le conteneur a été redémarré pour revenir à son état précédent."
        elif verb == "restart":
            _run_podman(context, ["start", name], timeout=120)
        _log_failure(context, action, log_params, command, message, result.duration_ms)
        raise ActionError("verify_failed", message)
    _log_action(
        _ctx(context),
        action=action,
        params=log_params,
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=result.duration_ms,
    )
    return {"verb": verb, "name": name, "state": state, "backup": backup_name, "command": command}


def _logs(params: dict, context: dict) -> dict:
    action = "containers.logs"
    try:
        name = validate_container_name(params.get("name"))
    except ContainerValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    _require_podman(context["which"])
    mode = load_mode(context["paths"])
    tail = params.get("tail", ct.MAX_LOGS)
    if tail != ct.MAX_LOGS:
        raise ActionError("invalid_params", f"Nombre de lignes de journaux invalide (maximum {ct.MAX_LOGS}).")
    command = f"podman logs --tail {ct.MAX_LOGS} {name}"
    result = _run_podman(context, ["logs", "--tail", str(ct.MAX_LOGS), name], timeout=60, mode=mode)
    if result.returncode != 0:
        detail = result.stderr.strip() or f"Code de sortie {result.returncode}"
        _log_failure(context, action, {"name": name}, command, detail, result.duration_ms)
        raise ActionError("command_failed", f"Lecture des journaux impossible : {_first_line(detail)}")
    output = "\n".join(part for part in ((result.stdout or "").rstrip("\n"), (result.stderr or "").rstrip("\n")) if part)
    _log_action(
        _ctx(context),
        action=action,
        params={"name": name, "lines": len(output.splitlines())},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=result.duration_ms,
    )
    return {"name": name, "output": output, "lines": len(output.splitlines()), "tail": ct.MAX_LOGS}
