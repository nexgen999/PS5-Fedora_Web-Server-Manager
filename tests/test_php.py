import json
import tempfile
import unittest
from pathlib import Path

from hostdeck import i18n
from hostdeck.core.paths import Paths
from hostdeck.engine import php as php_mod
from hostdeck.engine.php import (
    DEFAULT_EXTENSIONS,
    DEFAULT_SETTINGS,
    PhpValidationError,
    collect_php,
    demo_php,
    estimate_pool_mb,
    extension_package,
    format_mb,
    parse_size_mb,
    php_spec,
    render_ini,
    validate_extensions,
    validate_max_children,
    validate_settings,
)
from hostdeck.engine.runner import Result
from hostdeck.engine.sites import normalize_site, pool_file, render_pool, site_socket
from hostdeck.helper.server import ActionError, CommandResult, execute

FPM85 = "/usr/sbin/php-fpm"
FPM84 = "/opt/remi/php84/root/usr/sbin/php-fpm"
FPM83 = "/opt/remi/php83/root/usr/sbin/php-fpm"
FPM86 = "/opt/remi/php86/root/usr/sbin/php-fpm"
APACHE_BIN = "/usr/sbin/httpd"
NGINX_BIN = "/usr/sbin/nginx"
DNF = "/usr/bin/dnf"

# PHP 8.5 système est installé ; les versions Remi sont ajoutées selon le test.
WHICH = {
    "httpd": APACHE_BIN,
    "nginx": NGINX_BIN,
    "php-fpm": FPM85,
    "dnf": DNF,
}
PARALLEL_BINS = {
    "php83-php-fpm": FPM83,
    "php84-php-fpm": FPM84,
    "php86-php-fpm": FPM86,
}


def res(rc: int = 0, out: str = "", err: str = "", ms: int = 5) -> CommandResult:
    return CommandResult(rc, out, err, ms)


class FakeRun:
    def __init__(self, handler=None, default: CommandResult | None = None) -> None:
        self.calls: list[list[str]] = []
        self.handler = handler
        self.default = default or res()

    def __call__(self, argv, timeout=60, input_text=None) -> CommandResult:
        self.calls.append(list(argv))
        if self.handler is not None:
            answer = self.handler(list(argv))
            if answer is not None:
                return answer
        return self.default

    def count(self, argv_start: list[str]) -> int:
        return sum(1 for call in self.calls if call[: len(argv_start)] == argv_start)

    def find(self, argv_start: list[str]) -> list[list[str]]:
        return [call for call in self.calls if call[: len(argv_start)] == argv_start]


def php_handler(active=None, test_rc: int = 0, reload_rc: int = 0, start_rc: int = 0, rule=None):
    active = active if active is not None else {"php-fpm": True, "php84-php-fpm": True}

    def handler(argv):
        if rule is not None:
            answer = rule(argv)
            if answer is not None:
                return answer
        if argv[:2] == ["systemctl", "is-active"] and len(argv) == 3:
            if active.get(argv[2], False):
                return res(0, "active\n")
            return res(3, "inactive\n")
        if argv[:2] == ["systemctl", "is-enabled"] and len(argv) == 3:
            return res(0, "enabled\n")
        if argv[:2] in (["systemctl", "reload"], ["systemctl", "reload-or-restart"]):
            return res(reload_rc, "", "" if reload_rc == 0 else "reload failed\n")
        if argv[:4] == ["systemctl", "enable", "--now"] or argv[:3] == ["systemctl", "enable", "--now"]:
            return res(start_rc, "", "" if start_rc == 0 else "job failed\n")
        if argv and argv[0] in (FPM85, FPM84, FPM83, FPM86, APACHE_BIN, NGINX_BIN) and argv[1:] == ["-t"]:
            if test_rc == 0:
                return res(0, f"{Path(argv[0]).name}: configuration test is successful\n")
            return res(1, "", f"{Path(argv[0]).name}: configuration test failed\n")
        if argv[:2] == [DNF, "install"]:
            return res(0, "Complete!\n")
        return None

    return handler


class PhpCommon(unittest.TestCase):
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
        (self.root / "etc/httpd/conf.d").mkdir(parents=True)
        (self.root / "etc/nginx/conf.d").mkdir(parents=True)
        (self.root / "etc/php-fpm.d").mkdir(parents=True)
        (self.root / "etc/php.d").mkdir(parents=True)
        (self.root / "etc/opt/remi/php84/php-fpm.d").mkdir(parents=True)
        (self.root / "etc/opt/remi/php84/php.d").mkdir(parents=True)
        (self.root / "etc/yum.repos.d").mkdir(parents=True)
        (self.root / "srv/www/hostdeck").mkdir(parents=True)
        (self.root / "etc/os-release").write_text('ID=fedora\nVERSION_ID=45\n', encoding="utf-8")

    def run_action(self, action: str, params: dict, run: FakeRun, *, which=None):
        base = {**WHICH, "php84-php-fpm": FPM84}
        return execute(
            action,
            params,
            paths=self.paths,
            is_root=True,
            root=self.root,
            run=run,
            which=(base if which is None else which).get,
            root_user="alice",
        )

    def journal_entries(self) -> list[dict]:
        path = self.paths.journal_system
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class PhpSpecTest(unittest.TestCase):
    def test_specs(self):
        system = php_spec("8.5")
        self.assertFalse(system["parallel"])
        self.assertEqual(system["unit"], "php-fpm")
        self.assertEqual(system["base_packages"], ("php-cli", "php-fpm"))
        for version in ("8.3", "8.4", "8.6"):
            spec = php_spec(version)
            prefix = "php" + version.replace(".", "")
            self.assertTrue(spec["parallel"])
            self.assertEqual(spec["unit"], f"{prefix}-php-fpm")
            self.assertEqual(spec["base_packages"], (f"{prefix}-php-cli", f"{prefix}-php-fpm"))
            self.assertTrue(spec["fpm_path"].startswith(f"/opt/remi/{prefix}/"))
            self.assertTrue(spec["pool_dir"].startswith(f"/etc/opt/remi/{prefix}/"))
            self.assertEqual(extension_package(version, "mbstring"), f"{prefix}-php-mbstring")
        with self.assertRaises(PhpValidationError):
            php_spec("7.4")

    def test_parallel_packages_never_touch_system(self):
        for version in ("8.3", "8.4", "8.6"):
            for ext in DEFAULT_EXTENSIONS:
                package = extension_package(version, ext)
                self.assertTrue(package.startswith("php" + version.replace(".", "") + "-php-"))
                self.assertNotEqual(package, f"php-{ext}")
        self.assertEqual(extension_package("8.5", "mbstring"), "php-mbstring")
        with self.assertRaises(PhpValidationError):
            extension_package("8.5", "exif")

    def test_settings_validation(self):
        clean = validate_settings({"memory_limit": "256M", "upload_max_filesize": "32M", "post_max_size": "32M", "max_execution_time": "120", "max_input_time": "90"})
        self.assertEqual(clean["memory_limit"], "256M")
        self.assertEqual(clean["max_execution_time"], "120")
        defaults = validate_settings({})
        self.assertEqual(defaults, DEFAULT_SETTINGS)
        for bad in (
            {"memory_limit": "beaucoup"},
            {"memory_limit": "0M"},
            {"memory_limit": "9000M"},
            {"upload_max_filesize": "128"},
            {"post_max_size": ""},
            {"max_execution_time": "0"},
            {"max_execution_time": "abc"},
            {"max_input_time": "99999"},
        ):
            with self.assertRaises(PhpValidationError, msg=str(bad)):
                validate_settings(bad)
        with self.assertRaises(PhpValidationError):
            validate_settings("pas un dict")

    def test_children_and_extensions(self):
        self.assertEqual(validate_max_children(None), 2)
        self.assertEqual(validate_max_children(4), 4)
        for bad in (0, 33, "abc", True):
            with self.assertRaises(PhpValidationError):
                validate_max_children(bad)
        self.assertEqual(validate_extensions(["mbstring", "gd", "mbstring"]), ["mbstring", "gd"])
        with self.assertRaises(PhpValidationError):
            validate_extensions(["inconnue"])
        with self.assertRaises(PhpValidationError):
            validate_extensions("mbstring")

    def test_pool_sizes_and_ram_estimate(self):
        self.assertEqual(parse_size_mb("128M"), 128)
        self.assertEqual(parse_size_mb("1G"), 1024)
        self.assertEqual(parse_size_mb("512K"), 0.5)
        self.assertEqual(parse_size_mb("n'importe quoi"), 128)
        sizes = php_mod.pool_sizes(2)
        self.assertEqual(sizes["max_children"], 2)
        self.assertEqual(sizes["start_servers"], 1)
        self.assertLessEqual(sizes["max_spare_servers"], 2)
        big = php_mod.pool_sizes(8)
        self.assertEqual(big["max_children"], 8)
        self.assertLessEqual(big["max_spare_servers"], 8)
        self.assertEqual(estimate_pool_mb(2, {"memory_limit": "128M"}), 307.2)
        self.assertEqual(estimate_pool_mb(1, {"memory_limit": "64M"}), 76.8)
        self.assertEqual(format_mb(307.2), "307 Mo")
        self.assertEqual(format_mb(2048), "2,0 Go")

    def test_render_ini(self):
        text = render_ini("8.4", {"memory_limit": "256M", "upload_max_filesize": "32M", "post_max_size": "32M", "max_execution_time": "90", "max_input_time": "60"})
        self.assertTrue(text.startswith("; Généré par HostDeck\n"))
        self.assertIn("memory_limit = 256M", text)
        self.assertIn("upload_max_filesize = 32M", text)
        self.assertIn("max_execution_time = 90", text)
        self.assertFalse(php_mod.has_generated_header("; mon fichier\nmemory_limit = 1G\n"))
        self.assertTrue(php_mod.has_generated_header(text))

    def test_site_php_version_drives_pool_and_socket(self):
        site = normalize_site(
            {"name": "blog", "domains": "blog.example.org", "server": "apache", "php": "8.4", "php_pool": "site"}
        )
        self.assertEqual(site["php"], "8.4")
        self.assertEqual(site_socket(site), "/var/opt/remi/php84/run/php-fpm/hostdeck-blog.sock")
        self.assertEqual(pool_file("blog", version="8.4"), "/etc/opt/remi/php84/php-fpm.d/hostdeck-blog.conf")
        tuning = {"max_children": 3, "settings": {**DEFAULT_SETTINGS, "memory_limit": "256M"}}
        pool = render_pool(site, tuning=tuning)
        self.assertIn("listen = /var/opt/remi/php84/run/php-fpm/hostdeck-blog.sock", pool)
        self.assertIn("pm.max_children = 3", pool)
        self.assertIn("php_admin_value[memory_limit] = 256M", pool)
        self.assertIn("/var/opt/remi/php84/log/php-fpm/hostdeck-blog-error.log", pool)
        shared = render_pool({**site, "php_pool": "shared"}, shared=True)
        self.assertIn("listen = /var/opt/remi/php84/run/php-fpm/hostdeck-shared.sock", shared)
        self.assertIn("[hostdeck-shared]", shared)
        with self.assertRaises(Exception):
            normalize_site({"name": "blog", "domains": "blog.example.org", "server": "apache", "php": "7.4"})


class PhpListTest(PhpCommon):
    def test_php_list_read_only(self):
        data = execute("php.list", {}, paths=self.paths, is_root=False, root=self.root, run=FakeRun(), which=WHICH.get)
        versions = {item["version"]: item for item in data["versions"]}
        self.assertEqual(sorted(versions), ["8.3", "8.4", "8.5", "8.6"])
        self.assertTrue(versions["8.5"]["installed"])
        self.assertFalse(versions["8.4"]["installed"])
        self.assertFalse(versions["8.3"]["installed"])
        self.assertEqual(versions["8.4"]["settings"], DEFAULT_SETTINGS)
        self.assertEqual(versions["8.4"]["max_children"], 2)
        self.assertEqual(versions["8.4"]["estimate_mb"], 307.2)
        self.assertEqual(versions["8.5"]["pool_dir"], "/etc/php-fpm.d")
        self.assertEqual(versions["8.4"]["pool_dir"], "/etc/opt/remi/php84/php-fpm.d")
        self.assertTrue(data["systemd"])
        self.assertEqual(data["selinux"], "disabled")
        self.assertEqual(self.journal_entries(), [])  # lecture seule : pas de journal

    def test_php_list_reflects_saved_tuning(self):
        php_dir = self.paths.etc / "php"
        php_dir.mkdir(parents=True)
        (php_dir / "8.4.json").write_text(
            json.dumps({"settings": {"memory_limit": "256M"}, "max_children": 4, "extensions": ["gd"]}),
            encoding="utf-8",
        )
        data = execute("php.list", {}, paths=self.paths, is_root=False, root=self.root, run=FakeRun(), which=WHICH.get)
        item = next(v for v in data["versions"] if v["version"] == "8.4")
        self.assertEqual(item["settings"]["memory_limit"], "256M")
        self.assertEqual(item["settings"]["upload_max_filesize"], "16M")
        self.assertEqual(item["max_children"], 4)
        self.assertEqual(item["extensions"], ["gd"])
        self.assertEqual(item["estimate_mb"], 1228.8)


class PhpInstallTest(PhpCommon):
    def install_case(self, version="8.3", *, active=None, test_rc=0, start_rc=0, rule=None, keep_binary=False):
        """which() mutable : le binaire phpXX-fpm apparaît après dnf install."""
        prefix = "php" + version.replace(".", "")
        which = dict(WHICH)
        base = php_handler(active=active, test_rc=test_rc, start_rc=start_rc)

        def handler(argv):
            if rule is not None:
                answer = rule(argv)
                if answer is not None:
                    return answer
            answer = base(argv)
            if (
                argv[:2] == [DNF, "install"]
                and "--enablerepo=remi-safe" in argv
                and answer.returncode == 0
                and not keep_binary
            ):
                which[f"{prefix}-php-fpm"] = PARALLEL_BINS[f"{prefix}-php-fpm"]
            return answer

        return FakeRun(handler=handler), which

    def test_install_parallel_installs_remi_repo_and_packages(self):
        run, which = self.install_case("8.3", active={"php-fpm": True})
        data = self.run_action("php.install", {"version": "8.3"}, run, which=which)
        repo_calls = run.find([DNF, "install", "-y", "https://rpms.remirepo.net/fedora/remi-release-45.rpm"])
        self.assertEqual(len(repo_calls), 1)
        install = run.find([DNF, "install", "-y", "--enablerepo=remi-safe", "--enablerepo=remi"])
        self.assertEqual(len(install), 1)
        packages = install[0][5:]
        self.assertIn("php83-php-cli", packages)
        self.assertIn("php83-php-fpm", packages)
        self.assertIn("php83-php-mbstring", packages)
        self.assertIn("php83-php-mysqlnd", packages)
        self.assertNotIn("php-cli", packages)
        self.assertNotIn("php-fpm", packages)
        self.assertFalse(any(p.startswith("php-") for p in packages))
        self.assertEqual(run.count([FPM83, "-t"]), 1)
        self.assertEqual(run.count(["systemctl", "enable", "--now", "php83-php-fpm"]), 1)
        self.assertTrue(data["installed"])
        self.assertTrue(data["started"])
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "php.install")
        self.assertTrue(entry["ok"])
        self.assertIn("php83-php-cli", entry["command"])
        self.assertIn("remi-release-45.rpm", entry["command"])
        self.assertNotIn("php-cli php-fpm", entry["command"])

    def test_install_skips_repo_when_present(self):
        (self.root / "etc/yum.repos.d/remi.repo").write_text("[remi]\n", encoding="utf-8")
        run, which = self.install_case("8.6", active={"php-fpm": True})
        self.run_action("php.install", {"version": "8.6"}, run, which=which)
        self.assertEqual(run.count([DNF, "install", "-y", "https://rpms.remirepo.net/fedora/remi-release-45.rpm"]), 0)
        install = run.find([DNF, "install", "-y", "--enablerepo=remi-safe", "--enablerepo=remi"])
        self.assertEqual(len(install), 1)
        self.assertIn("php86-php-fpm", install[0])
        self.assertEqual(run.count([FPM86, "-t"]), 1)

    def test_install_already_installed(self):
        which = {**WHICH, "php84-php-fpm": FPM84}
        run = FakeRun(handler=php_handler())
        data = self.run_action("php.install", {"version": "8.4"}, run, which=which)
        self.assertEqual(data["note"], "already_installed")
        self.assertEqual(run.calls, [])

    def test_install_rejects_system_version(self):
        run, which = self.install_case("8.3")
        for params in ({"version": "8.5"}, {"version": "7.4"}, {}):
            with self.assertRaises(ActionError) as ctx:
                self.run_action("php.install", params, FakeRun(handler=php_handler()), which=which)
            self.assertEqual(ctx.exception.code, "invalid_params")

    def test_install_dnf_failure(self):
        run, which = self.install_case(
            "8.3",
            rule=lambda argv: res(1, "", "Error: no package\n")
            if argv[:2] == [DNF, "install"] and "--enablerepo=remi-safe" in argv
            else None,
        )
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php.install", {"version": "8.3"}, run, which=which)
        self.assertEqual(ctx.exception.code, "install_failed")
        self.assertIn("no package", ctx.exception.message)
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_install_repo_failure(self):
        run, which = self.install_case(
            "8.3",
            rule=lambda argv: res(1, "", "curl: (6) Could not resolve host\n")
            if argv[:2] == [DNF, "install"]
            else None,
        )
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php.install", {"version": "8.3"}, run, which=which)
        self.assertEqual(ctx.exception.code, "repo_failed")

    def test_install_test_failure(self):
        run, which = self.install_case("8.3", test_rc=1)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php.install", {"version": "8.3"}, run, which=which)
        self.assertEqual(ctx.exception.code, "config_test_failed")

    def test_install_start_failure_disables_unit(self):
        run, which = self.install_case("8.3", active={}, start_rc=1)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php.install", {"version": "8.3"}, run, which=which)
        self.assertEqual(ctx.exception.code, "start_failed")
        self.assertEqual(run.count(["systemctl", "disable", "--now", "php83-php-fpm"]), 1)

    def test_install_binary_missing_after_dnf(self):
        run, which = self.install_case("8.3", active={"php-fpm": True}, keep_binary=True)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php.install", {"version": "8.3"}, run, which=which)
        self.assertEqual(ctx.exception.code, "install_failed")
        self.assertIn("php83", ctx.exception.message)

    def test_install_without_dnf(self):
        which = dict(WHICH)
        which.pop("dnf")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php.install", {"version": "8.3"}, FakeRun(handler=php_handler()), which=which)
        self.assertEqual(ctx.exception.code, "install_failed")


class PhpConfigureTest(PhpCommon):
    def test_configure_writes_ini_meta_and_reloads(self):
        run = FakeRun(handler=php_handler())
        settings = {"memory_limit": "256M", "upload_max_filesize": "32M", "post_max_size": "32M", "max_execution_time": "120", "max_input_time": "90"}
        data = self.run_action("php.configure", {"version": "8.4", "settings": settings, "max_children": 4}, run)
        ini = self.root / "etc/opt/remi/php84/php.d/99-hostdeck.ini"
        self.assertTrue(ini.is_file())
        text = ini.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("; Généré par HostDeck\n"))
        self.assertIn("memory_limit = 256M", text)
        self.assertIn("max_execution_time = 120", text)
        meta = json.loads((self.paths.etc / "php" / "8.4.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["max_children"], 4)
        self.assertEqual(meta["settings"]["memory_limit"], "256M")
        self.assertEqual(meta["extensions"], list(DEFAULT_EXTENSIONS))
        self.assertTrue(data["backup"].startswith("php-"))
        self.assertTrue((self.paths.backups_dir / data["backup"] / "manifest.json").is_file())
        self.assertEqual(data["estimate_mb"], 1228.8)
        self.assertEqual(run.count([FPM84, "-t"]), 1)
        self.assertEqual(run.count(["systemctl", "reload-or-restart", "php84-php-fpm"]), 1)
        self.assertTrue(data["reloaded"])
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "php.configure")
        self.assertTrue(entry["ok"])
        self.assertIn("99-hostdeck.ini", entry["command"])
        self.assertIn("systemctl reload-or-restart php84-php-fpm", entry["command"])

    def test_configure_inactive_unit_warns(self):
        run = FakeRun(handler=php_handler(active={"php84-php-fpm": False}))
        data = self.run_action("php.configure", {"version": "8.4"}, run)
        self.assertFalse(data["reloaded"])
        self.assertIn("php_fpm_inactive", data["warnings"])
        self.assertEqual(run.count(["systemctl", "reload-or-restart", "php84-php-fpm"]), 0)

    def test_configure_rollback_on_test_failure(self):
        run = FakeRun(handler=php_handler())
        self.run_action("php.configure", {"version": "8.4", "settings": {"memory_limit": "128M"}}, run)
        ini = self.root / "etc/opt/remi/php84/php.d/99-hostdeck.ini"
        before = ini.read_bytes()
        failing = FakeRun(handler=php_handler(test_rc=1))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php.configure", {"version": "8.4", "settings": {"memory_limit": "512M"}}, failing)
        self.assertEqual(ctx.exception.code, "config_test_failed")
        self.assertEqual(ini.read_bytes(), before)
        self.assertEqual(failing.count(["systemctl", "reload-or-restart", "php84-php-fpm"]), 0)
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_configure_rollback_on_reload_failure(self):
        run = FakeRun(handler=php_handler())
        self.run_action("php.configure", {"version": "8.4", "settings": {"memory_limit": "128M"}}, run)
        ini = self.root / "etc/opt/remi/php84/php.d/99-hostdeck.ini"
        before = ini.read_bytes()
        failing = FakeRun(handler=php_handler(reload_rc=1))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php.configure", {"version": "8.4", "settings": {"memory_limit": "256M"}}, failing)
        self.assertEqual(ctx.exception.code, "reload_failed")
        self.assertEqual(ini.read_bytes(), before)
        self.assertEqual(failing.count(["systemctl", "reload-or-restart", "php84-php-fpm"]), 2)

    def test_configure_refuses_foreign_ini(self):
        ini = self.root / "etc/opt/remi/php84/php.d/99-hostdeck.ini"
        ini.write_text("; fichier à moi\nmemory_limit = 512M\n", encoding="utf-8")
        run = FakeRun(handler=php_handler())
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php.configure", {"version": "8.4", "settings": {"memory_limit": "256M"}}, run)
        self.assertEqual(ctx.exception.code, "foreign_file")
        self.assertEqual(ini.read_text(encoding="utf-8"), "; fichier à moi\nmemory_limit = 512M\n")
        self.assertEqual(self.journal_entries(), [])
        self.assertEqual(run.count([FPM84, "-t"]), 0)

    def test_configure_not_installed(self):
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php.configure", {"version": "8.3"}, FakeRun(handler=php_handler()))
        self.assertEqual(ctx.exception.code, "not_installed")

    def test_configure_invalid_values(self):
        for params in (
            {"version": "8.4", "settings": {"memory_limit": "beaucoup"}},
            {"version": "8.4", "settings": {"max_execution_time": "0"}},
            {"version": "8.4", "max_children": 0},
            {"version": "8.4", "max_children": 99},
            {"version": "7.4"},
        ):
            with self.assertRaises(ActionError) as ctx:
                self.run_action("php.configure", params, FakeRun(handler=php_handler()))
            self.assertEqual(ctx.exception.code, "invalid_params", str(params))


class PhpExtensionsTest(PhpCommon):
    def test_extensions_install_and_remember(self):
        run = FakeRun(handler=php_handler())
        data = self.run_action("php.extensions.install", {"version": "8.4", "extensions": ["mbstring", "intl"]}, run)
        install = run.find([DNF, "install", "-y", "--enablerepo=remi-safe", "--enablerepo=remi"])
        self.assertEqual(len(install), 1)
        packages = install[0][5:]
        self.assertEqual(packages, ["php84-php-mbstring", "php84-php-intl"])
        self.assertEqual(run.count([FPM84, "-t"]), 1)
        self.assertEqual(run.count(["systemctl", "reload-or-restart", "php84-php-fpm"]), 1)
        meta = json.loads((self.paths.etc / "php" / "8.4.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["extensions"], list(DEFAULT_EXTENSIONS))
        self.assertEqual(data["packages"], packages)
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "php.extensions.install")
        self.assertTrue(entry["ok"])

    def test_extensions_system_packages(self):
        run = FakeRun(handler=php_handler())
        self.run_action("php.extensions.install", {"version": "8.5", "extensions": ["zip"]}, run)
        install = run.find([DNF, "install", "-y"])
        self.assertEqual(len(install), 1)
        self.assertEqual(install[0][3:], ["php-zip"])
        self.assertNotIn("--enablerepo=remi-safe", install[0])
        self.assertEqual(run.count([FPM85, "-t"]), 1)

    def test_extensions_validation(self):
        for params in (
            {"version": "8.4", "extensions": []},
            {"version": "8.4", "extensions": ["inconnue"]},
            {"version": "8.4", "extensions": "gd"},
            {"version": "8.4"},
        ):
            with self.assertRaises(ActionError) as ctx:
                self.run_action("php.extensions.install", params, FakeRun(handler=php_handler()))
            self.assertEqual(ctx.exception.code, "invalid_params")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php.extensions.install", {"version": "8.3", "extensions": ["gd"]}, FakeRun(handler=php_handler()))
        self.assertEqual(ctx.exception.code, "not_installed")

    def test_extensions_dnf_failure(self):
        run = FakeRun(handler=php_handler(rule=lambda argv: res(1, "", "No match for argument\n") if argv[:2] == [DNF, "install"] else None))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php.extensions.install", {"version": "8.4", "extensions": ["intl"]}, run)
        self.assertEqual(ctx.exception.code, "install_failed")
        self.assertFalse(self.journal_entries()[-1]["ok"])


class PhpTestActionTest(PhpCommon):
    def test_php_test_ok(self):
        run = FakeRun(handler=php_handler())
        data = self.run_action("php.test", {"version": "8.4"}, run)
        self.assertTrue(data["passed"])
        self.assertIn("successful", data["output"])
        self.assertEqual(run.count([FPM84, "-t"]), 1)
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "php.test")
        self.assertTrue(entry["ok"])

    def test_php_test_failure_logged(self):
        run = FakeRun(handler=php_handler(test_rc=1))
        data = self.run_action("php.test", {"version": "8.5"}, run)
        self.assertFalse(data["passed"])
        self.assertIn("failed", data["output"])
        self.assertFalse(self.journal_entries()[-1]["ok"])

    def test_php_test_not_installed_and_invalid(self):
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php.test", {"version": "8.3"}, FakeRun(handler=php_handler()))
        self.assertEqual(ctx.exception.code, "not_installed")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("php.test", {"version": "7.4"}, FakeRun(handler=php_handler()))
        self.assertEqual(ctx.exception.code, "invalid_params")


class SitesWithPhpVersionTest(PhpCommon):
    def site_params(self, **overrides) -> dict:
        params = {
            "name": "blog",
            "domains": ["blog.example.org"],
            "docroot": "/srv/www/hostdeck/blog",
            "server": "apache",
            "php": "8.4",
            "php_pool": "site",
            "redirect_https": False,
            "cert": "none",
            "enabled": True,
        }
        params.update(overrides)
        return params

    def site_handler(self, active=None):
        base = php_handler(active=active if active is not None else {"httpd": True, "php84-php-fpm": True})

        def handler(argv):
            answer = base(argv)
            if answer is not None:
                return answer
            if argv[:2] == ["systemctl", "is-active"] and len(argv) == 3:
                if argv[2] == "httpd":
                    return res(0 if (active or {}).get("httpd", True) else 3, "active\n" if (active or {}).get("httpd", True) else "inactive\n")
                return res(3, "inactive\n")
            if argv[:2] == ["systemctl", "reload"]:
                return res(0)
            return None

        return handler

    def test_apply_site_with_php84(self):
        run = FakeRun(handler=self.site_handler())
        data = self.run_action("sites.apply", self.site_params(), run)
        vhost = (self.root / "etc/httpd/conf.d/hostdeck-blog.conf").read_text(encoding="utf-8")
        self.assertIn("proxy:unix:/var/opt/remi/php84/run/php-fpm/hostdeck-blog.sock|fcgi://localhost", vhost)
        pool_rel = "/etc/opt/remi/php84/php-fpm.d/hostdeck-blog.conf"
        pool = self.root / pool_rel.lstrip("/")
        self.assertTrue(pool.is_file())
        text = pool.read_text(encoding="utf-8")
        self.assertIn("listen = /var/opt/remi/php84/run/php-fpm/hostdeck-blog.sock", text)
        self.assertIn("pm.max_children = 2", text)
        self.assertFalse((self.root / "etc/php-fpm.d/hostdeck-blog.conf").exists())
        self.assertEqual(data["pool_path"], pool_rel)
        self.assertEqual(run.count([FPM84, "-t"]), 1)
        self.assertEqual(run.count([FPM85, "-t"]), 0)
        self.assertEqual(run.count(["systemctl", "reload-or-restart", "php84-php-fpm"]), 1)
        self.assertEqual(run.count(["systemctl", "reload-or-restart", "php-fpm"]), 0)
        meta = json.loads((self.paths.sites_dir / "blog.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["php"], "8.4")
        # SELinux est désactivé ici : saut propre, aucune tentative semanage.
        self.assertIn("selinux_disabled", data["warnings"])
        self.assertIn("SELinux désactivé : étiquetage ignoré", self.journal_entries()[-1]["command"])

    def test_apply_site_uses_saved_php_tuning(self):
        php_dir = self.paths.etc / "php"
        php_dir.mkdir(parents=True)
        (php_dir / "8.4.json").write_text(
            json.dumps({"settings": {"memory_limit": "256M"}, "max_children": 3}),
            encoding="utf-8",
        )
        run = FakeRun(handler=self.site_handler())
        self.run_action("sites.apply", self.site_params(), run)
        pool = (self.root / "etc/opt/remi/php84/php-fpm.d/hostdeck-blog.conf").read_text(encoding="utf-8")
        self.assertIn("pm.max_children = 3", pool)
        self.assertIn("php_admin_value[memory_limit] = 256M", pool)

    def test_apply_site_php84_not_installed(self):
        which = dict(WHICH)
        run = FakeRun(handler=self.site_handler())
        with self.assertRaises(ActionError) as ctx:
            self.run_action("sites.apply", self.site_params(), run, which=which)
        self.assertEqual(ctx.exception.code, "not_installed")
        self.assertIn("8.4", ctx.exception.message)

    def test_switch_site_php_version_moves_pool(self):
        run = FakeRun(handler=self.site_handler())
        self.run_action("sites.apply", self.site_params(), run)
        old_pool = self.root / "etc/opt/remi/php84/php-fpm.d/hostdeck-blog.conf"
        self.assertTrue(old_pool.is_file())
        self.run_action("sites.apply", self.site_params(php="8.5"), run)
        self.assertFalse(old_pool.exists())
        self.assertTrue((self.root / "etc/php-fpm.d/hostdeck-blog.conf").is_file())
        self.assertTrue((self.root / "etc/httpd/conf.d/hostdeck-blog.conf").read_text(encoding="utf-8").count("/run/php-fpm/hostdeck-blog.sock") >= 1)

    def test_selinux_disabled_never_asks_policycoreutils(self):
        run = FakeRun(handler=self.site_handler())
        data = self.run_action("sites.apply", self.site_params(php="none"), run)
        self.assertIn("selinux_disabled", data["warnings"])
        self.assertNotIn("semanage_missing", data["warnings"])
        self.assertNotIn("restorecon_missing", data["warnings"])
        self.assertEqual(data["selinux_commands"], [])
        self.assertEqual(run.count(["/usr/sbin/semanage"]), 0)


class CollectPhpTest(unittest.TestCase):
    def test_collect_php_ok(self):
        class Runner:
            def __init__(self) -> None:
                self.calls = []

            def call(self, action, params=None, **_kwargs):
                self.calls.append((action, params))
                if action == "php.list":
                    return Result(True, {"versions": [{"version": "8.4", "installed": True}], "systemd": True, "selinux": "disabled"})
                if action == "systemd.status":
                    return Result(True, {"systemd": True, "units": {"php84-php-fpm": {"installed": True, "active": "active"}}})
                return Result(False, code="unknown_action")

        runner = Runner()
        paths = Paths.default(env={"HOME": "/tmp/x"}, home="/tmp/x")
        data = collect_php(paths, runner)
        self.assertEqual(data["versions"][0]["version"], "8.4")
        self.assertTrue(data["systemd"])
        self.assertEqual(data["selinux"], "disabled")
        self.assertEqual(data["warnings"], [])
        units = runner.calls[1][1]["units"]
        for unit in ("php-fpm", "php83-php-fpm", "php84-php-fpm", "php86-php-fpm"):
            self.assertIn(unit, units)

    def test_collect_php_failures(self):
        class Runner:
            def call(self, action, params=None, **_kwargs):
                return Result(False, code="internal_error", message="boom")

        paths = Paths.default(env={"HOME": "/tmp/x"}, home="/tmp/x")
        data = collect_php(paths, Runner())
        self.assertEqual(data["versions"], [])
        self.assertFalse(data["systemd"])
        self.assertIn("php_list_failed", data["warnings"])
        self.assertIn("systemd_status_failed", data["warnings"])
        self.assertIn("systemd_unavailable", data["warnings"])

    def test_demo_php_shape(self):
        data = demo_php()
        self.assertEqual([v["version"] for v in data["versions"]], ["8.3", "8.4", "8.5", "8.6"])
        self.assertEqual(data["selinux"], "disabled")
        self.assertIn("demo", data["warnings"])
        for item in data["versions"]:
            self.assertIn("estimate_mb", item)
            self.assertIn("settings", item)


class PhpTranslationTest(unittest.TestCase):
    def tearDown(self):
        i18n.install("fr")

    def test_php_strings_translated(self):
        self.assertEqual(i18n.install("en"), "en")
        self.assertEqual(i18n._("Installer à côté"), "Install side by side")
        self.assertEqual(i18n._("PHP multi-versions"), "Multi-version PHP")
        self.assertEqual(i18n.install("fr"), "fr")
        self.assertEqual(i18n._("Installer à côté"), "Installer à côté")


if __name__ == "__main__":
    unittest.main()
