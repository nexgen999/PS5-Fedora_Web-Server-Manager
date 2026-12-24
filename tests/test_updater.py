"""Tests de la mise à jour automatique et des lanceurs (icône, menu)."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hostdeck import updater  # noqa: E402


def make_tarball(path: Path, files: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name=f"PS5-Fedora_Web-Server-Manager-main/{name}")
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class UpdaterTests(unittest.TestCase):
    def test_install_root_contient_hostdeck(self):
        self.assertTrue((updater.install_root() / "hostdeck" / "__init__.py").is_file())

    def test_revision_fichier_prioritaire(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "REVISION").write_text("abc123\n", encoding="utf-8")
            self.assertEqual(updater.read_local_revision(root), "abc123")

    def test_revision_git_si_pas_de_fichier(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            result = subprocess.run(["git", "-C", tmp, "init", "-q"], check=False)
            if result.returncode != 0:
                self.skipTest("git indisponible")
            self.assertIsNone(updater.read_local_revision(root))
            rev = subprocess.run(["git", "-C", tmp, "rev-parse", "HEAD"], capture_output=True, text=True)
            if rev.returncode != 0:
                self.skipTest("dépôt sans commit")

    def test_revision_inconnue_sans_marqueur(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(updater.read_local_revision(Path(tmp)))

    def test_remote_revision_lit_le_sha(self):
        opener = lambda req, timeout=0: FakeResponse(b'{"sha": "deadbeef"}')  # noqa: E731
        self.assertEqual(updater.remote_revision(opener=opener), "deadbeef")

    def test_remote_revision_hors_ligne(self):
        def opener(req, timeout=0):
            raise OSError("hors ligne")

        self.assertIsNone(updater.remote_revision(opener=opener))

    def test_maj_disponible_si_sha_different(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "REVISION").write_text("old\n", encoding="utf-8")
            opener = lambda req, timeout=0: FakeResponse(b'{"sha": "new"}')  # noqa: E731
            self.assertEqual(updater.update_available(root, opener=opener), "new")

    def test_pas_de_maj_si_sha_identique(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "REVISION").write_text("same\n", encoding="utf-8")
            opener = lambda req, timeout=0: FakeResponse(b'{"sha": "same"}')  # noqa: E731
            self.assertIsNone(updater.update_available(root, opener=opener))

    def test_apply_update_remplace_les_fichiers_et_ecrit_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "install"
            (root / "hostdeck").mkdir(parents=True)
            (root / "hostdeck" / "__init__.py").write_text("old", encoding="utf-8")
            (root / "README.md").write_text("ancien", encoding="utf-8")
            archive = base / "src.tar.gz"
            make_tarball(
                archive,
                {
                    "hostdeck/__init__.py": b"new",
                    "hostdeck/new_module.py": b"x = 1\n",
                    "README.md": b"nouveau",
                },
            )
            payload = archive.read_bytes()
            opener = lambda req, timeout=0: FakeResponse(payload)  # noqa: E731
            self.assertTrue(updater.apply_update(root, "cafebabe", opener=opener))
            self.assertEqual((root / "hostdeck" / "__init__.py").read_text(encoding="utf-8"), "new")
            self.assertTrue((root / "hostdeck" / "new_module.py").is_file())
            self.assertEqual((root / "README.md").read_text(encoding="utf-8"), "nouveau")
            self.assertEqual(updater.read_local_revision(root), "cafebabe")

    def test_apply_update_refuse_archive_dangereuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "install"
            (root / "hostdeck").mkdir(parents=True)
            (root / "hostdeck" / "__init__.py").write_text("old", encoding="utf-8")
            archive = base / "bad.tar.gz"
            make_tarball(archive, {"../evasion.py": b"x", "hostdeck/__init__.py": b"new"})
            payload = archive.read_bytes()
            opener = lambda req, timeout=0: FakeResponse(payload)  # noqa: E731
            self.assertFalse(updater.apply_update(root, "sha", opener=opener))
            self.assertEqual((root / "hostdeck" / "__init__.py").read_text(encoding="utf-8"), "old")
            self.assertFalse((base / "evasion.py").exists())

    def test_apply_update_sans_dossier_hostdeck_refuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "install"
            (root / "hostdeck").mkdir(parents=True)
            (root / "hostdeck" / "__init__.py").write_text("old", encoding="utf-8")
            archive = base / "bad.tar.gz"
            make_tarball(archive, {"lisezmoi.txt": b"x"})
            payload = archive.read_bytes()
            opener = lambda req, timeout=0: FakeResponse(payload)  # noqa: E731
            self.assertFalse(updater.apply_update(root, "sha", opener=opener))

    def test_auto_update_ignore_si_no_update(self):
        with mock.patch.object(updater, "update_available") as avail:
            self.assertFalse(updater.auto_update(["x", "--no-update"]))
            avail.assert_not_called()

    def test_auto_update_ignore_si_deja_relance(self):
        with mock.patch.dict(os.environ, {updater.SKIP_ENV: "1"}):
            with mock.patch.object(updater, "update_available") as avail:
                self.assertFalse(updater.auto_update([]))
                avail.assert_not_called()

    def test_auto_update_relance_apres_maj(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "hostdeck").mkdir()
            (root / "hostdeck" / "__init__.py").write_text("x", encoding="utf-8")
            with mock.patch.object(updater, "install_root", return_value=root), \
                 mock.patch.object(updater, "update_available", return_value="sha123"), \
                 mock.patch.object(updater, "apply_update", return_value=True), \
                 mock.patch.object(updater, "relaunch") as relaunch:
                self.assertTrue(updater.auto_update(["--demo"]))
                relaunch.assert_called_once_with(["--demo"])

    def test_auto_update_sans_maj_ne_relance_pas(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "hostdeck").mkdir()
            (root / "hostdeck" / "__init__.py").write_text("x", encoding="utf-8")
            with mock.patch.object(updater, "install_root", return_value=root), \
                 mock.patch.object(updater, "update_available", return_value=None), \
                 mock.patch.object(updater, "relaunch") as relaunch:
                self.assertFalse(updater.auto_update([]))
                relaunch.assert_not_called()

    def test_relaunch_execv_avec_les_memes_arguments(self):
        with mock.patch("os.execv") as execv, mock.patch.dict(os.environ, {}, clear=False):
            updater.relaunch(["--demo"])
            execv.assert_called_once_with(sys.executable, [sys.executable, "-m", "hostdeck", "--demo"])
            self.assertEqual(os.environ.get(updater.SKIP_ENV), "1")


class LanceurEtIconeTests(unittest.TestCase):
    def test_desktop_propose_desinstaller(self):
        text = (ROOT / "data" / "org.nexgen999.HostDeck.desktop").read_text(encoding="utf-8")
        self.assertIn("Icon=org.nexgen999.HostDeck", text)
        self.assertIn("Actions=Uninstall;", text)
        self.assertIn("[Desktop Action Uninstall]", text)
        self.assertIn("Exec=hostdeck-uninstall", text)
        self.assertIn("Name=Désinstaller HostDeck", text)

    def test_icone_serveur_web(self):
        svg = (ROOT / "data" / "org.nexgen999.HostDeck.svg").read_text(encoding="utf-8")
        self.assertIn("<svg", svg)
        self.assertIn("Serveur web", svg)
        self.assertIn("Globe", svg)
        self.assertIn("ellipse", svg)

    def test_script_desinstallation_lance_uninstall(self):
        script = (ROOT / "bin" / "hostdeck-uninstall").read_text(encoding="utf-8")
        self.assertIn("tools/uninstall.sh", script)
        self.assertIn("dnf remove hostdeck", script)
        result = subprocess.run(["bash", "-n", str(ROOT / "bin" / "hostdeck-uninstall")], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_install_sh_cree_icone_menu_et_bureau(self):
        text = (ROOT / "tools" / "install.sh").read_text(encoding="utf-8")
        self.assertIn(".local/share/applications", text)
        self.assertIn("XDG_DESKTOP_DIR", text)
        self.assertIn("hostdeck-uninstall", text)
        self.assertIn("bin/hostdeck-uninstall", text)

    def test_uninstall_sh_retire_icone_et_raccourci(self):
        text = (ROOT / "tools" / "uninstall.sh").read_text(encoding="utf-8")
        self.assertIn(".local/share/applications/org.nexgen999.HostDeck.desktop", text)
        self.assertIn("Desktop}/org.nexgen999.HostDeck.desktop", text)

    def test_meson_installe_desinstalleur(self):
        text = (ROOT / "meson.build").read_text(encoding="utf-8")
        self.assertIn("'bin/hostdeck-uninstall'", text)
        self.assertIn("'tools/uninstall.sh'", text)

    def test_spec_installe_desinstalleur(self):
        text = (ROOT / "rpm" / "hostdeck.spec").read_text(encoding="utf-8")
        self.assertIn("%{_bindir}/hostdeck-uninstall", text)
        self.assertIn("%{_datadir}/hostdeck/uninstall.sh", text)

    def test_option_no_update_dans_cli(self):
        text = (ROOT / "hostdeck" / "__main__.py").read_text(encoding="utf-8")
        self.assertIn('"--no-update"', text)
        self.assertIn("auto_update(", text)


if __name__ == "__main__":
    unittest.main()
