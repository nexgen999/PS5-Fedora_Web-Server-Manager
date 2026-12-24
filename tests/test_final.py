"""Étape 11 : finitions (journal .txt et rotation), scripts, .spec RPM, README."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hostdeck.core.paths import Paths
from hostdeck.engine.journal import (
    MAX_JOURNAL_BYTES,
    ROTATE_KEEP,
    Journal,
    JournalEntry,
    action_scope,
    entry_to_text,
    format_size,
    rotate_journal,
)

ROOT = Path(__file__).resolve().parents[1]


class JournalFinalTest(unittest.TestCase):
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

    def test_action_scope(self):
        self.assertEqual(action_scope("mail.account.create"), "mail")
        self.assertEqual(action_scope("systemd.control"), "systemd")
        self.assertEqual(action_scope("php85.install"), "php85")
        self.assertEqual(action_scope("site.test"), "site")
        self.assertEqual(action_scope(""), "autre")

    def test_format_size(self):
        self.assertEqual(format_size(512), "512 o")
        self.assertEqual(format_size(2048), "2.0 Ko")
        self.assertEqual(format_size(3 * 1024 * 1024), "3.00 Mo")
        self.assertEqual(format_size(None), "—")

    def test_entry_to_text(self):
        entry = JournalEntry(
            ts="2026-12-24T00:52:07+01:00",
            user="nexgen",
            action="systemd.control",
            command="systemctl restart httpd",
            exit_code=0,
            duration_ms=1420,
            ok=True,
            privileged=True,
        )
        line = entry_to_text(entry)
        self.assertIn("OK", line)
        self.assertIn("systemd.control", line)
        self.assertIn("scope=systemd", line)
        self.assertIn("root", line)
        self.assertIn("1420ms", line)
        self.assertTrue(line.endswith("systemctl restart httpd"))
        failed = JournalEntry(
            ts="2026-12-24T00:39:55+01:00",
            user="nexgen",
            action="mail.dns.verify",
            command="dig +short MX example.org",
            exit_code=1,
            ok=False,
            error="ligne 1\nligne 2",
        )
        text = entry_to_text(failed)
        self.assertIn("ECHEC", text)
        self.assertIn("erreur: ligne 1 ligne 2", text)

    def test_export_text_timestamped(self):
        self.journal.append(JournalEntry(action="db.create", ok=True, command="CREATE DATABASE"))
        self.journal.append(JournalEntry(action="mail.account.create", ok=False, command="postmap"), privileged=True)
        target = self.journal.export_text()
        self.assertEqual(target.suffix, ".txt")
        self.assertTrue(target.name.startswith("journal-"))
        self.assertEqual(target.parent, self.paths.exports_dir)
        content = target.read_text(encoding="utf-8")
        self.assertIn("# HostDeck — journal des commandes", content)
        self.assertIn("# 2 entrées", content)
        # Le plus ancien d'abord.
        self.assertLess(content.index("db.create"), content.index("mail.account.create"))
        self.assertGreater(target.stat().st_size, 40)

    def test_export_text_filtered(self):
        keep = JournalEntry(action="ftp.install", ok=True, command="dnf install -y vsftpd")
        self.journal.append(JournalEntry(action="db.install", ok=True, command="dnf install -y mariadb"))
        self.journal.append(keep)
        target = self.journal.export_text([keep])
        content = target.read_text(encoding="utf-8")
        self.assertIn("ftp.install", content)
        self.assertNotIn("db.install", content)
        self.assertIn("# 1 entrées", content)

    def test_rotation(self):
        self.assertTrue(0 < MAX_JOURNAL_BYTES and ROTATE_KEEP >= 1)
        log_dir = self.paths.log
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / "commands.jsonl"
        path.write_text("x" * (MAX_JOURNAL_BYTES + 10), encoding="utf-8")
        rotated = rotate_journal(path)
        self.assertIn(path, rotated)
        self.assertFalse(path.exists())
        self.assertTrue((log_dir / "commands.jsonl.1").exists())
        # Second dépassement : .1 devient .2, le nouveau reste en .1.
        path.write_text("y" * (MAX_JOURNAL_BYTES + 10), encoding="utf-8")
        rotate_journal(path)
        self.assertTrue((log_dir / "commands.jsonl.1").exists())
        self.assertTrue((log_dir / "commands.jsonl.2").exists())
        self.assertEqual((log_dir / "commands.jsonl.2").read_text(encoding="utf-8")[0], "x")

    def test_rotation_keeps_limit(self):
        log_dir = self.paths.log
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / "commands.jsonl"
        for index in range(ROTATE_KEEP + 2):
            path.write_text("z" * (MAX_JOURNAL_BYTES + 1), encoding="utf-8")
            rotate_journal(path)
        files = sorted(p.name for p in log_dir.iterdir())
        self.assertIn("commands.jsonl.1", files)
        self.assertIn(f"commands.jsonl.{ROTATE_KEEP}", files)
        self.assertNotIn(f"commands.jsonl.{ROTATE_KEEP + 1}", files)

    def test_append_rotates_automatically(self):
        self.paths.log.mkdir(parents=True, exist_ok=True)
        self.paths.journal_system.write_text("x" * (MAX_JOURNAL_BYTES + 1), encoding="utf-8")
        self.journal.append(JournalEntry(action="systemd.control", ok=True, command="systemctl start httpd"), privileged=True)
        self.assertTrue((self.paths.log / "commands.jsonl.1").exists())
        self.assertLess(self.paths.journal_system.stat().st_size, 1024)

    def test_rotate_small_file_untouched(self):
        self.journal.append(JournalEntry(action="system.info", ok=True))
        self.assertEqual(rotate_journal(self.paths.journal_user), [])
        self.assertFalse((self.paths.state / "commands.jsonl.1").exists())


class ScriptsTest(unittest.TestCase):
    def test_shell_syntax(self):
        if shutil.which("bash") is None:
            self.skipTest("bash absent")
        for script in ("tools/install.sh", "tools/uninstall.sh", "tools/screenshots.sh"):
            result = subprocess.run(["bash", "-n", str(ROOT / script)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, f"{script}: {result.stderr}")

    def test_screenshots_covers_all_pages(self):
        text = (ROOT / "tools/screenshots.sh").read_text(encoding="utf-8")
        for page in (
            "dashboard",
            "sites",
            "server",
            "php",
            "databases",
            "access",
            "webapps",
            "containers",
            "ftp",
            "mail",
            "journal",
            "settings",
        ):
            self.assertIn(f"--page {page}", text, page)
        self.assertIn("GTK4/libadwaita (PyGObject) est absent", text)
        self.assertIn("liste_attendue", text)
        self.assertIn("exit 2", text)
        self.assertNotIn("--1160", text)

    def test_install_script(self):
        text = (ROOT / "tools/install.sh").read_text(encoding="utf-8")
        self.assertIn("/etc/os-release", text)
        self.assertIn('"fedora"', text)
        self.assertIn("dnf install -y", text)
        self.assertIn("python3-gobject gtk4 libadwaita polkit", text)
        self.assertIn("chmod 755 bin/hostdeck bin/hostdeck-helper", text)
        self.assertIn("msgfmt", text)
        self.assertIn("exec ./bin/hostdeck", text)

    def test_uninstall_script(self):
        text = (ROOT / "tools/uninstall.sh").read_text(encoding="utf-8")
        self.assertIn("rpm -q hostdeck", text)
        self.assertIn("dnf remove -y hostdeck", text)
        self.assertIn("--purge", text)
        self.assertIn("/etc/hostdeck", text)
        self.assertIn("org.nexgen999.HostDeck.policy", text)


class RpmSpecTest(unittest.TestCase):
    SPEC = ROOT / "rpm" / "hostdeck.spec"

    def setUp(self):
        self.text = self.SPEC.read_text(encoding="utf-8")

    def test_identification(self):
        self.assertRegex(self.text, r"(?m)^Name:\s+%\{project\}$")
        self.assertRegex(self.text, r"(?m)^%global project\s+hostdeck$")
        self.assertRegex(self.text, r"(?m)^Version:\s+0\.1\.0$")
        self.assertRegex(self.text, r"(?m)^License:\s+MIT$")
        self.assertRegex(self.text, r"(?m)^BuildArch:\s+noarch$")
        self.assertRegex(self.text, r"(?m)^%global github\s+nexgen999/PS5-Fedora_Web-Server-Manager$")
        self.assertRegex(self.text, r"(?m)^URL:\s+https://github\.com/%\{github\}$")

    def test_base_requires(self):
        for pkg in ("python3", "python3-gobject", "gtk4", "libadwaita", "polkit", "systemd"):
            self.assertRegex(self.text, rf"(?m)^Requires:\s+{pkg}$")

    def test_requires_for_every_action_family(self):
        for pkg in (
            "httpd",
            "nginx",
            "mod_ssl",
            "firewalld",
            "php-cli",
            "php-fpm",
            "php-mbstring",
            "openssl",
            "mariadb",
            "mariadb-server",
            "curl",
            "certbot",
            "python3-certbot-nginx",
            "tar",
            "gzip",
            "unzip",
            "podman",
            "slirp4netns",
            "fuse-overlayfs",
            "vsftpd",
            "openssh-server",
            "postfix",
            "dovecot",
            "opendkim",
            "bind-utils",
            "iproute",
        ):
            self.assertRegex(self.text, rf"(?m)^Requires:\s+{pkg}$")

    def test_sections_and_files(self):
        for section in ("%prep", "%build", "%install", "%check", "%files", "%post", "%postun", "%preun", "%changelog"):
            self.assertRegex(self.text, rf"(?m)^{section}$")
        for entry in (
            "%{_bindir}/hostdeck",
            "%{_libexecdir}/hostdeck/hostdeck-helper",
            "%{python3_sitelib}/hostdeck",
            "polkit-1/actions/%{appid}.policy",
            "%{appid}.desktop",
            "%{appid}.appdata.xml",
            "%{appid}.png",
            "%{_datadir}/hostdeck/po/fr.po",
            "%{_datadir}/hostdeck/po/en.po",
            "%doc README.md",
            "%license LICENSE",
        ):
            self.assertIn(entry, self.text, entry)
        self.assertIn("rpmbuild -ba rpm/hostdeck.spec", self.text)
        self.assertLess(self.text.index("%files"), self.text.index("%post"))
        self.assertLess(self.text.index("%preun"), self.text.index("%changelog"))

    def test_scriptlets_are_safe(self):
        post = self.text[self.text.index("%post\n") : self.text.index("%postun")]
        self.assertIn("update-desktop-database", post)
        self.assertIn("|| :", post)
        preun = self.text[self.text.index("%preun\n") : self.text.index("%changelog")]
        self.assertIn("__pycache__", preun)
        self.assertIn("|| :", preun)
        self.assertNotIn("kill", post + preun)


class PackagingDocsTest(unittest.TestCase):
    def test_metadata(self):
        appdata = (ROOT / "data/org.nexgen999.HostDeck.appdata.xml").read_text(encoding="utf-8")
        self.assertIn('version="0.1.0"', appdata)
        self.assertIn("<project_license>MIT</project_license>", appdata)
        desktop = (ROOT / "data/org.nexgen999.HostDeck.desktop").read_text(encoding="utf-8")
        self.assertIn("Exec=hostdeck", desktop)
        policy = (ROOT / "data/org.nexgen999.HostDeck.policy").read_text(encoding="utf-8")
        self.assertIn("org.nexgen999.HostDeck.helper", policy)

    def test_readme_final(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("bash tools/install.sh", text)
        self.assertIn("doc/installation.md", text)
        self.assertIn("doc/fonctionnement.md", text)
        self.assertIn("doc/depannage.md", text)
        self.assertIn("étape 12", text)
        self.assertIn("data/org.nexgen999.HostDeck.png", text)
        self.assertIn("dashboardicons.com", text)
        self.assertIn("CHANGELOG.md", text)
        self.assertIn("tools/uninstall.sh", text)
        self.assertIn("rpm/hostdeck.spec", text)
        self.assertIn("Désinstaller HostDeck", text)
        self.assertIn("étapes 0 à 11 livrées", text)
        for trouble in ("port 80", "SELinux", "IP résidentielle", "Remi"):
            self.assertIn(trouble, (ROOT / "doc" / "depannage.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
