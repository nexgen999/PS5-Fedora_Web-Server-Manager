"""Journal des modifications (CHANGELOG.md) affiché depuis l'application."""

from __future__ import annotations

import os
from pathlib import Path

_here = Path(__file__).resolve()
_SOURCE_ROOT = _here.parents[2]  # hostdeck/ui/changelog.py -> racine du dépôt


def changelog_path() -> Path | None:
    """Cherche ``CHANGELOG.md`` : variable d'env, dépôt, puis ``/usr/share/hostdeck``."""
    candidates: list[Path] = []
    override = os.environ.get("HOSTDECK_CHANGELOG")
    if override:
        candidates.append(Path(override))
    candidates.append(_SOURCE_ROOT / "CHANGELOG.md")
    candidates.append(Path("/usr/share/hostdeck/CHANGELOG.md"))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def read_changelog() -> str:
    """Texte du journal des modifications, ou message d'absence lisible."""
    path = changelog_path()
    if path is None:
        return "Aucun journal des modifications trouvé."
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return "Aucun journal des modifications trouvé."


def create_changelog_window(parent):
    """Fenêtre lisible et copiable qui affiche le journal des modifications."""
    import gi

    gi.require_version("Adw", "1")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Adw, Gtk

    window = Adw.Window(
        transient_for=parent,
        title="Journal des modifications",
        default_width=760,
        default_height=620,
    )
    try:
        window.set_size_request(420, 320)
    except Exception:
        pass

    toolbar = Adw.ToolbarView()
    header = Adw.HeaderBar()
    toolbar.add_top_bar(header)

    label = Gtk.Label(label=read_changelog())
    label.set_wrap(True)
    label.set_xalign(0)
    label.set_yalign(0)
    label.set_selectable(True)
    label.set_margin_top(18)
    label.set_margin_bottom(18)
    label.set_margin_start(18)
    label.set_margin_end(18)

    scrolled = Gtk.ScrolledWindow()
    scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scrolled.set_vexpand(True)
    scrolled.set_child(label)
    toolbar.set_content(scrolled)
    window.set_content(toolbar)
    return window
