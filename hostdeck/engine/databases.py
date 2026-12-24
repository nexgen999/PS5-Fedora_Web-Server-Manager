"""MariaDB : validation, SQL fixe, secrets, sauvegardes et page Bases de données.

Les noms de bases et d'utilisateurs sont validés par une expression stricte,
puis insérés uniquement dans des requêtes à arguments fixes. Aucune commande
SQL n'est construite par concaténation depuis l'interface. L'accès root passe
par le socket Unix (``--protocol=socket --user=root``), sans mot de passe root.
"""

from __future__ import annotations

import json
import re
import secrets
import string
from datetime import datetime
from pathlib import Path

from hostdeck.core.paths import Paths

MARIADB_UNIT = "mariadb"
MARIADB_PACKAGES = ("mariadb-server", "mariadb")
MARIADB_SOCKET = "/var/lib/mysql/mysql.sock"
BACKUP_DIR = "/var/backups/hostdeck"
DEFAULT_CHARSET = "utf8mb4"
DEFAULT_COLLATION = "utf8mb4_unicode_ci"
SYSTEM_DATABASES = ("mysql", "information_schema", "performance_schema", "sys")
SYSTEM_USERS = (
    "root",
    "mysql.sys",
    "mysql.session",
    "mysql.infoschema",
    "mariadb.sys",
    "PUBLIC",
)

DB_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
USER_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,15}$")
PASSWORD_LENGTH = 24

# Requêtes fixes : seuls des jetons déjà validés (noms) ou générés
# (mot de passe alphanumérique) entrent dans les modèles ci-dessous.
HARDEN_SQL = (
    "DROP USER IF EXISTS ''@'localhost';\n"
    "DROP USER IF EXISTS ''@'127.0.0.1';\n"
    "DROP USER IF EXISTS ''@'::1';\n"
    "DROP USER IF EXISTS ''@'%';\n"
    "DROP USER IF EXISTS 'root'@'%';\n"
    "DROP USER IF EXISTS 'root'@'127.0.0.1';\n"
    "DROP USER IF EXISTS 'root'@'::1';\n"
    "DROP DATABASE IF EXISTS `test`;\n"
    "DELETE FROM `mysql`.`db` WHERE `Db` = 'test' OR `Db` LIKE 'test\\_%';\n"
    "ALTER USER IF EXISTS 'root'@'localhost' IDENTIFIED VIA unix_socket;\n"
    "FLUSH PRIVILEGES;\n"
)
LIST_DATABASES_SQL = "SELECT `SCHEMA_NAME` FROM `information_schema`.`SCHEMATA` ORDER BY `SCHEMA_NAME`;\n"
LIST_USERS_SQL = "SELECT `User`, `Host` FROM `mysql`.`user` ORDER BY `User`, `Host`;\n"
CHECK_ANONYMOUS_SQL = "SELECT COUNT(*) FROM `mysql`.`user` WHERE `User` = '';\n"
CHECK_TEST_DB_SQL = (
    "SELECT COUNT(*) FROM `information_schema`.`SCHEMATA` WHERE `SCHEMA_NAME` = 'test';\n"
)
CHECK_ROOT_HOSTS_SQL = "SELECT `Host` FROM `mysql`.`user` WHERE `User` = 'root';\n"


class DbValidationError(ValueError):
    """Nom de base ou d'utilisateur refusé ; message lisible par l'utilisateur."""


def validate_database_name(value: object) -> str:
    if not isinstance(value, str):
        raise DbValidationError("Nom de base invalide.")
    name = value.strip().lower()
    if not name or not DB_NAME_RE.match(name):
        raise DbValidationError(
            "Nom de base invalide : lettres minuscules, chiffres et « _ » (32 caractères au plus, commence par une lettre)."
        )
    if name in SYSTEM_DATABASES:
        raise DbValidationError(f"Le nom « {name} » est réservé à MariaDB.")
    return name


def validate_user_name(value: object) -> str:
    if not isinstance(value, str):
        raise DbValidationError("Nom d'utilisateur invalide.")
    name = value.strip().lower()
    if not name or not USER_NAME_RE.match(name):
        raise DbValidationError(
            "Nom d'utilisateur invalide : lettres minuscules, chiffres et « _ » (16 caractères au plus, commence par une lettre)."
        )
    if name in SYSTEM_USERS:
        raise DbValidationError(f"Le nom « {name} » est réservé à MariaDB.")
    return name


def generate_password(length: int = PASSWORD_LENGTH) -> str:
    """Mot de passe aléatoire (lettres et chiffres, jamais d'espace ni de guillemet)."""
    alphabet = string.ascii_letters + string.digits
    while True:
        candidate = "".join(secrets.choice(alphabet) for _ in range(max(16, length)))
        if candidate[0].isalpha() and any(c.isdigit() for c in candidate) and any(c.isalpha() for c in candidate):
            return candidate


def normalize_database(params: dict) -> dict:
    """Valide la description d'une base (sans effet de bord)."""
    database = validate_database_name(params.get("database"))
    raw_user = params.get("user")
    user = validate_user_name(database if raw_user in (None, "") else raw_user)
    return {
        "database": database,
        "user": user,
        "charset": DEFAULT_CHARSET,
        "collation": DEFAULT_COLLATION,
    }


def sql_literal(value: str) -> str:
    """Littéral SQL pour une valeur déjà validée ou générée (jamais de saisie brute)."""
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def create_sql(database: str, user: str, password: str) -> str:
    db = validate_database_name(database)
    account = validate_user_name(user)
    return (
        f"CREATE DATABASE `{db}` CHARACTER SET {DEFAULT_CHARSET} COLLATE {DEFAULT_COLLATION};\n"
        f"CREATE USER '{account}'@'localhost' IDENTIFIED BY {sql_literal(password)};\n"
        f"GRANT ALL PRIVILEGES ON `{db}`.* TO '{account}'@'localhost';\n"
        "FLUSH PRIVILEGES;\n"
    )


def drop_sql(database: str, user: str | None = None) -> str:
    db = validate_database_name(database)
    statements = [f"DROP DATABASE IF EXISTS `{db}`;"]
    if user:
        account = validate_user_name(user)
        statements.append(f"DROP USER IF EXISTS '{account}'@'localhost';")
    statements.append("FLUSH PRIVILEGES;")
    return "\n".join(statements) + "\n"


def check_database_sql(database: str) -> str:
    db = validate_database_name(database)
    return (
        "SELECT COUNT(*) FROM `information_schema`.`SCHEMATA` "
        f"WHERE `SCHEMA_NAME` = {sql_literal(db)};\n"
    )


def check_user_sql(user: str) -> str:
    account = validate_user_name(user)
    return (
        "SELECT COUNT(*) FROM `mysql`.`user` "
        f"WHERE `User` = {sql_literal(account)} AND `Host` = 'localhost';\n"
    )


def meta_file(paths: Paths) -> Path:
    return Path(paths.etc) / "db" / "databases.json"


def secrets_dir(paths: Paths) -> Path:
    return Path(paths.etc) / "secrets"


def secret_file(paths: Paths, database: str) -> Path:
    return secrets_dir(paths) / f"{validate_database_name(database)}.txt"


def render_secret(database: str, user: str, password: str, created_at: str) -> str:
    return (
        "# Généré par HostDeck — accès à la base MariaDB\n"
        f"# Créé : {created_at}\n"
        "Hôte : localhost\n"
        f"Base : {database}\n"
        f"Utilisateur : {user}\n"
        f"Mot de passe : {password}\n"
        f"Charset : {DEFAULT_CHARSET}\n"
    )


def config_block(database: str, user: str) -> str:
    """Bloc de configuration prêt à copier pour un site (hôte localhost)."""
    db = validate_database_name(database)
    account = validate_user_name(user)
    return (
        "# Base de données MariaDB (hôte localhost)\n"
        "Hôte : localhost\n"
        f"Base : {db}\n"
        f"Utilisateur : {account}\n"
        f"Charset : {DEFAULT_CHARSET}\n"
        "Mot de passe : voir /etc/hostdeck/secrets/\n\n"
        "define('DB_HOST', 'localhost');\n"
        f"define('DB_NAME', '{db}');\n"
        f"define('DB_USER', '{account}');\n"
    )


def normalize_records(raw: object) -> list[dict]:
    """Relit les métadonnées enregistrées ; ignore les entrées invalides."""
    items: list[dict] = []
    if not isinstance(raw, dict):
        return items
    entries = raw.get("databases")
    if not isinstance(entries, list):
        return items
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            db = validate_database_name(entry.get("database"))
            user = validate_user_name(entry.get("user"))
        except DbValidationError:
            continue
        site = entry.get("site")
        items.append(
            {
                "database": db,
                "user": user,
                "charset": DEFAULT_CHARSET,
                "created_at": str(entry.get("created_at") or ""),
                "site": str(site) if isinstance(site, str) and site else None,
            }
        )
    return items


def load_records(paths: Paths) -> tuple[list[dict], bool]:
    """Retourne (bases enregistrées, lisible). Ne lève jamais."""
    try:
        raw = json.loads(meta_file(paths).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], True
    except (OSError, json.JSONDecodeError):
        return [], False
    return normalize_records(raw), True


def render_records(records: list[dict]) -> str:
    return json.dumps({"databases": records}, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def format_bytes(size: int | None) -> str:
    if size is None:
        return "—"
    value = float(size)
    if value >= 1048576:
        return f"{value / 1048576:.1f} Mo".replace(".", ",")
    if value >= 1024:
        return f"{value / 1024:.1f} Ko".replace(".", ",")
    return f"{int(value)} o"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def collect_databases(paths: Paths, runner) -> dict:
    """Interroge l'assistant et systemd pour la page Bases de données. Ne lève jamais."""
    warnings: list[str] = []
    result = runner.call("db.list")
    if result.ok:
        databases = result.data.get("databases", [])
        installed = bool(result.data.get("installed"))
        readable = bool(result.data.get("readable", True))
        if not readable:
            warnings.append("db_unreadable")
    else:
        databases = []
        installed = False
        warnings.append("db_list_failed")
    status = runner.call("systemd.status", {"units": [MARIADB_UNIT]})
    systemd_available = bool(status.data.get("systemd")) if status.ok else False
    units = status.data.get("units", {}) if status.ok else {}
    if not status.ok:
        warnings.append("systemd_status_failed")
    state = units.get(MARIADB_UNIT) or {}
    active = bool(systemd_available and state.get("installed") and state.get("active") == "active")
    if not installed and state.get("installed"):
        installed = True
    return {
        "databases": databases,
        "installed": installed,
        "systemd": systemd_available,
        "units": units,
        "active": active,
        "warnings": warnings,
    }


def demo_databases(paths=None) -> dict:
    """Données d'exemple de la page Bases de données (mode démo)."""
    from hostdeck.engine.demo import DEMO_WARNING

    databases = [
        {
            "database": "blog",
            "user": "blog_user",
            "charset": DEFAULT_CHARSET,
            "created_at": "2026-12-24T01:10:00+01:00",
            "site": "blog",
        },
        {
            "database": "boutique",
            "user": "boutique_user",
            "charset": DEFAULT_CHARSET,
            "created_at": "2026-12-24T01:15:00+01:00",
            "site": None,
        },
    ]
    units = {
        MARIADB_UNIT: {
            "installed": True,
            "active": "active",
            "enabled": "enabled",
            "load": "loaded",
        }
    }
    return {
        "databases": databases,
        "installed": True,
        "systemd": True,
        "units": units,
        "active": True,
        "warnings": [DEMO_WARNING],
    }
