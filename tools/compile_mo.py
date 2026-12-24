#!/usr/bin/env python3
"""Compile les fichiers .po de HostDeck en .mo, sans dépendre de msgfmt.

Usage : python3 tools/compile_mo.py [po_dir] [locale_dir]
Par défaut : po/ et hostdeck/locale/.

Les .mo ne sont pas versionnés : l'application lit directement po/<langue>.po
(voir hostdeck/po.py). Ce script reste utile pour un empaqueteur.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hostdeck.po import parse_po, write_mo  # noqa: E402

MAGIC = 0x950412DE


def compile_po_file(po_path: Path, mo_path: Path) -> tuple[int, list[str]]:
    entries = parse_po(po_path)
    missing = [key for key in entries if not entries[key]]
    write_mo(entries, mo_path)
    return len(entries), missing


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    po_dir = Path(argv[0]) if len(argv) > 0 else ROOT / "po"
    locale_dir = Path(argv[1]) if len(argv) > 1 else ROOT / "hostdeck" / "locale"
    status = 0
    for po_path in sorted(po_dir.glob("*.po")):
        lang = po_path.stem
        mo_path = locale_dir / lang / "LC_MESSAGES" / "hostdeck.mo"
        count, missing = compile_po_file(po_path, mo_path)
        print(f"{po_path.name} -> {mo_path} ({count} entrées)")
        if missing:
            status = 1
            for key in missing:
                print(f"  msgstr vide : {key!r}", file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main())
