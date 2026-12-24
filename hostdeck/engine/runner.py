"""Appel des actions du moteur depuis l'application.

- Action en lecture seule : exécutée dans le processus de l'application.
- Action privilégiée : exécutée par l'assistant via ``pkexec`` (polkit).

Le résultat est toujours un objet ``Result`` : l'interface n'a pas à gérer
les exceptions ni à interpréter les codes de sortie de polkit.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field

from hostdeck.core.paths import Paths
from hostdeck.helper import server
from hostdeck.helper.actions import ACTIONS
from hostdeck.helper.server import ActionError, helper_path, run_command


@dataclass
class Result:
    ok: bool
    data: dict = field(default_factory=dict)
    code: str = ""
    message: str = ""


class Runner:
    def __init__(
        self,
        paths: Paths | None = None,
        *,
        helper: str | None = None,
        pkexec: str = "pkexec",
        local_executor=None,
        run=run_command,
        which=shutil.which,
    ) -> None:
        self.paths = paths or Paths.default()
        self.helper = helper or helper_path()
        if "/" in pkexec:
            self._pkexec_path = pkexec if _helper_exists(pkexec) else None
        else:
            self._pkexec_path = which(pkexec)
        self._local = local_executor
        self._run = run

    def call(self, action: str, params: dict | None = None, *, privileged: bool | None = None, timeout: int = 90) -> Result:
        spec = ACTIONS.get(action)
        if spec is None:
            return Result(False, code="unknown_action", message=f"Action inconnue : {action}")
        if privileged is None:
            privileged = spec.needs_root
        params = params or {}
        if not privileged:
            try:
                executor = self._local or server.execute
                data = executor(action, params, paths=self.paths, is_root=False)
            except ActionError as exc:
                return Result(False, code=exc.code, message=exc.message)
            except Exception as exc:  # défensif
                return Result(False, code="internal_error", message=str(exc))
            return Result(True, data=data or {})

        pkexec_path = self._pkexec_path
        if not pkexec_path:
            return Result(
                False,
                code="pkexec_missing",
                message="pkexec est introuvable. Installez polkit pour les actions système.",
            )
        if not _helper_exists(self.helper):
            return Result(
                False,
                code="helper_missing",
                message="L'assistant HostDeck n'est pas installé. Installez le paquet HostDeck.",
            )
        payload = json.dumps({"params": params}, ensure_ascii=False)
        try:
            proc = self._run([pkexec_path, self.helper, action], timeout=timeout, input_text=payload)
        except OSError as exc:
            return Result(False, code="pkexec_failed", message=str(exc))
        if proc.returncode == 126:
            return Result(False, code="authorization_cancelled", message="Autorisation annulée.")
        if proc.returncode == 127:
            return Result(False, code="authorization_denied", message="Autorisation refusée.")
        response = _parse_response(proc.stdout)
        if response is None:
            detail = (proc.stderr or "").strip()
            message = "Réponse invalide de l'assistant."
            if detail:
                message = f"{message} {detail}"
            return Result(False, code="invalid_response", message=message)
        if response.get("ok"):
            data = response.get("data")
            return Result(True, data=data if isinstance(data, dict) else {})
        error = response.get("error") if isinstance(response.get("error"), dict) else {}
        return Result(
            False,
            code=str(error.get("code") or "action_failed"),
            message=str(error.get("message") or "L'action a échoué."),
        )


def _helper_exists(path: str) -> bool:
    from pathlib import Path

    return Path(path).is_file()


def _parse_response(stdout: str) -> dict | None:
    for line in reversed((stdout or "").strip().splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and "ok" in parsed:
            return parsed
    return None
