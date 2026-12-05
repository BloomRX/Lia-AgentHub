"""Snapshot da validação para uma janela aberta pelo dono da tarefa."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from ..domain.model import Severity
from .supervised_execution import CAPABILITY, CONTEXT_MAX_BYTES, LEDGER_FILENAME, ExecutionError, _credential_hash

TASK_ID = re.compile(r"[0-9a-f]{32}")
STATES = {"queued", "running", "completed", "failed", "cancelled"}
CODES = {None, "cancelled", "grant-expired", "execution-timeout", "execution-failed"}
COUNT_KEYS = {severity.value for severity in Severity}
MAX_EVENTS = 16


class TaskObservation:
    """Vinculada a um único ID e ao token de consumidor já emitido pelo broker."""

    def __init__(self, root: Path, task_id: str, token: str):
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            raise ExecutionError("invalid-request", "Identificador da tarefa inválido.")
        self._digest = _credential_hash(token)
        self._uri = (root / LEDGER_FILENAME).absolute().as_uri() + "?mode=ro"
        self._task_id = task_id

    def read(self) -> dict:
        # O caminho de status da CLI também expira tarefas. Este leitor abre
        # SQLite em modo somente leitura e mostra o último estado no ledger.
        try:
            with closing(sqlite3.connect(self._uri, uri=True, timeout=0.5, isolation_level=None)) as db:
                db.execute("BEGIN")
                return self._read_snapshot(db)
        except (OSError, sqlite3.Error, ValueError, RecursionError) as exc:
            raise ExecutionError("unavailable", "Acompanhamento indisponível.") from exc

    def _read_snapshot(self, db) -> dict:
        task = db.execute(
            """SELECT tasks.state, tasks.error,
                      CASE WHEN length(tasks.result) <= 256 THEN tasks.result END
               FROM tasks JOIN consumers ON tasks.consumer=consumers.name
               WHERE tasks.id=? AND consumers.token_hash=?""",
            (self._task_id, self._digest),
        ).fetchone()
        if task is None:
            raise ExecutionError("not-found", "Tarefa indisponível para este consumidor.")
        state, error, result = task
        if state not in STATES or error not in CODES:
            raise ValueError("estado ou código fora do contrato")

        counts = None
        if state == "completed":
            payload = json.loads(result) if isinstance(result, str) else None
            counts = payload.get("counts") if isinstance(payload, dict) and set(payload) == {"counts"} else None
            if not isinstance(counts, dict) or set(counts) != COUNT_KEYS or any(
                type(value) is not int or not 0 <= value <= CONTEXT_MAX_BYTES for value in counts.values()
            ):
                raise ValueError("contagens fora do contrato")

        rows = db.execute(
            """SELECT sequence,state,at,code FROM events WHERE task_id=?
               ORDER BY sequence DESC LIMIT ?""",
            (self._task_id, MAX_EVENTS),
        ).fetchall()
        events = []
        for sequence, event_state, at, code in reversed(rows):
            if event_state not in STATES or code not in CODES or type(sequence) is not int or not (
                type(at) is int and 0 <= at <= 253_402_300_799
            ):
                raise ValueError("evento fora do contrato")
            events.append({"sequence": sequence, "state": event_state, "at": at, "code": code})

        return {"taskId": self._task_id, "capability": CAPABILITY, "state": state,
                "code": error, "counts": counts, "events": events}
