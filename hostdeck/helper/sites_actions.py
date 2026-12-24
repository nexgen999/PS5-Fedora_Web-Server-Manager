"""Actions de l'assistant pour les sites web (étape 3).

Cycle commun : validation → sauvegarde → écriture atomique → test de
configuration (`httpd -t` / `nginx -t`, `php-fpm -t`) → rechargement →
annulation (fichiers remis dans leur état précédent) si un test ou le
rechargement échoue → journal. Aucune commande ne passe par un shell.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from hostdeck.engine import php as php_mod
from hostdeck.engine import system as system_mod
from hostdeck.engine.php import PHP_VERSIONS, load_stored_tuning, php_spec
from hostdeck.engine.sites import (
    GENERATED_META_MARKER,
    PHP_85,
    PHP_PACKAGES,
    SELINUX_CONTENT_TYPE,
    SiteValidationError,
    cert_paths,
    has_generated_header,
    meta_path,
    normalize_proxies,
    normalize_site,
    pool_file,
    render_meta,
    render_pool,
    render_vhost,
    selinux_fcontext_pattern,
    site_socket,
    validate_docroot,
    validate_name,
    vhost_paths,
)
from hostdeck.engine.webserver import WEB_SERVERS
from hostdeck.helper.server import (
    ActionError,
    _backup_create,
    _config_test,
    _first_line,
    _is_active,
    _is_enabled,
    _log_action,
    _server_binary,
)

PHP_BINARIES = ("php-fpm",)
PHP_DEFAULT_PATH = "/usr/sbin/php-fpm"


def dispatch(action: str, params: dict, context: dict) -> dict:
    if action == "sites.list":
        return _sites_list(context)
    if action == "sites.apply":
        return _sites_apply(params, context)
    if action == "sites.remove":
        return _sites_remove(params, context)
    if action == "proxy.save":
        return _proxy_save(params, context)
    if action == "site.test":
        return _site_test(params, context)
    if action == "php85.install":
        return _php85_install(context)
    if action == "selinux.fcontext":
        return _selinux_fcontext(params, context)
    raise ActionError("unknown_action", f"Action inconnue : {action}")  # pragma: no cover


# -- utilitaires -----------------------------------------------------------


def _ctx(context: dict) -> dict:
    return {
        "paths": context["paths"],
        "journal": context.get("journal"),
        "root_user": context.get("root_user"),
    }


def _php_binary(which, version: str = PHP_85) -> str | None:
    """Binaire php-fpm de la version demandée (système ou paquet Remi parallèle)."""
    spec = php_spec(version)
    found = which(spec["fpm"])
    if found:
        return found
    return spec["fpm_path"] if Path(spec["fpm_path"]).is_file() else None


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


def _snapshot(files: list[Path]) -> dict[Path, bytes | None]:
    snapshot: dict[Path, bytes | None] = {}
    for path in files:
        try:
            snapshot[path] = path.read_bytes()
        except FileNotFoundError:
            snapshot[path] = None
    return snapshot


def _restore(snapshot: dict[Path, bytes | None]) -> None:
    for path, data in snapshot.items():
        try:
            if data is None:
                path.unlink(missing_ok=True)
            else:
                _atomic_write(path, data)
        except OSError:
            pass


def _owned_file(root: Path, absolute: str, *, pool: bool = False) -> Path | None:
    """Retourne le fichier s'il existe et porte l'en-tête HostDeck ; refuse sinon."""
    full = _full(root, absolute)
    if not full.exists():
        return None
    try:
        text = full.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ActionError("foreign_file", f"Lecture impossible de {absolute} : {exc}") from exc
    if not has_generated_header(text, pool=pool):
        raise ActionError(
            "foreign_file",
            f"Le fichier {absolute} n'a pas l'en-tête « Généré par HostDeck » : HostDeck ne le modifie pas.",
        )
    return full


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


def _apply_selinux(docroot: str, root: Path, run, which) -> dict:
    """Applique semanage fcontext + restorecon. Ne lève pas : retourne l'état."""
    result = {"applied": False, "warnings": [], "commands": [], "detail": "", "reason": ""}
    if system_mod.selinux_state(root) is None:
        # SELinux est désactivé (getenforce -> Disabled) : on saute proprement,
        # sans réclamer policycoreutils ni semanage.
        result["warnings"].append("selinux_disabled")
        result["reason"] = "selinux_disabled"
        return result
    pattern = selinux_fcontext_pattern(docroot)
    semanage = which("semanage") or ("/usr/sbin/semanage" if Path("/usr/sbin/semanage").is_file() else None)
    restorecon = which("restorecon") or ("/usr/sbin/restorecon" if Path("/usr/sbin/restorecon").is_file() else None)
    detail = ""
    ok = True
    if semanage is None:
        result["warnings"].append("semanage_missing")
        ok = False
        detail = "semanage est introuvable (paquet policycoreutils-python-utils)."
    else:
        res = run([semanage, "fcontext", "-a", "-t", SELINUX_CONTENT_TYPE, pattern], timeout=30)
        result["commands"].append(f"semanage fcontext -a -t {SELINUX_CONTENT_TYPE} '{pattern}'")
        output = f"{res.stdout}\n{res.stderr}"
        if res.returncode != 0 and "already defined" in output.lower():
            res = run([semanage, "fcontext", "-m", "-t", SELINUX_CONTENT_TYPE, pattern], timeout=30)
            result["commands"].append(f"semanage fcontext -m -t {SELINUX_CONTENT_TYPE} '{pattern}'")
        if res.returncode != 0:
            ok = False
            detail = (res.stderr.strip() or res.stdout.strip() or f"code {res.returncode}")
            result["warnings"].append("semanage_failed")
    if restorecon is None:
        ok = False
        result["warnings"].append("restorecon_missing")
        detail = detail or "restorecon est introuvable (paquet policycoreutils)."
    else:
        target = _full(root, docroot)
        res = run([restorecon, "-R", str(target)], timeout=120)
        result["commands"].append(f"restorecon -R {docroot}")
        if res.returncode != 0:
            ok = False
            detail = detail or (res.stderr.strip() or res.stdout.strip() or f"code {res.returncode}")
            result["warnings"].append("restorecon_failed")
    result["applied"] = ok
    result["detail"] = detail
    result["pattern"] = pattern
    return result


def _ensure_docroot(root: Path, docroot: str) -> tuple[Path, bool]:
    full = _full(root, docroot)
    created = False
    if not full.exists():
        full.mkdir(parents=True, exist_ok=True)
        created = True
    if not full.is_dir():
        raise ActionError("invalid_params", f"Le dossier racine {docroot} n'est pas un dossier.")
    try:
        os.chmod(full, 0o755)
    except OSError:
        pass
    return full, created


def _ensure_cert(site: dict, root: Path, run, which) -> tuple[list[Path], list[str]]:
    if site["cert"] != "selfsigned":
        return [], []
    crt_rel, key_rel = cert_paths(site["name"])
    crt = _full(root, crt_rel)
    key = _full(root, key_rel)
    if crt.exists() and key.exists():
        return [], []
    openssl = which("openssl") or ("/usr/bin/openssl" if Path("/usr/bin/openssl").is_file() else None)
    if openssl is None:
        raise ActionError("cert_failed", "openssl est introuvable : impossible de créer le certificat auto-signé.")
    crt.parent.mkdir(parents=True, exist_ok=True)
    key.parent.mkdir(parents=True, exist_ok=True)
    domain = site["domains"][0]
    command = [
        openssl,
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-days",
        "825",
        "-subj",
        f"/CN={domain}",
        "-keyout",
        str(key),
        "-out",
        str(crt),
    ]
    res = run(command, timeout=60)
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"code {res.returncode}"
        for path in (crt, key):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise ActionError("cert_failed", f"Création du certificat auto-signé impossible : {detail}")
    for path, mode in ((key, 0o600), (crt, 0o644)):
        try:
            if path.exists():
                os.chmod(path, mode)
        except OSError:
            pass
    readable = (
        f"openssl req -x509 -newkey rsa:2048 -nodes -days 825 -subj /CN={domain} "
        f"-keyout {key_rel} -out {crt_rel}"
    )
    return [crt, key], [readable]


# -- sites.list ------------------------------------------------------------


def _sites_list(context: dict) -> dict:
    paths = context["paths"]
    root = context["root"]
    which = context["which"]
    out: list[dict] = []
    readable = True
    try:
        entries = sorted(paths.sites_dir.glob("*.json"))
    except OSError:
        entries = []
        readable = False
    for entry in entries:
        try:
            data = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            readable = False
            continue
        if not isinstance(data, dict) or data.get("hostdeck_site") != GENERATED_META_MARKER:
            continue
        name = data.get("name")
        server = data.get("server")
        if not isinstance(name, str) or server not in WEB_SERVERS:
            continue
        enabled = bool(data.get("enabled", True))
        paths_for = vhost_paths(name)[server]
        conf_rel = paths_for["enabled" if enabled else "disabled"]
        domains = data.get("domains")
        raw_proxies = data.get("proxies")
        try:
            proxies = normalize_proxies(raw_proxies if isinstance(raw_proxies, list) else [])
        except SiteValidationError:
            proxies = []
        site = {
            "name": name,
            "domains": [str(d) for d in domains] if isinstance(domains, list) else [],
            "docroot": str(data.get("docroot") or ""),
            "server": server,
            "php": str(data.get("php") or "none"),
            "php_pool": str(data.get("php_pool") or "site"),
            "redirect_https": bool(data.get("redirect_https", False)),
            "cert": str(data.get("cert") or "none"),
            "enabled": enabled,
            "proxies": proxies,
            "conf_path": conf_rel,
            "conf_exists": _full(root, conf_rel).exists(),
            "meta_path": str(entry),
        }
        if site["php"] != "none":
            shared = site["php_pool"] == "shared"
            pool_rel = pool_file(name, shared=shared)
            site["pool_path"] = pool_rel
            site["socket"] = site_socket(site)
            site["pool_exists"] = _full(root, pool_rel).exists()
        out.append(site)
    installed_versions = {version: _php_binary(which, version) is not None for version in PHP_VERSIONS}
    selinux = system_mod.selinux_state(root)
    return {
        "sites": out,
        "readable": readable,
        "php85_installed": installed_versions[PHP_85],
        "php_versions": installed_versions,
        "selinux": selinux if selinux is not None else "disabled",
    }


# -- sites.apply -----------------------------------------------------------


def _sites_apply(params: dict, context: dict, action: str = "sites.apply") -> dict:
    paths = context["paths"]
    root = context["root"]
    run = context["run"]
    which = context["which"]
    try:
        site = normalize_site(params)
    except SiteValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    name = site["name"]
    # Emplacements proxy : fournis, sinon conservés depuis les métadonnées.
    if "proxies" in params:
        try:
            proxies = normalize_proxies(params.get("proxies"))
        except SiteValidationError as exc:
            raise ActionError("invalid_params", str(exc)) from exc
    else:
        try:
            existing = _read_meta(paths, name)
            proxies = normalize_proxies(existing.get("proxies") if isinstance(existing.get("proxies"), list) else [])
        except (ActionError, SiteValidationError):
            proxies = []
    site["proxies"] = proxies
    if site["cert"] == "letsencrypt":
        crt_rel, key_rel = cert_paths(name)
        if not _full(root, crt_rel).exists() or not _full(root, key_rel).exists():
            raise ActionError(
                "cert_missing",
                "Aucun certificat Let's Encrypt n'existe pour ce site : obtiens-le d'abord depuis la page Accès et domaines.",
            )
    server = site["server"]
    spec = WEB_SERVERS[server]
    binary = _server_binary(spec, which)
    if binary is None:
        raise ActionError("not_installed", f"{spec['label']} n'est pas installé.")
    php_needed = site["php"] != "none"
    php_version = site["php"] if php_needed else None
    php_binary = _php_binary(which, php_version) if php_needed else None
    if php_needed and php_binary is None:
        raise ActionError(
            "not_installed",
            f"PHP {php_version} n'est pas installé. Installe-le depuis la page PHP avant d'activer PHP pour ce site.",
        )
    php_spec_cur = php_spec(php_version) if php_needed else None
    log_params = {
        "name": name,
        "server": server,
        "php": site["php"],
        "php_pool": site["php_pool"],
        "enabled": site["enabled"],
        "cert": site["cert"],
        "redirect_https": site["redirect_https"],
        "proxies": len(proxies),
    }

    # 1) Plan des fichiers et refus d'écraser un fichier étranger.
    all_vhosts = vhost_paths(name)
    target_rel = all_vhosts[server]["enabled" if site["enabled"] else "disabled"]
    other_state_rel = all_vhosts[server]["disabled" if site["enabled"] else "enabled"]
    plan: dict[str, str | None] = {}
    pool_written = False
    try:
        target_full = _full(root, target_rel)
        if target_full.exists():
            text = target_full.read_text(encoding="utf-8", errors="replace")
            if not has_generated_header(text):
                raise ActionError(
                    "foreign_file",
                    f"Le fichier {target_rel} n'a pas l'en-tête « Généré par HostDeck » : HostDeck ne l'écrase pas.",
                )
        plan[target_rel] = render_vhost(site)
        # Autres fichiers HostDeck du même site : ancien état, autre serveur.
        for rel in (
            other_state_rel,
            all_vhosts["apache"]["enabled"],
            all_vhosts["apache"]["disabled"],
            all_vhosts["nginx"]["enabled"],
            all_vhosts["nginx"]["disabled"],
        ):
            if rel == target_rel or rel in plan:
                continue
            owned = _owned_file(root, rel)
            if owned is not None:
                plan[rel] = None

        # Anciens pools HostDeck du site, toutes versions PHP confondues.
        old_pools = [pool_file(name, version=version) for version in PHP_VERSIONS]
        if php_needed:
            tuning = load_stored_tuning(paths, php_version)
            if site["php_pool"] == "shared":
                shared_rel = pool_file(shared=True, version=php_version)
                _owned_file(root, shared_rel, pool=True)
                plan[shared_rel] = render_pool(site, shared=True, tuning=tuning)
                pool_written = True
                own_rel = pool_file(name, version=php_version)
                if _owned_file(root, own_rel, pool=True) is not None:
                    plan[own_rel] = None
            else:
                own_rel = pool_file(name, version=php_version)
                _owned_file(root, own_rel, pool=True)
                plan[own_rel] = render_pool(site, shared=False, tuning=tuning)
                pool_written = True
            for rel in old_pools:
                if rel != own_rel and rel not in plan and _owned_file(root, rel, pool=True) is not None:
                    plan[rel] = None
        else:
            for rel in old_pools:
                if rel not in plan and _owned_file(root, rel, pool=True) is not None:
                    plan[rel] = None
    except ActionError:
        raise
    except OSError as exc:
        raise ActionError("invalid_params", f"Lecture impossible des fichiers de configuration : {exc}") from exc

    # 2) Sauvegarde avant toute modification.
    initial_snapshot = _snapshot([_full(root, rel) for rel in plan])
    meta_file = meta_path(paths, name)
    initial_snapshot[meta_file] = meta_file.read_bytes() if meta_file.exists() else None
    try:
        backup = _backup_create({"scope": "sites"}, paths, root)
    except ActionError as exc:
        _log_failure(context, action, log_params, "sauvegarde de la configuration des sites", "backup_failed", exc.message)
        raise ActionError("backup_failed", exc.message) from exc

    commands: list[str] = []
    warnings: list[str] = []
    created_docroot = False
    created_cert: list[Path] = []
    docroot_full = _full(root, site["docroot"])
    rollback_snapshot = dict(initial_snapshot)

    def rollback() -> None:
        _restore(rollback_snapshot)
        for cert_file in created_cert:
            try:
                cert_file.unlink(missing_ok=True)
            except OSError:
                pass
        if created_docroot:
            try:
                if docroot_full.is_dir() and not any(docroot_full.iterdir()):
                    docroot_full.rmdir()
            except OSError:
                pass

    try:
        # 3) Dossier racine, permissions et certificat.
        docroot_full, created_docroot = _ensure_docroot(root, site["docroot"])
        created_cert, cert_commands = _ensure_cert(site, root, run, which)
        commands.extend(cert_commands)

        # 4) Écriture atomique des fichiers de configuration.
        for rel, content in plan.items():
            full = _full(root, rel)
            if content is None:
                full.unlink(missing_ok=True)
                commands.append(f"rm {rel}")
            else:
                is_pool = rel.endswith(".conf") and rel.startswith("/etc/php-fpm.d/")
                _atomic_write(full, content, 0o644)
                commands.append(f"écriture de {rel}")
        meta_file.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(meta_file, render_meta(site), 0o644)

        # 5) SELinux : semanage fcontext + restorecon (jamais chmod 777).
        selinux = _apply_selinux(site["docroot"], root, run, which)
        warnings.extend(selinux["warnings"])
        commands.extend(selinux["commands"])
        if selinux.get("reason") == "selinux_disabled":
            commands.append("SELinux désactivé : étiquetage ignoré")

        # 6) Tests de configuration : PHP-FPM puis serveur web.
        test_output = ""
        if pool_written and php_binary is not None:
            php_result = run([php_binary, "-t"], timeout=30)
            php_output = "\n".join(
                part for part in (php_result.stdout.strip(), php_result.stderr.strip()) if part
            ).strip()
            if php_result.returncode != 0:
                rollback()
                detail = php_output or f"code {php_result.returncode}"
                message = f"PHP-FPM n'a pas passé le test de configuration : {detail}"
                _log_failure(context, action, log_params, "; ".join(commands), "config_test_failed", message)
                raise ActionError("config_test_failed", message)
            test_output = php_output

        test_result, output, passed = _config_test(spec, binary, run)
        if not passed:
            rollback()
            detail = output or f"code {test_result.returncode}"
            message = f"{spec['short']} n'a pas passé le test de configuration : {detail}"
            _log_failure(context, action, log_params, "; ".join(commands), "config_test_failed", message, test_result.duration_ms)
            raise ActionError("config_test_failed", message)

        # 7) Rechargement du serveur web (s'il tourne) ; annulation en cas d'échec.
        reloaded = False
        if _is_active(spec["unit"], run):
            reload_res = run(["systemctl", "reload", spec["unit"]], timeout=60)
            if reload_res.returncode != 0:
                rollback()
                run(["systemctl", "reload", spec["unit"]], timeout=60)
                detail = reload_res.stderr.strip() or f"code {reload_res.returncode}"
                message = f"Le rechargement de {spec['short']} a échoué : {detail}. La configuration précédente a été remise."
                _log_failure(context, action, log_params, "; ".join(commands), "reload_failed", message, reload_res.duration_ms)
                raise ActionError("reload_failed", message)
            reloaded = True
            commands.append(f"systemctl reload {spec['unit']}")
        else:
            warnings.append("server_inactive")

        if pool_written and php_binary is not None and php_spec_cur is not None:
            php_unit = php_spec_cur["unit"]
            if _is_active(php_unit, run):
                php_reload = run(["systemctl", "reload-or-restart", php_unit], timeout=60)
                if php_reload.returncode != 0:
                    rollback()
                    detail = php_reload.stderr.strip() or f"code {php_reload.returncode}"
                    message = f"Le rechargement de {php_unit} a échoué : {detail}. La configuration précédente a été remise."
                    _log_failure(context, action, log_params, "; ".join(commands), "reload_failed", message, php_reload.duration_ms)
                    raise ActionError("reload_failed", message)
                commands.append(f"systemctl reload-or-restart {php_unit}")
            else:
                warnings.append("php_fpm_inactive")
    except ActionError:
        raise
    except OSError as exc:
        rollback()
        _log_failure(context, action, log_params, "; ".join(commands), "write_failed", str(exc))
        raise ActionError("write_failed", f"Écriture impossible : {exc}") from exc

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
        "site": site,
        "conf_path": target_rel,
        "pool_path": next(
            (
                rel
                for rel, content in plan.items()
                if content is not None and php_spec_cur is not None and rel.startswith(php_spec_cur["pool_dir"] + "/")
            ),
            None,
        ),
        "backup": backup["backup"],
        "warnings": warnings,
        "test_output": test_output or output,
        "reloaded": reloaded,
        "created_docroot": created_docroot,
        "selinux_commands": selinux["commands"],
    }


# -- sites.remove ----------------------------------------------------------


def _proxy_save(params: dict, context: dict) -> dict:
    """Remplace les emplacements proxy d'un site via le cycle sites.apply."""
    paths = context["paths"]
    try:
        name = validate_name(params.get("name"))
    except SiteValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    meta = _read_meta(paths, name)
    merged = {
        "name": name,
        "domains": meta.get("domains"),
        "docroot": meta.get("docroot"),
        "server": meta.get("server"),
        "php": meta.get("php", "none"),
        "php_pool": meta.get("php_pool", "site"),
        "redirect_https": bool(meta.get("redirect_https", False)),
        "cert": meta.get("cert", "none"),
        "enabled": bool(meta.get("enabled", True)),
        "proxies": params.get("proxies"),
    }
    return _sites_apply(merged, context, action="proxy.save")


def _read_meta(paths, name: str) -> dict:
    file = meta_path(paths, name)
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ActionError("unknown_site", f"Site inconnu : {name}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ActionError("unknown_site", f"Métadonnées illisibles pour {name}.") from exc
    if not isinstance(data, dict) or data.get("hostdeck_site") != GENERATED_META_MARKER:
        raise ActionError("unknown_site", f"Site inconnu : {name}")
    return data


def _sites_remove(params: dict, context: dict) -> dict:
    paths = context["paths"]
    root = context["root"]
    run = context["run"]
    which = context["which"]
    action = "sites.remove"
    try:
        name = validate_name(params.get("name"))
    except SiteValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    meta = _read_meta(paths, name)
    server = meta.get("server") if meta.get("server") in WEB_SERVERS else "apache"
    spec = WEB_SERVERS[server]
    log_params = {"name": name, "server": server}

    candidates: list[tuple[str, bool]] = []
    for srv in ("apache", "nginx"):
        for state in ("enabled", "disabled"):
            candidates.append((vhost_paths(name)[srv][state], False))
    for version in PHP_VERSIONS:
        candidates.append((pool_file(name, version=version), True))
    targets: list[Path] = []
    removed: list[str] = []
    try:
        for rel, is_pool in candidates:
            owned = _owned_file(root, rel, pool=is_pool)
            if owned is not None:
                targets.append(owned)
                removed.append(rel)
    except ActionError:
        raise
    meta_file = meta_path(paths, name)
    targets.append(meta_file)
    removed.append(str(meta_file))
    snapshot = _snapshot(targets)
    try:
        backup = _backup_create({"scope": "sites"}, paths, root)
    except ActionError as exc:
        _log_failure(context, action, log_params, f"suppression du site {name}", "backup_failed", exc.message)
        raise ActionError("backup_failed", exc.message) from exc

    binary = _server_binary(spec, which)
    commands = [f"rm {rel}" for rel in removed]
    try:
        for path in targets:
            path.unlink(missing_ok=True)
        test_output = ""
        if binary is not None:
            test_result, output, passed = _config_test(spec, binary, run)
            if not passed:
                _restore(snapshot)
                detail = output or f"code {test_result.returncode}"
                message = f"{spec['short']} n'a pas passé le test de configuration après suppression : {detail}"
                _log_failure(context, action, log_params, "; ".join(commands), "config_test_failed", message, test_result.duration_ms)
                raise ActionError("config_test_failed", message)
            test_output = output
            if _is_active(spec["unit"], run):
                reload_res = run(["systemctl", "reload", spec["unit"]], timeout=60)
                if reload_res.returncode != 0:
                    _restore(snapshot)
                    run(["systemctl", "reload", spec["unit"]], timeout=60)
                    detail = reload_res.stderr.strip() or f"code {reload_res.returncode}"
                    message = f"Le rechargement de {spec['short']} a échoué : {detail}. Le site a été conservé."
                    _log_failure(context, action, log_params, "; ".join(commands), "reload_failed", message, reload_res.duration_ms)
                    raise ActionError("reload_failed", message)
                commands.append(f"systemctl reload {spec['unit']}")
    except ActionError:
        raise
    except OSError as exc:
        _restore(snapshot)
        _log_failure(context, action, log_params, "; ".join(commands), "write_failed", str(exc))
        raise ActionError("write_failed", f"Suppression impossible : {exc}") from exc

    warnings: list[str] = []
    if binary is None:
        warnings.append("server_inactive")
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
        "name": name,
        "server": server,
        "backup": backup["backup"],
        "removed": removed,
        "docroot": str(meta.get("docroot") or ""),
        "docroot_kept": True,
        "warnings": warnings,
        "test_output": test_output if binary is not None else "",
    }


# -- site.test -------------------------------------------------------------


def _site_test(params: dict, context: dict) -> dict:
    run = context["run"]
    which = context["which"]
    name = params.get("name")
    server = params.get("server")
    site_name: str | None = None
    if name is not None:
        try:
            site_name = validate_name(name)
        except SiteValidationError as exc:
            raise ActionError("invalid_params", str(exc)) from exc
        meta = _read_meta(context["paths"], site_name)
        server = meta.get("server")
    if server not in WEB_SERVERS:
        raise ActionError("invalid_params", "Serveur web invalide.")
    spec = WEB_SERVERS[server]
    binary = _server_binary(spec, which)
    if binary is None:
        raise ActionError("not_installed", f"{spec['label']} n'est pas installé.")
    result, output, passed = _config_test(spec, binary, run)
    log_params = {"server": server}
    if site_name:
        log_params["name"] = site_name
    _log_action(
        _ctx(context),
        action="site.test",
        params=log_params,
        command=f"{binary} -t",
        ok=passed,
        exit_code=result.returncode,
        duration_ms=result.duration_ms,
        error=None if passed else _first_line(output or f"code {result.returncode}"),
    )
    return {
        "server": server,
        "name": site_name,
        "passed": passed,
        "exit_code": result.returncode,
        "output": output,
    }


# -- php85.install ---------------------------------------------------------


def _php85_install(context: dict) -> dict:
    run = context["run"]
    which = context["which"]
    action = "php85.install"
    dnf = which("dnf") or which("dnf5")
    if dnf is None:
        raise ActionError("install_failed", "dnf est introuvable sur cette machine.")
    packages = list(PHP_PACKAGES[PHP_85])
    base_command = f"dnf install -y {' '.join(packages)}"
    install = run([dnf, "install", "-y", *packages], timeout=900)
    if install.returncode != 0:
        detail = install.stderr.strip() or install.stdout.strip() or f"code {install.returncode}"
        _log_failure(context, action, {"packages": packages}, base_command, "install_failed", detail, install.duration_ms)
        raise ActionError("install_failed", detail)

    binary = _php_binary(which)
    if binary is None:
        message = "Le binaire php-fpm est introuvable après l'installation."
        _log_failure(context, action, {"packages": packages}, base_command, "install_failed", message, install.duration_ms)
        raise ActionError("install_failed", message)

    test_result = run([binary, "-t"], timeout=30)
    output = "\n".join(part for part in (test_result.stdout.strip(), test_result.stderr.strip()) if part).strip()
    if test_result.returncode != 0:
        detail = output or f"code {test_result.returncode}"
        message = f"PHP-FPM n'a pas passé le test de configuration : {detail}"
        _log_failure(context, action, {"packages": packages}, base_command, "config_test_failed", message, install.duration_ms + test_result.duration_ms)
        raise ActionError("config_test_failed", message)

    started = False
    note: str | None = None
    command = base_command
    total_ms = install.duration_ms + test_result.duration_ms
    if _is_active("php-fpm", run):
        note = "already_active"
    else:
        command = f"{base_command} && systemctl enable --now php-fpm"
        start = run(["systemctl", "enable", "--now", "php-fpm"], timeout=120)
        total_ms += start.duration_ms
        if start.returncode != 0:
            run(["systemctl", "disable", "--now", "php-fpm"], timeout=60)
            detail = start.stderr.strip() or f"code {start.returncode}"
            message = f"Les paquets sont installés, mais PHP-FPM n'a pas démarré : {detail}"
            _log_failure(context, action, {"packages": packages}, command, "start_failed", message, total_ms)
            raise ActionError("start_failed", message)
        started = True

    _log_action(
        _ctx(context),
        action=action,
        params={"packages": packages, "started": started},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=total_ms,
    )
    return {
        "php": PHP_85,
        "packages": packages,
        "started": started,
        "note": note,
        "test_output": output,
    }


# -- selinux.fcontext ------------------------------------------------------


def _selinux_fcontext(params: dict, context: dict) -> dict:
    root = context["root"]
    run = context["run"]
    which = context["which"]
    action = "selinux.fcontext"
    raw = params.get("path")
    if not isinstance(raw, str):
        raise ActionError("invalid_params", "Chemin invalide.")
    try:
        docroot = validate_docroot(raw, "site")
    except SiteValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    full = _full(root, docroot)
    if not full.is_dir():
        raise ActionError("invalid_params", f"Dossier introuvable : {docroot}")
    result = _apply_selinux(docroot, root, run, which)
    log_params = {"path": docroot}
    command = "; ".join(result["commands"]) or "SELinux : vérification"
    if "selinux_disabled" in result["warnings"]:
        _log_action(_ctx(context), action=action, params=log_params, command=command, ok=True, exit_code=0, duration_ms=None)
        return {"path": docroot, "applied": False, "reason": "selinux_disabled", "pattern": result.get("pattern", ""), "commands": []}
    if not result["applied"]:
        message = result["detail"] or "L'étiquetage SELinux a échoué."
        _log_failure(context, action, log_params, command, "command_failed", message)
        raise ActionError("command_failed", message)
    _log_action(_ctx(context), action=action, params=log_params, command=command, ok=True, exit_code=0, duration_ms=None)
    return {
        "path": docroot,
        "applied": True,
        "pattern": result["pattern"],
        "commands": result["commands"],
    }
