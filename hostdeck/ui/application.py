"""Application GTK4/libadwaita HostDeck."""

from __future__ import annotations

import sys
from pathlib import Path

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from hostdeck import APP_ID, PROJECT_URL, __version__, i18n  # noqa: E402
from hostdeck.core.paths import Paths  # noqa: E402
from hostdeck.core.preferences import Preferences  # noqa: E402
from hostdeck.i18n import _  # noqa: E402
from hostdeck.ui.screenshot import capture_widget  # noqa: E402
from hostdeck.ui.window import HostDeckWindow  # noqa: E402


def _css_file() -> Path | None:
    candidates = []
    override = Path("/usr/share/hostdeck/style.css")
    candidates.append(override)
    candidates.append(Path(__file__).resolve().parents[2] / "data" / "style.css")
    import os

    env_dir = os.environ.get("HOSTDECK_DATA_DIR")
    if env_dir:
        candidates.insert(0, Path(env_dir) / "style.css")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


class HostDeckApplication(Adw.Application):
    def __init__(
        self,
        *,
        demo: bool = False,
        lang: str | None = None,
        screenshot: str | None = None,
        page: str | None = None,
        width: int | None = None,
        height: int | None = None,
        dialog: str | None = None,
        paths: Paths | None = None,
    ) -> None:
        flags = Gio.ApplicationFlags.NON_UNIQUE if screenshot else Gio.ApplicationFlags.DEFAULT_FLAGS
        super().__init__(application_id=APP_ID, flags=flags)
        self.paths = paths or Paths.default()
        self.prefs = Preferences.load(self.paths)
        self.demo = demo
        self.window: HostDeckWindow | None = None
        self._lang_override = lang
        self._screenshot = screenshot
        self._page = page
        self._width = width
        self._height = height
        self._dialog = dialog

    # -- cycle de vie -----------------------------------------------------
    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        self._install_css()
        language = self._lang_override or self.prefs.language
        i18n.install(language)
        self._install_app_actions()

    def do_activate(self) -> None:
        if self.window is None:
            self.window = HostDeckWindow(
                self,
                demo=self.demo,
                page=self._page,
                width=self._width,
                height=self._height,
            )
        self.window.present()
        if self._screenshot:
            self._schedule_screenshot()

    # -- actions ----------------------------------------------------------
    def _install_app_actions(self) -> None:
        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", self._on_about)
        self.add_action(about)
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.quit())
        self.add_action(quit_action)
        changelog = Gio.SimpleAction.new("changelog", None)
        changelog.connect("activate", self._on_changelog)
        self.add_action(changelog)

    def _on_changelog(self, *_args) -> None:
        from hostdeck.ui.changelog import create_changelog_window

        window = create_changelog_window(self.window)
        self._changelog_window = window
        window.present()

    def _on_about(self, *_args) -> None:
        about = Adw.AboutWindow(
            transient_for=self.window,
            application_name="HostDeck",
            application_icon=APP_ID,
            developer_name="nexgen999",
            version=__version__,
            comments=_("Installe et gère ton serveur web Fedora sans taper de commande."),
            website=PROJECT_URL,
            issue_url=PROJECT_URL + "/issues",
            license_type=Gtk.License.MIT_X11,
            copyright="© 2026 nexgen999",
        )
        about.present()

    def _install_css(self) -> None:
        css_path = _css_file()
        if css_path is None:
            return
        provider = Gtk.CssProvider()
        try:
            provider.load_from_path(str(css_path))
        except Exception as exc:  # défensif : un souci de style ne doit pas empêcher le lancement
            print(f"hostdeck: style non chargé : {exc}", file=sys.stderr)
            return
        display = self.get_display() if hasattr(self, "get_display") else None
        if display is None:
            from gi.repository import Gdk

            display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    # -- langue -----------------------------------------------------------
    def set_language(self, code: str) -> None:
        if code not in ("auto", "fr", "en"):
            return
        self.prefs.language = code
        self.prefs.save(self.paths)
        i18n.install(code)
        GLib.idle_add(self._reload_window)

    def _reload_window(self) -> bool:
        old = self.window
        self.window = HostDeckWindow(
            self,
            demo=self.demo,
            page="settings",
            width=self._width,
            height=self._height,
        )
        self.window.present()
        if old is not None:
            old.destroy()
        return False

    # -- capture de test --------------------------------------------------
    def _schedule_screenshot(self) -> None:
        GLib.timeout_add(500, self._screenshot_first_tick)

    def _screenshot_first_tick(self) -> bool:
        if self.window is not None and self._page:
            self.window.show_page(self._page)
            if self._dialog == "new-site":
                page = self.window._pages.get("sites")
                if page is not None and hasattr(page, "open_editor"):
                    page.open_editor()
            # Laisse le temps au tableau de bord ou au journal de se rafraîchir.
            GLib.timeout_add(1500, self._take_screenshot)
        else:
            GLib.timeout_add(1000, self._take_screenshot)
        return False

    def _take_screenshot(self) -> bool:
        target = self._screenshot
        try:
            if self.window is None or not target:
                raise RuntimeError("fenêtre absente")
            widget = self.window
            if self._dialog == "new-site":
                page = self.window._pages.get("sites")
                editor = getattr(page, "editor", None)
                if editor is not None:
                    widget = editor
            capture_widget(widget, target)
        except Exception as exc:
            print(f"hostdeck: échec de la capture : {exc}", file=sys.stderr)
            self.quit()
            return False
        self.quit()
        return False
