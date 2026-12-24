import tempfile
import unittest
from pathlib import Path

from hostdeck.core.paths import Paths
from hostdeck.engine.dashboard import SERVICE_DEFS, collect_dashboard
from hostdeck.engine.journal import Journal, JournalEntry
from hostdeck.engine.runner import Result


class FakeRunner:
    def __init__(self, info=None, status=None, info_ok=True, status_ok=True):
        self._info = info or {}
        self._status = status or {}
        self._info_ok = info_ok
        self._status_ok = status_ok
        self.calls = []

    def call(self, action, params=None, **_kwargs):
        self.calls.append((action, params))
        if action == "system.info":
            return Result(self._info_ok, self._info if self._info_ok else {})
        if action == "systemd.status":
            return Result(self._status_ok, self._status if self._status_ok else {})
        return Result(False, code="unknown_action")


class DashboardTest(unittest.TestCase):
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

    def test_only_installed_or_active_services_are_listed(self):
        units = {
            "httpd": {"installed": True, "active": "active", "enabled": "enabled"},
            "nginx": {"installed": False, "active": None, "enabled": None},
            "mariadb": {"installed": True, "active": "failed", "enabled": "disabled"},
        }
        runner = FakeRunner(
            info={"distro": "Fedora Linux 45"},
            status={"systemd": True, "units": units},
        )
        data = collect_dashboard(self.paths, runner)
        labels = [service["label"] for service in data["services"]]
        self.assertEqual(labels, ["Apache (httpd)", "MariaDB"])
        self.assertEqual(data["warnings"], [])
        self.assertEqual(data["system"]["distro"], "Fedora Linux 45")
        self.assertTrue(data["systemd"])
        status_call = runner.calls[1]
        self.assertEqual(status_call[0], "systemd.status")
        self.assertEqual(status_call[1]["units"], [item["unit"] for item in SERVICE_DEFS])

    def test_no_systemd_keeps_installed_binaries(self):
        units = {"postfix": {"installed": True, "active": None, "enabled": None}}
        runner = FakeRunner(info={"distro": ""}, status={"systemd": False, "units": units})
        data = collect_dashboard(self.paths, runner)
        self.assertFalse(data["systemd"])
        self.assertEqual([s["id"] for s in data["services"]], ["postfix"])
        self.assertIsNone(data["services"][0]["active"])

    def test_failures_become_warnings(self):
        runner = FakeRunner(info_ok=False, status_ok=False)
        data = collect_dashboard(self.paths, runner)
        self.assertIn("system_info_failed", data["warnings"])
        self.assertIn("systemd_status_failed", data["warnings"])
        self.assertEqual(data["services"], [])
        self.assertEqual(data["system"], {})

    def test_recent_entries_and_warning_merge(self):
        journal = Journal(self.paths, user="alice")
        journal.append(JournalEntry(action="system.info", ok=True, command="lecture"))
        self.paths.log.mkdir(parents=True, exist_ok=True)
        self.paths.journal_system.mkdir()
        runner = FakeRunner(info={}, status={"systemd": False, "units": {}})
        data = collect_dashboard(self.paths, runner, journal)
        self.assertEqual(len(data["entries"]), 1)
        self.assertIn("system_log_unreadable", data["warnings"])


if __name__ == "__main__":
    unittest.main()
