import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from hostdeck.core.paths import Paths
from hostdeck.engine.runner import Runner
from hostdeck.helper import server
from hostdeck.helper.__main__ import main as helper_main
from hostdeck.helper.actions import ACTIONS, UNIT_WHITELIST
from hostdeck.helper.server import ActionError, CommandResult, execute


class SecureOSError(OSError):
    pass


class FakeRun:
    """Simule run_command et enregistre les commandes reçues."""

    def __init__(self, results=None, default=None):
        self.calls = []
        self.results = results or {}
        self.default = default or CommandResult(0, "", "", 5)

    def __call__(self, argv, timeout=60, input_text=None):
        self.calls.append(list(argv))
        return self.results.get(tuple(argv), self.default)


class HelperExecuteTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.paths = Paths.default(
            env={
                "HOME": str(base / "home"),
                "HOSTDECK_ETC_DIR": str(base / "etc"),
                "HOSTDECK_LOG_DIR": str(base / "log"),
                "HOSTDECK_STATE_DIR": str(base / "state"),
            }
        )
        self.paths.log.mkdir(parents=True, exist_ok=True)
        self.root = base / "root"
        (self.root / "etc").mkdir(parents=True)
        (self.root / "proc").mkdir(parents=True)
        (self.root / "run/systemd/system").mkdir(parents=True)
        (self.root / "etc/os-release").write_text('PRETTY_NAME="Fedora Linux 45"\nID=fedora\n', encoding="utf-8")
        (self.root / "proc/meminfo").write_text("MemTotal: 1000 kB\n", encoding="utf-8")

    def test_unknown_action(self):
        with self.assertRaises(ActionError) as ctx:
            execute("rm -rf /", {}, paths=self.paths, is_root=True, root=self.root)
        self.assertEqual(ctx.exception.code, "unknown_action")

    def test_invalid_params_type(self):
        with self.assertRaises(ActionError) as ctx:
            execute("system.info", ["x"], paths=self.paths, root=self.root)
        self.assertEqual(ctx.exception.code, "invalid_params")

    def test_root_required_for_privileged_action(self):
        with self.assertRaises(ActionError) as ctx:
            execute("systemd.control", {"verb": "restart", "unit": "httpd"}, paths=self.paths, is_root=False, root=self.root)
        self.assertEqual(ctx.exception.code, "root_required")

    def test_system_info(self):
        data = execute(
            "system.info",
            {},
            paths=self.paths,
            root=self.root,
            is_root=False,
            which=lambda name: "/usr/bin/pkexec" if name == "pkexec" else None,
            run=FakeRun(),
        )
        self.assertEqual(data["distro"], "Fedora Linux 45")
        self.assertEqual(data["mem_total_kb"], 1000)
        self.assertTrue(data["systemd"])
        self.assertEqual(data["pkexec_path"], "/usr/bin/pkexec")
        self.assertIn("helper_installed", data)
        self.assertIsNone(data["firewalld"])

    def test_status_without_systemd(self):
        empty_root = Path(self._tmp.name) / "nosystemd"
        empty_root.mkdir()
        data = execute(
            "systemd.status",
            {"units": ["httpd", "nginx"]},
            paths=self.paths,
            root=empty_root,
            is_root=False,
            which=lambda name: "/usr/sbin/httpd" if name == "httpd" else None,
            run=FakeRun(),
        )
        self.assertFalse(data["systemd"])
        self.assertTrue(data["units"]["httpd"]["installed"])
        self.assertFalse(data["units"]["nginx"]["installed"])
        self.assertIsNone(data["units"]["httpd"]["active"])

    def test_status_parses_systemctl_output(self):
        output = (
            "Id=httpd.service\nLoadState=loaded\nActiveState=active\nSubState=running\nUnitFileState=enabled\n\n"
            "Id=nginx.service\nLoadState=not-found\nActiveState=inactive\nSubState=dead\nUnitFileState=\n\n"
            "Id=mariadb.service\nLoadState=loaded\nActiveState=failed\nSubState=failed\nUnitFileState=disabled\n"
        )
        run = FakeRun(results={("systemctl", "show", "httpd", "nginx", "mariadb", "--property=Id,LoadState,ActiveState,SubState,UnitFileState", "--no-pager"): CommandResult(0, output, "", 10)})
        data = execute(
            "systemd.status",
            {"units": ["httpd", "nginx", "mariadb"]},
            paths=self.paths,
            root=self.root,
            is_root=False,
            run=run,
        )
        self.assertTrue(data["systemd"])
        self.assertEqual(data["units"]["httpd"], {"installed": True, "active": "active", "enabled": "enabled", "load": "loaded"})
        self.assertEqual(data["units"]["nginx"], {"installed": False, "active": None, "enabled": None, "load": "not-found"})
        self.assertEqual(data["units"]["mariadb"]["active"], "failed")
        self.assertIn("--property=Id,LoadState,ActiveState,SubState,UnitFileState", run.calls[0])

    def test_status_rejects_unknown_unit_and_bad_list(self):
        for params in (
            {"units": ["sshd"]},
            {"units": []},
            {"units": "httpd"},
            {"units": ["httpd"] * 25},
            {},
        ):
            with self.assertRaises(ActionError):
                execute("systemd.status", params, paths=self.paths, root=self.root, run=FakeRun())

    def test_control_success_logs(self):
        run = FakeRun()
        data = execute(
            "systemd.control",
            {"verb": "restart", "unit": "httpd"},
            paths=self.paths,
            is_root=True,
            root=self.root,
            run=run,
            root_user="alice",
        )
        self.assertEqual(data["exit_code"], 0)
        self.assertEqual(run.calls, [["systemctl", "restart", "httpd"]])
        lines = self.paths.journal_system.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 1)
        entry = json.loads(lines[0])
        self.assertEqual(entry["action"], "systemd.control")
        self.assertEqual(entry["command"], "systemctl restart httpd")
        self.assertEqual(entry["user"], "alice")
        self.assertTrue(entry["privileged"])
        self.assertTrue(entry["ok"])

    def test_control_failure_logs_and_raises(self):
        run = FakeRun(default=CommandResult(1, "", "Unit httpd.service not found.", 12))
        with self.assertRaises(ActionError) as ctx:
            execute(
                "systemd.control",
                {"verb": "start", "unit": "httpd"},
                paths=self.paths,
                is_root=True,
                root=self.root,
                run=run,
            )
        self.assertEqual(ctx.exception.code, "command_failed")
        entry = json.loads(self.paths.journal_system.read_text(encoding="utf-8").strip())
        self.assertFalse(entry["ok"])
        self.assertEqual(entry["exit_code"], 1)
        self.assertIn("not found", entry["error"])

    def test_control_rejects_bad_verb_or_unit(self):
        for params in (
            {"verb": "rm", "unit": "httpd"},
            {"verb": "restart", "unit": "sshd"},
            {"verb": "restart", "unit": "httpd; rm -rf /"},
            {"verb": "restart"},
        ):
            with self.assertRaises(ActionError):
                execute("systemd.control", params, paths=self.paths, is_root=True, root=self.root, run=FakeRun())

    def test_control_requires_systemd(self):
        empty_root = Path(self._tmp.name) / "nosystemd2"
        empty_root.mkdir()
        with self.assertRaises(ActionError) as ctx:
            execute(
                "systemd.control",
                {"verb": "restart", "unit": "httpd"},
                paths=self.paths,
                is_root=True,
                root=empty_root,
                run=FakeRun(),
            )
        self.assertEqual(ctx.exception.code, "systemd_unavailable")

    def test_whitelist_matches_registry(self):
        for unit in UNIT_WHITELIST:
            self.assertIsInstance(unit, str)
        self.assertIn("systemd.control", ACTIONS)
        self.assertTrue(ACTIONS["systemd.control"].needs_root)
        self.assertFalse(ACTIONS["systemd.status"].needs_root)


class HelperCliTest(unittest.TestCase):
    def run_helper(self, argv, stdin_text=""):
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin_text)), redirect_stdout(out):
            code = helper_main(argv)
        return code, json.loads(out.getvalue().strip().splitlines()[-1])

    def test_usage(self):
        code, payload = self.run_helper([])
        self.assertEqual(code, 2)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "usage")

    def test_invalid_json(self):
        code, payload = self.run_helper(["system.info"], "{pas du json")
        self.assertEqual(code, 2)
        self.assertEqual(payload["error"]["code"], "invalid_json")

    def test_unknown_action(self):
        code, payload = self.run_helper(["inconnu"], "{}")
        self.assertEqual(code, 1)
        self.assertEqual(payload["error"]["code"], "unknown_action")

    def test_system_info_ok(self):
        code, payload = self.run_helper(["system.info"], '{"params": {}}')
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        self.assertIn("systemd", payload["data"])

    def test_privileged_action_refused_when_not_root(self):
        if __import__("os").geteuid() == 0:
            self.skipTest("test lancé en root")
        code, payload = self.run_helper(["systemd.control"], '{"params": {"verb": "restart", "unit": "httpd"}}')
        self.assertEqual(code, 1)
        self.assertEqual(payload["error"]["code"], "root_required")


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.paths = Paths.default(
            env={
                "HOME": str(base / "home"),
                "HOSTDECK_ETC_DIR": str(base / "etc"),
                "HOSTDECK_LOG_DIR": str(base / "log"),
                "HOSTDECK_STATE_DIR": str(base / "state"),
            }
        )
        self.helper = base / "hostdeck-helper"
        self.helper.write_text("#!/bin/sh\n", encoding="utf-8")
        self.base = base

    def test_unknown_action(self):
        runner = Runner(self.paths, helper=str(self.helper), pkexec="/bin/true")
        result = runner.call("nope")
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "unknown_action")

    def test_local_action_uses_executor(self):
        runner = Runner(self.paths, local_executor=lambda action, params, paths, is_root: {"echo": action, "params": params})
        result = runner.call("system.info", {"a": 1})
        self.assertTrue(result.ok)
        self.assertEqual(result.data, {"echo": "system.info", "params": {"a": 1}})

    def test_local_action_error(self):
        def boom(*_a, **_k):
            raise ActionError("invalid_params", "mauvais paramètres")

        runner = Runner(self.paths, local_executor=boom)
        result = runner.call("systemd.status", {})
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "invalid_params")
        self.assertEqual(result.message, "mauvais paramètres")

    def test_privileged_without_pkexec(self):
        runner = Runner(self.paths, helper=str(self.helper), which=lambda _n: None)
        result = runner.call("systemd.control", {"verb": "restart", "unit": "httpd"})
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "pkexec_missing")

    def test_privileged_without_helper(self):
        runner = Runner(self.paths, helper=str(self.base / "absent"), pkexec="/bin/true")
        result = runner.call("systemd.control", {"verb": "restart", "unit": "httpd"})
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "helper_missing")

    def _runner_with_response(self, ar, stdout="", stderr=""):
        def fake_run(argv, timeout=90, input_text=None):
            fake_run.argv = argv
            fake_run.input_text = input_text
            return CommandResult(ar, stdout, stderr, 25)

        runner = Runner(self.paths, helper=str(self.helper), pkexec="/bin/true", run=fake_run)
        return runner, fake_run

    def test_privileged_success(self):
        runner, fake = self._runner_with_response(0, '{"ok": true, "data": {"exit_code": 0}}\n')
        result = runner.call("systemd.control", {"verb": "restart", "unit": "httpd"})
        self.assertTrue(result.ok)
        self.assertEqual(result.data, {"exit_code": 0})
        self.assertEqual(fake.argv[0], "/bin/true")
        self.assertEqual(fake.argv[2], "systemd.control")
        self.assertEqual(json.loads(fake.input_text), {"params": {"verb": "restart", "unit": "httpd"}})

    def test_privileged_error_payload(self):
        runner, _ = self._runner_with_response(1, '{"ok": false, "error": {"code": "command_failed", "message": "échec"}}\n')
        result = runner.call("systemd.control", {"verb": "restart", "unit": "httpd"})
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "command_failed")
        self.assertEqual(result.message, "échec")

    def test_polkit_exit_codes(self):
        runner, _ = self._runner_with_response(126)
        result = runner.call("systemd.control", {"verb": "restart", "unit": "httpd"})
        self.assertEqual(result.code, "authorization_cancelled")
        runner, _ = self._runner_with_response(127)
        result = runner.call("systemd.control", {"verb": "restart", "unit": "httpd"})
        self.assertEqual(result.code, "authorization_denied")

    def test_invalid_response(self):
        runner, _ = self._runner_with_response(0, "pas du json", "bruit")
        result = runner.call("systemd.control", {"verb": "restart", "unit": "httpd"})
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "invalid_response")
        self.assertIn("bruit", result.message)


if __name__ == "__main__":
    unittest.main()
