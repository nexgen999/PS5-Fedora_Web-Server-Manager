"""Fenêtre principale de HostDeck : barre latérale, pages, en-tête."""

from __future__ import annotations

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gio, Gtk  # noqa: E402

from hostdeck.core.preferences import Preferences  # noqa: E402
from hostdeck.engine.journal import Journal  # noqa: E402
from hostdeck.engine.runner import Runner  # noqa: E402
from hostdeck.i18n import N_, _  # noqa: E402
from hostdeck.ui.pages.access import AccessPage  # noqa: E402
from hostdeck.ui.pages.apps import AppsPage  # noqa: E402
from hostdeck.ui.pages.containers import ContainersPage  # noqa: E402
from hostdeck.ui.pages.dashboard import DashboardPage  # noqa: E402
from hostdeck.ui.pages.databases import DatabasesPage  # noqa: E402
from hostdeck.ui.pages.ftp import FtpPage  # noqa: E402
from hostdeck.ui.pages.mail import MailPage  # noqa: E402
from hostdeck.ui.pages.sites import SitesPage  # noqa: E402
from hostdeck.ui.pages.journal import JournalPage  # noqa: E402
from hostdeck.ui.pages.php import PhpPage  # noqa: E402
from hostdeck.ui.pages.placeholder import create_placeholder_page  # noqa: E402
from hostdeck.ui.pages.settings import SettingsPage  # noqa: E402
from hostdeck.ui.pages.webserver import WebServerPage  # noqa: E402
from hostdeck.ui.icons import app_icon_path, service_icon_path  # noqa: E402

# (id, icône, titre, étape, description) — étape 0 = page déjà construite.
PAGE_DEFS = [
    ("dashboard", "view-grid-symbolic", N_("Tableau de bord"), 0, ""),
    ("sites", "folder-symbolic", N_("Sites"), 3, N_("Créer et gérer les sites : nom, dossier racine, version de PHP, redirection HTTPS et certificat.")),
    ("server", "network-server-symbolic", N_("Serveur web"), 2, N_("Installer Apache ou nginx, démarrer, arrêter, tester la configuration et basculer proprement de serveur.")),
    ("php", "application-x-executable-symbolic", "PHP", 0, N_("Installer PHP 8.3, 8.4, 8.5 et 8.6 en parallèle, choisir les extensions, régler les pools et la mémoire.")),
    ("databases", "drive-harddisk-symbolic", N_("Bases de données"), 0, N_("Installer MariaDB, créer des bases et des utilisateurs avec un mot de passe généré.")),
    ("access", "network-workgroup-symbolic", N_("Accès et domaines"), 0, N_("DDNS changeip ou URL personnalisée, certificats Let's Encrypt et minuteur de renouvellement.")),
    ("webapps", "folder-download-symbolic", N_("Applications web"), 0, N_("Installer WordPress ou h5ai en un clic : téléchargement, base MariaDB et configuration du site.")),
    ("containers", "view-list-symbolic", N_("Conteneurs"), 0, N_("Gérer Podman ou Docker : conteneurs, images, volumes, journaux et déploiement depuis un formulaire ou un compose.")),
    ("ftp", "folder-remote-symbolic", "FTP", 0, N_("Installer vsftpd et gérer les dossiers, les utilisateurs et les accès FTP.")),
    ("mail", "mail-send-symbolic", N_("Serveur mail"), 0, N_("Installer Postfix, Dovecot et DKIM, créer les boîtes et afficher les avertissements nécessaires.")),
    ("journal", "document-open-recent-symbolic", N_("Journal"), 0, ""),
    ("settings", "emblem-system-symbolic", N_("Réglages"), 0, ""),
]
PAGE_IDS = [item[0] for item in PAGE_DEFS]

# Icônes de services (dashboardicons.com) affichées dans la barre latérale.
SERVICE_ICONS = {
    "server": "apache",
    "php": "php",
    "databases": "mariadb",
    "access": "lets-encrypt",
    "webapps": "wordpress",
    "containers": "podman",
    "ftp": "filezilla",
    "mail": "postfix",
}


class HostDeckWindow(Adw.ApplicationWindow):
    def __init__(self, app, *, demo: bool = False, page: str | None = None, width: int | None = None, height: int | None = None) -> None:
        super().__init__(application=app, title="HostDeck")
        self.app = app
        self.demo = demo
        self.paths = app.paths
        self.journal = Journal(self.paths)
        self.runner = Runner(self.paths)

        prefs = app.prefs
        self.set_default_size(width or prefs.width, height or prefs.height)
        try:
            self.set_size_request(720, 520)
        except Exception:
            pass

        self._pages: dict[str, Gtk.Widget] = {}
        self._rows: dict[str, Gtk.ListBoxRow] = {}
        self._current: str | None = None
        self._changing_selection = False
        self._toast: Adw.ToastOverlay | None = None
        self._header_title: Adw.WindowTitle | None = None
        self._refresh_button: Gtk.Button | None = None

        self._install_actions()
        self._build()
        target = page if page in PAGE_IDS else prefs.last_page
        if target not in PAGE_IDS:
            target = "dashboard"
        self.show_page(target)

    # -- actions ----------------------------------------------------------
    def _install_actions(self) -> None:
        for name, callback in (
            ("journal", lambda *_: self.show_page("journal")),
            ("settings", lambda *_: self.show_page("settings")),
            ("refresh", lambda *_: self.refresh_current()),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)

    # -- construction -----------------------------------------------------
    def _build(self) -> None:
        split = Adw.NavigationSplitView()
        try:
            split.set_collapsed(False)
        except Exception:
            pass
        split.set_min_sidebar_width(230)
        split.set_max_sidebar_width(300)
        split.set_sidebar_width_fraction(0.23)

        # Barre latérale
        sidebar_toolbar = Adw.ToolbarView()
        sidebar_header = Adw.HeaderBar()
        sidebar_header.set_show_start_title_buttons(False)
        sidebar_header.set_show_end_title_buttons(False)
        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        app_icon = app_icon_path()
        if app_icon is not None:
            brand = Gtk.Image.new_from_file(str(app_icon))
            brand.set_pixel_size(28)
            title_box.append(brand)
        title_box.append(Adw.WindowTitle(title="HostDeck", subtitle=_("Serveur web local")))
        sidebar_header.set_title_widget(title_box)
        sidebar_toolbar.add_top_bar(sidebar_header)

        self._listbox = Gtk.ListBox()
        self._listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._listbox.add_css_class("navigation-sidebar")
        self._listbox.set_margin_top(6)
        self._listbox.set_margin_bottom(6)
        for page_id, icon_name, title, _step, _desc in PAGE_DEFS:
            row = Gtk.ListBoxRow()
            row.page_id = page_id  # type: ignore[attr-defined]
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            box.set_margin_top(9)
            box.set_margin_bottom(9)
            box.set_margin_start(10)
            box.set_margin_end(10)
            service_path = service_icon_path(SERVICE_ICONS.get(page_id, ""))
            if service_path is not None:
                icon = Gtk.Image.new_from_file(str(service_path))
                icon.set_pixel_size(18)
            else:
                icon = Gtk.Image.new_from_icon_name(icon_name)
                icon.set_pixel_size(16)
            box.append(icon)
            label = Gtk.Label(label=_(title))
            label.set_halign(Gtk.Align.START)
            label.set_hexpand(True)
            box.append(label)
            row.set_child(box)
            self._rows[page_id] = row
            self._listbox.append(row)
        self._listbox.connect("row-selected", self._on_row_selected)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(self._listbox)
        sidebar_toolbar.set_content(scrolled)
        sidebar_page = Adw.NavigationPage(child=sidebar_toolbar, title="HostDeck")

        # Contenu
        content_toolbar = Adw.ToolbarView()
        content_header = Adw.HeaderBar()
        self._header_title = Adw.WindowTitle(title="", subtitle="")
        content_header.set_title_widget(self._header_title)

        self._refresh_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        self._refresh_button.set_tooltip_text(_("Actualiser"))
        self._refresh_button.set_action_name("win.refresh")
        content_header.pack_end(self._refresh_button)

        menu = Gio.Menu()
        section1 = Gio.Menu()
        section1.append(_("Journal des commandes"), "win.journal")
        section1.append("Journal des modifications", "app.changelog")
        section1.append(_("Réglages"), "win.settings")
        menu.append_section(None, section1)
        section2 = Gio.Menu()
        section2.append(_("À propos de HostDeck"), "app.about")
        section2.append(_("Quitter"), "app.quit")
        menu.append_section(None, section2)
        menu_button = Gtk.MenuButton()
        menu_button.set_icon_name("open-menu-symbolic")
        menu_button.set_tooltip_text(_("Menu principal"))
        menu_button.set_menu_model(menu)
        content_header.pack_end(menu_button)
        content_toolbar.add_top_bar(content_header)

        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.set_vexpand(True)
        self._stack.set_hexpand(True)
        for page_id, icon_name, title, step, description in PAGE_DEFS:
            widget = self._create_page(page_id, icon_name, title, step, description)
            self._pages[page_id] = widget
            self._stack.add_named(widget, page_id)
        content_toolbar.set_content(self._stack)
        content_page = Adw.NavigationPage(child=content_toolbar, title="HostDeck")

        split.set_sidebar(sidebar_page)
        split.set_content(content_page)

        self._toast = Adw.ToastOverlay()
        self._toast.set_child(split)
        self.set_content(self._toast)

    def _create_page(self, page_id: str, icon_name: str, title: str, step: int, description: str) -> Gtk.Widget:
        if page_id == "dashboard":
            return DashboardPage(self)
        if page_id == "journal":
            return JournalPage(self)
        if page_id == "settings":
            return SettingsPage(self)
        if page_id == "server":
            return WebServerPage(self)
        if page_id == "sites":
            return SitesPage(self)
        if page_id == "php":
            return PhpPage(self)
        if page_id == "databases":
            return DatabasesPage(self)
        if page_id == "access":
            return AccessPage(self)
        if page_id == "webapps":
            return AppsPage(self)
        if page_id == "containers":
            return ContainersPage(self)
        if page_id == "ftp":
            return FtpPage(self)
        if page_id == "mail":
            return MailPage(self)
        return create_placeholder_page(icon_name=icon_name, description=_(description), step=step)

    # -- navigation -------------------------------------------------------
    def _on_row_selected(self, _listbox, row) -> None:
        if self._changing_selection or row is None:
            return
        page_id = getattr(row, "page_id", None)
        if page_id and page_id != self._current:
            self.show_page(page_id)

    def show_page(self, page_id: str) -> None:
        if page_id not in self._pages:
            page_id = "dashboard"
        row = self._rows[page_id]
        if self._listbox.get_selected_row() is not row:
            self._changing_selection = True
            try:
                self._listbox.select_row(row)
            finally:
                self._changing_selection = False
        self._current = page_id
        self._stack.set_visible_child_name(page_id)

        title = next(item[2] for item in PAGE_DEFS if item[0] == page_id)
        assert self._header_title is not None
        self._header_title.set_title(_(title))
        if self.demo:
            self._header_title.set_subtitle(_("Mode démo"))
        else:
            self._header_title.set_subtitle("")

        page = self._pages[page_id]
        if self._refresh_button is not None:
            self._refresh_button.set_visible(hasattr(page, "refresh"))
        if hasattr(page, "refresh"):
            page.refresh()

        prefs: Preferences = self.app.prefs
        if prefs.last_page != page_id:
            prefs.last_page = page_id
            prefs.save(self.paths)

    def refresh_current(self) -> None:
        if self._current is None:
            return
        page = self._pages.get(self._current)
        if page is not None and hasattr(page, "refresh"):
            page.refresh()

    def toast(self, text: str) -> None:
        if self._toast is not None:
            self._toast.add_toast(Adw.Toast.new(text))
