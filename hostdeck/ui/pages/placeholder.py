"""Page « en préparation » pour les fonctions des étapes suivantes."""

from __future__ import annotations

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gtk  # noqa: E402

from hostdeck.i18n import _  # noqa: E402


def create_placeholder_page(icon_name: str, description: str, step: int) -> Adw.StatusPage:
    """Adw.StatusPage n'est pas héritable : on fabrique la page via cette fonction."""
    page = Adw.StatusPage(
        icon_name=icon_name,
        title=_("Page en préparation"),
        description=description,
    )
    page.set_hexpand(True)
    page.set_vexpand(True)
    caption = Gtk.Label(label=_("Étape {step} du plan").format(step=step))
    caption.add_css_class("dim-label")
    caption.set_margin_top(6)
    page.set_child(caption)
    return page
