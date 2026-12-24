"""Actions de l'assistant pour MariaDB (étape 5).

Accès root par socket Unix uniquement (``mariadb --protocol=socket --user=root``),
jamais de mot de passe root. Les requêtes SQL sont des modèles fixes : seuls
des noms validés par expression stricte et le mot de passe aléatoire généré
sont placés dans les modèles. Aucune commande ne passe par un shell.

Cycle commun : validation → sauvegarde → exécution → vérification → annulation
si échec → journal. Les mots de passe générés ne sont jamais journalisés.
"""

from __future__ import annotations

import os
import tempfile
from datetime import datetime
from pathlib import Path

from hostdeck.engine import databases as db_mod
from hostdeck.engine.databases import (
    BACKUP_DIR,
    CHECK_ANONYMOUS_SQL,
    CHECK_ROOT_HOSTS_SQL,
    CHECK_TEST_DB_SQL,
    HARDEN_SQL,
    MARIADB_PACKAGES,
    MARIADB_UNIT,
    DbValidationError,
    check_database_sql,
    check_user_sql,
    config_block,
    create_sql,
    drop_sql,
    generate_password,
    load_records,
    normalize_database,
    normalize_records,
    render_records,
    render_secret,
    secret_file,
    validate_database_name,
)
from hostdeck.engine.sites import SiteValidationError, validate_name as validate_site_name
from hostdeck.helper.server import (
    ActionError,
    _backup_create,
    _first_line,
    _is_active,
    _log_action,
)


def dispatch(action: str, params: dict, context: dict) -> dict:
    if action == "db.list":
        return _db_list(context)
    if action == "db.install":
        return _db_install(context)
    if action == "db.start":
        return _db_start(context)
    if action == "db.harden":
        return _db_harden(context)
    if action == "db.create":
        return _db_create(params, context)
    if action == "db.dump":
        return _db_dump_action(params, context)
    if action == "db.drop":
        return _db_drop(params, context)
    if action == "db.link":
        return _db_link(params, context)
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


def _client(which) -> str | None:
    found = which("mariadb")
    if found:
        return found
    return "/usr/bin/mariadb" if Path("/usr/bin/mariadb").is_file() else None


def _require_client(which) -> str:
    client = _client(which)
    if client is None:
        raise ActionError(
            "mariadb_unavailable",
            "MariaDB n'est pas installé. Installe-le depuis la page Bases de données.",
        )
    return client


def _dump_binary(which) -> str | None:
    found = which("mariadb-dump")
    if found:
        return found
    return "/usr/bin/mariadb-dump" if Path("/usr/bin/mariadb-dump").is_file() else None


def _sql_argv(client: str) -> list[str]:
    """Arguments fixes du client MariaDB : socket Unix, root sans mot de passe."""
    return [client, "--protocol=socket", "--user=root", "--batch", "--skip-column-names"]


def _sql(run, which, sql: str, timeout: int = 60):
    client = _require_client(which)
    return run(_sql_argv(client), timeout=timeout, input_text=sql)


def _scalar(run, which, sql: str) -> int:
    result = _sql(run, which, sql)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"code {result.returncode}"
        raise ActionError("command_failed", f"Requête MariaDB impossible : {detail}")
    lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    try:
        return int(lines[0])
    except (IndexError, ValueError) as exc:
        raise ActionError("verify_failed", "Réponse inattendue de MariaDB.") from exc


def _lines(run, which, sql: str) -> list[str]:
    result = _sql(run, which, sql)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"code {result.returncode}"
        raise ActionError("command_failed", f"Requête MariaDB impossible : {detail}")
    return [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]


def _records_or_error(paths) -> list[dict]:
    records, readable = load_records(paths)
    if not readable:
        raise ActionError(
            "write_failed",
            "Les métadonnées des bases (/etc/hostdeck/db/databases.json) sont illisibles.",
        )
    return records


def _find_record(records: list[dict], database: str) -> dict | None:
    for record in records:
        if record["database"] == database:
            return record
    return None


# -- db.list ----------------------------------------------------------------


def _db_list(context: dict) -> dict:
    paths = context["paths"]
    which = context["which"]
    records, readable = load_records(paths)
    installed = _client(which) is not None
    return {
        "databases": records,
        "readable": readable,
        "installed": installed,
        "backup_dir": BACKUP_DIR,
    }


# -- db.install -------------------------------------------------------------


def _db_install(context: dict) -> dict:
    run = context["run"]
    which = context["which"]
    root = context["root"]
    action = "db.install"
    dnf = which("dnf") or which("dnf5")
    if dnf is None:
        raise ActionError("install_failed", "dnf est introuvable sur cette machine.")
    packages = list(MARIADB_PACKAGES)
    base_command = f"dnf install -y {' '.join(packages)}"
    try:
        backup = _backup_create({"scope": "mariadb"}, context["paths"], root)
    except ActionError as exc:
        _log_failure(context, action, {}, "sauvegarde de la configuration MariaDB", exc.message)
        raise ActionError("backup_failed", exc.message) from exc
    install = run([dnf, "install", "-y", *packages], timeout=900)
    if install.returncode != 0:
        detail = install.stderr.strip() or install.stdout.strip() or f"code {install.returncode}"
        _log_failure(context, action, {"packages": packages}, base_command, detail, install.duration_ms)
        raise ActionError("install_failed", detail)

    client = _client(which)
    if client is None:
        message = "Le client mariadb est introuvable après l'installation."
        _log_failure(context, action, {"packages": packages}, base_command, message, install.duration_ms)
        raise ActionError("install_failed", message)

    total_ms = install.duration_ms
    started = False
    note: str | None = None
    command = base_command
    if _is_active(MARIADB_UNIT, run):
        note = "already_active"
    else:
        command = f"{base_command} && systemctl enable --now {MARIADB_UNIT}"
        start = run(["systemctl", "enable", "--now", MARIADB_UNIT], timeout=120)
        total_ms += start.duration_ms
        if start.returncode != 0:
            run(["systemctl", "disable", "--now", MARIADB_UNIT], timeout=60)
            detail = start.stderr.strip() or f"code {start.returncode}"
            message = f"Les paquets sont installés, mais MariaDB n'a pas démarré : {detail}"
            _log_failure(context, action, {"packages": packages}, command, message, total_ms)
            raise ActionError("start_failed", message)
        if not _is_active(MARIADB_UNIT, run):
            run(["systemctl", "disable", "--now", MARIADB_UNIT], timeout=60)
            message = "MariaDB a été activé, mais le service n'est pas actif après le démarrage."
            _log_failure(context, action, {"packages": packages}, command, message, total_ms)
            raise ActionError("start_failed", message)
        started = True

    _log_action(
        _ctx(context),
        action=action,
        params={"packages": packages, "started": started, "backup": backup["backup"]},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=total_ms,
    )
    return {
        "packages": packages,
        "started": started,
        "note": note,
        "backup": backup["backup"],
    }


# -- db.start ---------------------------------------------------------------


def _db_start(context: dict) -> dict:
    run = context["run"]
    which = context["which"]
    action = "db.start"
    _require_client(which)
    command = f"systemctl enable --now {MARIADB_UNIT}"
    if _is_active(MARIADB_UNIT, run):
        _log_action(
            _ctx(context),
            action=action,
            params={"note": "already_active"},
            command=command,
            ok=True,
            exit_code=0,
            duration_ms=None,
        )
        return {"started": False, "note": "already_active"}
    start = run(["systemctl", "enable", "--now", MARIADB_UNIT], timeout=120)
    if start.returncode != 0 or not _is_active(MARIADB_UNIT, run):
        detail = start.stderr.strip() or f"code {start.returncode}"
        if start.returncode == 0:
            detail = "le service n'est pas actif après le démarrage"
        _log_failure(context, action, {}, command, detail, start.duration_ms)
        raise ActionError("start_failed", f"MariaDB n'a pas démarré : {detail}")
    _log_action(
        _ctx(context),
        action=action,
        params={"started": True},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=start.duration_ms,
    )
    return {"started": True, "note": None}


# -- db.harden --------------------------------------------------------------


def _db_harden(context: dict) -> dict:
    run = context["run"]
    which = context["which"]
    root = context["root"]
    action = "db.harden"
    _require_client(which)
    command = "mariadb --protocol=socket --user=root (SQL fixe de durcissement)"
    try:
        backup = _backup_create({"scope": "mariadb"}, context["paths"], root)
    except ActionError as exc:
        _log_failure(context, action, {}, "sauvegarde de la configuration MariaDB", exc.message)
        raise ActionError("backup_failed", exc.message) from exc
    result = _sql(run, which, HARDEN_SQL)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"code {result.returncode}"
        _log_failure(context, action, {}, command, detail, result.duration_ms)
        raise ActionError("command_failed", f"Durcissement MariaDB impossible : {detail}")

    try:
        anonymous = _scalar(run, which, CHECK_ANONYMOUS_SQL)
        test_dbs = _scalar(run, which, CHECK_TEST_DB_SQL)
        root_hosts = _lines(run, which, CHECK_ROOT_HOSTS_SQL)
    except ActionError as exc:
        _log_failure(context, action, {}, command, exc.message, result.duration_ms)
        raise ActionError("verify_failed", exc.message) from exc
    problems: list[str] = []
    if anonymous != 0:
        problems.append("des comptes anonymes subsistent")
    if test_dbs != 0:
        problems.append("la base test existe encore")
    if not root_hosts:
        problems.append("le compte root@localhost est absent")
    elif any(host != "localhost" for host in root_hosts):
        problems.append("root reste autorisé depuis un autre hôte que localhost")
    if problems:
        message = "Vérification après durcissement : " + ", ".join(problems) + "."
        _log_failure(context, action, {}, command, message, result.duration_ms)
        raise ActionError("verify_failed", message)

    _log_action(
        _ctx(context),
        action=action,
        params={"backup": backup["backup"]},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=result.duration_ms,
    )
    return {
        "hardened": True,
        "anonymous": anonymous,
        "test_databases": test_dbs,
        "root_hosts": root_hosts,
        "backup": backup["backup"],
    }


# -- db.create --------------------------------------------------------------


def _db_create(params: dict, context: dict) -> dict:
    run = context["run"]
    which = context["which"]
    root = context["root"]
    paths = context["paths"]
    action = "db.create"
    try:
        clean = normalize_database(params)
    except DbValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    database = clean["database"]
    user = clean["user"]
    _require_client(which)
    records = _records_or_error(paths)
    if _find_record(records, database) is not None:
        raise ActionError("database_exists", f"La base « {database} » est déjà gérée par HostDeck.")
    if _scalar(run, which, check_database_sql(database)) != 0:
        raise ActionError("database_exists", f"La base « {database} » existe déjà dans MariaDB.")
    if _scalar(run, which, check_user_sql(user)) != 0:
        raise ActionError(
            "user_exists",
            f"L'utilisateur « {user} » existe déjà dans MariaDB. Choisis un autre nom.",
        )
    log_params = {"database": database, "user": user, "charset": clean["charset"]}
    command = f"mariadb --protocol=socket --user=root (SQL fixe : création de {database} et {user})"
    try:
        backup = _backup_create({"scope": "mariadb"}, paths, root)
    except ActionError as exc:
        _log_failure(context, action, log_params, "sauvegarde de la configuration MariaDB", exc.message)
        raise ActionError("backup_failed", exc.message) from exc

    password = generate_password()
    created_at = db_mod.now_iso()
    secret = secret_file(paths, database)
    secret_written = False
    try:
        _atomic_write(secret, render_secret(database, user, password, created_at), 0o600)
        secret_written = True
    except OSError as exc:
        _log_failure(context, action, log_params, command, str(exc))
        raise ActionError("write_failed", f"Écriture du secret impossible : {exc}") from exc

    def rollback() -> None:
        try:
            _sql(run, which, drop_sql(database, user))
        except ActionError:
            pass
        if secret_written:
            try:
                secret.unlink(missing_ok=True)
            except OSError:
                pass

    result = _sql(run, which, create_sql(database, user, password))
    if result.returncode != 0:
        rollback()
        detail = result.stderr.strip() or result.stdout.strip() or f"code {result.returncode}"
        _log_failure(context, action, log_params, command, detail, result.duration_ms)
        raise ActionError("command_failed", f"Création de la base impossible : {detail}")

    try:
        db_ok = _scalar(run, which, check_database_sql(database)) == 1
        user_ok = _scalar(run, which, check_user_sql(user)) == 1
    except ActionError as exc:
        rollback()
        _log_failure(context, action, log_params, command, exc.message, result.duration_ms)
        raise ActionError("verify_failed", exc.message) from exc
    if not (db_ok and user_ok):
        rollback()
        message = "Vérification après création : la base ou l'utilisateur est introuvable."
        _log_failure(context, action, log_params, command, message, result.duration_ms)
        raise ActionError("verify_failed", message)

    updated = list(records)
    existing = _find_record(updated, database)
    if existing is None:
        updated.append(
            {
                "database": database,
                "user": user,
                "charset": clean["charset"],
                "created_at": created_at,
                "site": None,
            }
        )
    else:
        existing.update({"user": user, "site": None})
    try:
        _atomic_write(db_mod.meta_file(paths), render_records(normalize_records({"databases": updated})), 0o644)
    except OSError as exc:
        rollback()
        _log_failure(context, action, log_params, command, str(exc), result.duration_ms)
        raise ActionError("write_failed", f"Écriture des métadonnées impossible : {exc}") from exc

    _log_action(
        _ctx(context),
        action=action,
        params={**log_params, "backup": backup["backup"]},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=result.duration_ms,
    )
    return {
        "database": database,
        "user": user,
        "password": password,
        "host": "localhost",
        "charset": clean["charset"],
        "secret_path": f"/etc/hostdeck/secrets/{database}.txt",
        "backup": backup["backup"],
    }


# -- sauvegarde (db.dump et usage interne pour db.drop) ---------------------


def _dump_database(database: str, root: Path, run, which, context: dict) -> tuple[str, int]:
    """mariadb-dump vers /var/backups/hostdeck/ ; lève si la sauvegarde échoue."""
    binary = _dump_binary(which)
    if binary is None:
        raise ActionError("mariadb_unavailable", "mariadb-dump est introuvable sur cette machine.")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    directory = _full(root, BACKUP_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    base = f"{database}-{stamp}.sql"
    target = directory / base
    suffix = 1
    while target.exists():
        target = directory / f"{database}-{stamp}-{suffix}.sql"
        suffix += 1
    argv = [
        binary,
        "--protocol=socket",
        "--user=root",
        "--single-transaction",
        "--routines",
        "--triggers",
        f"--result-file={target}",
        database,
    ]
    result = run(argv, timeout=600)
    if result.returncode != 0:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        detail = result.stderr.strip() or result.stdout.strip() or f"code {result.returncode}"
        raise ActionError("dump_failed", f"Sauvegarde de « {database} » impossible : {detail}")
    try:
        size = target.stat().st_size
        if size <= 0:
            raise OSError("fichier vide")
        os.chmod(target, 0o600)
    except OSError as exc:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise ActionError("dump_failed", f"Sauvegarde de « {database} » invalide : {exc}") from exc
    return f"{BACKUP_DIR}/{target.name}", size


def _db_dump_action(params: dict, context: dict) -> dict:
    run = context["run"]
    which = context["which"]
    root = context["root"]
    action = "db.dump"
    try:
        database = validate_database_name(params.get("database"))
    except DbValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    _require_client(which)
    records = _records_or_error(context["paths"])
    if _find_record(records, database) is None:
        raise ActionError("unknown_database", f"Base inconnue : {database}")
    if _scalar(run, which, check_database_sql(database)) != 1:
        raise ActionError("unknown_database", f"La base « {database} » n'existe plus dans MariaDB.")
    try:
        relative, size = _dump_database(database, root, run, which, context)
    except ActionError as exc:
        _log_failure(context, action, {"database": database}, f"mariadb-dump {database}", exc.message)
        raise
    _log_action(
        _ctx(context),
        action=action,
        params={"database": database, "size": size},
        command=f"mariadb-dump --protocol=socket --user=root --result-file={relative} {database}",
        ok=True,
        exit_code=0,
        duration_ms=None,
    )
    return {"database": database, "file": relative, "size": size}


# -- db.drop ----------------------------------------------------------------


def _db_drop(params: dict, context: dict) -> dict:
    run = context["run"]
    which = context["which"]
    root = context["root"]
    paths = context["paths"]
    action = "db.drop"
    try:
        database = validate_database_name(params.get("database"))
    except DbValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    _require_client(which)
    records = _records_or_error(paths)
    record = _find_record(records, database)
    if record is None:
        raise ActionError("unknown_database", f"Base inconnue : {database}")
    user = record["user"]
    log_params = {"database": database, "user": user}
    command = f"mariadb-dump {database} puis SQL fixe de suppression"
    try:
        backup = _backup_create({"scope": "mariadb"}, paths, root)
    except ActionError as exc:
        _log_failure(context, action, log_params, "sauvegarde de la configuration MariaDB", exc.message)
        raise ActionError("backup_failed", exc.message) from exc

    # 1) Sauvegarde obligatoire : jamais de suppression sans dump réussi.
    try:
        dump_rel, size = _dump_database(database, root, run, which, context)
    except ActionError as exc:
        _log_failure(context, action, log_params, command, exc.message)
        raise ActionError("dump_failed", exc.message) from exc
    dump_full = _full(root, dump_rel)
    try:
        dump_text = dump_full.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        _log_failure(context, action, log_params, command, str(exc))
        raise ActionError("dump_failed", f"Sauvegarde illisible : {exc}") from exc
    if not dump_text.strip():
        _log_failure(context, action, log_params, command, "sauvegarde vide")
        raise ActionError("dump_failed", "La sauvegarde est vide : suppression annulée.")

    # 2) Suppression de la base et de son utilisateur dédié.
    drop_result = _sql(run, which, drop_sql(database, user))
    message = ""
    if drop_result.returncode != 0:
        message = drop_result.stderr.strip() or drop_result.stdout.strip() or f"code {drop_result.returncode}"
    else:
        try:
            remaining = _scalar(run, which, check_database_sql(database))
            user_left = _scalar(run, which, check_user_sql(user))
            if remaining != 0 or user_left != 0:
                message = "la base ou l'utilisateur existe encore après la suppression"
        except ActionError as exc:
            message = exc.message

    # 3) Annulation : la sauvegarde est réinjectée si la suppression a échoué.
    if message:
        restored = False
        try:
            client = _require_client(which)
            restore = run(_sql_argv(client), timeout=600, input_text=dump_text)
            restored = restore.returncode == 0
        except ActionError:
            restored = False
        suffix = " La sauvegarde a été réinjectée." if restored else f" Sauvegarde conservée : {dump_rel}."
        full_message = f"Suppression de « {database} » impossible : {message}.{suffix}"
        _log_failure(context, action, log_params, command, full_message)
        raise ActionError("verify_failed", full_message)

    # 4) Métadonnées, lien de site et fichier de secret.
    updated = [item for item in records if item["database"] != database]
    try:
        _atomic_write(db_mod.meta_file(paths), render_records(updated), 0o644)
        secret_file(paths, database).unlink(missing_ok=True)
    except OSError as exc:
        _log_failure(context, action, log_params, command, str(exc))
        raise ActionError("write_failed", f"Mise à jour des métadonnées impossible : {exc}") from exc

    _log_action(
        _ctx(context),
        action=action,
        params={**log_params, "dump": dump_rel, "size": size, "backup": backup["backup"]},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=drop_result.duration_ms,
    )
    return {
        "database": database,
        "user": user,
        "dump": dump_rel,
        "size": size,
        "backup": backup["backup"],
    }


# -- db.link ----------------------------------------------------------------


def _db_link(params: dict, context: dict) -> dict:
    root = context["root"]
    paths = context["paths"]
    action = "db.link"
    try:
        site = validate_site_name(params.get("site"))
    except SiteValidationError as exc:
        raise ActionError("invalid_params", str(exc)) from exc
    raw_database = params.get("database")
    unlink = raw_database in (None, "", "none")
    database: str | None = None
    if not unlink:
        try:
            database = validate_database_name(raw_database)
        except DbValidationError as exc:
            raise ActionError("invalid_params", str(exc)) from exc
    records = _records_or_error(paths)
    record = _find_record(records, database) if database else None
    if database and record is None:
        raise ActionError("unknown_database", f"Base inconnue : {database}")
    log_params: dict = {"site": site, "database": database or "none"}
    try:
        backup = _backup_create({"scope": "mariadb"}, paths, root)
    except ActionError as exc:
        _log_failure(context, action, log_params, "sauvegarde de la configuration MariaDB", exc.message)
        raise ActionError("backup_failed", exc.message) from exc

    updated: list[dict] = []
    for item in records:
        copy = dict(item)
        if database and copy["database"] == database:
            copy["site"] = site
        elif copy.get("site") == site:
            copy["site"] = None
        updated.append(copy)
    try:
        _atomic_write(db_mod.meta_file(paths), render_records(updated), 0o644)
    except OSError as exc:
        _log_failure(context, action, log_params, "écriture des liens base-site", str(exc))
        raise ActionError("write_failed", f"Écriture des liens impossible : {exc}") from exc

    command = (
        f"lier la base {database} au site {site}" if database else f"délier la base du site {site}"
    )
    _log_action(
        _ctx(context),
        action=action,
        params={**log_params, "backup": backup["backup"]},
        command=command,
        ok=True,
        exit_code=0,
        duration_ms=None,
    )
    result: dict = {"site": site, "database": database or "none", "backup": backup["backup"]}
    if record is not None:
        result["user"] = record["user"]
        result["config"] = config_block(database, record["user"])
    else:
        result["user"] = None
        result["config"] = ""
    return result
