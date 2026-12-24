"""Point d'entrée de l'assistant : ``hostdeck-helper <action>``.

Lit ``{"params": {...}}`` sur l'entrée standard et écrit un résultat JSON sur
la sortie standard. Code de sortie 0 si l'action réussit, 1 sinon, 2 si la
requête est mal formée.
"""

from __future__ import annotations

import json
import sys

from hostdeck.helper import server
from hostdeck.helper.server import ActionError


def _emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _fail(code: str, message: str) -> None:
    _emit({"ok": False, "error": {"code": code, "message": message}})


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or not argv[0]:
        _fail("usage", "Usage : hostdeck-helper <action> (paramètres JSON sur stdin).")
        return 2
    action = argv[0]
    raw = sys.stdin.read()
    params: dict = {}
    if raw.strip():
        try:
            payload = json.loads(raw)
            if isinstance(payload, dict) and "params" in payload:
                params = payload["params"]
            else:
                params = payload
        except json.JSONDecodeError:
            _fail("invalid_json", "Requête JSON invalide.")
            return 2
        if not isinstance(params, dict):
            _fail("invalid_params", "Les paramètres doivent être un objet JSON.")
            return 2
    try:
        data = server.execute(action, params)
    except ActionError as exc:
        _fail(exc.code, exc.message)
        return 1
    except Exception as exc:  # défensif : ne jamais laisser une trace brute à l'app
        _fail("internal_error", f"Erreur interne de l'assistant : {exc}")
        return 1
    _emit({"ok": True, "data": data})
    return 0


if __name__ == "__main__":
    sys.exit(main())
