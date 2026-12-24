"""Réglages : langue, emplacements des fichiers, à propos."""

from __future__ import annotations

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gio, Gtk  # noqa: E402

from hostdeck import PROJECT_URL, __version__  # noqa: E402
from hostdeck.core.paths import SITES_DEFAULT_ROOT  # noqa: E402
from hostdeck.i18n import _  # noqa: E402
from hostdeck.ui.widgets import make_info_row  # noqa: E402

LANGUAGE_CODES = ("auto", "fr", "en")


class SettingsPage(Adw.PreferencesPage):
    def __init__(self, window) -> None:
        super().__init__()
        self._window = window
        self._ready = False

        # -- langue --------------------------------------------------------
        language_group = Adw.PreferencesGroup(
            title=_("Langue"),
            description=_("Le changement de langue s'applique tout de suite à toute l'interface."),
        )
        language_row = Adw.ActionRow(title=_("Langue de l'interface"))
        self._language_dropdown = Gtk.DropDown.new_from_strings(
            [_("Automatique (langue du système)"), "Français", "English"]
        )
        self._language_dropdown.set_valign(Gtk.Align.CENTER)
        current = window.app.prefs.language
        self._language_dropdown.set_selected(LANGUAGE_CODES.index(current) if current in LANGUAGE_CODES else 0)
        self._language_dropdown.connect("notify::selected", self._on_language_changed)
        language_row.add_suffix(self._language_dropdown)
        language_group.add(language_row)
        self.add(language_group)
        self._ready = True

        # -- emplacements --------------------------------------------------
        paths = window.paths
        files_group = Adw.PreferencesGroup(
            title=_("Fichiers"),
            description=_("Les sauvegardes sont créées avant chaque modification de configuration."),
        )
        files_group.add(make_info_row(_("Dossier par défaut des sites"), str(SITES_DEFAULT_ROOT / "<nom>")))
        files_group.add(make_info_row(_("Configuration"), str(paths.etc)))
        files_group.add(make_info_row(_("Sauvegardes"), str(paths.backups_dir)))
        files_group.add(make_info_row(_("Journal système"), str(paths.journal_system)))
        self.add(files_group)

        # -- à propos ------------------------------------------------------
        about_group = Adw.PreferencesGroup(title=_("À propos"))
        about_group.add(make_info_row(_("Projet"), "HostDeck"))
        about_group.add(make_info_row("HostDeck", _("Version {version}").format(version=__version__)))
        about_group.add(make_info_row(_("Licence"), "MIT"))
        about_group.add(make_info_row(_("Crédit"), _("Développé par nexgen999")))
        repository_row = Adw.ActionRow(title=_("Dépôt"), subtitle=PROJECT_URL)
        repository_row.set_subtitle_selectable(True)
        repository_row.set_activatable(False)
        about_group.add(repository_row)

        readme_row = Adw.ActionRow(
            title=_("Ouvrir le README"),
            subtitle=_("Documentation complète du projet (dépôt GitHub)"),
        )
        open_button = Gtk.Button(label=_("Ouvrir"))
        open_button.set_valign(Gtk.Align.CENTER)
        open_button.add_css_class("pill")
        open_button.connect("clicked", self._on_open_readme)
        readme_row.add_suffix(open_button)
        readme_row.set_activatable_widget(open_button)
        about_group.add(readme_row)
        self.add(about_group)

    def _on_open_readme(self, *_args) -> None:
        uri = PROJECT_URL + "/blob/main/README.md"
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except Exception as exc:  # défensif : navigateur absent
            self._window.toast(_("Impossible d'ouvrir le navigateur : {error}").format(error=str(exc)))

    def _on_language_changed(self, dropdown, *_args) -> None:
        if not self._ready:
            return
        index = dropdown.get_selected()
        if index < 0 or index >= len(LANGUAGE_CODES):
            return
        code = LANGUAGE_CODES[index]
        if code != self._window.app.prefs.language:
            self._window.app.set_language(code)
