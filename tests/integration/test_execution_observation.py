"""A janela lê o ledger real no escopo de um único consumidor."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from lia_agenthub.adapters import supervised_execution as execution
from lia_agenthub.adapters.execution_observation import TaskObservation
from lia_agenthub.interface.execution_watch import render_document


@pytest.fixture
def task(tmp_path):
    root = tmp_path / "SupervisedExecution"
    broker = execution.Broker(root)
    operator = broker.initialize()["operatorToken"]
    owner = broker.provision("owner")["token"]
    other = broker.provision("other")["token"]
    grant = broker.grant("owner", 60)["grantId"]

    def call(action, **fields):
        return broker.call({"schemaVersion": 1, "token": owner, "action": action, **fields})

    queued = call("submit", requestId="sentinela-request", grantId=grant,
                  capability="skill.validate", context={"text": "sentinela-contexto"})
    return root, broker.db, queued["taskId"], call, owner, other, operator, grant


def test_snapshot_uses_existing_owner_and_never_writes(task):
    root, db, task_id, call, owner, other, operator, grant = task
    observation = TaskObservation(root, task_id, owner)
    stored = db.read_bytes()
    queued = observation.read()
    assert type(queued["events"][0]["at"]) is int
    assert queued == {
        "taskId": task_id, "capability": "skill.validate", "state": "queued",
        "code": None, "counts": None, "events": [{"sequence": 1, "at": queued["events"][0]["at"],
                                                  "state": "queued", "code": None}],
    }
    assert db.read_bytes() == stored
    for unauthorized, id_to_check in [(other, task_id), (operator, task_id), (owner, "0" * 32)]:
        with pytest.raises(execution.ExecutionError) as err:
            TaskObservation(root, id_to_check, unauthorized).read()
        assert (err.value.code, err.value.message) == ("not-found", "Tarefa indisponível para este consumidor.")

    completed = call("start", taskId=task_id)
    recorded = observation.read()
    assert recorded["state"] == "completed"
    assert recorded["counts"] == completed["result"]["counts"]
    assert [e["state"] for e in recorded["events"]] == ["queued", "running", "completed"]
    rendered = render_document("", recorded)
    assert "Resultado da validação estrutural" in rendered
    assert "Eventos registrados" in rendered
    for private in (owner, other, operator, grant, "sentinela-request", "sentinela-contexto"):
        assert private not in rendered
        assert private not in json.dumps(recorded)


def test_snapshot_does_not_finalize_expired_queue(task, monkeypatch):
    root, db, task_id, call, owner, *_ = task
    now = execution.time.time() + 61
    monkeypatch.setattr(execution.time, "time", lambda: now)
    stored = db.read_bytes()
    reader = TaskObservation(root, task_id, owner)
    assert reader.read()["state"] == "queued"
    assert db.read_bytes() == stored
    assert call("status", taskId=task_id)["state"] == "failed"
    result = reader.read()
    assert result["state"] == "failed"
    assert result["code"] == "grant-expired"


def test_reader_requires_existing_ledger_and_rejects_unsafe_result(task, tmp_path):
    root, db, task_id, call, owner, *_ = task
    missing = tmp_path / "ausente"
    with pytest.raises(execution.ExecutionError) as err:
        TaskObservation(missing, task_id, owner).read()
    assert err.value.code == "unavailable"
    assert not missing.exists()
    call("start", taskId=task_id)
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE tasks SET result=? WHERE id=?", (
            json.dumps({"counts": {"error": "sentinela-resultado"}}), task_id,
        ))
    with pytest.raises(execution.ExecutionError) as err:
        TaskObservation(root, task_id, owner).read()
    assert err.value.code == "unavailable"
    assert "sentinela-resultado" not in str(err.value)


def test_watch_rejects_foreign_task_and_extra_fields_before_native_start(task):
    root, _, task_id, _, owner, other, operator, _ = task
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    command = [sys.executable, "-m", "lia_agenthub", "--home", str(root.parent), "execution", "watch", task_id]
    for payload, expected in [({"token": other}, "not-found"),
                              ({"operatorToken": operator}, "invalid-request"),
                              ({"token": owner, "action": "cancel"}, "invalid-request"),
                              ({"token": owner, "targetUrl": "https://invalid.invalid"}, "invalid-request")]:
        result = subprocess.run(command, env=env, input=json.dumps(payload).encode("utf-8"),
                                capture_output=True, timeout=8, check=False)
        assert result.returncode == 1
        assert not result.stderr
        assert json.loads(result.stdout)["error"]["code"] == expected
        assert all(value.encode("ascii") not in result.stdout for value in (owner, other, operator))
