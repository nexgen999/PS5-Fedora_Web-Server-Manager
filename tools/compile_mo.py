#!/usr/bin/env python3
"""Compile les fichiers .po de HostDeck en .mo, sans dépendre de msgfmt.

Usage : python3 tools/compile_mo.py [po_dir] [locale_dir]
Par défaut : po/ et hostdeck/locale/.
"""

from __future__ import annotations

import ast
import struct
import sys
from pathlib import Path

MAGIC = 0x950412DE
ROOT = Path(__file__).resolve().parents[1]


def parse_po(path: Path) -> dict[str, str]:
    """Parse un fichier .po simple (msgid/msgstr, lignes de continuation)."""
    entries: dict[str, str] = {}
    msgid: str | None = None
    msgstr: str | None = None
    field: str | None = None

    def flush() -> None:
        nonlocal msgid, msgstr
        if msgid is not None and msgstr is not None:
            entries[msgid] = msgstr
        msgid, msgstr = None, None

    def unquote(raw: str) -> str:
        return ast.literal_eval(raw.strip())

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            if not line:
                flush()
                field = None
            continue
        if line.startswith("msgid "):
            if msgid is not None and msgstr is not None:
                flush()
            msgid = unquote(line[len("msgid "):])
            msgstr = None
            field = "msgid"
        elif line.startswith("msgstr "):
            msgstr = unquote(line[len("msgstr "):])
            field = "msgstr"
        elif line.startswith('"'):
            value = unquote(line)
            if field == "msgid":
                msgid = (msgid or "") + value
            elif field == "msgstr":
                msgstr = (msgstr or "") + value
    flush()
    return entries


def write_mo(entries: dict[str, str], destination: Path) -> None:
    keys = sorted(entries.keys())
    ids = b""
    strs = b""
    offsets = []
    for key in keys:
        key_bytes = key.encode("utf-8")
        str_bytes = entries[key].encode("utf-8")
        offsets.append((len(ids), len(key_bytes), len(strs), len(str_bytes)))
        ids += key_bytes + b"\0"
        strs += str_bytes + b"\0"

    count = len(keys)
    keystart = 7 * 4 + 16 * count
    valuestart = keystart + len(ids)
    koffsets = []
    voffsets = []
    for offset, length, str_offset, str_length in offsets:
        koffsets += [length, offset + keystart]
        voffsets += [str_length, str_offset + valuestart]

    output = struct.pack(
        "Iiiiiii",
        MAGIC,
        0,
        count,
        7 * 4,
        7 * 4 + 8 * count,
        0,
        0,
    )
    output += struct.pack("i" * len(koffsets), *koffsets)
    output += struct.pack("i" * len(voffsets), *voffsets)
    output += ids + strs
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(output)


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
