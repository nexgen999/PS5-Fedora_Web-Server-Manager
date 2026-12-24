"""Lecture des fichiers gettext ``.po`` et compilation en mémoire (format ``.mo``).

Le français est la langue source. Les traductions sont versionnées en texte
dans ``po/<langue>.po`` et lues directement à l'exécution : aucun fichier
binaire ``.mo`` n'est nécessaire dans le dépôt. ``tools/compile_mo.py`` réutilise
ces fonctions pour produire des ``.mo`` si un empaqueteur en a besoin.
"""

from __future__ import annotations

import ast
import io
import struct
from pathlib import Path

MAGIC = 0x950412DE


def parse_po_text(text: str) -> dict[str, str]:
    """Parse un fichier ``.po`` simple (msgid/msgstr, lignes de continuation)."""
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

    for raw_line in text.splitlines():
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


def parse_po(path: Path) -> dict[str, str]:
    return parse_po_text(Path(path).read_text(encoding="utf-8"))


def build_mo(entries: dict[str, str]) -> bytes:
    """Compile un dictionnaire msgid → msgstr en octets ``.mo``."""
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
    koffsets: list[int] = []
    voffsets: list[int] = []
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
    return output


def write_mo(entries: dict[str, str], destination: Path) -> None:
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(build_mo(entries))


def mo_stream(entries: dict[str, str]) -> io.BytesIO:
    return io.BytesIO(build_mo(entries))
