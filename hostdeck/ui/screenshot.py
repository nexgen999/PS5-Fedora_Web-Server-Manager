"""Capture d'une fenêtre GTK4 en PNG, sans outil externe (pour les captures de test)."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Graphene, Gsk, Gtk  # noqa: E402


def capture_widget(widget: Gtk.Widget, path: str) -> None:
    """Rend le contenu de ``widget`` dans un fichier PNG.

    Nécessite GTK ≥ 4.14 (``Gsk.Renderer.render_texture``).
    """
    width = widget.get_width()
    height = widget.get_height()
    if width <= 0 or height <= 0:
        raise RuntimeError("fenêtre non dimensionnée")
    paintable = Gtk.WidgetPaintable.new(widget)
    snapshot = Gtk.Snapshot.new()
    paintable.snapshot(snapshot, width, height)
    node = snapshot.to_node()
    if node is None:
        raise RuntimeError("aucun rendu disponible")
    renderer = Gsk.CairoRenderer.new()
    renderer.realize(None)
    try:
        rect = Graphene.Rect().init(0, 0, width, height)
        texture = renderer.render_texture(node, rect)
        if texture is None:
            raise RuntimeError("texture vide")
        if not texture.save_to_png(path):
            raise RuntimeError("écriture PNG refusée")
    finally:
        renderer.unrealize()
