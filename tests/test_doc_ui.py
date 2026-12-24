"""Étape 12 : documentation, icônes dashboardicons et journal des modifications."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hostdeck.ui import changelog, icons  # noqa: E402

DOC_PAGES = (
    "README.md",
    "installation.md",
    "fonctionnement.md",
    "serveur-web.md",
    "sites.md",
    "php.md",
    "bases-de-donnees.md",
    "acces-domaines.md",
    "applications-web.md",
    "conteneurs.md",
    "ftp-sftp.md",
    "messagerie.md",
    "journal.md",
    "depannage.md",
    "AVANCEMENT.md",
)

SERVICES = (
    "apache", "nginx", "php", "mariadb", "wordpress", "h5ai",
    "podman", "docker", "postfix", "dovecot", "filezilla", "lets-encrypt",
)


class DocumentationTests(unittest.TestCase):
    def test_pages_doc_presentes_et_non_vides(self):
        for name in DOC_PAGES:
            path = ROOT / "doc" / name
            self.assertTrue(path.is_file(), name)
            self.assertGreater(len(path.read_text(encoding="utf-8")), 400, name)

    def test_index_doc_lie_chaque_service(self):
        index = (ROOT / "doc" / "README.md").read_text(encoding="utf-8")
        for name in DOC_PAGES:
            if name in ("README.md", "AVANCEMENT.md"):
                continue
            self.assertIn(f"({name})", index, name)

    def test_readme_essentiel_et_renvois_doc(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("bash tools/install.sh", text)
        self.assertNotIn("tools/install.sh ;", text)
        self.assertIn("doc/installation.md", text)
        self.assertIn("doc/AVANCEMENT.md", text)
        self.assertIn("CHANGELOG.md", text)
        self.assertIn("synology-webstation", text)
        self.assertLess(len(text.splitlines()), 200)

    def test_commande_une_ligne_avec_bash(self):
        text = (ROOT / "doc" / "installation.md").read_text(encoding="utf-8")
        self.assertIn("bash tools/install.sh", text)
        self.assertIn("git clone https://github.com/nexgen999/PS5-Fedora_Web-Server-Manager.git", text)
        self.assertIn("uninstall.sh --yes --purge", text)


class IconesTests(unittest.TestCase):
    def test_icone_projet_png_synology(self):
        png = ROOT / "data" / "org.nexgen999.HostDeck.png"
        self.assertTrue(png.is_file())
        self.assertEqual(png.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(icons.app_icon_path(), png)

    def test_icones_services_svg(self):
        for name in SERVICES:
            path = ROOT / "data" / "icons" / "services" / f"{name}.svg"
            self.assertTrue(path.is_file(), name)
            self.assertIn("<svg", path.read_text(encoding="utf-8")[:400], name)

    def test_service_icon_path_connu_et_inconnu(self):
        self.assertEqual(icons.service_icon_path("apache").name, "apache.svg")
        self.assertIsNone(icons.service_icon_path("inexistant"))
        self.assertIsNone(icons.service_icon_path(""))

    def test_icones_referencees_par_la_documentation(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("data/icons/services/apache.svg", text)
        self.assertIn("data/org.nexgen999.HostDeck.png", text)

    def test_barre_laterale_utilise_les_icones_de_service(self):
        text = (ROOT / "hostdeck" / "ui" / "window.py").read_text(encoding="utf-8")
        self.assertIn("service_icon_path(SERVICE_ICONS.get(page_id", text)
        self.assertIn("app_icon_path()", text)
        for key in ('"server": "apache"', '"php": "php"', '"databases": "mariadb"',
                    '"access": "lets-encrypt"', '"webapps": "wordpress"',
                    '"containers": "podman"', '"ftp": "filezilla"', '"mail": "postfix"'):
            self.assertIn(key, text)


class ChangelogTests(unittest.TestCase):
    def test_changelog_present_et_lisible(self):
        path = changelog.changelog_path()
        self.assertIsNotNone(path)
        self.assertEqual(path.name, "CHANGELOG.md")
        content = changelog.read_changelog()
        self.assertIn("Étape 12", content)
        self.assertIn("Étape 11", content)
        self.assertIn("Version 0.1.0", content)

    def test_changelog_variable_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            custom = Path(tmp) / "NOTES.md"
            custom.write_text("Contenu de test", encoding="utf-8")
            with mock.patch.dict(os.environ, {"HOSTDECK_CHANGELOG": str(custom)}):
                self.assertEqual(changelog.changelog_path(), custom)
                self.assertEqual(changelog.read_changelog(), "Contenu de test")

    def test_changelog_absent_message_traduit(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"HOSTDECK_CHANGELOG": str(Path(tmp) / "absent.md")}), \
                 mock.patch.object(changelog, "_SOURCE_ROOT", Path(tmp)):
                self.assertEqual(changelog.changelog_path(), None)
                self.assertEqual(changelog.read_changelog(), "Aucun journal des modifications trouvé.")

    def test_menu_et_action_changelog(self):
        window = (ROOT / "hostdeck" / "ui" / "window.py").read_text(encoding="utf-8")
        self.assertIn('"Journal des modifications", "app.changelog"', window)
        app = (ROOT / "hostdeck" / "ui" / "application.py").read_text(encoding="utf-8")
        self.assertIn('Gio.SimpleAction.new("changelog"', app)
        self.assertIn("create_changelog_window", app)

    def test_titre_changelog_sans_nouvelle_chaine_po(self):
        text = (ROOT / "hostdeck" / "ui" / "changelog.py").read_text(encoding="utf-8")
        self.assertIn("Journal des modifications", text)
        self.assertNotIn("_(", text)


class AvancementTests(unittest.TestCase):
    def test_fichier_avancement_complet(self):
        text = (ROOT / "doc" / "AVANCEMENT.md").read_text(encoding="utf-8")
        self.assertIn("## Résumé", text)
        self.assertIn("Étape 12", text)
        self.assertIn("À vérifier sur une vraie Fedora", text)
        self.assertIn("- [x] Étape 11", text)

    def test_changelog_documente_etape_12(self):
        text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        for item in ("Synology", "dashboardicons", "Désinstaller", "Mise à jour automatique",
                     "Journal des modifications", "doc/"):
            self.assertIn(item, text)


if __name__ == "__main__":
    unittest.main()
