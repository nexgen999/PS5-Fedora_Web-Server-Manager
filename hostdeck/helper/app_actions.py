"""Actions de l'assistant pour les applications web (étape 7).

WordPress et h5ai sont téléchargés avec ``curl`` (liste d'arguments, jamais de
shell), vérifiés (archive, structure, empreinte SHA-256), puis extraits dans
le dossier du site. Cycle commun : validation → sauvegarde → exécution →
vérification → annulation si échec → journal. Le mot de passe admin et les
mots de passe de base ne sont jamais journalisés.
"""

from __future__ import annotations

import hashlib
import json
import os
import pwd
import re
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from hostdeck.engine import apps as apps_mod
from hostdeck.engine import databases as db_mod
from hostdeck.engine.apps import (
    AppValidationError,
    H5AI_API_URL,
    H5AI_FALLBACK_URL,
    H5AI_FALLBACK_VERSION,
    H5AI_REQUIRED,
    WORDPRESS_ARCHIVE_NAME,
    WORDPRESS_REQUIRED,
    WORDPRESS_URL,
    normalize_h5ai,
    normalize_wordpress,
)
from hostdeck.engine.databases import (
    DbValidationError,
    check_database_sql,
    check_user_sql,
    load_records,
    validate_database_name,
    validate_user_name,
)
from hostdeck.engine.sites import (
    PHP_VERSIONS,
    SiteValidationError,
    normalize_proxies,
    normalize_site,
    site_url,
    validate_name as validate_site_name,
)
from hostdeck.engine.webserver import WEB_SERVER_IDS, WEB_SERVERS
from hostdeck.helper import db_actions, sites_actions
from hostdeck.helper.server import (
    ActionError,
    _backup_create,
    _first_line,
    _is_active,
    _log_action,
    _prune_backups,
)

WEB_USER = "apache"
WEB_GROUP = "apache"
PHP_CHOICES = PHP_VERSIONS
DOWNLOAD_TIMEOUT = 240
CURL_BASE = ("-f", "-L", "--retry", "2", "--connect-timeout", "30")


def dispatch(action: str, params: dict, context: dict) -> dict:
    if action == "apps.list":
        return _apps_list(context)
    if action == "apps.install_wordpress":
        return _install_wordpress(params, context)
    if action == "apps.install_h5ai":
        return _install_h5ai(params, context)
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


def _require_binary(which, name: str, fallback: str, label: str) -> str:
    binary = _binary(which, name, fallback)
    if binary is None:
        raise ActionError("install_failed", f"{label} est introuvable sur cette machine.")
    return binary


def _web_ids() -> tuple[int, int] | None:
    """(uid, gid) du propriétaire apache:apache, ou None s'il n'existe pas."""
    try:
        entry = pwd.getpwnam(WEB_USER)
    except KeyError:
        return None
    return entry.pw_uid, entry.pw_gid


def _apply_tree(path: Path, *, dirs_mode: int, files_mode: int, uid_gid: tuple[int, int] | None) -> None:
    """Applique permissions et propriétaire à tout un dossier (sans suivre les liens)."""
    if not path.exists():
        return
    if path.is_file() or path.is_symlink():
        os.chmod(path, files_mode, follow_symlinks=False)
        if uid_gid is not None and not path.is_symlink():
            os.chown(path, uid_gid[0], uid_gid[1])
        return
    for current, dirnames, filenames in os.walk(path, topdown=False):
        current_path = Path(current)
        for name in filenames:
            item = current_path / name
            try:
                os.chmod(item, files_mode, follow_symlinks=False)
                if uid_gid is not None and not item.is_symlink():
                    os.chown(item, uid_gid[0], uid_gid[1])
            except OSError:
                pass
        for name in dirnames:
            item = current_path / name
            if item.is_symlink():
                continue
            try:
                os.chmod(item, dirs_mode)
                if uid_gid is not None:
                    os.chown(item, uid_gid[0], uid_gid[1])
            except OSError:
                pass
    try:
        os.chmod(path, dirs_mode)
        if uid_gid is not None:
            os.chown(path, uid_gid[0], uid_gid[1])
    except OSError:
        pass


def _dir_is_empty(path: Path) -> bool:
    if not path.exists():
        return True
    if not path.is_dir():
        return False
    try:
        return next(path.iterdir(), None) is None
    except OSError:
        return False


def _clear_dir(path: Path) -> None:
    if not path.exists():
        path.mkdir(parents=True, exist_ok=True)
        return
    for child in path.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink(missing_ok=True)


def _snapshot_dir(target: Path) -> Path | None:
    if not target.is_dir():
        return None
    holder = Path(tempfile.mkdtemp(prefix="hostdeck-app-snap-"))
    shutil.copytree(target, holder / "content", symlinks=True)
    return holder


def _restore_dir(target: Path, snapshot: Path | None, *, existed: bool) -> None:
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    if snapshot is not None:
        shutil.copytree(snapshot / "content", target, symlinks=True)
    elif existed:
        target.mkdir(parents=True, exist_ok=True)


def _cleanup_snapshot(snapshot: Path | None) -> None:
    if snapshot is not None:
        shutil.rmtree(snapshot, ignore_errors=True)


def _backup_content(paths, source: Path) -> dict:
    """Sauvegarde persistante du contenu d'un dossier avant écrasement confirmé."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base_name = f"apps-{stamp}"
    target = paths.backups_dir / base_name
    suffix = 1
    while target.exists():
        target = paths.backups_dir / f"{base_name}-{suffix}"
        suffix += 1
    try:
        target.mkdir(parents=True, exist_ok=False)
        shutil.copytree(source, target / "content", symlinks=True)
        manifest = {
            "name": target.name,
            "scope": "apps",
            "created_at": apps_mod.now_iso(),
            "items": [f"contenu de {source}"],
        }
        (target / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        shutil.rmtree(target, ignore_errors=True)
        raise ActionError("backup_failed", f"La sauvegarde du dossier a échoué : {exc}") from exc
    _prune_backups(paths.backups_dir, "apps")
    return {"backup": target.name, "path": str(target)}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


# -- sites et bases ---------------------------------------------------------


def _installed_php(which) -> list[str]:
    return [version for version in PHP_VERSIONS if sites_actions._php_binary(which, version) is not None]


def _active_server(run, which) -> str | None:
    for server_id in WEB_SERVER_IDS:
        if _is_active(WEB_SERVERS[server_id]["unit"], run):
            return server_id
    return None


def _prepare_site(params: dict, clean: dict, context: dict, action: str) -> tuple[dict, bool, list[str]]:
    """Trouve ou crée le site cible (PHP actif, HTTPS + redirection si certificat)."""
    paths = context["paths"]
    root = context["root"]
    run = context["run"]
    which = context["which"]
    name = clean["site"]
    warnings: list[str] = []
    try:
        existing = sites_actions._read_meta(paths, name)
    except ActionError:
        existing = None

    if existing is None:
        if not clean.get("create"):
            raise ActionError("unknown_site", f"Site inconnu : {name}. Choisis un site existant ou crée-le.")
        installed = _installed_php(which)
        if not installed:
            raise ActionError(
                "not_installed",
                "PHP n'est installé dans aucune version. Installe PHP depuis la page PHP avant WordPress ou h5ai.",
            )
        php = params.get("php")
        if php in (None, "", "none"):
            php = installed[0]
        if php not in installed:
            raise ActionError("not_installed", f"PHP {php} n'est pas installé.")
        server = params.get("server")
        if server in (None, ""):
            server = _active_server(run, which)
            if server is None:
                raise ActionError(
                    "no_active_server",
                    "Aucun serveur web actif. Démarre Apache ou nginx depuis la page Serveur web.",
                )
        if server not in WEB_SERVER_IDS:
            raise ActionError("invalid_params", "Serveur web invalide.")
        cert = params.get("cert", "selfsigned" if params.get("https", True) else "none")
        if cert not in ("none", "selfsigned", "letsencrypt"):
            raise ActionError("invalid_params", "Type de certificat invalide.")
        raw = {
            "name": name,
            "domains": params.get("domains"),
            "docroot": params.get("docroot"),
            "server": server,
            "php": php,
            "php_pool": params.get("php_pool", "site"),
            "cert": cert,
            "redirect_https": cert != "none",
            "enabled": True,
        }
        try:
            normalized = normalize_site(raw)
        except SiteValidationError as exc:
            raise ActionError("invalid_params", str(exc)) from exc
        applied = sites_actions._sites_apply(normalized, context, action=action)
        return applied["site"], True, warnings

    meta = existing
    try:
        raw = {
            "name": name,
            "domains": meta.get("domains"),
            "docroot": meta.get("docroot"),
            "server": meta.get("server"),
            "php": meta.get("php"),
            "php_pool": meta.get("php_pool", "site"),
            "cert": meta.get("cert", "none"),
            "redirect_https": bool(meta.get("redirect_https", False)),
            "enabled": bool(meta.get("enabled", True)),
        }
        site = normalize_site(raw)
    except SiteValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    site["proxies"] = normalize_proxies(meta.get("proxies") if isinstance(meta.get("proxies"), list) else [])

    changed = False
    if site["php"] == "none":
        installed = _installed_php(which)
        if not installed:
            raise ActionError(
                "not_installed",
                "PHP n'est installé dans aucune version. Installe PHP depuis la page PHP avant WordPress ou h5ai.",
            )
        site["php"] = params.get("php") if params.get("php") in installed else installed[0]
        changed = True
    crt_rel, key_rel = (f"/etc/pki/tls/certs/hostdeck-{name}.crt", f"/etc/pki/tls/private/hostdeck-{name}.key")
    cert_exists = _full(root, crt_rel).is_file() and _full(root, key_rel).is_file()
    requested_cert = params.get("cert")
    if requested_cert in ("selfsigned", "letsencrypt") and site["cert"] == "none":
        site["cert"] = requested_cert
        changed = True
    if site["cert"] == "none" and cert_exists:
        site["cert"] = "selfsigned"
        changed = True
    if site["cert"] != "none" and not site["redirect_https"]:
        site["redirect_https"] = True
        changed = True
    if changed:
        applied = sites_actions._sites_apply(site, context, action=action)
        return applied["site"], False, warnings
    return site, False, warnings


def _read_password(secret_path: Path) -> str:
    try:
        text = secret_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ActionError("secret_missing", f"Secret de base illisible : {exc}") from exc
    match = re.search(r"^Mot de passe\s*:\s*(\S+)\s*$", text, flags=re.MULTILINE)
    if not match:
        raise ActionError("secret_missing", "Mot de passe absent du fichier de secret.")
    return match.group(1)


def _ensure_database(site_name: str, context: dict) -> tuple[dict, bool]:
    """Trouve la base liée au site ou la crée à la volée. Retourne (infos, créée)."""
    paths = context["paths"]
    run = context["run"]
    which = context["which"]
    records, readable = load_records(paths)
    if not readable:
        raise ActionError("write_failed", "Les métadonnées des bases (/etc/hostdeck/db/databases.json) sont illisibles.")
    linked = next((item for item in records if item.get("site") == site_name), None)
    created = False
    if linked is not None:
        record = linked
    else:
        raw = site_name.replace("-", "_")
        if not raw[0].isalpha():
            raw = "wp_" + raw
        raw = raw[:32]
        try:
            database = validate_database_name(raw)
            user = validate_user_name(raw[:16])
        except DbValidationError as exc:
            raise ActionError("invalid_params", f"Nom de base dérivé du site refusé : {exc}") from exc
        existing = next((item for item in records if item["database"] == database), None)
        if existing is not None:
            record = existing
            db_actions._db_link({"site": site_name, "database": database}, context)
        else:
            db_actions._db_create({"database": database, "user": user}, context)
            db_actions._db_link({"site": site_name, "database": database}, context)
            created = True
            records, readable = load_records(paths)
            record = next((item for item in records if item["database"] == database), None)
            if record is None:
                raise ActionError("write_failed", "La base créée est introuvable dans les métadonnées.")
    password = _read_password(db_mod.secret_file(paths, record["database"]))
    return (
        {
            "database": record["database"],
            "user": record["user"],
            "password": password,
            "host": "localhost",
            "secret_path": f"/etc/hostdeck/secrets/{record['database']}.txt",
        },
        created,
    )


def _rollback_database(database: str, context: dict) -> None:
    try:
        db_actions._db_drop({"database": database}, context)
    except ActionError:
        pass


def _save_app_record(paths, record: dict, existing: list[dict]) -> list[dict]:
    updated = []
    replaced = False
    for item in existing:
        if item.get("app") == record.get("app") and item.get("site") == record.get("site") and item.get("folder", "") == record.get("folder", ""):
            updated.append(record)
            replaced = True
        else:
            updated.append(item)
    if not replaced:
        updated.append(record)
    _atomic_write(apps_mod.meta_file(paths), apps_mod.render_apps(apps_mod.normalize_apps({"apps": updated})), 0o644)
    return updated


# -- lecture ----------------------------------------------------------------


def _apps_list(context: dict) -> dict:
    paths = context["paths"]
    which = context["which"]
    records, readable = apps_mod.load_apps(paths)
    sites_data = sites_actions._sites_list(context)
    db_records, db_readable = load_records(paths)
    return {
        "apps": records,
        "readable": readable and db_readable,
        "sites": sites_data.get("sites", []),
        "databases": db_records,
        "php_versions": {version: sites_actions._php_binary(which, version) is not None for version in PHP_VERSIONS},
    }


# -- WordPress --------------------------------------------------------------


def _verify_wordpress_archive(archive: Path, run, gzip_bin: str, tar_bin: str) -> list[str]:
    if not archive.is_file() or archive.stat().st_size < 100:
        raise ActionError("archive_invalid", "L'archive WordPress téléchargée est vide ou trop petite.")
    check = run([gzip_bin, "-t", str(archive)], timeout=60)
    if check.returncode != 0:
        detail = check.stderr.strip() or f"code {check.returncode}"
        raise ActionError("archive_invalid", f"Archive gzip invalide : {detail}")
    listing = run([tar_bin, "-tzf", str(archive)], timeout=120)
    if listing.returncode != 0:
        detail = listing.stderr.strip() or f"code {listing.returncode}"
        raise ActionError("archive_invalid", f"Archive tar illisible : {detail}")
    entries = [line.strip() for line in (listing.stdout or "").splitlines() if line.strip()]
    if not entries:
        raise ActionError("archive_invalid", "L'archive WordPress est vide.")
    cleaned: set[str] = set()
    for entry in entries:
        normalized = entry.lstrip("./")
        parts = [part for part in normalized.split("/") if part not in ("", ".")]
        if entry.startswith("/") or ".." in parts or not parts or parts[0] != WORDPRESS_ARCHIVE_NAME:
            raise ActionError("archive_invalid", "L'archive WordPress contient un chemin refusé.")
        cleaned.add("/".join(parts))
    for required in WORDPRESS_REQUIRED:
        if required not in cleaned:
            raise ActionError("archive_invalid", f"L'archive WordPress est incomplète (élément manquant : {required}).")
    return entries


def _install_wordpress(params: dict, context: dict) -> dict:
    paths = context["paths"]
    root = context["root"]
    run = context["run"]
    which = context["which"]
    action = "apps.install_wordpress"
    try:
        clean = normalize_wordpress(params)
    except AppValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    curl_bin = _require_binary(which, "curl", "/usr/bin/curl", "curl")
    tar_bin = _require_binary(which, "tar", "/usr/bin/tar", "tar")
    gzip_bin = _require_binary(which, "gzip", "/usr/bin/gzip", "gzip")

    site, site_created, site_warnings = _prepare_site(params, clean, context, action)
    warnings = list(site_warnings)
    name = site["name"]
    docroot = _full(root, site["docroot"])
    base_url = site_url(site)
    host = site["domains"][0]
    title = clean["title"] or name
    admin_email = clean["admin_email"] or f"admin@{host}"
    try:
        admin_email_checked = apps_mod.validate_email(admin_email, admin_email)
    except AppValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    admin_email = admin_email_checked

    non_empty = not _dir_is_empty(docroot)
    if non_empty and not clean["allow_overwrite"]:
        message = (
            f"Le dossier {site['docroot']} n'est pas vide. Confirme explicitement l'écrasement : "
            "son contenu sera sauvegardé avant remplacement."
        )
        _log_failure(context, action, {"site": name}, "vérification du dossier racine", message)
        raise ActionError("docroot_not_empty", message)
    backup_name = ""
    try:
        config_backup = _backup_create({"scope": "apps"}, paths, root)
    except ActionError as exc:
        _log_failure(context, action, {"site": name}, "sauvegarde de la configuration", exc.message)
        raise ActionError("backup_failed", exc.message) from exc
    backup_name = config_backup["backup"]
    content_backup = ""
    if non_empty:
        content = _backup_content(paths, docroot)
        content_backup = content["backup"]

    existed = docroot.is_dir()
    snapshot = _snapshot_dir(docroot)
    temp_dir = Path(tempfile.mkdtemp(prefix="hostdeck-wp-"))
    archive = temp_dir / "latest.tar.gz"
    extract_dir = temp_dir / "extract"
    command = (
        f"{curl_bin} {' '.join(CURL_BASE)} -o <temporaire> {WORDPRESS_URL}; "
        f"{gzip_bin} -t; {tar_bin} -tzf (vérification); "
        f"{tar_bin} -xzf --no-same-owner --no-same-permissions; "
        f"écriture de wp-config.php; chown {WEB_USER}:{WEB_GROUP}; permissions 0644/0755"
    )
    log_params = {"site": name, "database": "", "backup": backup_name, "content_backup": content_backup}
    database_info: dict | None = None
    db_created = False
    wrote_record = False
    try:
        _clear_dir(docroot)

        # 1) Téléchargement officiel par curl (sans shell).
        download = run(
            [curl_bin, *CURL_BASE, "--max-time", str(DOWNLOAD_TIMEOUT), "-o", str(archive), WORDPRESS_URL],
            timeout=DOWNLOAD_TIMEOUT + 20,
        )
        if download.returncode != 0:
            detail = download.stderr.strip() or f"code {download.returncode}"
            raise ActionError("download_failed", f"Téléchargement de WordPress impossible : {detail}")

        # 2) Vérification de l'archive (gzip, structure, empreinte).
        _verify_wordpress_archive(archive, run, gzip_bin, tar_bin)
        archive_sha = _sha256(archive)

        # 3) Extraction dans un dossier temporaire, puis copie dans le docroot.
        extract_dir.mkdir(parents=True, exist_ok=True)
        extraction = run(
            [tar_bin, "-xzf", str(archive), "-C", str(extract_dir), "--no-same-owner", "--no-same-permissions"],
            timeout=180,
        )
        if extraction.returncode != 0:
            detail = extraction.stderr.strip() or f"code {extraction.returncode}"
            raise ActionError("archive_invalid", f"Extraction de WordPress impossible : {detail}")
        source = extract_dir / WORDPRESS_ARCHIVE_NAME
        if not (source / "wp-settings.php").is_file() or not (source / "index.php").is_file():
            raise ActionError("archive_invalid", "L'archive WordPress ne contient pas le dossier attendu.")
        shutil.copytree(source, docroot, symlinks=False, dirs_exist_ok=True)
        try:
            version_php = (docroot / "wp-includes/version.php").read_text(encoding="utf-8", errors="replace")
            wp_version = apps_mod.parse_wp_version(version_php)
        except OSError:
            wp_version = ""

        # 4) Base MariaDB liée (créée à la volée si besoin).
        database_info, db_created = _ensure_database(name, context)
        log_params["database"] = database_info["database"]

        # 5) wp-config.php avec clés de sécurité et préfixe de table aléatoire.
        salts = apps_mod.generate_salts()
        table_prefix = apps_mod.generate_table_prefix()
        admin_password = apps_mod.generate_admin_password()
        config = apps_mod.render_wp_config(
            database=database_info["database"],
            user=database_info["user"],
            password=database_info["password"],
            table_prefix=table_prefix,
            salts=salts,
            site_url=base_url,
        )
        _atomic_write(docroot / "wp-config.php", config, 0o644)

        # 6) Permissions et propriétaire.
        uid_gid = _web_ids()
        if uid_gid is None:
            warnings.append("web_user_missing")
        _apply_tree(docroot, dirs_mode=0o755, files_mode=0o644, uid_gid=uid_gid)

        # 7) Création silencieuse des tables et du compte admin via PHP CLI.
        admin_url = base_url + "wp-admin/"
        admin_created = False
        from hostdeck.engine.php import php_spec

        spec = php_spec(site["php"])
        php_bin = _binary(which, spec["cli"], f"/usr/bin/{spec['cli']}")
        if php_bin is not None:
            script = apps_mod.apps_secrets_dir(paths) / f".wp-install-{name}.php"
            _atomic_write(
                script,
                apps_mod.render_install_script(
                    docroot=str(docroot),
                    host=host,
                    title=title,
                    admin_user=clean["admin_user"],
                    admin_password=admin_password,
                    admin_email=admin_email,
                ),
                0o600,
            )
            try:
                install = run([php_bin, str(script)], timeout=120)
                admin_created = install.returncode == 0
                if not admin_created:
                    warnings.append("wp_admin_manual")
            finally:
                try:
                    script.unlink(missing_ok=True)
                except OSError:
                    pass
        else:
            warnings.append("wp_admin_manual")

        # 8) Secret 0600 et métadonnées (jamais le mot de passe dans le journal).
        created_at = apps_mod.now_iso()
        secret_path = apps_mod.wordpress_secret_file(paths, name)
        _atomic_write(
            secret_path,
            apps_mod.render_wordpress_secret(
                site=name,
                admin_user=clean["admin_user"],
                admin_password=admin_password,
                admin_url=admin_url,
                database=database_info["database"],
                db_user=database_info["user"],
                db_password=database_info["password"],
                table_prefix=table_prefix,
                created_at=created_at,
            ),
            0o600,
        )
        record = {
            "app": "wordpress",
            "site": name,
            "path": site["docroot"],
            "url": base_url,
            "admin_url": admin_url,
            "admin_user": clean["admin_user"],
            "database": database_info["database"],
            "db_user": database_info["user"],
            "table_prefix": table_prefix,
            "secret_path": f"/etc/hostdeck/secrets/wp-{name}.txt",
            "version": wp_version,
            "admin_created": admin_created,
            "created_at": created_at,
            "warnings": warnings,
        }
        existing_records, readable = apps_mod.load_apps(paths)
        if not readable:
            existing_records = []
        _save_app_record(paths, record, existing_records)
        wrote_record = True
        log_params.update(
            {
                "backup": backup_name,
                "content_backup": content_backup,
                "version": wp_version,
                "https": site["cert"] != "none",
                "redirect_https": bool(site["redirect_https"]),
                "admin_created": admin_created,
                "archive_sha256": archive_sha,
                "site_created": site_created,
            }
        )
        _log_action(
            _ctx(context),
            action=action,
            params=log_params,
            command=command,
            ok=True,
            exit_code=0,
            duration_ms=download.duration_ms,
        )
        return {
            "app": "wordpress",
            "site": name,
            "path": site["docroot"],
            "url": base_url,
            "admin_url": admin_url,
            "admin_user": clean["admin_user"],
            "admin_password": admin_password,
            "admin_created": admin_created,
            "database": database_info["database"],
            "db_user": database_info["user"],
            "table_prefix": table_prefix,
            "version": wp_version,
            "https": site["cert"] != "none",
            "redirect_https": bool(site["redirect_https"]),
            "archive_sha256": archive_sha,
            "secret_path": f"/etc/hostdeck/secrets/wp-{name}.txt",
            "backup": backup_name,
            "content_backup": content_backup,
            "warnings": warnings,
            "site_created": site_created,
        }
    except ActionError as exc:
        if not wrote_record:
            _restore_dir(docroot, snapshot, existed=existed)
            if database_info is not None and db_created:
                _rollback_database(database_info["database"], context)
        _log_failure(context, action, log_params, command, exc.message)
        raise
    except Exception as exc:  # défensif (erreur d'écriture, etc.)
        if not wrote_record:
            _restore_dir(docroot, snapshot, existed=existed)
            if database_info is not None and db_created:
                _rollback_database(database_info["database"], context)
        _log_failure(context, action, log_params, command, str(exc))
        raise ActionError("write_failed", f"Installation de WordPress impossible : {exc}") from exc
    finally:
        _cleanup_snapshot(snapshot)
        shutil.rmtree(temp_dir, ignore_errors=True)


# -- h5ai -------------------------------------------------------------------


def _validate_zip_members(archive: Path) -> list[zipfile.ZipInfo]:
    try:
        with zipfile.ZipFile(archive) as bundle:
            bad = bundle.testzip()
            if bad is not None:
                raise ActionError("archive_invalid", f"Archive h5ai corrompue (élément {bad}).")
            infos = bundle.infolist()
    except (zipfile.BadZipFile, OSError) as exc:
        raise ActionError("archive_invalid", f"Archive h5ai illisible : {exc}") from exc
    if not infos:
        raise ActionError("archive_invalid", "L'archive h5ai est vide.")
    names: set[str] = set()
    for info in infos:
        raw = info.filename
        if raw.startswith("/") or "\\" in raw or ":" in raw.split("/")[0]:
            raise ActionError("archive_invalid", "L'archive h5ai contient un chemin absolu refusé.")
        parts = [part for part in raw.split("/") if part not in ("", ".")]
        if ".." in parts:
            raise ActionError("archive_invalid", "L'archive h5ai contient un chemin « .. » refusé.")
        if parts:
            names.add("/".join(parts))
        if info.is_dir() and any(name.startswith("/") for name in parts):
            raise ActionError("archive_invalid", "L'archive h5ai contient un chemin refusé.")
    for required in H5AI_REQUIRED:
        if required not in names:
            raise ActionError("archive_invalid", f"L'archive h5ai est incomplète (élément manquant : {required}).")
    return infos


def _extract_zip(archive: Path, destination: Path, infos: list[zipfile.ZipInfo]) -> None:
    destination_root = destination.resolve()
    with zipfile.ZipFile(archive) as bundle:
        for info in infos:
            parts = [part for part in info.filename.split("/") if part not in ("", ".")]
            if not parts:
                continue
            target = (destination_root.joinpath(*parts)).resolve()
            if not str(target).startswith(str(destination_root) + os.sep) and target != destination_root:
                raise ActionError("archive_invalid", "Chemin d'extraction refusé dans l'archive h5ai.")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(info) as source, target.open("wb") as handle:
                shutil.copyfileobj(source, handle)


def _latest_h5ai(curl_bin: str, run) -> tuple[str, str]:
    result = run(
        [curl_bin, "-fsSL", "--connect-timeout", "20", "--max-time", "40", H5AI_API_URL],
        timeout=50,
    )
    if result.returncode != 0 or not (result.stdout or "").strip():
        return H5AI_FALLBACK_VERSION, H5AI_FALLBACK_URL
    version, url = apps_mod.parse_h5ai_release(result.stdout)
    if not url.startswith("https://"):
        return H5AI_FALLBACK_VERSION, H5AI_FALLBACK_URL
    return version, url


def _install_h5ai(params: dict, context: dict) -> dict:
    paths = context["paths"]
    root = context["root"]
    run = context["run"]
    which = context["which"]
    action = "apps.install_h5ai"
    try:
        clean = normalize_h5ai(params)
    except AppValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    curl_bin = _require_binary(which, "curl", "/usr/bin/curl", "curl")

    site, site_created, site_warnings = _prepare_site(params, clean, context, action)
    warnings = list(site_warnings)
    name = site["name"]
    docroot = _full(root, site["docroot"])
    folder = clean["folder"]
    target = docroot / folder
    base_url = site_url(site)
    title = clean["title"] or f"{name} — {folder}"

    if target.exists() and not target.is_dir():
        raise ActionError("docroot_not_empty", f"Le chemin {site['docroot']}/{folder} existe et n'est pas un dossier.")
    non_empty = not _dir_is_empty(target)
    if non_empty and not clean["allow_overwrite"]:
        message = (
            f"Le dossier {site['docroot']}/{folder} n'est pas vide. Confirme explicitement l'écrasement : "
            "son contenu sera sauvegardé avant remplacement."
        )
        _log_failure(context, action, {"site": name, "folder": folder}, "vérification du dossier cible", message)
        raise ActionError("docroot_not_empty", message)
    try:
        config_backup = _backup_create({"scope": "apps"}, paths, root)
    except ActionError as exc:
        _log_failure(context, action, {"site": name, "folder": folder}, "sauvegarde de la configuration", exc.message)
        raise ActionError("backup_failed", exc.message) from exc
    backup_name = config_backup["backup"]
    content_backup = ""
    if non_empty:
        content_backup = _backup_content(paths, target)["backup"]

    existed = target.is_dir()
    snapshot = _snapshot_dir(target)
    temp_dir = Path(tempfile.mkdtemp(prefix="hostdeck-h5ai-"))
    archive = temp_dir / "h5ai.zip"
    extract_dir = temp_dir / "extract"
    log_params = {"site": name, "folder": folder, "backup": backup_name, "content_backup": content_backup}
    command = ""
    wrote_record = False
    try:
        target.mkdir(parents=True, exist_ok=True)
        _clear_dir(target)

        # 1) Dernière version publiée (API GitHub, repli sur la version connue).
        version, download_url = _latest_h5ai(curl_bin, run)
        log_params["version"] = version
        command = (
            f"{curl_bin} {' '.join(CURL_BASE)} -o <temporaire> {download_url}; "
            f"vérification zip; écriture de {folder}/index.php et {folder}/_h5ai/private/conf/options.json; "
            f"chown {WEB_USER}:{WEB_GROUP}; permissions "
            + ("0644/0755" if clean["writable"] else "0444/0555 (lecture seule)")
        )
        download = run(
            [curl_bin, *CURL_BASE, "--max-time", str(DOWNLOAD_TIMEOUT), "-o", str(archive), download_url],
            timeout=DOWNLOAD_TIMEOUT + 20,
        )
        if download.returncode != 0:
            detail = download.stderr.strip() or f"code {download.returncode}"
            raise ActionError("download_failed", f"Téléchargement de h5ai impossible : {detail}")

        # 2) Vérification de l'archive zip (intégrité, chemins, structure).
        if not archive.is_file() or archive.stat().st_size < 100:
            raise ActionError("archive_invalid", "L'archive h5ai téléchargée est vide.")
        infos = _validate_zip_members(archive)
        archive_sha = _sha256(archive)
        extract_dir.mkdir(parents=True, exist_ok=True)
        _extract_zip(archive, extract_dir, infos)
        source = extract_dir / "_h5ai"
        if not (source / "public" / "index.php").is_file():
            raise ActionError("archive_invalid", "L'archive h5ai ne contient pas le dossier _h5ai attendu.")
        shutil.copytree(source, target / "_h5ai", symlinks=False)

        # 3) Configuration minimale : mode d'affichage et titre.
        options_path = target / "_h5ai" / "private" / "conf" / "options.json"
        try:
            existing_options = options_path.read_text(encoding="utf-8", errors="replace") if options_path.is_file() else None
        except OSError:
            existing_options = None
        options_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(options_path, apps_mod.apply_h5ai_options(existing_options, view_mode=clean["view"]), 0o644)
        page_path = target / "_h5ai" / "private" / "php" / "pages" / "index.php"
        if page_path.is_file():
            try:
                page_html = page_path.read_text(encoding="utf-8", errors="replace")
                updated_html = apps_mod.apply_h5ai_title(page_html, title)
                if updated_html != page_html:
                    _atomic_write(page_path, updated_html, 0o644)
            except OSError:
                pass
        _atomic_write(target / "index.php", apps_mod.render_h5ai_index(), 0o644)

        # 4) Permissions et propriétaire : lecture seule sauf besoin d'écriture.
        uid_gid = _web_ids()
        if uid_gid is None:
            warnings.append("web_user_missing")
        if clean["writable"]:
            _apply_tree(target, dirs_mode=0o755, files_mode=0o644, uid_gid=uid_gid)
        else:
            _apply_tree(target, dirs_mode=0o555, files_mode=0o444, uid_gid=uid_gid)

        # 5) Métadonnées et secret éventuel (aucun mot de passe pour h5ai).
        created_at = apps_mod.now_iso()
        url = base_url + folder + "/"
        record = {
            "app": "h5ai",
            "site": name,
            "folder": folder,
            "path": f"{site['docroot'].rstrip('/')}/{folder}",
            "url": url,
            "version": version,
            "view": clean["view"],
            "writable": clean["writable"],
            "created_at": created_at,
            "warnings": warnings,
        }
        existing_records, readable = apps_mod.load_apps(paths)
        if not readable:
            existing_records = []
        _save_app_record(paths, record, existing_records)
        wrote_record = True
        log_params.update(
            {
                "writable": clean["writable"],
                "view": clean["view"],
                "https": site["cert"] != "none",
                "redirect_https": bool(site["redirect_https"]),
                "archive_sha256": archive_sha,
                "site_created": site_created,
            }
        )
        _log_action(
            _ctx(context),
            action=action,
            params=log_params,
            command=command,
            ok=True,
            exit_code=0,
            duration_ms=download.duration_ms,
        )
        return {
            "app": "h5ai",
            "site": name,
            "folder": folder,
            "path": record["path"],
            "url": url,
            "version": version,
            "title": title,
            "view": clean["view"],
            "writable": clean["writable"],
            "archive_sha256": archive_sha,
            "https": site["cert"] != "none",
            "redirect_https": bool(site["redirect_https"]),
            "backup": backup_name,
            "content_backup": content_backup,
            "warnings": warnings,
            "site_created": site_created,
        }
    except ActionError as exc:
        if not wrote_record:
            _restore_dir(target, snapshot, existed=existed)
        _log_failure(context, action, log_params, command or "installation h5ai", exc.message)
        raise
    except Exception as exc:  # défensif
        if not wrote_record:
            _restore_dir(target, snapshot, existed=existed)
        _log_failure(context, action, log_params, command or "installation h5ai", str(exc))
        raise ActionError("write_failed", f"Installation de h5ai impossible : {exc}") from exc
    finally:
        _cleanup_snapshot(snapshot)
        shutil.rmtree(temp_dir, ignore_errors=True)
