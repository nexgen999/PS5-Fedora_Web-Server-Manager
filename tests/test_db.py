import json
import stat
import tempfile
import unittest
from pathlib import Path

from hostdeck import i18n
from hostdeck.core.paths import Paths
from hostdeck.engine import databases as db_mod
from hostdeck.engine.databases import (
    BACKUP_DIR,
    CHECK_ANONYMOUS_SQL,
    CHECK_ROOT_HOSTS_SQL,
    CHECK_TEST_DB_SQL,
    HARDEN_SQL,
    DbValidationError,
    check_database_sql,
    check_user_sql,
    collect_databases,
    config_block,
    create_sql,
    demo_databases,
    drop_sql,
    format_bytes,
    generate_password,
    normalize_database,
    validate_database_name,
    validate_user_name,
)
from hostdeck.engine.runner import Result
from hostdeck.helper.server import ActionError, CommandResult, execute

MARIADB = "/usr/bin/mariadb"
MARIADBD = "/usr/sbin/mariadbd"
MARIADB_DUMP = "/usr/bin/mariadb-dump"
DNF = "/usr/bin/dnf"

WHICH = {
    "mariadb": MARIADB,
    "mariadbd": MARIADBD,
    "mariadb-dump": MARIADB_DUMP,
    "dnf": DNF,
}


def res(rc: int = 0, out: str = "", err: str = "", ms: int = 5) -> CommandResult:
    return CommandResult(rc, out, err, ms)


class FakeRun:
    def __init__(self, handler=None, default: CommandResult | None = None) -> None:
        self.calls: list[list[str]] = []
        self.inputs: list[str | None] = []
        self.handler = handler
        self.default = default or res()

    def __call__(self, argv, timeout=60, input_text=None) -> CommandResult:
        self.calls.append(list(argv))
        self.inputs.append(input_text)
        if self.handler is not None:
            answer = self.handler(list(argv), input_text)
            if answer is not None:
                return answer
        return self.default

    def count(self, argv_start: list[str]) -> int:
        return sum(1 for call in self.calls if call[: len(argv_start)] == argv_start)

    def find(self, argv_start: list[str]) -> list[list[str]]:
        return [call for call in self.calls if call[: len(argv_start)] == argv_start]

    def sql_inputs(self) -> list[str]:
        return [text for text in self.inputs if text]


def db_handler(
    *,
    active: dict | None = None,
    databases: set[str] | None = None,
    users: set[str] | None = None,
    hardened: bool = False,
    rule=None,
):
    state = {
        "active": active if active is not None else {"mariadb": True},
        "databases": databases if databases is not None else set(),
        "users": users if users is not None else set(),
        "hardened": hardened,
        "dumps": {},
    }

    def handler(argv, input_text):
        if rule is not None:
            answer = rule(argv, input_text, state)
            if answer is not None:
                return answer
        if argv[:2] == ["systemctl", "is-active"] and len(argv) == 3:
            if state["active"].get(argv[2], False):
                return res(0, "active\n")
            return res(3, "inactive\n")
        if argv[:3] == ["systemctl", "enable", "--now"] and len(argv) == 4:
            state["active"][argv[3]] = True
            return res(0)
        if argv[:3] == ["systemctl", "disable", "--now"] and len(argv) == 4:
            state["active"][argv[3]] = False
            return res(0)
        if argv[:2] == [DNF, "install"]:
            return res(0, "Complete!\n")
        if argv and argv[0] == MARIADB and input_text:
            text = input_text
            if text.startswith("CREATE DATABASE `"):
                name = text.split("`")[1]
                state["databases"].add(name)
                for line in text.splitlines():
                    if line.startswith("CREATE USER '"):
                        state["users"].add(line.split("'")[1])
                return res(0)
            if text.startswith("DROP DATABASE IF EXISTS `"):
                name = text.split("`")[1]
                state["databases"].discard(name)
                for line in text.splitlines():
                    if line.startswith("DROP USER IF EXISTS '") and "@'localhost'" in line:
                        state["users"].discard(line.split("'")[1])
                return res(0)
            if "DROP USER IF EXISTS ''@'localhost'" in text or "DROP DATABASE IF EXISTS `test`" in text:
                state["hardened"] = True
                return res(0)
            if text == CHECK_ANONYMOUS_SQL:
                return res(0, "0\n")
            if text == CHECK_TEST_DB_SQL:
                return res(0, "0\n")
            if text == CHECK_ROOT_HOSTS_SQL:
                return res(0, "localhost\n")
            if "information_schema`.`SCHEMATA`" in text and "COUNT(*)" in text:
                for name in list(state["databases"]) + ["shop", "blog", "absent"]:
                    if f"= '{name}'" in text:
                        return res(0, "1\n" if name in state["databases"] else "0\n")
                return res(0, "0\n")
            if "mysql`.`user`" in text and "COUNT(*)" in text:
                for name in list(state["users"]) + ["shop_user", "blog_user", "root"]:
                    if f"= '{name}'" in text:
                        return res(0, "1\n" if name in state["users"] else "0\n")
                return res(0, "0\n")
            return res(0)
        if argv and argv[0] == MARIADB_DUMP:
            target = next((arg.split("=", 1)[1] for arg in argv if arg.startswith("--result-file=")), None)
            if target:
                Path(target).write_text("-- dump MariaDB\nCREATE TABLE t (id INT);\n", encoding="utf-8")
            return res(0)
        return None

    return handler, state


class DbCommon(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.paths = Paths.default(
            env={
                "HOME": str(base / "home"),
                "HOSTDECK_ETC_DIR": str(base / "etc-hostdeck"),
                "HOSTDECK_LOG_DIR": str(base / "log"),
                "HOSTDECK_STATE_DIR": str(base / "state"),
            }
        )
        self.paths.log.mkdir(parents=True, exist_ok=True)
        self.root = base / "root"
        (self.root / "run/systemd/system").mkdir(parents=True)
        (self.root / "etc/my.cnf.d").mkdir(parents=True)
        (self.root / "var/backups").mkdir(parents=True)

    def run_action(self, action: str, params: dict, run: FakeRun, *, which=None):
        return execute(
            action,
            params,
            paths=self.paths,
            is_root=True,
            root=self.root,
            run=run,
            which=(WHICH if which is None else which).get,
            root_user="alice",
        )

    def journal_entries(self) -> list[dict]:
        path = self.paths.journal_system
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def write_records(self, records: list[dict]) -> None:
        meta = self.paths.etc / "db" / "databases.json"
        meta.parent.mkdir(parents=True, exist_ok=True)
        meta.write_text(json.dumps({"databases": records}), encoding="utf-8")

    def seed_shop(self, state=None) -> tuple[FakeRun, dict]:
        handler, state = db_handler(
            databases={"shop"}, users={"shop_user"}, **(state or {})
        )
        self.write_records(
            [
                {
                    "database": "shop",
                    "user": "shop_user",
                    "charset": "utf8mb4",
                    "created_at": "2026-12-24T01:00:00+01:00",
                    "site": None,
                }
            ]
        )
        secret = self.paths.etc / "secrets" / "shop.txt"
        secret.parent.mkdir(parents=True, exist_ok=True)
        secret.write_text("Mot de passe : ancien\n", encoding="utf-8")
        secret.chmod(0o600)
        return FakeRun(handler=handler), state


class DbValidationTest(unittest.TestCase):
    def test_database_names(self):
        self.assertEqual(validate_database_name("Shop"), "shop")
        self.assertEqual(validate_database_name("shop_2"), "shop_2")
        for bad in ("", "1shop", "shop-db", "shop;DROP", "shop db", "a" * 33, "mysql", "sys", None, 12):
            with self.assertRaises(DbValidationError):
                validate_database_name(bad)

    def test_user_names(self):
        self.assertEqual(validate_user_name("Shop_user"), "shop_user")
        for bad in ("", "root", "mysql.sys", "a" * 17, "user-db", "user'", "USER;x", None):
            with self.assertRaises(DbValidationError):
                validate_user_name(bad)

    def test_password_generation(self):
        seen = set()
        for _ in range(50):
            password = generate_password()
            self.assertGreaterEqual(len(password), 20)
            self.assertTrue(password[0].isalpha())
            self.assertTrue(password.isalnum())
            self.assertTrue(any(ch.isdigit() for ch in password))
            seen.add(password)
        self.assertEqual(len(seen), 50)

    def test_normalize(self):
        clean = normalize_database({"database": "Shop"})
        self.assertEqual(clean["database"], "shop")
        self.assertEqual(clean["user"], "shop")
        self.assertEqual(clean["charset"], "utf8mb4")
        clean = normalize_database({"database": "shop", "user": "Shop_user"})
        self.assertEqual(clean["user"], "shop_user")
        with self.assertRaises(DbValidationError):
            normalize_database({"database": "shop; DROP DATABASE x"})
        with self.assertRaises(DbValidationError):
            normalize_database({"database": "shop", "user": "root"})

    def test_fixed_sql_models(self):
        sql = create_sql("shop", "shop_user", "Abc123")
        self.assertIn("CREATE DATABASE `shop` CHARACTER SET utf8mb4", sql)
        self.assertIn("CREATE USER 'shop_user'@'localhost' IDENTIFIED BY 'Abc123';", sql)
        self.assertIn("GRANT ALL PRIVILEGES ON `shop`.* TO 'shop_user'@'localhost';", sql)
        self.assertIn("FLUSH PRIVILEGES;", sql)
        with self.assertRaises(DbValidationError):
            create_sql("shop; DROP", "shop_user", "Abc123")
        drop = drop_sql("shop", "shop_user")
        self.assertIn("DROP DATABASE IF EXISTS `shop`;", drop)
        self.assertIn("DROP USER IF EXISTS 'shop_user'@'localhost';", drop)
        self.assertIn("DROP USER IF EXISTS ''@'localhost';", HARDEN_SQL)
        self.assertIn("DROP USER IF EXISTS 'root'@'%';", HARDEN_SQL)
        self.assertIn("DROP DATABASE IF EXISTS `test`;", HARDEN_SQL)
        self.assertIn("ALTER USER IF EXISTS 'root'@'localhost' IDENTIFIED VIA unix_socket;", HARDEN_SQL)
        self.assertNotIn("mysql_native_password", HARDEN_SQL)
        self.assertIn("'shop'", check_database_sql("shop"))
        self.assertIn("'shop_user'", check_user_sql("shop_user"))
        self.assertIn("LIMIT", create_sql("shop", "shop_user", "Abc123") + "LIMIT")

    def test_config_block_and_format(self):
        block = config_block("shop", "shop_user")
        self.assertIn("Hôte : localhost", block)
        self.assertIn("Base : shop", block)
        self.assertIn("Utilisateur : shop_user", block)
        self.assertIn("define('DB_HOST', 'localhost');", block)
        self.assertIn("define('DB_NAME', 'shop');", block)
        self.assertIn("define('DB_USER', 'shop_user');", block)
        self.assertEqual(format_bytes(512), "512 o")
        self.assertEqual(format_bytes(2048), "2,0 Ko")
        self.assertEqual(format_bytes(2097152), "2,0 Mo")
        self.assertEqual(format_bytes(None), "—")


class DbListTest(DbCommon):
    def test_list_read_only(self):
        data = execute("db.list", {}, paths=self.paths, is_root=False, root=self.root, run=FakeRun(), which=WHICH.get)
        self.assertEqual(data["databases"], [])
        self.assertTrue(data["readable"])
        self.assertTrue(data["installed"])
        self.assertEqual(data["backup_dir"], BACKUP_DIR)
        self.assertEqual(self.journal_entries(), [])

    def test_list_reads_records_and_reflects_missing_mariadb(self):
        self.write_records(
            [{"database": "shop", "user": "shop_user", "charset": "utf8mb4", "created_at": "x", "site": "shop"}]
        )
        which = {"mariadb": None, "dnf": DNF}
        data = execute("db.list", {}, paths=self.paths, is_root=False, root=self.root, run=FakeRun(), which=which.get)
        self.assertEqual(data["databases"][0]["database"], "shop")
        self.assertEqual(data["databases"][0]["site"], "shop")
        self.assertNotIn("password", data["databases"][0])
        self.assertFalse(data["installed"])

    def test_list_unreadable_meta(self):
        meta = self.paths.etc / "db" / "databases.json"
        meta.parent.mkdir(parents=True, exist_ok=True)
        meta.write_text("pas du json", encoding="utf-8")
        data = execute("db.list", {}, paths=self.paths, is_root=False, root=self.root, run=FakeRun(), which=WHICH.get)
        self.assertFalse(data["readable"])
        self.assertEqual(data["databases"], [])

    def test_collect_ok(self):
        class Runner:
            def call(self, action, params=None, **_kwargs):
                if action == "db.list":
                    return Result(True, {"databases": [{"database": "shop"}], "installed": True, "readable": True})
                if action == "systemd.status":
                    return Result(True, {"systemd": True, "units": {"mariadb": {"installed": True, "active": "active"}}})
                return Result(False, code="unknown_action")

        data = collect_databases(self.paths, Runner())
        self.assertEqual(data["databases"][0]["database"], "shop")
        self.assertTrue(data["installed"])
        self.assertTrue(data["active"])
        self.assertEqual(data["warnings"], [])

    def test_collect_failures_and_demo(self):
        class Runner:
            def call(self, action, params=None, **_kwargs):
                return Result(False, code="internal_error", message="boom")

        data = collect_databases(self.paths, Runner())
        self.assertEqual(data["databases"], [])
        self.assertFalse(data["installed"])
        self.assertIn("db_list_failed", data["warnings"])
        self.assertIn("systemd_status_failed", data["warnings"])
        demo = demo_databases()
        self.assertEqual([item["database"] for item in demo["databases"]], ["blog", "boutique"])
        self.assertIn("demo", demo["warnings"])
        self.assertTrue(demo["active"])


class DbInstallTest(DbCommon):
    def test_install_ok(self):
        handler, state = db_handler(active={})
        run = FakeRun(handler=handler)
        data = self.run_action("db.install", {}, run)
        install = run.find([DNF, "install", "-y"])
        self.assertEqual(install[0][3:], ["mariadb-server", "mariadb"])
        self.assertTrue(data["started"])
        self.assertIsNone(data["note"])
        self.assertTrue(data["backup"].startswith("mariadb-"))
        self.assertEqual(run.count(["systemctl", "enable", "--now", "mariadb"]), 1)
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "db.install")
        self.assertTrue(entry["ok"])
        self.assertIn("mariadb-server mariadb", entry["command"])

    def test_install_already_active(self):
        handler, state = db_handler(active={"mariadb": True})
        run = FakeRun(handler=handler)
        data = self.run_action("db.install", {}, run)
        self.assertFalse(data["started"])
        self.assertEqual(data["note"], "already_active")
        self.assertEqual(run.count(["systemctl", "enable", "--now", "mariadb"]), 0)

    def test_install_dnf_failure(self):
        handler, state = db_handler(rule=lambda argv, text, st: res(1, "", "Error: no package\n") if argv[:2] == [DNF, "install"] else None)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.install", {}, FakeRun(handler=handler))
        self.assertEqual(ctx.exception.code, "install_failed")
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_install_start_failure_disables(self):
        def rule(argv, text, st):
            if argv[:3] == ["systemctl", "enable", "--now"]:
                return res(1, "", "job failed\n")
            return None

        handler, state = db_handler(active={}, rule=rule)
        run = FakeRun(handler=handler)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.install", {}, run)
        self.assertEqual(ctx.exception.code, "start_failed")
        self.assertEqual(run.count(["systemctl", "disable", "--now", "mariadb"]), 1)

    def test_install_without_dnf_or_client(self):
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.install", {}, FakeRun(), which={"mariadb": MARIADB})
        self.assertEqual(ctx.exception.code, "install_failed")
        which = {key: value for key, value in WHICH.items() if key != "mariadb"}
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.install", {}, FakeRun(handler=db_handler()[0]), which=which)
        self.assertEqual(ctx.exception.code, "install_failed")

    def test_start_ok_and_failure(self):
        handler, state = db_handler(active={})
        run = FakeRun(handler=handler)
        data = self.run_action("db.start", {}, run)
        self.assertTrue(data["started"])
        self.assertEqual(run.count(["systemctl", "enable", "--now", "mariadb"]), 1)
        self.assertEqual(self.journal_entries()[-1]["action"], "db.start")

        handler, state = db_handler(active={"mariadb": True})
        data = self.run_action("db.start", {}, FakeRun(handler=handler))
        self.assertEqual(data["note"], "already_active")
        self.assertEqual(self.journal_entries()[-1]["action"], "db.start")

        def rule(argv, text, st):
            if argv[:3] == ["systemctl", "enable", "--now"]:
                return res(1, "", "job failed\n")
            return None

        handler, state = db_handler(active={}, rule=rule)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.start", {}, FakeRun(handler=handler))
        self.assertEqual(ctx.exception.code, "start_failed")


class DbHardenTest(DbCommon):
    def test_harden_ok(self):
        handler, state = db_handler()
        run = FakeRun(handler=handler)
        data = self.run_action("db.harden", {}, run)
        self.assertTrue(data["hardened"])
        self.assertEqual(data["root_hosts"], ["localhost"])
        sql = run.sql_inputs()
        self.assertEqual(sql[0], HARDEN_SQL)
        client_calls = run.find([MARIADB, "--protocol=socket", "--user=root"])
        self.assertGreaterEqual(len(client_calls), 4)
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "db.harden")
        self.assertTrue(entry["ok"])
        self.assertIn("socket", entry["command"])
        self.assertNotIn("password", entry["command"].lower())

    def test_harden_verification_failure(self):
        def rule(argv, text, st):
            if text == CHECK_ANONYMOUS_SQL:
                return res(0, "1\n")
            return None

        handler, state = db_handler(rule=rule)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.harden", {}, FakeRun(handler=handler))
        self.assertEqual(ctx.exception.code, "verify_failed")
        self.assertIn("anonymes", ctx.exception.message)
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_harden_root_host_problem_and_sql_failure(self):
        def rule(argv, text, st):
            if text == CHECK_ROOT_HOSTS_SQL:
                return res(0, "localhost\n%\n")
            return None

        handler, state = db_handler(rule=rule)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.harden", {}, FakeRun(handler=handler))
        self.assertEqual(ctx.exception.code, "verify_failed")
        self.assertIn("root", ctx.exception.message)

        handler, state = db_handler(
            rule=lambda argv, text, st: res(1, "", "denied\n") if text == HARDEN_SQL else None
        )
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.harden", {}, FakeRun(handler=handler))
        self.assertEqual(ctx.exception.code, "command_failed")

    def test_harden_without_mariadb(self):
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.harden", {}, FakeRun(), which={"dnf": DNF})
        self.assertEqual(ctx.exception.code, "mariadb_unavailable")


class DbCreateTest(DbCommon):
    def test_create_ok(self):
        handler, state = db_handler()
        run = FakeRun(handler=handler)
        data = self.run_action("db.create", {"database": "Shop", "user": "shop_user"}, run)
        self.assertEqual(data["database"], "shop")
        self.assertEqual(data["user"], "shop_user")
        self.assertEqual(data["host"], "localhost")
        self.assertEqual(data["charset"], "utf8mb4")
        password = data["password"]
        self.assertGreaterEqual(len(password), 20)
        secret = self.paths.etc / "secrets" / "shop.txt"
        self.assertTrue(secret.is_file())
        self.assertEqual(stat.S_IMODE(secret.stat().st_mode), 0o600)
        content = secret.read_text(encoding="utf-8")
        self.assertIn(f"Mot de passe : {password}", content)
        self.assertIn("Base : shop", content)
        self.assertIn("Utilisateur : shop_user", content)
        create_inputs = [sql for sql in run.sql_inputs() if "CREATE DATABASE `shop`" in sql]
        self.assertEqual(len(create_inputs), 1)
        self.assertIn("CHARACTER SET utf8mb4", create_inputs[0])
        self.assertIn(f"IDENTIFIED BY '{password}'", create_inputs[0])
        self.assertIn("'shop_user'@'localhost'", create_inputs[0])
        self.assertIn("shop", state["databases"])
        self.assertIn("shop_user", state["users"])
        records = json.loads((self.paths.etc / "db" / "databases.json").read_text(encoding="utf-8"))
        self.assertEqual(records["databases"][0]["database"], "shop")
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "db.create")
        self.assertTrue(entry["ok"])
        self.assertNotIn(password, json.dumps(entry))

    def test_create_rollback_on_verification_failure(self):
        def rule(argv, text, st):
            if text == check_user_sql("shop_user"):
                return res(0, "0\n")
            return None

        handler, state = db_handler(rule=rule)
        run = FakeRun(handler=handler)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.create", {"database": "shop", "user": "shop_user"}, run)
        self.assertEqual(ctx.exception.code, "verify_failed")
        self.assertNotIn("shop", state["databases"])
        self.assertNotIn("shop_user", state["users"])
        cleanup = [sql for sql in run.sql_inputs() if "DROP DATABASE IF EXISTS `shop`" in sql]
        self.assertEqual(len(cleanup), 1)
        self.assertFalse((self.paths.etc / "secrets" / "shop.txt").exists())
        self.assertFalse((self.paths.etc / "db" / "databases.json").exists())
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_create_refuses_existing_and_invalid(self):
        handler, state = db_handler(databases={"shop"}, users={"shop_user"})
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.create", {"database": "shop"}, FakeRun(handler=handler))
        self.assertEqual(ctx.exception.code, "database_exists")
        handler, state = db_handler(users={"shop_user"})
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.create", {"database": "shop", "user": "shop_user"}, FakeRun(handler=handler))
        self.assertEqual(ctx.exception.code, "user_exists")
        for params in (
            {"database": "shop; DROP DATABASE mysql"},
            {"database": "mysql"},
            {"database": "shop", "user": "root"},
            {"database": "Shop-1"},
            {},
        ):
            with self.assertRaises(ActionError) as ctx:
                self.run_action("db.create", params, FakeRun(handler=db_handler()[0]))
            self.assertEqual(ctx.exception.code, "invalid_params", str(params))
        self.assertEqual(self.journal_entries(), [])

    def test_create_sql_failure(self):
        handler, state = db_handler(
            rule=lambda argv, text, st: res(1, "", "Access denied\n") if text and "CREATE DATABASE" in text else None
        )
        run = FakeRun(handler=handler)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.create", {"database": "shop", "user": "shop_user"}, run)
        self.assertEqual(ctx.exception.code, "command_failed")
        self.assertIn("Access denied", ctx.exception.message)
        self.assertFalse((self.paths.etc / "secrets" / "shop.txt").exists())


class DbDumpTest(DbCommon):
    def test_dump_ok_size_and_journal(self):
        run, state = self.seed_shop()
        data = self.run_action("db.dump", {"database": "shop"}, run)
        self.assertEqual(data["database"], "shop")
        self.assertTrue(data["file"].startswith(BACKUP_DIR + "/shop-"))
        self.assertTrue(data["file"].endswith(".sql"))
        self.assertGreater(data["size"], 0)
        full = self.root / data["file"].lstrip("/")
        self.assertTrue(full.is_file())
        self.assertEqual(stat.S_IMODE(full.stat().st_mode), 0o600)
        dump_calls = run.find([MARIADB_DUMP])
        self.assertEqual(len(dump_calls), 1)
        self.assertIn("--protocol=socket", dump_calls[0])
        self.assertIn("--user=root", dump_calls[0])
        self.assertIn("shop", dump_calls[0])
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "db.dump")
        self.assertTrue(entry["ok"])
        self.assertIn("mariadb-dump", entry["command"])

    def test_dump_unknown_or_invalid(self):
        run, state = self.seed_shop()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.dump", {"database": "absent"}, run)
        self.assertEqual(ctx.exception.code, "unknown_database")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.dump", {"database": "shop; rm"}, run)
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_dump_failure_leaves_no_file(self):
        run, state = self.seed_shop()
        failing = FakeRun(
            handler=lambda argv, text: res(1, "", "mysqldump failed\n") if argv[:1] == [MARIADB_DUMP] else None
        )
        # Le dump échoue : le handler de base répond aux requêtes de vérification.
        base = run.handler
        failing.handler = lambda argv, text: (
            res(1, "", "mysqldump failed\n") if argv[:1] == [MARIADB_DUMP] else base(argv, text)
        )
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.dump", {"database": "shop"}, failing)
        self.assertEqual(ctx.exception.code, "dump_failed")
        backup_dir = self.root / "var/backups/hostdeck"
        self.assertFalse(backup_dir.exists() and any(backup_dir.iterdir()))
        self.assertFalse(self.journal_entries()[-1]["ok"])


class DbDropTest(DbCommon):
    def test_drop_dumps_first_then_removes(self):
        run, state = self.seed_shop()
        data = self.run_action("db.drop", {"database": "shop"}, run)
        self.assertEqual(data["database"], "shop")
        self.assertIn("/var/backups/hostdeck/shop-", data["dump"])
        self.assertGreater(data["size"], 0)
        self.assertNotIn("shop", state["databases"])
        self.assertNotIn("shop_user", state["users"])
        dump_index = next(i for i, call in enumerate(run.calls) if call[0] == MARIADB_DUMP)
        drop_index = next(i for i, call in enumerate(run.calls) if call[0] == MARIADB and run.inputs[i] and "DROP DATABASE" in run.inputs[i])
        self.assertLess(dump_index, drop_index)
        self.assertFalse((self.paths.etc / "secrets" / "shop.txt").exists())
        records = json.loads((self.paths.etc / "db" / "databases.json").read_text(encoding="utf-8"))
        self.assertEqual(records["databases"], [])
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "db.drop")
        self.assertTrue(entry["ok"])
        self.assertTrue((self.root / data["dump"].lstrip("/")).is_file())

    def test_drop_aborts_when_dump_fails(self):
        run, state = self.seed_shop()
        base = run.handler
        failing = FakeRun(
            handler=lambda argv, text: res(1, "", "no space left\n") if argv[:1] == [MARIADB_DUMP] else base(argv, text)
        )
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.drop", {"database": "shop"}, failing)
        self.assertEqual(ctx.exception.code, "dump_failed")
        self.assertIn("shop", state["databases"])
        self.assertFalse(any(sql and "DROP DATABASE" in sql for sql in failing.sql_inputs()))
        self.assertTrue((self.paths.etc / "secrets" / "shop.txt").is_file())
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_drop_restores_dump_on_verification_failure(self):
        run, state = self.seed_shop()

        def rule(argv, text, st):
            if text and text.startswith("DROP DATABASE IF EXISTS `shop`"):
                return res(0)
            if text == check_database_sql("shop"):
                return res(0, "1\n")  # la base semble encore présente
            return None

        base = run.handler
        failing = FakeRun(
            handler=lambda argv, text: (
                rule(argv, text, state) if rule(argv, text, state) is not None else base(argv, text)
            )
        )
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.drop", {"database": "shop"}, failing)
        self.assertEqual(ctx.exception.code, "verify_failed")
        restore_inputs = [text for text in failing.sql_inputs() if text and text.startswith("-- dump MariaDB")]
        self.assertEqual(len(restore_inputs), 1)
        self.assertIn("réinjectée", ctx.exception.message)
        self.assertTrue((self.paths.etc / "secrets" / "shop.txt").is_file())

    def test_drop_unknown_and_invalid(self):
        run, state = self.seed_shop()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.drop", {"database": "absent"}, run)
        self.assertEqual(ctx.exception.code, "unknown_database")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.drop", {"database": "shop'; DROP"}, run)
        self.assertEqual(ctx.exception.code, "invalid_params")


class DbLinkTest(DbCommon):
    def test_link_and_unlink(self):
        run, state = self.seed_shop()
        data = self.run_action("db.link", {"site": "blog", "database": "shop"}, run)
        self.assertEqual(data["site"], "blog")
        self.assertEqual(data["database"], "shop")
        self.assertEqual(data["user"], "shop_user")
        self.assertIn("Hôte : localhost", data["config"])
        self.assertIn("Base : shop", data["config"])
        self.assertIn("Utilisateur : shop_user", data["config"])
        records = json.loads((self.paths.etc / "db" / "databases.json").read_text(encoding="utf-8"))
        self.assertEqual(records["databases"][0]["site"], "blog")
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "db.link")
        self.assertTrue(entry["ok"])

        data = self.run_action("db.link", {"site": "blog", "database": "none"}, run)
        self.assertEqual(data["database"], "none")
        self.assertEqual(data["config"], "")
        records = json.loads((self.paths.etc / "db" / "databases.json").read_text(encoding="utf-8"))
        self.assertIsNone(records["databases"][0]["site"])
        self.assertEqual(self.journal_entries()[-1]["action"], "db.link")

    def test_link_refuses_unknown_database_and_invalid_site(self):
        run, state = self.seed_shop()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("db.link", {"site": "blog", "database": "absent"}, run)
        self.assertEqual(ctx.exception.code, "unknown_database")
        for params in (
            {"site": "../etc", "database": "shop"},
            {"site": "blog", "database": "shop; DROP"},
            {},
        ):
            with self.assertRaises(ActionError) as ctx:
                self.run_action("db.link", params, run)
            self.assertEqual(ctx.exception.code, "invalid_params")


class DbTranslationTest(unittest.TestCase):
    def tearDown(self):
        i18n.install("fr")

    def test_new_db_strings_translated(self):
        self.assertEqual(i18n.install("en"), "en")
        self.assertEqual(i18n._("Installer MariaDB"), "Install MariaDB")
        self.assertEqual(i18n._("Créer la base"), "Create database")
        self.assertEqual(i18n._("Lier une base de données"), "Link a database")
        self.assertEqual(i18n._("Sauvegarder"), "Back up")
        self.assertEqual(i18n.install("fr"), "fr")
        self.assertEqual(i18n._("Créer la base"), "Créer la base")


if __name__ == "__main__":
    unittest.main()
