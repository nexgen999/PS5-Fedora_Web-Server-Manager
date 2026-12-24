import io
import json
import os
import shutil
import stat
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

from hostdeck.core.paths import Paths
from hostdeck.engine import apps as apps_mod
from hostdeck.engine.apps import (
    AppValidationError,
    H5AI_FALLBACK_URL,
    H5AI_FALLBACK_VERSION,
    WORDPRESS_URL,
    apply_h5ai_options,
    apply_h5ai_title,
    collect_apps,
    demo_apps,
    generate_admin_password,
    generate_salts,
    generate_table_prefix,
    normalize_h5ai,
    normalize_wordpress,
    parse_h5ai_release,
    parse_wp_version,
    render_install_script,
    render_wp_config,
    validate_email,
    validate_folder,
    validate_title,
    validate_view_mode,
)
from hostdeck.engine.demo import DEMO_WARNING
from hostdeck.engine.runner import Result
from hostdeck.helper import app_actions
from hostdeck.helper.server import ActionError, CommandResult, execute

APACHE_BIN = "/usr/sbin/httpd"
PHP_BIN = "/usr/sbin/php-fpm"
PHP_CLI = "/usr/bin/php"
CURL = "/usr/bin/curl"
TAR = "/usr/bin/tar"
GZIP = "/usr/bin/gzip"
MARIADB = "/usr/bin/mariadb"

WHICH = {
    "httpd": APACHE_BIN,
    "php-fpm": PHP_BIN,
    "php": PHP_CLI,
    "curl": CURL,
    "tar": TAR,
    "gzip": GZIP,
    "mariadb": MARIADB,
}


def res(rc: int = 0, out: str = "", err: str = "", ms: int = 5) -> CommandResult:
    return CommandResult(rc, out, err, ms)


def make_wp_archive(path: Path, *, complete: bool = True) -> None:
    files = {
        "wordpress/index.php": "<?php // index\n",
        "wordpress/wp-settings.php": "<?php // settings\n",
        "wordpress/wp-config-sample.php": "<?php // sample\n",
        "wordpress/wp-includes/version.php": "$wp_version = '6.9';\n",
        "wordpress/wp-content/index.php": "<?php // silence\n",
        "wordpress/wp-includes/js/padding.js": "/* " + ("x" * 3000) + " */\n",
    }
    if not complete:
        files.pop("wordpress/wp-settings.php")
    with tarfile.open(path, "w:gz") as bundle:
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))


def make_h5ai_zip(path: Path, *, complete: bool = True) -> None:
    files = {
        "_h5ai/public/index.php": "<?php // h5ai\n",
        "_h5ai/private/conf/options.json": '{\n    /* options */\n    // vue\n    "view": {\n        "theme": "comity",\n        "hidden": ["^\\\\."]\n    }\n}\n',
        "_h5ai/private/php/pages/index.php": "<html><head><title>index - powered by h5ai</title></head></html>\n",
    }
    if not complete:
        files.pop("_h5ai/public/index.php")
    with zipfile.ZipFile(path, "w") as bundle:
        for name, text in files.items():
            bundle.writestr(name, text)
    return files


class FakeRun:
    def __init__(self, handler=None) -> None:
        self.calls: list[list[str]] = []
        self.inputs: list[str | None] = []
        self.handler = handler

    def __call__(self, argv, timeout=60, input_text=None) -> CommandResult:
        self.calls.append(list(argv))
        self.inputs.append(input_text)
        if self.handler is not None:
            answer = self.handler(list(argv), input_text)
            if answer is not None:
                return answer
        return res()

    def count(self, argv_start: list[str]) -> int:
        return sum(1 for call in self.calls if call[: len(argv_start)] == argv_start)

    def find(self, argv_start: list[str]) -> list[list[str]]:
        return [call for call in self.calls if call[: len(argv_start)] == argv_start]


def make_handler(
    wp_archive: Path,
    h5_archive: Path,
    *,
    wp_ok: bool = True,
    h5_ok: bool = True,
    api_ok: bool = True,
    api_json: str | None = None,
    php_rc: int = 0,
    existing_dbs: tuple[str, ...] = (),
):
    state = {
        "dbs": set(existing_dbs),
        "users": set(),
    }

    def handler(argv, input_text):
        if argv[:2] == ["systemctl", "is-active"] and len(argv) == 3:
            if argv[2] in ("httpd", "php-fpm"):
                return res(0, "active\n")
            return res(3, "inactive\n")
        if argv[:2] == ["systemctl", "reload"] or argv[:2] == ["systemctl", "reload-or-restart"]:
            return res(0)
        if argv and argv[0] in (APACHE_BIN, PHP_BIN) and argv[1:] == ["-t"]:
            return res(0, "syntax ok\n")
        if argv and argv[0] == PHP_CLI and len(argv) == 2 and str(argv[1]).endswith(".php"):
            return res(php_rc, "", "" if php_rc == 0 else "install failed\n")
        if argv and argv[0] == CURL:
            if apps_mod.H5AI_API_URL in argv:
                if not api_ok:
                    return res(28, "", "timeout\n")
                payload = api_json or json.dumps(
                    {
                        "tag_name": "v0.31.0",
                        "assets": [
                            {
                                "name": "h5ai-0.31.0.zip",
                                "browser_download_url": "https://github.com/lrsjng/h5ai/releases/download/v0.31.0/h5ai-0.31.0.zip",
                            }
                        ],
                    }
                )
                return res(0, payload)
            destination = argv[argv.index("-o") + 1] if "-o" in argv else ""
            if WORDPRESS_URL in argv:
                if not wp_ok:
                    return res(22, "", "HTTP 404\n")
                shutil.copy(wp_archive, destination)
                return res(0)
            if "h5ai" in argv[-1] and argv[-1].endswith(".zip"):
                if not h5_ok:
                    return res(22, "", "HTTP 404\n")
                shutil.copy(h5_archive, destination)
                return res(0)
            return res(22, "", "unexpected url\n")
        if argv and argv[0] == GZIP and argv[:2] == [GZIP, "-t"]:
            return res(0)
        if argv and argv[0] == TAR:
            if argv[1] == "-tzf":
                try:
                    with tarfile.open(argv[2], "r:gz") as bundle:
                        return res(0, "\n".join(bundle.getnames()) + "\n")
                except (OSError, tarfile.TarError) as exc:
                    return res(2, "", str(exc))
            if argv[1] == "-xzf":
                dest = argv[argv.index("-C") + 1]
                with tarfile.open(argv[2], "r:gz") as bundle:
                    bundle.extractall(dest)
                return res(0)
        if argv and argv[0] == MARIADB:
            sql = input_text or ""
            if "CREATE DATABASE" in sql:
                import re

                db = re.search(r"CREATE DATABASE `([^`]+)`", sql).group(1)
                user = re.search(r"CREATE USER '([^']+)'@", sql).group(1)
                state["dbs"].add(db)
                state["users"].add(user)
                return res(0)
            if "DROP DATABASE" in sql:
                import re

                match = re.search(r"DROP DATABASE IF EXISTS `([^`]+)`", sql)
                if match:
                    state["dbs"].discard(match.group(1))
                return res(0)
            if "SELECT COUNT(*) FROM `information_schema`.`SCHEMATA`" in sql:
                import re

                match = re.search(r"SCHEMA_NAME` = '([^']+)'", sql)
                return res(0, ("1" if match and match.group(1) in state["dbs"] else "0") + "\n")
            if "SELECT COUNT(*) FROM `mysql`.`user`" in sql:
                import re

                match = re.search(r"User` = '([^']+)'", sql)
                return res(0, ("1" if match and match.group(1) in state["users"] else "0") + "\n")
        return None

    return handler, state


class AppsCommon(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.addCleanup(self._cleanup, base)
        self.paths = Paths.default(
            env={
                "HOME": str(base / "home"),
                "HOSTDECK_ETC_DIR": str(base / "etc-hostdeck"),
                "HOSTDECK_LOG_DIR": str(base / "log"),
                "HOSTDECK_STATE_DIR": str(base / "state"),
            }
        )
        self.paths.log.mkdir(parents=True, exist_ok=True)
        self.paths.etc.mkdir(parents=True, exist_ok=True)
        self.root = base / "root"
        (self.root / "run/systemd/system").mkdir(parents=True)
        (self.root / "etc/httpd/conf.d").mkdir(parents=True)
        (self.root / "etc/nginx/conf.d").mkdir(parents=True)
        (self.root / "etc/php-fpm.d").mkdir(parents=True)
        (self.root / "srv/www/hostdeck").mkdir(parents=True)
        self.wp_archive = base / "latest.tar.gz"
        make_wp_archive(self.wp_archive)
        self.h5_archive = base / "h5ai.zip"
        make_h5ai_zip(self.h5_archive)

    @staticmethod
    def _cleanup(base: Path) -> None:
        for current, dirs, _files in os.walk(base, topdown=False):
            try:
                os.chmod(current, 0o700)
            except OSError:
                pass
        shutil.rmtree(base, ignore_errors=True)

    def enable_web_owner(self):
        original = app_actions._web_ids
        app_actions._web_ids = lambda: (os.getuid(), os.getgid())
        self.addCleanup(setattr, app_actions, "_web_ids", original)

    def make_run(self, **kwargs):
        handler, state = make_handler(self.wp_archive, self.h5_archive, **kwargs)
        return FakeRun(handler), state

    def run_action(self, action: str, params: dict, run: FakeRun, *, is_root: bool = True, which=None):
        return execute(
            action,
            params,
            paths=self.paths,
            is_root=is_root,
            root=self.root,
            run=run,
            which=(WHICH if which is None else which).get,
            root_user="alice",
        )

    def wp_params(self, **overrides):
        params = {
            "site": "blog",
            "create": True,
            "domains": "blog.example.org,www.blog.example.org",
            "docroot": "/srv/www/hostdeck/blog",
            "php": "8.5",
            "cert": "selfsigned",
            "title": "Mon blog",
            "admin_email": "admin@blog.example.org",
            "allow_overwrite": False,
        }
        params.update(overrides)
        return params

    def h5_params(self, **overrides):
        params = {
            "site": "blog",
            "create": True,
            "domains": "blog.example.org",
            "docroot": "/srv/www/hostdeck/blog",
            "php": "8.5",
            "cert": "selfsigned",
            "folder": "files",
            "title": "Mes fichiers",
            "view": "grid",
            "allow_overwrite": False,
            "writable": False,
        }
        params.update(overrides)
        return params

    def journal_entries(self) -> list[dict]:
        path = self.paths.journal_system
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class AppsEngineTest(unittest.TestCase):
    def test_folder(self):
        self.assertEqual(validate_folder(None), "files")
        self.assertEqual(validate_folder(" Mes-Fichiers "), "mes-fichiers")
        for bad in ("../etc", "a/b", "-x", "a" * 32, "é"):
            with self.assertRaises(AppValidationError):
                validate_folder(bad)

    def test_title(self):
        self.assertEqual(validate_title("", "défaut"), "défaut")
        self.assertEqual(validate_title(" Mon blog 2026 ", "x"), "Mon blog 2026")
        for bad in ("a<b", "a&b", "a'b", 'a"b', "x" * 121, "\\"):
            with self.assertRaises(AppValidationError):
                validate_title(bad, "x")

    def test_email(self):
        self.assertEqual(validate_email("", "admin@example.org"), "admin@example.org")
        self.assertEqual(validate_email(" a.b+c@example.org ", "x"), "a.b+c@example.org")
        for bad in ("pas-un-email", "a@b", "a@b.c\n", "x" * 121 + "@example.org"):
            with self.assertRaises(AppValidationError):
                validate_email(bad, "x")

    def test_view_mode(self):
        self.assertEqual(validate_view_mode(None), "details")
        self.assertEqual(validate_view_mode("grid"), "grid")
        with self.assertRaises(AppValidationError):
            validate_view_mode("liste")

    def test_normalize_wordpress(self):
        clean = normalize_wordpress({"site": " Blog ", "create": True, "domains": "blog.example.org"})
        self.assertEqual(clean["site"], "blog")
        self.assertEqual(clean["admin_user"], "admin")
        self.assertTrue(clean["create"])
        self.assertFalse(clean["allow_overwrite"])
        with self.assertRaises(AppValidationError):
            normalize_wordpress({"site": "bad name!"})
        with self.assertRaises(AppValidationError):
            normalize_wordpress({"site": "blog", "allow_overwrite": "oui"})

    def test_normalize_h5ai(self):
        clean = normalize_h5ai({"site": "blog", "folder": "Docs", "view": "icons", "writable": True, "create": True})
        self.assertEqual(clean["folder"], "docs")
        self.assertEqual(clean["view"], "icons")
        self.assertTrue(clean["writable"])
        self.assertTrue(clean["create"])
        with self.assertRaises(AppValidationError):
            normalize_h5ai({"site": "blog", "writable": 1})

    def test_secrets_and_prefix(self):
        salts = generate_salts()
        self.assertEqual(len(salts), 8)
        self.assertEqual(len(set(salts.values())), 8)
        for value in salts.values():
            self.assertEqual(len(value), 64)
            self.assertTrue(value.isalnum())
        prefix = generate_table_prefix()
        self.assertRegex(prefix, r"^wp_[a-z0-9]{6}_$")
        self.assertNotEqual(prefix, generate_table_prefix())
        password = generate_admin_password()
        self.assertGreaterEqual(len(password), 24)
        self.assertTrue(password[0].isalpha())
        self.assertTrue(any(c.isdigit() for c in password))

    def test_render_wp_config(self):
        salts = generate_salts()
        config = render_wp_config(
            database="blog",
            user="blog_user",
            password="Secret123",
            table_prefix="wp_abc123_",
            salts=salts,
            site_url="https://blog.example.org/",
        )
        self.assertIn("define('DB_NAME', 'blog');", config)
        self.assertIn("define('DB_USER', 'blog_user');", config)
        self.assertIn("define('DB_PASSWORD', 'Secret123');", config)
        self.assertIn("define('DB_HOST', 'localhost');", config)
        self.assertIn("$table_prefix = 'wp_abc123_';", config)
        self.assertIn("define('WP_DEBUG', false);", config)
        self.assertIn("define('WP_HOME', 'https://blog.example.org');", config)
        for key, value in salts.items():
            self.assertIn(f"define('{key}', '{value}');", config)
        quoted = render_wp_config(database="d", user="u", password="a'b\\c", table_prefix="wp_x_", salts={})
        self.assertIn("define('DB_PASSWORD', 'a\\'b\\\\c');", quoted)

    def test_render_install_script(self):
        script = render_install_script(
            docroot="/srv/www/blog",
            host="blog.example.org",
            title="Mon blog",
            admin_user="admin",
            admin_password="Pass1234",
            admin_email="admin@blog.example.org",
        )
        self.assertIn("wp_install(", script)
        self.assertIn("is_blog_installed()", script)
        self.assertIn("chdir('/srv/www/blog');", script)
        self.assertIn("'admin@blog.example.org'", script)
        self.assertNotIn("shell_exec", script)

    def test_parse_wp_version(self):
        self.assertEqual(parse_wp_version("$wp_version = '6.9.1';\n"), "6.9.1")
        self.assertEqual(parse_wp_version("rien"), "")

    def test_h5ai_release_parsing(self):
        payload = json.dumps(
            {
                "tag_name": "v0.30.0",
                "assets": [
                    {"name": "notes.txt", "browser_download_url": "https://example.org/notes.txt"},
                    {"name": "h5ai-0.30.0.zip", "browser_download_url": "https://github.com/lrsjng/h5ai/releases/download/v0.30.0/h5ai-0.30.0.zip"},
                ],
            }
        )
        self.assertEqual(
            parse_h5ai_release(payload),
            ("0.30.0", "https://github.com/lrsjng/h5ai/releases/download/v0.30.0/h5ai-0.30.0.zip"),
        )
        self.assertEqual(parse_h5ai_release("pas du json"), (H5AI_FALLBACK_VERSION, H5AI_FALLBACK_URL))
        self.assertEqual(
            parse_h5ai_release(json.dumps({"tag_name": "v0.31.0", "assets": []}))[1],
            "https://github.com/lrsjng/h5ai/releases/download/v0.31.0/h5ai-0.31.0.zip",
        )

    def test_h5ai_options_jsonc(self):
        original = '{\n /* commentaire */\n // ligne\n "view": {"theme": "comity", "hidden": ["^\\\\."]},\n "search": {"enabled": false}\n}\n'
        updated = json.loads(apply_h5ai_options(original, view_mode="grid"))
        self.assertEqual(updated["view"]["modes"], ["grid"])
        self.assertIn("^_h5ai", updated["view"]["hidden"])
        self.assertEqual(updated["view"]["theme"], "comity")
        self.assertFalse(updated["search"]["enabled"])
        fresh = json.loads(apply_h5ai_options(None, view_mode="details"))
        self.assertEqual(fresh["view"]["modes"], ["details"])
        self.assertIn("^_h5ai", fresh["view"]["hidden"])

    def test_h5ai_title(self):
        page = "<html><head><title>index - powered by h5ai</title></head></html>"
        self.assertIn("<title>Mes fichiers</title>", apply_h5ai_title(page, "Mes fichiers"))
        self.assertIn("<title>A &amp; B</title>", apply_h5ai_title(page, "A & B"))

    def test_meta_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths.default(env={"HOME": tmp, "HOSTDECK_ETC_DIR": tmp + "/etc"}, home=tmp)
            records = [
                {
                    "app": "wordpress",
                    "site": "blog",
                    "path": "/srv/blog",
                    "url": "https://blog/",
                    "admin_url": "https://blog/wp-admin/",
                    "admin_user": "admin",
                    "database": "blog",
                    "db_user": "blog_user",
                    "table_prefix": "wp_abc123_",
                    "secret_path": "/etc/hostdeck/secrets/wp-blog.txt",
                    "version": "6.9",
                    "admin_created": True,
                    "created_at": "2026-12-24T00:00:00+01:00",
                    "warnings": [],
                },
                {"app": "h5ai", "site": "blog", "folder": "files", "path": "/srv/blog/files", "url": "https://blog/files/", "version": "0.30.0", "view": "details", "writable": False, "created_at": "", "warnings": []},
                {"app": "inconnue", "site": "x"},
            ]
            self.assertEqual(apps_mod.normalize_apps({"apps": records}), apps_mod.normalize_apps({"apps": records[:2]}))
            apps_mod.meta_file(paths).parent.mkdir(parents=True, exist_ok=True)
            apps_mod.meta_file(paths).write_text(apps_mod.render_apps(records[:2]), encoding="utf-8")
            loaded, readable = apps_mod.load_apps(paths)
            self.assertTrue(readable)
            self.assertEqual(len(loaded), 2)
            self.assertEqual(loaded[0]["table_prefix"], "wp_abc123_")

    def test_collect_and_demo(self):
        class FakeRunner:
            def __init__(self, ok=True):
                self.ok = ok
                self.calls = []

            def call(self, action, params=None, **kwargs):
                self.calls.append((action, params))
                if action == "apps.list":
                    if not self.ok:
                        return Result(False, code="x", message="erreur")
                    return Result(True, {"apps": [], "sites": [{"name": "blog"}], "databases": [], "php_versions": {"8.5": True}})
                return Result(True, {"systemd": True, "units": {}})

        data = collect_apps(Paths.default(env={"HOME": "/tmp/h", "HOSTDECK_ETC_DIR": "/tmp/e"}), FakeRunner())
        self.assertEqual(data["sites"], [{"name": "blog"}])
        self.assertEqual(len(data["catalog"]), 2)
        self.assertEqual([item["id"] for item in data["catalog"]], ["wordpress", "h5ai"])
        self.assertEqual(data["warnings"], [])
        failed = collect_apps(Paths.default(env={"HOME": "/tmp/h", "HOSTDECK_ETC_DIR": "/tmp/e"}), FakeRunner(ok=False))
        self.assertIn("apps_list_failed", failed["warnings"])
        demo = demo_apps()
        self.assertIn(DEMO_WARNING, demo["warnings"])
        self.assertEqual(len(demo["apps"]), 2)
        self.assertNotIn("admin_password", json.dumps(demo))


class AppsActionsTest(AppsCommon):
    def test_list_action_read_only(self):
        run, _state = self.make_run()
        data = self.run_action("apps.list", {}, run, is_root=False)
        self.assertEqual(data["apps"], [])
        self.assertTrue(data["readable"])
        self.assertTrue(data["php_versions"]["8.5"])
        self.assertFalse(data["php_versions"]["8.3"])

    def test_list_requires_no_root_for_install(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("apps.install_wordpress", self.wp_params(), run, is_root=False)
        self.assertEqual(ctx.exception.code, "root_required")

    def test_wordpress_install_success(self):
        self.enable_web_owner()
        run, _state = self.make_run()
        data = self.run_action("apps.install_wordpress", self.wp_params(), run)
        docroot = self.root / "srv/www/hostdeck/blog"
        self.assertEqual(data["app"], "wordpress")
        self.assertEqual(data["site"], "blog")
        self.assertEqual(data["url"], "https://blog.example.org/")
        self.assertEqual(data["admin_url"], "https://blog.example.org/wp-admin/")
        self.assertEqual(data["admin_user"], "admin")
        self.assertGreaterEqual(len(data["admin_password"]), 24)
        self.assertEqual(data["database"], "blog")
        self.assertEqual(data["db_user"], "blog")
        self.assertRegex(data["table_prefix"], r"^wp_[a-z0-9]{6}_$")
        self.assertEqual(data["version"], "6.9")
        self.assertTrue(data["admin_created"])
        self.assertTrue(data["https"])
        self.assertTrue(data["redirect_https"])
        self.assertEqual(data["warnings"], [])
        # Fichiers WordPress et wp-config.php.
        self.assertTrue((docroot / "index.php").is_file())
        config = (docroot / "wp-config.php").read_text(encoding="utf-8")
        self.assertIn("define('DB_NAME', 'blog');", config)
        self.assertIn("define('DB_USER', 'blog');", config)
        self.assertIn(data["table_prefix"], config)
        self.assertIn("AUTH_KEY", config)
        self.assertNotIn("define('WP_DEBUG', true)", config)
        # Permissions 0644 / 0755 et propriétaire.
        self.assertEqual(stat.S_IMODE((docroot / "wp-config.php").stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE((docroot / "index.php").stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE((docroot / "wp-content").stat().st_mode), 0o755)
        self.assertEqual((docroot / "index.php").stat().st_uid, os.getuid())
        # Site en HTTPS avec redirection.
        meta = json.loads((self.paths.sites_dir / "blog.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["php"], "8.5")
        self.assertEqual(meta["cert"], "selfsigned")
        self.assertTrue(meta["redirect_https"])
        vhost = (self.root / "etc/httpd/conf.d/hostdeck-blog.conf").read_text(encoding="utf-8")
        self.assertIn("Redirect permanent / https://blog.example.org/", vhost)
        self.assertIn("SSLEngine on", vhost)
        # Base créée et liée.
        records = json.loads((self.paths.etc / "db/databases.json").read_text(encoding="utf-8"))
        self.assertEqual(records["databases"][0]["database"], "blog")
        self.assertEqual(records["databases"][0]["site"], "blog")
        secret_db = self.paths.etc / "secrets/blog.txt"
        self.assertEqual(stat.S_IMODE(secret_db.stat().st_mode), 0o600)
        # Secret WordPress 0600 avec le mot de passe admin.
        secret_wp = self.paths.etc / "secrets/wp-blog.txt"
        self.assertEqual(stat.S_IMODE(secret_wp.stat().st_mode), 0o600)
        secret_text = secret_wp.read_text(encoding="utf-8")
        self.assertIn(data["admin_password"], secret_text)
        self.assertIn("blog", secret_text)
        # Métadonnées, sans mot de passe.
        apps_meta = json.loads((self.paths.etc / "apps/apps.json").read_text(encoding="utf-8"))
        self.assertEqual(apps_meta["hostdeck_apps"], "hostdeck-apps")
        self.assertEqual(apps_meta["apps"][0]["site"], "blog")
        self.assertNotIn(data["admin_password"], json.dumps(apps_meta))
        # Script PHP temporaire exécuté puis supprimé.
        php_calls = run.find([PHP_CLI])
        self.assertEqual(len(php_calls), 1)
        self.assertFalse(Path(php_calls[0][1]).exists())
        self.assertFalse(any(data["admin_password"] in str(arg) for call in run.calls for arg in call))
        # Téléchargement, vérifications et journal sans secret.
        curl_calls = run.find([CURL])
        self.assertTrue(any(WORDPRESS_URL in call for call in curl_calls))
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "apps.install_wordpress")
        self.assertTrue(entries[-1]["ok"])
        self.assertEqual(entries[-1]["user"], "alice")
        self.assertIn("curl", entries[-1]["command"])
        self.assertIn("wp-config.php", entries[-1]["command"])
        self.assertNotIn(data["admin_password"], json.dumps(entries))

    def test_wordpress_without_apache_user_warns(self):
        original = app_actions._web_ids
        app_actions._web_ids = lambda: None
        self.addCleanup(setattr, app_actions, "_web_ids", original)
        run, _state = self.make_run()
        data = self.run_action("apps.install_wordpress", self.wp_params(), run)
        self.assertIn("web_user_missing", data["warnings"])

    def test_wordpress_refuses_non_empty_docroot(self):
        docroot = self.root / "srv/www/hostdeck/blog"
        docroot.mkdir(parents=True)
        (docroot / "important.txt").write_text("données", encoding="utf-8")
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("apps.install_wordpress", self.wp_params(), run)
        self.assertEqual(ctx.exception.code, "docroot_not_empty")
        self.assertEqual((docroot / "important.txt").read_text(encoding="utf-8"), "données")
        self.assertEqual(run.count([CURL]), 0)
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "apps.install_wordpress")
        self.assertFalse(entries[-1]["ok"])

    def test_wordpress_overwrite_backs_up_content(self):
        docroot = self.root / "srv/www/hostdeck/blog"
        docroot.mkdir(parents=True)
        (docroot / "important.txt").write_text("à garder", encoding="utf-8")
        run, _state = self.make_run()
        data = self.run_action("apps.install_wordpress", self.wp_params(allow_overwrite=True), run)
        backup_dir = self.paths.backups_dir / data["content_backup"]
        self.assertTrue((backup_dir / "manifest.json").is_file())
        self.assertEqual((backup_dir / "content/important.txt").read_text(encoding="utf-8"), "à garder")
        self.assertTrue((docroot / "wp-config.php").is_file())
        self.assertFalse((docroot / "important.txt").exists())
        manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["scope"], "apps")

    def test_wordpress_existing_site_enables_https_when_cert_exists(self):
        run, state = self.make_run()
        site_params = {
            "name": "blog",
            "domains": ["blog.example.org"],
            "docroot": "/srv/www/hostdeck/blog",
            "server": "apache",
            "php": "8.5",
            "php_pool": "site",
            "cert": "none",
            "redirect_https": False,
            "enabled": True,
        }
        self.run_action("sites.apply", site_params, run)
        certs = self.root / "etc/pki/tls/certs"
        keys = self.root / "etc/pki/tls/private"
        certs.mkdir(parents=True)
        keys.mkdir(parents=True)
        (certs / "hostdeck-blog.crt").write_text("cert", encoding="utf-8")
        (keys / "hostdeck-blog.key").write_text("key", encoding="utf-8")
        data = self.run_action("apps.install_wordpress", self.wp_params(create=False), run)
        self.assertTrue(data["https"])
        self.assertTrue(data["redirect_https"])
        meta = json.loads((self.paths.sites_dir / "blog.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["cert"], "selfsigned")
        self.assertTrue(meta["redirect_https"])
        vhost = (self.root / "etc/httpd/conf.d/hostdeck-blog.conf").read_text(encoding="utf-8")
        self.assertIn("Redirect permanent / https://blog.example.org/", vhost)
        self.assertFalse(data["site_created"])

    def test_wordpress_existing_site_without_cert_stays_http(self):
        run, _state = self.make_run()
        site_params = {
            "name": "blog",
            "domains": ["blog.example.org"],
            "docroot": "/srv/www/hostdeck/blog",
            "server": "apache",
            "php": "8.5",
            "php_pool": "site",
            "cert": "none",
            "redirect_https": False,
            "enabled": True,
        }
        self.run_action("sites.apply", site_params, run)
        data = self.run_action("apps.install_wordpress", self.wp_params(create=False, cert=None), run)
        self.assertFalse(data["https"])
        self.assertFalse(data["redirect_https"])
        self.assertEqual(data["url"], "http://blog.example.org/")

    def test_wordpress_reuses_linked_database(self):
        run, _state = self.make_run()
        # Créer le site, la base et le lien avant l'installation.
        self.run_action("sites.apply", {
            "name": "blog", "domains": ["blog.example.org"], "docroot": "/srv/www/hostdeck/blog",
            "server": "apache", "php": "8.5", "php_pool": "site", "cert": "selfsigned",
            "redirect_https": True, "enabled": True,
        }, run)
        self.run_action("db.create", {"database": "blog", "user": "blog_user"}, run)
        self.run_action("db.link", {"site": "blog", "database": "blog"}, run)
        before = len(run.find([MARIADB]))
        data = self.run_action("apps.install_wordpress", self.wp_params(create=False), run)
        self.assertEqual(data["db_user"], "blog_user")
        creates = [call for call in run.find([MARIADB])[before:] if "CREATE DATABASE" in str(call)]
        self.assertEqual(creates, [])

    def test_wordpress_rollback_on_invalid_archive(self):
        docroot = self.root / "srv/www/hostdeck/blog"
        docroot.mkdir(parents=True)
        (docroot / "ancien.txt").write_text("ancien", encoding="utf-8")
        make_wp_archive(self.wp_archive, complete=False)
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("apps.install_wordpress", self.wp_params(allow_overwrite=True), run)
        self.assertEqual(ctx.exception.code, "archive_invalid")
        self.assertEqual((docroot / "ancien.txt").read_text(encoding="utf-8"), "ancien")
        self.assertFalse((docroot / "wp-config.php").exists())
        entries = self.journal_entries()
        self.assertFalse(entries[-1]["ok"])

    def test_wordpress_download_failure_rolls_back(self):
        run, _state = self.make_run(wp_ok=False)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("apps.install_wordpress", self.wp_params(), run)
        self.assertEqual(ctx.exception.code, "download_failed")
        docroot = self.root / "srv/www/hostdeck/blog"
        self.assertFalse((docroot / "wp-config.php").exists())
        self.assertEqual([], list(docroot.iterdir()))

    def test_wordpress_admin_manual_when_php_cli_missing(self):
        which = dict(WHICH)
        which.pop("php")
        run, _state = self.make_run()
        data = self.run_action("apps.install_wordpress", self.wp_params(), run, which=which)
        self.assertFalse(data["admin_created"])
        self.assertIn("wp_admin_manual", data["warnings"])
        self.assertTrue((self.root / "srv/www/hostdeck/blog/wp-config.php").is_file())

    def test_wordpress_invalid_params(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("apps.install_wordpress", self.wp_params(domains=""), run)
        self.assertEqual(ctx.exception.code, "invalid_params")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("apps.install_wordpress", self.wp_params(site="inconnu", create=False), run)
        self.assertEqual(ctx.exception.code, "unknown_site")

    def test_wordpress_php_not_installed(self):
        run, _state = self.make_run()
        which = {key: value for key, value in WHICH.items() if key not in ("php", "php-fpm")}
        with self.assertRaises(ActionError) as ctx:
            self.run_action("apps.install_wordpress", self.wp_params(), run, which=which)
        self.assertEqual(ctx.exception.code, "not_installed")

    def test_h5ai_install_success_read_only(self):
        self.enable_web_owner()
        run, _state = self.make_run()
        data = self.run_action("apps.install_h5ai", self.h5_params(), run)
        target = self.root / "srv/www/hostdeck/blog/files"
        self.assertEqual(data["app"], "h5ai")
        self.assertEqual(data["site"], "blog")
        self.assertEqual(data["folder"], "files")
        self.assertEqual(data["version"], "0.31.0")
        self.assertEqual(data["url"], "https://blog.example.org/files/")
        self.assertEqual(data["view"], "grid")
        self.assertFalse(data["writable"])
        self.assertTrue(data["https"])
        self.assertTrue((target / "index.php").is_file())
        self.assertTrue((target / "_h5ai/public/index.php").is_file())
        options = json.loads((target / "_h5ai/private/conf/options.json").read_text(encoding="utf-8"))
        self.assertEqual(options["view"]["modes"], ["grid"])
        self.assertIn("^_h5ai", options["view"]["hidden"])
        page = (target / "_h5ai/private/php/pages/index.php").read_text(encoding="utf-8")
        self.assertIn("<title>Mes fichiers</title>", page)
        # Lecture seule : fichiers 0444, dossiers 0555.
        self.assertEqual(stat.S_IMODE((target / "index.php").stat().st_mode), 0o444)
        self.assertEqual(stat.S_IMODE((target / "_h5ai").stat().st_mode), 0o555)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o555)
        # Métadonnées et journal.
        apps_meta = json.loads((self.paths.etc / "apps/apps.json").read_text(encoding="utf-8"))
        record = apps_meta["apps"][0]
        self.assertEqual(record["app"], "h5ai")
        self.assertEqual(record["folder"], "files")
        self.assertFalse(record["writable"])
        entries = self.journal_entries()
        self.assertEqual(entries[-1]["action"], "apps.install_h5ai")
        self.assertTrue(entries[-1]["ok"])
        self.assertIn("curl", entries[-1]["command"])
        self.assertIn("lecture seule", entries[-1]["command"])
        # Téléchargement de la dernière version via l'API.
        api_calls = [call for call in run.find([CURL]) if apps_mod.H5AI_API_URL in call]
        self.assertEqual(len(api_calls), 1)
        self.assertTrue(any("h5ai-0.31.0.zip" in call[-1] for call in run.find([CURL])))

    def test_h5ai_install_writable(self):
        run, _state = self.make_run()
        data = self.run_action("apps.install_h5ai", self.h5_params(folder="Docs", view="details", writable=True), run)
        target = self.root / "srv/www/hostdeck/blog/docs"
        self.assertTrue(data["writable"])
        self.assertEqual(data["folder"], "docs")
        self.assertEqual(stat.S_IMODE((target / "index.php").stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE((target / "_h5ai").stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755)

    def test_h5ai_fallback_version_when_api_fails(self):
        run, _state = self.make_run(api_ok=False)
        data = self.run_action("apps.install_h5ai", self.h5_params(), run)
        self.assertEqual(data["version"], H5AI_FALLBACK_VERSION)
        self.assertTrue(any(H5AI_FALLBACK_URL in call for call in run.find([CURL])))

    def test_h5ai_refuses_non_empty_folder(self):
        target = self.root / "srv/www/hostdeck/blog/files"
        target.mkdir(parents=True)
        (target / "doc.pdf").write_text("pdf", encoding="utf-8")
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("apps.install_h5ai", self.h5_params(), run)
        self.assertEqual(ctx.exception.code, "docroot_not_empty")
        self.assertEqual((target / "doc.pdf").read_text(encoding="utf-8"), "pdf")

    def test_h5ai_overwrite_backs_up_folder(self):
        target = self.root / "srv/www/hostdeck/blog/files"
        target.mkdir(parents=True)
        (target / "doc.pdf").write_text("pdf", encoding="utf-8")
        run, _state = self.make_run()
        data = self.run_action("apps.install_h5ai", self.h5_params(allow_overwrite=True), run)
        backup_dir = self.paths.backups_dir / data["content_backup"]
        self.assertEqual((backup_dir / "content/doc.pdf").read_text(encoding="utf-8"), "pdf")
        self.assertFalse((target / "doc.pdf").exists())
        self.assertTrue((target / "_h5ai/public/index.php").is_file())

    def test_h5ai_invalid_archive_rolls_back(self):
        target = self.root / "srv/www/hostdeck/blog/files"
        target.mkdir(parents=True)
        (target / "doc.pdf").write_text("pdf", encoding="utf-8")
        make_h5ai_zip(self.h5_archive, complete=False)
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("apps.install_h5ai", self.h5_params(allow_overwrite=True), run)
        self.assertEqual(ctx.exception.code, "archive_invalid")
        self.assertEqual((target / "doc.pdf").read_text(encoding="utf-8"), "pdf")

    def test_h5ai_rejects_zip_slip(self):
        with zipfile.ZipFile(self.h5_archive, "a") as bundle:
            bundle.writestr("../evil.php", "<?php // evil\n")
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("apps.install_h5ai", self.h5_params(), run)
        self.assertEqual(ctx.exception.code, "archive_invalid")
        self.assertFalse((self.root / "srv/www/hostdeck/evil.php").exists())

    def test_h5ai_no_active_server(self):
        def handler(argv, input_text):
            if argv[:2] == ["systemctl", "is-active"]:
                return res(3, "inactive\n")
            return make_handler(self.wp_archive, self.h5_archive)[0](argv, input_text)

        run = FakeRun(handler)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("apps.install_h5ai", self.h5_params(), run)
        self.assertEqual(ctx.exception.code, "no_active_server")

    def test_unknown_action(self):
        run, _state = self.make_run()
        with self.assertRaises(ActionError) as ctx:
            self.run_action("apps.inconnue", {}, run)
        self.assertEqual(ctx.exception.code, "unknown_action")


if __name__ == "__main__":
    unittest.main()
