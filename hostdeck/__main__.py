"""Point d'entrée en ligne de commande de HostDeck."""

from __future__ import annotations

import argparse
import sys

from hostdeck import __version__
from hostdeck.ui.window import PAGE_IDS
from hostdeck.updater import auto_update


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hostdeck",
        description="HostDeck — installe et gère un serveur web Fedora sans ligne de commande.",
    )
    parser.add_argument("--version", action="version", version=f"HostDeck {__version__}")
    parser.add_argument("--demo", action="store_true", help="affiche des données d'exemple (aucune commande réelle)")
    parser.add_argument("--lang", choices=("fr", "en"), help="force la langue pour cette session (non enregistrée)")
    parser.add_argument("--page", choices=PAGE_IDS, help="page affichée au démarrage (non enregistrée)")
    parser.add_argument("--width", type=int, help="largeur de fenêtre pour cette session")
    parser.add_argument("--height", type=int, help="hauteur de fenêtre pour cette session")
    parser.add_argument("--screenshot", metavar="FICHIER.png", help="enregistre une capture de la fenêtre puis quitte")
    parser.add_argument("--dialog", choices=("new-site",), help="ouvre un dialogue au démarrage (pour les captures)")
    parser.add_argument("--no-update", action="store_true", help="ne pas chercher de mise à jour sur GitHub au lancement")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # Avant toute interface : mise à jour silencieuse depuis GitHub, puis relance.
    auto_update(sys.argv[1:] if argv is None else list(argv))
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from hostdeck.ui.application import HostDeckApplication
    except (ImportError, ValueError) as exc:
        print(f"HostDeck ne peut pas démarrer : GTK4/libadwaita (PyGObject) est requis ({exc}).", file=sys.stderr)
        return 1
    app = HostDeckApplication(
        demo=args.demo,
        lang=args.lang,
        screenshot=args.screenshot,
        page=args.page,
        width=args.width,
        height=args.height,
        dialog=args.dialog,
    )
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
