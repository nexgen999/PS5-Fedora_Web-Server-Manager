"""Actions de l'assistant pour PHP multi-versions (étape 4).

PHP 8.5 reste le PHP système de Fedora ; 8.3, 8.4 et 8.6 sont installés à
côté depuis les paquets parallèles Remi (``phpXX-php-*``) qui n'écrasent
jamais les paquets système. Même cycle que les sites : validation → sauvegarde
→ écriture atomique → test (``php-fpm -t``) → rechargement → annulation si
échec → journal. Aucune commande ne passe par un shell.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from hostdeck.engine import php as php_mod
from hostdeck.engine import system as system_mod
from hostdeck.engine.php import (
    DEFAULT_EXTENSIONS,
    PARALLEL_VERSIONS,
    PHP_VERSIONS,
    PhpValidationError,
    extension_package,
    php_spec,
    render_ini,
    validate_extensions,
    validate_max_children,
    validate_settings,
)
from hostdeck.helper.server import (
    ActionError,
    _backup_create,
    _first_line,
    _is_active,
    _log_action,
)

REMI_REPO_MARKERS = ("remi.repo", "remi-safe.repo")


def dispatch(action: str, params: dict, context: dict) -> dict:
    if action == "php.list":
        return _php_list(context)
    if action == "php.install":
        return _php_install(params, context)
    if action == "php.configure":
        return _php_configure(params, context)
    if action == "php.extensions.install":
        return _php_extensions_install(params, context)
    if action == "php.test":
        return _php_test(params, context)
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


def _fpm_binary(spec: dict, which) -> str | None:
    found = which(spec["fpm"])
    if found:
        return found
    return spec["fpm_path"] if Path(spec["fpm_path"]).is_file() else None


def _version(value: object, *, parallel_only: bool = False) -> str:
    version = str(value or "")
    if version not in PHP_VERSIONS:
        raise ActionError("invalid_params", "Version de PHP invalide.")
    if parallel_only and version not in PARALLEL_VERSIONS:
        raise ActionError(
            "invalid_params",
            "Seules les versions 8.3, 8.4 et 8.6 s'installent à côté (8.5 est le PHP système).",
        )
    return version


def _meta_file(paths, version: str) -> Path:
    return Path(paths.etc) / "php" / f"{version}.json"


def load_tuning(paths, version: str) -> dict:
    return php_mod.load_stored_tuning(paths, version)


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


def _dnf(context: dict) -> str:
    dnf = context["which"]("dnf") or context["which"]("dnf5")
    if dnf is None:
        raise ActionError("install_failed", "dnf est introuvable sur cette machine.")
    return dnf


def _test_fpm(binary: str, run) -> tuple[object, str, bool]:
    result = run([binary, "-t"], timeout=30)
    output = "\n".join(part for part in (result.stdout.strip(), result.stderr.strip()) if part).strip()
    return result, output, result.returncode == 0


def _reload_if_active(unit: str, run, *, verb: str = "reload-or-restart") -> tuple[bool, str | None]:
    """Recharge l'unité si elle tourne. Retourne (rechargé, erreur)."""
    if not _is_active(unit, run):
        return False, None
    res = run(["systemctl", verb, unit], timeout=60)
    if res.returncode != 0:
        return False, res.stderr.strip() or f"code {res.returncode}"
    return True, None


# -- php.list --------------------------------------------------------------


def _php_list(context: dict) -> dict:
    paths = context["paths"]
    root = context["root"]
    which = context["which"]
    versions: list[dict] = []
    for version in PHP_VERSIONS:
        spec = php_spec(version)
        tuning = load_tuning(paths, version)
        installed = _fpm_binary(spec, which) is not None
        versions.append(
            {
                "version": version,
                "label": spec["label"],
                "parallel": spec["parallel"],
                "installed": installed,
                "unit": spec["unit"],
                "binary": spec["fpm_path"],
                "cli": spec["cli"],
                "ini_dropin": spec["ini_dropin"],
                "pool_dir": spec["pool_dir"],
                "socket_dir": spec["socket_dir"],
                "settings": tuning["settings"],
                "extensions": tuning["extensions"],
                "max_children": tuning["max_children"],
                "estimate_mb": php_mod.estimate_pool_mb(tuning["max_children"], tuning["settings"]),
                "packages": [spec["base_packages"][0], spec["base_packages"][1]]
                + [extension_package(version, ext) for ext in DEFAULT_EXTENSIONS],
            }
        )
    selinux = system_mod.selinux_state(root)
    return {
        "versions": versions,
        "systemd": system_mod.systemd_running(root),
        "selinux": selinux if selinux is not None else "disabled",
    }


# -- php.install -----------------------------------------------------------


def _php_install(params: dict, context: dict) -> dict:
    run = context["run"]
    which = context["which"]
    root = context["root"]
    action = "php.install"
    version = _version(params.get("version"), parallel_only=True)
    spec = php_spec(version)
    if _fpm_binary(spec, which) is not None:
        return {
            "version": version,
            "installed": True,
            "started": False,
            "note": "already_installed",
            "packages": [],
        }
    dnf = _dnf(context)
    packages = [spec["base_packages"][0], spec["base_packages"][1]] + [
        extension_package(version, ext) for ext in DEFAULT_EXTENSIONS
    ]
    commands: list[str] = []
    total_ms = 0

    # 1) Dépôt Remi si nécessaire (aucun paquet système n'est remplacé).
    repo_dir = _full(root, "/etc/yum.repos.d")
    repo_present = any((repo_dir / marker).exists() for marker in REMI_REPO_MARKERS)
    if not repo_present:
        release = system_mod.read_os_release(root).get("VERSION_ID", "")
        digits = "".join(ch for ch in release if ch.isdigit())
        if not digits:
            message = "Version de Fedora introuvable : impossible d'installer le dépôt Remi."
            _log_failure(context, action, {"version": version}, "installation du dépôt Remi", "repo_failed", message)
            raise ActionError("repo_failed", message)
        url = f"https://rpms.remirepo.net/fedora/remi-release-{digits}.rpm"
        repo_res = run([dnf, "install", "-y", url], timeout=300)
        total_ms += repo_res.duration_ms
        commands.append(f"dnf install -y {url}")
        if repo_res.returncode != 0:
            detail = repo_res.stderr.strip() or repo_res.stdout.strip() or f"code {repo_res.returncode}"
            _log_failure(context, action, {"version": version}, "; ".join(commands), "repo_failed", detail, total_ms)
            raise ActionError("repo_failed", detail)

    # 2) Installation des paquets parallèles phpXX-php-* (jamais php-*).
    install_argv = [
        dnf,
        "install",
        "-y",
        "--enablerepo=remi-safe",
        "--enablerepo=remi",
        *packages,
    ]
    base_command = f"dnf install -y --enablerepo=remi-safe --enablerepo=remi {' '.join(packages)}"
    install = run(install_argv, timeout=900)
    total_ms += install.duration_ms
    commands.append(base_command)
    if install.returncode != 0:
        detail = install.stderr.strip() or install.stdout.strip() or f"code {install.returncode}"
        _log_failure(context, action, {"version": version, "packages": packages}, "; ".join(commands), "install_failed", detail, total_ms)
        raise ActionError("install_failed", detail)

    binary = _fpm_binary(spec, which)
    if binary is None:
        message = f"Le binaire {spec['fpm_path']} est introuvable après l'installation."
        _log_failure(context, action, {"version": version, "packages": packages}, "; ".join(commands), "install_failed", message, total_ms)
        raise ActionError("install_failed", message)

    # 3) Test de configuration.
    test_result, output, passed = _test_fpm(binary, run)
    total_ms += test_result.duration_ms
    commands.append(f"{spec['fpm_path']} -t")
    if not passed:
        detail = output or f"code {test_result.returncode}"
        message = f"{spec['label']} n'a pas passé le test de configuration : {detail}"
        _log_failure(context, action, {"version": version, "packages": packages}, "; ".join(commands), "config_test_failed", message, total_ms)
        raise ActionError("config_test_failed", message)

    # 4) Démarrage de l'unité dédiée.
    started = False
    note: str | None = None
    if _is_active(spec["unit"], run):
        note = "already_active"
    else:
        start = run(["systemctl", "enable", "--now", spec["unit"]], timeout=120)
        total_ms += start.duration_ms
        commands.append(f"systemctl enable --now {spec['unit']}")
        if start.returncode != 0:
            run(["systemctl", "disable", "--now", spec["unit"]], timeout=60)
            detail = start.stderr.strip() or f"code {start.returncode}"
            message = f"Les paquets sont installés, mais {spec['unit']} n'a pas démarré : {detail}"
            _log_failure(context, action, {"version": version, "packages": packages}, "; ".join(commands), "start_failed", message, total_ms)
            raise ActionError("start_failed", message)
        started = True

    _log_action(
        _ctx(context),
        action=action,
        params={"version": version, "packages": packages, "started": started},
        command="; ".join(commands),
        ok=True,
        exit_code=0,
        duration_ms=total_ms,
    )
    return {
        "version": version,
        "installed": True,
        "started": started,
        "note": note,
        "packages": packages,
        "test_output": output,
    }


# -- php.configure ---------------------------------------------------------


def _php_configure(params: dict, context: dict) -> dict:
    paths = context["paths"]
    root = context["root"]
    run = context["run"]
    which = context["which"]
    action = "php.configure"
    version = _version(params.get("version"))
    spec = php_spec(version)
    try:
        settings = validate_settings(params.get("settings") or {})
        max_children = validate_max_children(params.get("max_children"))
    except PhpValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    binary = _fpm_binary(spec, which)
    if binary is None:
        raise ActionError(
            "not_installed",
            f"{spec['label']} n'est pas installé. Installe-le depuis la page PHP avant de régler cette version.",
        )
    ini_rel = spec["ini_dropin"]
    ini_full = _full(root, ini_rel)
    if ini_full.exists():
        try:
            existing = ini_full.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise ActionError("foreign_file", f"Lecture impossible de {ini_rel} : {exc}") from exc
        if not php_mod.has_generated_header(existing):
            raise ActionError(
                "foreign_file",
                f"Le fichier {ini_rel} n'a pas l'en-tête « Généré par HostDeck » : HostDeck ne l'écrase pas.",
            )
    meta_file = _meta_file(paths, version)
    try:
        meta_before = meta_file.read_bytes()
    except FileNotFoundError:
        meta_before = None
    try:
        ini_before = ini_full.read_bytes()
    except FileNotFoundError:
        ini_before = None

    log_params = {"version": version, "max_children": max_children, "settings": settings}
    try:
        backup = _backup_create({"scope": "php"}, paths, root)
    except ActionError as exc:
        _log_failure(context, action, log_params, f"réglages PHP {version}", "backup_failed", exc.message)
        raise ActionError("backup_failed", exc.message) from exc

    tuning = {
        "version": version,
        "settings": settings,
        "extensions": load_tuning(paths, version)["extensions"],
        "max_children": max_children,
    }
    commands = [f"écriture de {ini_rel}", f"réglages /etc/hostdeck/php/{version}.json"]
    warnings: list[str] = []

    def restore() -> None:
        try:
            if ini_before is None:
                ini_full.unlink(missing_ok=True)
            else:
                _atomic_write(ini_full, ini_before)
        except OSError:
            pass
        try:
            if meta_before is None:
                meta_file.unlink(missing_ok=True)
            else:
                _atomic_write(meta_file, meta_before)
        except OSError:
            pass

    try:
        _atomic_write(ini_full, render_ini(version, settings), 0o644)
        meta_file.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(meta_file, json.dumps(tuning, ensure_ascii=False, indent=2, sort_keys=True) + "\n", 0o644)
    except OSError as exc:
        restore()
        _log_failure(context, action, log_params, "; ".join(commands), "write_failed", str(exc))
        raise ActionError("write_failed", f"Écriture impossible : {exc}") from exc

    test_result, output, passed = _test_fpm(binary, run)
    if not passed:
        restore()
        detail = output or f"code {test_result.returncode}"
        message = f"{spec['label']} n'a pas passé le test de configuration : {detail}"
        _log_failure(context, action, log_params, "; ".join(commands), "config_test_failed", message, test_result.duration_ms)
        raise ActionError("config_test_failed", message)

    reloaded, reload_error = _reload_if_active(spec["unit"], run)
    if reload_error is not None:
        restore()
        run(["systemctl", "reload-or-restart", spec["unit"]], timeout=60)
        message = f"Le rechargement de {spec['unit']} a échoué : {reload_error}. Les réglages précédents ont été remis."
        _log_failure(context, action, log_params, "; ".join(commands), "reload_failed", message)
        raise ActionError("reload_failed", message)
    if reloaded:
        commands.append(f"systemctl reload-or-restart {spec['unit']}")
    else:
        warnings.append("php_fpm_inactive")

    _log_action(
        _ctx(context),
        action=action,
        params={**log_params, "backup": backup["backup"]},
        command="; ".join(commands),
        ok=True,
        exit_code=0,
        duration_ms=test_result.duration_ms,
    )
    return {
        "version": version,
        "ini_path": ini_rel,
        "backup": backup["backup"],
        "warnings": warnings,
        "reloaded": reloaded,
        "test_output": output,
        "tuning": tuning,
        "estimate_mb": php_mod.estimate_pool_mb(max_children, settings),
    }


# -- php.extensions.install ------------------------------------------------


def _php_extensions_install(params: dict, context: dict) -> dict:
    paths = context["paths"]
    root = context["root"]
    run = context["run"]
    which = context["which"]
    action = "php.extensions.install"
    version = _version(params.get("version"))
    spec = php_spec(version)
    try:
        extensions = validate_extensions(params.get("extensions"))
    except PhpValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    if not extensions:
        raise ActionError("invalid_params", "Choisis au moins une extension à installer.")
    if _fpm_binary(spec, which) is None:
        raise ActionError("not_installed", f"{spec['label']} n'est pas installé.")
    dnf = _dnf(context)
    packages = [extension_package(version, ext) for ext in extensions]
    base_command = f"dnf install -y {' '.join(packages)}"
    log_params = {"version": version, "extensions": extensions, "packages": packages}
    argv = [dnf, "install", "-y"]
    if spec["parallel"]:
        argv += ["--enablerepo=remi-safe", "--enablerepo=remi"]
    argv += packages
    install = run(argv, timeout=600)
    if install.returncode != 0:
        detail = install.stderr.strip() or install.stdout.strip() or f"code {install.returncode}"
        _log_failure(context, action, log_params, base_command, "install_failed", detail, install.duration_ms)
        raise ActionError("install_failed", detail)

    binary = _fpm_binary(spec, which)
    assert binary is not None
    test_result, output, passed = _test_fpm(binary, run)
    if not passed:
        detail = output or f"code {test_result.returncode}"
        message = (
            f"Les paquets sont installés, mais {spec['label']} n'a pas passé le test de configuration : {detail}"
        )
        _log_failure(context, action, log_params, base_command, "config_test_failed", message, install.duration_ms + test_result.duration_ms)
        raise ActionError("config_test_failed", message)

    # Mémorise les extensions choisies (avec sauvegarde des réglages).
    tuning = load_tuning(paths, version)
    merged = list(tuning["extensions"])
    for ext in extensions:
        if ext not in merged:
            merged.append(ext)
    tuning["extensions"] = merged
    meta_file = _meta_file(paths, version)
    try:
        backup = _backup_create({"scope": "php"}, paths, root)
    except ActionError as exc:
        _log_failure(context, action, log_params, base_command, "backup_failed", exc.message)
        raise ActionError("backup_failed", exc.message) from exc
    try:
        _atomic_write(meta_file, json.dumps(tuning, ensure_ascii=False, indent=2, sort_keys=True) + "\n", 0o644)
    except OSError as exc:
        _log_failure(context, action, log_params, base_command, "write_failed", str(exc))
        raise ActionError("write_failed", f"Écriture impossible : {exc}") from exc

    warnings: list[str] = []
    reloaded, reload_error = _reload_if_active(spec["unit"], run)
    if reload_error is not None:
        message = f"Les extensions sont installées, mais le rechargement de {spec['unit']} a échoué : {reload_error}"
        _log_failure(context, action, log_params, base_command, "reload_failed", message)
        raise ActionError("reload_failed", message)
    command = base_command + (f"; systemctl reload-or-restart {spec['unit']}" if reloaded else "")
    if not reloaded:
        warnings.append("php_fpm_inactive")

    _log_action(
        _ctx(context),
        action=action,
        params={**log_params, "backup": backup["backup"]},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=install.duration_ms + test_result.duration_ms,
    )
    return {
        "version": version,
        "extensions": extensions,
        "packages": packages,
        "backup": backup["backup"],
        "warnings": warnings,
        "reloaded": reloaded,
        "test_output": output,
    }


# -- php.test --------------------------------------------------------------


def _php_test(params: dict, context: dict) -> dict:
    run = context["run"]
    which = context["which"]
    version = _version(params.get("version"))
    spec = php_spec(version)
    binary = _fpm_binary(spec, which)
    if binary is None:
        raise ActionError("not_installed", f"{spec['label']} n'est pas installé.")
    result, output, passed = _test_fpm(binary, run)
    _log_action(
        _ctx(context),
        action="php.test",
        params={"version": version},
        command=f"{spec['fpm_path']} -t",
        ok=passed,
        exit_code=result.returncode,
        duration_ms=result.duration_ms,
        error=None if passed else _first_line(output or f"code {result.returncode}"),
    )
    return {
        "version": version,
        "passed": passed,
        "exit_code": result.returncode,
        "output": output,
    }
