import json
import os
import tempfile
import unittest
from pathlib import Path

from hostdeck.core.paths import Paths
from hostdeck.engine.runner import Result
from hostdeck.engine.webserver import active_servers, collect_webserver
from hostdeck.helper.server import ActionError, CommandResult, execute
from hostdeck.helper.actions import MAX_BACKUPS_PER_SCOPE

APACHE_BIN = "/usr/sbin/httpd"
NGINX_BIN = "/usr/sbin/nginx"
DNF = "/usr/bin/dnf"
FIREWALL = "/usr/bin/firewall-cmd"

WHICH = {
    "httpd": APACHE_BIN,
    "nginx": NGINX_BIN,
    "dnf": DNF,
    "firewall-cmd": FIREWALL,
}


def res(rc: int = 0, out: str = "", err: str = "", ms: int = 5) -> CommandResult:
    return CommandResult(rc, out, err, ms)


class FakeRun:
    """Simule les commandes ; ``handler(argv)`` peut renvoyer un CommandResult ou None."""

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


class WebServerCommon(unittest.TestCase):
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
        (self.root / "etc/httpd/conf").mkdir(parents=True)
        (self.root / "etc/httpd/conf.d").mkdir(parents=True)
        (self.root / "etc/nginx/conf.d").mkdir(parents=True)
        (self.root / "etc/httpd/conf/httpd.conf").write_text("# httpd\n", encoding="utf-8")
        (self.root / "etc/httpd/conf.d/hello.conf").write_text("# hello\n", encoding="utf-8")
        (self.root / "etc/nginx/nginx.conf").write_text("# nginx\n", encoding="utf-8")
        (self.root / "etc/nginx/conf.d/site.conf").write_text("# site\n", encoding="utf-8")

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


class ActiveServersTest(unittest.TestCase):
    def test_active_servers(self) -> None:
        self.assertEqual(active_servers({}), [])
        self.assertEqual(
            active_servers({"httpd": {"installed": True, "active": "active"}}),
            ["apache"],
        )
        self.assertEqual(
            active_servers(
                {
                    "httpd": {"installed": True, "active": "active"},
                    "nginx": {"installed": True, "active": "active"},
                }
            ),
            ["apache", "nginx"],
        )
        self.assertEqual(
            active_servers(
                {
                    "httpd": {"installed": True, "active": "inactive"},
                    "nginx": {"installed": False, "active": None},
                }
            ),
            [],
        )


class CollectWebServerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.paths = Paths.default(env={"HOME": self._tmp.name}, home=self._tmp.name)

    def test_collect_ok(self) -> None:
        class Runner:
            def __init__(self) -> None:
                self.calls = []

            def call(self, action, params=None, **_kwargs):
                self.calls.append((action, params))
                if action == "systemd.status":
                    return Result(
                        True,
                        {
                            "systemd": True,
                            "units": {
                                "httpd": {"installed": True, "active": "active", "enabled": "enabled"},
                                "nginx": {"installed": True, "active": "inactive", "enabled": "disabled"},
                            },
                        },
                    )
                if action == "firewall.web_status":
                    return Result(True, {"installed": True, "running": True, "http": True, "https": False})
                if action == "backup.list":
                    return Result(True, {"backups": [{"name": "webserver-1"}], "readable": True})
                return Result(False, code="unknown_action")

        runner = Runner()
        data = collect_webserver(self.paths, runner)
        self.assertTrue(data["systemd"])
        self.assertEqual(data["active"], ["apache"])
        self.assertEqual(data["firewall"]["https"], False)
        self.assertEqual(len(data["backups"]), 1)
        self.assertEqual(data["warnings"], [])
        self.assertEqual(runner.calls[0], ("systemd.status", {"units": ["httpd", "nginx", "firewalld"]}))

    def test_collect_failures(self) -> None:
        class Runner:
            def call(self, action, params=None, **_kwargs):
                return Result(False, code="internal_error", message="boom")

        data = collect_webserver(self.paths, Runner())
        self.assertFalse(data["systemd"])
        self.assertEqual(data["units"], {})
        self.assertTrue(data["warnings"])
        self.assertEqual(data["firewall"]["running"], False)
        self.assertEqual(data["backups"], [])

    def test_collect_unreadable_backups(self) -> None:
        class Runner:
            def call(self, action, params=None, **_kwargs):
                if action == "systemd.status":
                    return Result(True, {"systemd": True, "units": {}})
                if action == "firewall.web_status":
                    return Result(True, {"installed": True, "running": True, "http": None, "https": None})
                return Result(True, {"backups": [], "readable": False})

        data = collect_webserver(self.paths, Runner())
        self.assertIn("backups_unreadable", data["warnings"])


class WebServerTestActionTest(WebServerCommon):
    def test_config_valid(self) -> None:
        run = FakeRun(default=res(0, "Syntax OK\n"))
        data = self.run_action("webserver.test", {"server": "apache"}, run)
        self.assertTrue(data["passed"])
        self.assertIn("Syntax OK", data["output"])
        self.assertEqual(run.calls, [[APACHE_BIN, "-t"]])
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "webserver.test")
        self.assertTrue(entry["ok"])
        self.assertEqual(entry["command"], f"{APACHE_BIN} -t")
        self.assertEqual(entry["user"], "alice")

    def test_config_invalid(self) -> None:
        run = FakeRun(default=res(1, "", "nginx: [emerg] unknown directive\n"))
        data = self.run_action("webserver.test", {"server": "nginx"}, run)
        self.assertFalse(data["passed"])
        self.assertEqual(data["exit_code"], 1)
        self.assertIn("unknown directive", data["output"])
        entry = self.journal_entries()[-1]
        self.assertFalse(entry["ok"])
        self.assertIn("unknown directive", entry["error"])

    def test_not_installed(self) -> None:
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.test", {"server": "apache"}, FakeRun(), which={})
        self.assertEqual(ctx.exception.code, "not_installed")

    def test_invalid_server(self) -> None:
        for params in ({"server": "lighttpd"}, {}, {"server": None}):
            with self.assertRaises(ActionError) as ctx:
                self.run_action("webserver.test", params, FakeRun())
            self.assertEqual(ctx.exception.code, "invalid_params")


class WebServerInstallTest(WebServerCommon):
    def test_install_starts_when_other_inactive(self) -> None:
        def handler(argv):
            if argv[:3] == ["systemctl", "is-active", "nginx"]:
                return res(3, "inactive\n")
            if argv[:3] == ["systemctl", "is-enabled", "nginx"]:
                return res(1, "disabled\n")
            return None

        run = FakeRun(handler=handler)
        data = self.run_action("webserver.install", {"server": "apache"}, run)
        self.assertTrue(data["started"])
        self.assertIsNone(data["note"])
        self.assertEqual(run.calls[0], [DNF, "install", "-y", "httpd", "mod_ssl"])
        self.assertIn([APACHE_BIN, "-t"], run.calls)
        self.assertIn(["systemctl", "enable", "--now", "httpd"], run.calls)
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "webserver.install")
        self.assertTrue(entry["ok"])
        self.assertEqual(entry["command"], "dnf install -y httpd mod_ssl && systemctl enable --now httpd")
        self.assertEqual(entry["params"], {"server": "apache", "started": True})

    def test_install_does_not_start_when_other_active(self) -> None:
        def handler(argv):
            if argv[:3] == ["systemctl", "is-active", "nginx"]:
                return res(0, "active\n")
            return None

        run = FakeRun(handler=handler)
        data = self.run_action("webserver.install", {"server": "apache"}, run)
        self.assertFalse(data["started"])
        self.assertEqual(data["note"], "other_active")
        self.assertEqual(run.count(["systemctl", "enable", "--now", "httpd"]), 0)
        self.assertEqual(self.journal_entries()[-1]["command"], "dnf install -y httpd mod_ssl")

    def test_install_does_not_start_when_other_enabled_only(self) -> None:
        def handler(argv):
            if argv == ["systemctl", "is-active", "httpd"]:
                return res(3, "inactive\n")
            if argv == ["systemctl", "is-enabled", "httpd"]:
                return res(0, "enabled\n")
            return None

        run = FakeRun(handler=handler)
        data = self.run_action("webserver.install", {"server": "nginx"}, run)
        self.assertFalse(data["started"])
        self.assertEqual(data["note"], "other_active")  # httpd est activé au démarrage
        self.assertEqual(run.calls[0], [DNF, "install", "-y", "nginx"])
        self.assertEqual(run.count(["systemctl", "enable", "--now", "nginx"]), 0)

    def test_install_dnf_failure(self) -> None:
        run = FakeRun(default=res(1, "", "No match for argument: httpd\n"))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.install", {"server": "apache"}, run)
        self.assertEqual(ctx.exception.code, "install_failed")
        self.assertIn("No match", ctx.exception.message)
        self.assertEqual(run.count(["systemctl", "enable", "--now"]), 0)
        entry = self.journal_entries()[-1]
        self.assertFalse(entry["ok"])
        self.assertEqual(entry["command"], "dnf install -y httpd mod_ssl")

    def test_install_dnf_missing(self) -> None:
        which = dict(WHICH)
        which.pop("dnf")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.install", {"server": "nginx"}, FakeRun(), which=which)
        self.assertEqual(ctx.exception.code, "install_failed")
        self.assertIn("dnf", ctx.exception.message)

    def test_install_config_test_failure(self) -> None:
        def handler(argv):
            if argv == [APACHE_BIN, "-t"]:
                return res(1, "", "Syntax error on line 42\n")
            return None

        run = FakeRun(handler=handler)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.install", {"server": "apache"}, run)
        self.assertEqual(ctx.exception.code, "config_test_failed")
        self.assertIn("Syntax error", ctx.exception.message)
        self.assertEqual(run.count(["systemctl", "enable", "--now"]), 0)
        entry = self.journal_entries()[-1]
        self.assertFalse(entry["ok"])
        self.assertIn("Syntax error", entry["error"])

    def test_install_start_failure_cleans_up(self) -> None:
        def handler(argv):
            if argv[:2] == ["systemctl", "enable"] and argv[-1] == "httpd":
                return res(1, "", "Job for httpd.service failed\n")
            return None

        run = FakeRun(handler=handler)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.install", {"server": "apache"}, run)
        self.assertEqual(ctx.exception.code, "start_failed")
        self.assertIn("paquets sont installés", ctx.exception.message)
        self.assertIn(["systemctl", "disable", "--now", "httpd"], run.calls)
        entry = self.journal_entries()[-1]
        self.assertFalse(entry["ok"])
        self.assertEqual(entry["command"], "dnf install -y httpd mod_ssl && systemctl enable --now httpd")


class WebServerSwitchTest(WebServerCommon):
    def _handler_switch_ok(self, src="httpd"):
        def handler(argv):
            if argv == [NGINX_BIN, "-t"]:
                return res(0, "", "nginx: configuration file /etc/nginx/nginx.conf test is successful\n")
            if argv == ["systemctl", "is-active", src]:
                return res(0, "active\n")
            if argv == ["systemctl", "is-enabled", src]:
                return res(0, "enabled\n")
            return None

        return handler

    def test_switch_success_with_backup(self) -> None:
        run = FakeRun(handler=self._handler_switch_ok())
        data = self.run_action("webserver.switch", {"from": "apache", "to": "nginx"}, run)
        self.assertEqual(data["from"], "apache")
        self.assertEqual(data["to"], "nginx")
        self.assertTrue(data["backup"].startswith("webserver-"))
        self.assertIn("configuration file", data["test_output"])

        expected_order = [
            [NGINX_BIN, "-t"],
            ["systemctl", "is-active", "httpd"],
            ["systemctl", "is-enabled", "httpd"],
            ["systemctl", "disable", "--now", "httpd"],
            ["systemctl", "enable", "--now", "nginx"],
        ]
        self.assertEqual(run.calls, expected_order)

        backup_dir = self.paths.backups_dir / data["backup"]
        self.assertTrue((backup_dir / "etc/httpd/conf/httpd.conf").is_file())
        self.assertTrue((backup_dir / "etc/nginx/conf.d/site.conf").is_file())
        manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["scope"], "webserver")
        self.assertIn("etc/nginx/nginx.conf", manifest["items"])

        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "webserver.switch")
        self.assertTrue(entry["ok"])
        self.assertEqual(entry["command"], "systemctl disable --now httpd; systemctl enable --now nginx")
        self.assertEqual(entry["params"]["backup"], data["backup"])
        self.assertEqual(entry["params"]["to"], "nginx")

    def test_switch_config_failure_changes_nothing(self) -> None:
        run = FakeRun(
            handler=lambda argv: res(1, "", "unknown directive") if argv == [NGINX_BIN, "-t"] else None
        )
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.switch", {"from": "apache", "to": "nginx"}, run)
        self.assertEqual(ctx.exception.code, "config_test_failed")
        self.assertEqual(run.calls, [[NGINX_BIN, "-t"]])
        self.assertFalse(self.paths.backups_dir.exists())
        entry = self.journal_entries()[-1]
        self.assertFalse(entry["ok"])
        self.assertEqual(entry["command"], f"{NGINX_BIN} -t")

    def test_switch_stop_failure(self) -> None:
        def handler(argv):
            if argv == ["systemctl", "disable", "--now", "httpd"]:
                return res(1, "", "Failed to stop httpd.service")
            return self._handler_switch_ok()(argv)

        run = FakeRun(handler=handler)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.switch", {"from": "apache", "to": "nginx"}, run)
        self.assertEqual(ctx.exception.code, "stop_failed")
        self.assertIn("Aucun changement", ctx.exception.message)
        self.assertEqual(run.count(["systemctl", "enable", "--now", "nginx"]), 0)
        entry = self.journal_entries()[-1]
        self.assertFalse(entry["ok"])

    def test_switch_start_failure_rolls_back(self) -> None:
        def handler(argv):
            if argv == ["systemctl", "enable", "--now", "nginx"]:
                return res(1, "", "Job for nginx.service failed")
            return self._handler_switch_ok()(argv)

        run = FakeRun(handler=handler)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.switch", {"from": "apache", "to": "nginx"}, run)
        self.assertEqual(ctx.exception.code, "switch_failed")
        self.assertIn("n'a pas démarré", ctx.exception.message)
        self.assertIn("Apache a été remis en service.", ctx.exception.message)
        tail = run.calls[-3:]
        self.assertEqual(
            tail,
            [
                ["systemctl", "enable", "--now", "nginx"],
                ["systemctl", "disable", "--now", "nginx"],
                ["systemctl", "enable", "--now", "httpd"],
            ],
        )
        entry = self.journal_entries()[-1]
        self.assertFalse(entry["ok"])
        self.assertIn("remis en service", entry["error"])
        self.assertIn("backup", entry["params"])
        # La sauvegarde a bien été faite avant la bascule.
        self.assertTrue((self.paths.backups_dir / entry["params"]["backup"]).is_dir())

    def test_switch_rolls_back_enabled_but_inactive_source(self) -> None:
        def handler(argv):
            if argv == ["systemctl", "is-active", "httpd"]:
                return res(3, "inactive\n")
            if argv == ["systemctl", "is-enabled", "httpd"]:
                return res(0, "enabled\n")
            if argv == ["systemctl", "enable", "--now", "nginx"]:
                return res(1, "", "boom")
            return self._handler_switch_ok()(argv)

        run = FakeRun(handler=handler)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.switch", {"from": "apache", "to": "nginx"}, run)
        self.assertIn("de nouveau activé au démarrage", ctx.exception.message)
        self.assertIn(["systemctl", "enable", "httpd"], run.calls)
        self.assertNotIn(["systemctl", "enable", "--now", "httpd"], run.calls)

    def test_switch_rolls_back_inactive_source(self) -> None:
        def handler(argv):
            if argv == ["systemctl", "is-active", "httpd"]:
                return res(3, "inactive\n")
            if argv == ["systemctl", "is-enabled", "httpd"]:
                return res(1, "disabled\n")
            if argv == ["systemctl", "enable", "--now", "nginx"]:
                return res(1, "", "boom")
            return self._handler_switch_ok()(argv)

        run = FakeRun(handler=handler)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.switch", {"from": "apache", "to": "nginx"}, run)
        self.assertIn("reste arrêté", ctx.exception.message)
        self.assertEqual(run.count(["systemctl", "enable", "--now", "httpd"]), 0)

    def test_switch_rollback_failure_is_reported(self) -> None:
        def handler(argv):
            if argv == ["systemctl", "enable", "--now", "nginx"]:
                return res(1, "", "boom")
            if argv == ["systemctl", "enable", "--now", "httpd"]:
                return res(1, "", "double panne")
            return self._handler_switch_ok()(argv)

        run = FakeRun(handler=handler)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.switch", {"from": "apache", "to": "nginx"}, run)
        self.assertEqual(ctx.exception.code, "switch_failed")
        self.assertIn("a échoué", ctx.exception.message)

    def test_switch_destination_not_installed(self) -> None:
        which = dict(WHICH)
        which.pop("nginx")
        run = FakeRun(handler=self._handler_switch_ok())
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.switch", {"from": "apache", "to": "nginx"}, run, which=which)
        self.assertEqual(ctx.exception.code, "not_installed")
        self.assertEqual(run.calls, [])

    def test_switch_from_not_installed(self) -> None:
        which = dict(WHICH)
        which.pop("nginx")
        run = FakeRun(
            handler=lambda argv: res(0, "disabled\n") if argv[:2] == ["systemctl", "is-enabled"] else None
        )
        data = self.run_action("webserver.switch", {"from": "nginx", "to": "apache"}, run, which=which)
        self.assertEqual(data["to"], "apache")
        self.assertEqual(run.count(["systemctl", "disable", "--now", "nginx"]), 0)
        self.assertIn(["systemctl", "enable", "--now", "httpd"], run.calls)
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["command"], "systemctl enable --now httpd")

    def test_switch_invalid_params(self) -> None:
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.switch", {"from": "apache", "to": "apache"}, FakeRun())
        self.assertEqual(ctx.exception.code, "invalid_params")
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.switch", {"from": "apache", "to": "lighttpd"}, FakeRun())
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_privileged_actions_need_root(self) -> None:
        for action, params in (
            ("webserver.install", {"server": "apache"}),
            ("webserver.test", {"server": "apache"}),
            ("webserver.switch", {"from": "apache", "to": "nginx"}),
            ("firewall.open_web", {}),
            ("backup.create", {"scope": "webserver"}),
        ):
            with self.assertRaises(ActionError) as ctx:
                execute(action, params, paths=self.paths, is_root=False, root=self.root, run=FakeRun(), which=WHICH.get)
            self.assertEqual(ctx.exception.code, "root_required", action)


class FirewallTest(WebServerCommon):
    def _handler(self, state_rc=0, http_rc=0, https_rc=1, add_rc=0, reload_rc=0):
        def handler(argv):
            if argv[1:] == ["--state"]:
                return res(state_rc, "running\n" if state_rc == 0 else "not running\n", "" if state_rc == 0 else "FirewallD is not running")
            if len(argv) == 3 and argv[1] == "--permanent" and argv[2].startswith("--query-service="):
                return res(http_rc if argv[2].endswith("=http") else https_rc)
            if len(argv) == 3 and argv[1] == "--permanent" and argv[2].startswith("--add-service="):
                return res(add_rc, "success\n" if add_rc == 0 else "", "" if add_rc == 0 else f"cannot add {argv[2]}")
            if argv[1:] == ["--reload"]:
                return res(reload_rc)
            return None

        return handler

    def test_web_status_not_installed(self) -> None:
        data = execute("firewall.web_status", {}, paths=self.paths, is_root=False, root=self.root, run=FakeRun(), which=lambda _name: None)
        self.assertEqual(data, {"installed": False, "running": False, "http": None, "https": None})

    def test_web_status_not_running(self) -> None:
        run = FakeRun(handler=self._handler(state_rc=252))
        data = execute("firewall.web_status", {}, paths=self.paths, is_root=False, root=self.root, run=run, which=WHICH.get)
        self.assertEqual(data, {"installed": True, "running": False, "http": None, "https": None})
        self.assertEqual(run.calls, [[FIREWALL, "--state"]])

    def test_web_status_services(self) -> None:
        run = FakeRun(handler=self._handler(state_rc=0, http_rc=0, https_rc=1))
        data = execute("firewall.web_status", {}, paths=self.paths, is_root=False, root=self.root, run=run, which=WHICH.get)
        self.assertEqual(data, {"installed": True, "running": True, "http": True, "https": False})
        self.assertIn([FIREWALL, "--permanent", "--query-service=http"], run.calls)

    def test_web_status_unknown_answer(self) -> None:
        run = FakeRun(handler=self._handler(state_rc=0, http_rc=2, https_rc=2))
        data = execute("firewall.web_status", {}, paths=self.paths, is_root=False, root=self.root, run=run, which=WHICH.get)
        self.assertIsNone(data["http"])
        self.assertIsNone(data["https"])

    def test_open_web_success(self) -> None:
        run = FakeRun(handler=self._handler())
        data = self.run_action("firewall.open_web", {}, run)
        self.assertEqual(data["services"], ["http", "https"])
        self.assertEqual(
            run.calls,
            [
                [FIREWALL, "--state"],
                [FIREWALL, "--permanent", "--add-service=http"],
                [FIREWALL, "--permanent", "--add-service=https"],
                [FIREWALL, "--reload"],
            ],
        )
        entry = self.journal_entries()[-1]
        self.assertEqual(entry["action"], "firewall.open_web")
        self.assertTrue(entry["ok"])
        self.assertIn("--add-service http", entry["command"])
        self.assertEqual(entry["params"], {"services": ["http", "https"]})

    def test_open_web_firewalld_not_running(self) -> None:
        run = FakeRun(handler=self._handler(state_rc=252))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("firewall.open_web", {}, run)
        self.assertEqual(ctx.exception.code, "firewalld_unavailable")
        self.assertEqual(run.count([FIREWALL, "--permanent"]), 0)
        self.assertEqual(self.journal_entries(), [])

    def test_open_web_firewalld_missing(self) -> None:
        with self.assertRaises(ActionError) as ctx:
            self.run_action("firewall.open_web", {}, FakeRun(), which={})
        self.assertEqual(ctx.exception.code, "firewalld_unavailable")

    def test_open_web_add_failure(self) -> None:
        calls = {"add": 0}

        def handler(argv):
            if len(argv) == 3 and argv[2].startswith("--add-service="):
                calls["add"] += 1
                if calls["add"] == 2:
                    return res(1, "", "ALREADY_ENABLED: https")
            return self._handler()(argv)

        run = FakeRun(handler=handler)
        with self.assertRaises(ActionError) as ctx:
            self.run_action("firewall.open_web", {}, run)
        self.assertEqual(ctx.exception.code, "command_failed")
        self.assertIn("https", ctx.exception.message)
        self.assertEqual(run.count([FIREWALL, "--reload"]), 0)
        entry = self.journal_entries()[-1]
        self.assertFalse(entry["ok"])

    def test_open_web_reload_failure(self) -> None:
        run = FakeRun(handler=self._handler(reload_rc=1))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("firewall.open_web", {}, run)
        self.assertEqual(ctx.exception.code, "command_failed")
        entry = self.journal_entries()[-1]
        self.assertFalse(entry["ok"])


class BackupTest(WebServerCommon):
    def test_create_and_list(self) -> None:
        data = self.run_action("backup.create", {"scope": "webserver"}, FakeRun())
        self.assertTrue(data["backup"].startswith("webserver-"))
        backup_dir = self.paths.backups_dir / data["backup"]
        self.assertTrue((backup_dir / "etc/httpd/conf/httpd.conf").is_file())
        self.assertTrue((backup_dir / "etc/nginx/conf.d/site.conf").is_file())
        self.assertIn("etc/httpd/conf.d", data["items"])
        self.assertNotIn("etc/hostdeck/settings.json", data["items"])

        listed = execute("backup.list", {"limit": 5}, paths=self.paths, is_root=False, run=FakeRun())
        self.assertTrue(listed["readable"])
        self.assertEqual(listed["backups"][0]["name"], data["backup"])
        self.assertEqual(listed["backups"][0]["scope"], "webserver")
        self.assertIn("etc/nginx/nginx.conf", listed["backups"][0]["items"])
        self.assertTrue(listed["backups"][0]["created_at"])

    def test_list_missing_directory(self) -> None:
        listed = execute("backup.list", {}, paths=self.paths, is_root=False, run=FakeRun())
        self.assertEqual(listed, {"backups": [], "readable": True})

    def test_list_invalid_limit(self) -> None:
        for limit in (0, -1, 51, "3", True):
            with self.assertRaises(ActionError) as ctx:
                execute("backup.list", {"limit": limit}, paths=self.paths, is_root=False, run=FakeRun())
            self.assertEqual(ctx.exception.code, "invalid_params")

    def test_list_unreadable_directory(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("test non fiable en root")
        self.paths.backups_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.paths.backups_dir, 0)
        self.addCleanup(os.chmod, self.paths.backups_dir, 0o755)
        listed = execute("backup.list", {}, paths=self.paths, is_root=False, run=FakeRun())
        self.assertEqual(listed, {"backups": [], "readable": False})

    def test_create_invalid_scope(self) -> None:
        with self.assertRaises(ActionError) as ctx:
            self.run_action("backup.create", {"scope": "inconnu"}, FakeRun())
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_prune_keeps_last_backups(self) -> None:
        self.paths.backups_dir.mkdir(parents=True, exist_ok=True)
        for index in range(MAX_BACKUPS_PER_SCOPE + 2):
            old = self.paths.backups_dir / f"webserver-20260101-0000{index:02d}"
            old.mkdir()
            (old / "manifest.json").write_text("{}", encoding="utf-8")
        data = self.run_action("backup.create", {"scope": "webserver"}, FakeRun())
        remaining = sorted(p.name for p in self.paths.backups_dir.iterdir() if p.is_dir())
        self.assertEqual(len(remaining), MAX_BACKUPS_PER_SCOPE)
        self.assertIn(data["backup"], remaining)
        self.assertNotIn("webserver-20260101-000000", remaining)
        self.assertNotIn("webserver-20260101-000001", remaining)

    def test_backup_failure_is_reported_in_switch(self) -> None:
        # Un fichier ordinaire à la place du dossier des sauvegardes fait échouer la sauvegarde.
        self.paths.backups_dir.parent.mkdir(parents=True, exist_ok=True)
        self.paths.backups_dir.write_text("bloqué", encoding="utf-8")
        run = FakeRun(handler=lambda argv: res(0, "", "ok\n"))
        with self.assertRaises(ActionError) as ctx:
            self.run_action("webserver.switch", {"from": "apache", "to": "nginx"}, run)
        self.assertEqual(ctx.exception.code, "backup_failed")
        self.assertEqual(run.count(["systemctl", "disable", "--now", "httpd"]), 0)


if __name__ == "__main__":
    unittest.main()
