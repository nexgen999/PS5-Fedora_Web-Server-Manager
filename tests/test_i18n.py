import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from hostdeck import i18n
from hostdeck.core.paths import Paths
from hostdeck.core.preferences import Preferences
from hostdeck.engine import system as system_mod
from hostdeck.engine.journal import Journal, JournalEntry, sanitize_params

ROOT = Path(__file__).resolve().parents[1]


def _msgids_from_source():
    pattern = re.compile(r'(?<![A-Za-z0-9_])(?:_|N_)\(\s*"((?:[^"\\]|\\.)*)"\s*\)')
    found = set()
    for path in (ROOT / "hostdeck").rglob("*.py"):
        for match in pattern.finditer(path.read_text(encoding="utf-8")):
            found.add(match.group(1))
    return found


def _placeholders(text):
    return sorted(re.findall(r"\{[a-z_]+\}", text))


class I18nTest(unittest.TestCase):
    def tearDown(self):
        i18n.install("fr")

    def test_normalize(self):
        self.assertEqual(i18n.normalize_language("en_US.UTF-8"), "en")
        self.assertEqual(i18n.normalize_language("fr_FR.UTF-8"), "fr")
        self.assertEqual(i18n.normalize_language("de_DE.UTF-8"), "fr")
        self.assertEqual(i18n.normalize_language(None), "fr")

    def test_system_language(self):
        self.assertEqual(i18n.system_language({"LANG": "en_US.UTF-8"}), "en")
        self.assertEqual(i18n.system_language({"LC_ALL": "fr_FR.UTF-8", "LANG": "en_US.UTF-8"}), "fr")
        self.assertEqual(i18n.system_language({}), "fr")

    def test_translate_en_and_fr(self):
        self.assertEqual(i18n.install("en"), "en")
        self.assertEqual(i18n._("Tableau de bord"), "Dashboard")
        self.assertEqual(i18n._("Réglages"), "Settings")
        self.assertEqual(i18n.install("fr"), "fr")
        self.assertEqual(i18n._("Tableau de bord"), "Tableau de bord")

    def test_translations_complete(self):
        from tools.compile_mo import parse_po

        sources = _msgids_from_source()
        # Chaînes traduites via une variable (textes d'avertissement du tableau de bord).
        extra = {
            "Impossible de lire les informations système.",
            "Impossible de lire l'état des services.",
            "Le journal système n'est pas lisible (droits insuffisants).",
            "Impossible de lire l'état du pare-feu.",
            "Le dossier des sauvegardes n'est pas lisible.",
            "systemd est indisponible : les actions sur les services sont désactivées.",
            "httpd et nginx sont actifs en même temps : arrête l'un des deux serveurs.",
        }
        expected = sources | extra
        for lang in ("fr", "en"):
            po = parse_po(ROOT / "po" / f"{lang}.po")
            po.pop("", None)
            self.assertEqual(set(po.keys()), expected, f"msgids différents dans {lang}.po")
            for key, value in po.items():
                self.assertTrue(value.strip(), f"msgstr vide pour {key!r} dans {lang}.po")
                self.assertEqual(_placeholders(key), _placeholders(value), f"placeholders différents: {key!r}")
            # Les traductions sont lues depuis po/<lang>.po (texte), sans .mo versionné.
            i18n.install(lang)
            self.assertEqual(i18n._("Tableau de bord"), "Dashboard" if lang == "en" else "Tableau de bord")
            source = i18n.po_file(lang)
            self.assertIsNotNone(source, f"po/{lang}.po introuvable")
            from hostdeck.po import build_mo

            self.assertEqual(build_mo(parse_po(source))[:4], b"\xde\x12\x04\x95")


class PathsPreferencesTest(unittest.TestCase):
    def test_defaults(self):
        paths = Paths.default(env={"HOME": "/home/alice"}, home="/home/alice")
        self.assertEqual(str(paths.etc), "/etc/hostdeck")
        self.assertEqual(str(paths.log), "/var/log/hostdeck")
        self.assertEqual(str(paths.journal_system), "/var/log/hostdeck/commands.jsonl")
        self.assertEqual(str(paths.journal_user), "/home/alice/.local/state/hostdeck/commands.jsonl")
        self.assertEqual(str(paths.preferences_file), "/home/alice/.config/hostdeck/preferences.ini")
        self.assertEqual(str(paths.backups_dir), "/etc/hostdeck/backups")

    def test_env_overrides(self):
        paths = Paths.default(
            env={
                "HOME": "/home/alice",
                "HOSTDECK_ETC_DIR": "/tmp/e",
                "HOSTDECK_LOG_DIR": "/tmp/l",
                "HOSTDECK_STATE_DIR": "/tmp/s",
                "HOSTDECK_CONFIG_DIR": "/tmp/c",
            }
        )
        self.assertEqual(str(paths.journal_system), "/tmp/l/commands.jsonl")
        self.assertEqual(str(paths.exports_dir), "/tmp/s/exports")
        self.assertEqual(str(paths.preferences_file), "/tmp/c/preferences.ini")

    def test_preferences_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths.default(env={"HOME": tmp}, home=tmp)
            prefs = Preferences(language="en", last_page="journal", width=1000, height=650)
            prefs.save(paths)
            loaded = Preferences.load(paths)
            self.assertEqual(loaded, prefs)

    def test_preferences_invalid_values_are_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths.default(env={"HOME": tmp}, home=tmp)
            paths.config.mkdir(parents=True, exist_ok=True)
            paths.preferences_file.write_text("[ui]\nlanguage=de\nwidth=10\nheight=abc\n", encoding="utf-8")
            loaded = Preferences.load(paths)
            self.assertEqual(loaded.language, "auto")
            self.assertEqual(loaded.last_page, "dashboard")
            self.assertEqual(loaded.width, 800)
            self.assertEqual(loaded.height, 760)

    def test_preferences_corrupt_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths.default(env={"HOME": tmp}, home=tmp)
            paths.config.mkdir(parents=True, exist_ok=True)
            paths.preferences_file.write_text("pas un ini", encoding="utf-8")
            loaded = Preferences.load(paths)
            self.assertEqual(loaded.language, "auto")


class JournalTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        home = Path(self._tmp.name) / "home"
        self.paths = Paths.default(
            env={
                "HOME": str(home),
                "HOSTDECK_ETC_DIR": str(Path(self._tmp.name) / "etc"),
                "HOSTDECK_LOG_DIR": str(Path(self._tmp.name) / "log"),
                "HOSTDECK_STATE_DIR": str(Path(self._tmp.name) / "state"),
            }
        )
        self.journal = Journal(self.paths, user="alice")

    def test_append_user_and_privileged(self):
        self.journal.append(JournalEntry(action="system.info", ok=True, command="lecture"), privileged=False)
        self.journal.append(
            JournalEntry(action="systemd.control", ok=True, command="systemctl restart httpd", exit_code=0),
            privileged=True,
        )
        self.assertTrue(self.paths.journal_system.is_file())
        self.assertTrue(self.paths.journal_user.is_file())
        entries = self.journal.read()
        self.assertEqual(len(entries), 2)
        self.journal.read()
        self.assertEqual(self.journal.warnings, [])

    def test_sanitize_secrets(self):
        clean = sanitize_params({"user": "bob", "password": "secret", "nested": {"api_token": "abc", "db": "ok"}})
        self.assertEqual(clean["password"], "***")
        self.assertEqual(clean["nested"]["api_token"], "***")
        self.assertEqual(clean["nested"]["db"], "ok")
        self.assertEqual(clean["user"], "bob")
        entry = JournalEntry(action="db.create", params={"password": "hunter2"})
        line = self.paths.state / "x"
        self.journal.append(entry)
        content = self.paths.journal_user.read_text(encoding="utf-8")
        self.assertNotIn("hunter2", content)

    def test_read_ignores_bad_lines_and_sorts(self):
        self.paths.state.mkdir(parents=True, exist_ok=True)
        self.paths.journal_user.write_text(
            '{"ts": "2026-12-24T00:00:01+00:00", "action": "system.info", "ok": true}\n'
            "not json\n"
            '{"ts": "pas une date"}\n'
            '{"ts": "2026-12-24T00:00:05+00:00", "action": "systemd.status", "ok": false}\n',
            encoding="utf-8",
        )
        entries = self.journal.read()
        self.assertEqual([e.action for e in entries], ["systemd.status", "system.info"])
        self.assertFalse(entries[0].ok)

    def test_unreadable_system_log_warns(self):
        # Un dossier au chemin du journal système provoque une erreur de lecture.
        self.paths.log.mkdir(parents=True, exist_ok=True)
        self.paths.journal_system.mkdir()
        self.journal.read()
        self.assertIn("system_log_unreadable", self.journal.warnings)

    def test_export(self):
        self.journal.append(JournalEntry(action="system.info", ok=True, command="lecture"))
        target = self.journal.export()
        self.assertTrue(target.is_file())
        import json

        payload = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(payload["application"], "HostDeck")
        self.assertEqual(len(payload["entries"]), 1)


class SystemInfoTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "etc").mkdir()
        (self.root / "proc").mkdir()
        (self.root / "sys/fs/selinux").mkdir(parents=True)
        (self.root / "run/systemd/system").mkdir(parents=True)

    def test_read_system_info(self):
        (self.root / "etc/os-release").write_text(
            'NAME=Fedora\nPRETTY_NAME="Fedora Linux 45 (Workstation Edition)"\nID=fedora\nVERSION_ID=45\n',
            encoding="utf-8",
        )
        (self.root / "proc/meminfo").write_text("MemTotal:       14336 kB\nMemAvailable:    8192 kB\n", encoding="utf-8")
        (self.root / "sys/fs/selinux/enforce").write_text("1\n", encoding="utf-8")
        info = system_mod.read_system_info(self.root)
        self.assertEqual(info["distro"], "Fedora Linux 45 (Workstation Edition)")
        self.assertEqual(info["mem_total_kb"], 14336)
        self.assertEqual(info["mem_available_kb"], 8192)
        self.assertEqual(info["selinux"], "enforcing")
        self.assertTrue(info["systemd"])
        self.assertTrue(info["arch"])
        self.assertTrue(info["hostname"])

    def test_missing_files(self):
        empty = Path(self._tmp.name) / "empty"
        empty.mkdir()
        self.assertEqual(system_mod.read_os_release(empty), {})
        self.assertEqual(system_mod.read_meminfo(empty), {})
        self.assertIsNone(system_mod.selinux_state(empty))
        self.assertFalse(system_mod.systemd_running(empty))

    def test_selinux_permissive(self):
        (self.root / "sys/fs/selinux/enforce").write_text("0\n", encoding="utf-8")
        self.assertEqual(system_mod.selinux_state(self.root), "permissive")

    def test_detect_firewalld(self):
        class R:
            def __init__(self, rc, out):
                self.returncode = rc
                self.stdout = out

        self.assertIsNone(system_mod.detect_firewalld(which=lambda _n: None))
        self.assertTrue(system_mod.detect_firewalld(which=lambda _n: "/usr/bin/firewall-cmd", run=lambda _a: R(0, "running\n")))
        self.assertFalse(system_mod.detect_firewalld(which=lambda _n: "/usr/bin/firewall-cmd", run=lambda _a: R(252, "not running\n")))


if __name__ == "__main__":
    unittest.main()
