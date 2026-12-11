"""Verify batch sizing at the CLI and before the broker touches SQLite."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from lia_agenthub.adapters import supervised_execution as execution


SOURCE = Path(__file__).resolve().parents[2] / "src"


def envelope(token, action, **fields):
    return {"schemaVersion": 1, "token": token, "action": action, **fields}


def item(index, grant_id, text):
    return {
        "requestId": f"{index:064d}",
        "grantId": grant_id,
        "capability": "skill.validate",
        "context": {"text": text},
    }


def json_bytes(request):
    return json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def call_cli(home, raw):
    process = subprocess.run(
        [sys.executable, "-m", "lia_agenthub", "--home", str(home), "execution", "call"],
        input=raw, capture_output=True, timeout=15, check=False,
        env={**os.environ, "PYTHONPATH": str(SOURCE)},
    )
    assert not process.stderr
    response = json.loads(process.stdout)
    assert response["schemaVersion"] == 1
    assert process.returncode == (0 if response["ok"] else 1)
    return response


def ledger_counts(db_path):
    with closing(sqlite3.connect(db_path)) as db:
        return db.execute(
            """SELECT (SELECT count(*) FROM tasks),
                      (SELECT count(*) FROM grants),
                      (SELECT count(*) FROM grants JOIN tasks ON grants.id = tasks.grant_id),
                      (SELECT count(*) FROM events)"""
        ).fetchone()


@pytest.fixture
def ledger(tmp_path):
    broker = execution.Broker(tmp_path / "SupervisedExecution")
    token = broker.provision("headroom")["token"]
    return tmp_path, broker, token


def test_full_batch_with_decoded_limit_is_rejected_by_cli(ledger):
    home, broker, token = ledger
    requests = [
        item(index, broker.grant("headroom", 300)["grantId"], "a" * 65_536)
        for index in range(8)
    ]
    raw = json_bytes(envelope(token, "submitBatch", requests=requests))
    assert len(raw) > 524_288
    before = ledger_counts(broker.db)

    response = call_cli(home, raw)

    assert response["error"]["code"] == "payload_too_large"
    assert "envelope JSON serializado" in response["error"]["message"]
    assert "texto UTF-8 decodificado" in response["error"]["message"]
    assert ledger_counts(broker.db) == before == (0, 8, 0, 0)


def test_full_batch_at_discovered_limit_is_accepted_by_cli(ledger):
    home, broker, token = ledger
    limits = call_cli(home, json_bytes(envelope(token, "discoverBatch")))["result"]
    assert limits["maxEnvelopeBytes"] == 524_288
    assert limits["maxItems"] == 8
    max_id_requests = [item(index, f"{index:064d}", "") for index in range(limits["maxItems"])]
    framing = len(json_bytes(envelope(token, "submitBatch", requests=max_id_requests)))
    assert limits["framingReserveBytes"] == framing == 1_789
    limit = limits["batchItemMaxBytes"]
    assert limit == (limits["maxEnvelopeBytes"] - framing) // 8 == 65_312

    # Use grants issued by the Hub and exercise an escaped/multibyte text too.
    texts = ["a" * limit] * 7 + ['"\\é' * (limit // 6) + "a" * (limit % 6)]
    assert all(len(json_bytes(text)) - 2 == limit for text in texts)
    requests = [
        item(index, broker.grant("headroom", 300)["grantId"], text)
        for index, text in enumerate(texts)
    ]
    raw = json_bytes(envelope(token, "submitBatch", requests=requests))
    assert len(raw) + 8 * (64 - 32) == framing + 8 * limit <= limits["maxEnvelopeBytes"]
    response = call_cli(home, raw)

    assert [task["requestId"] for task in response["result"]["tasks"]] == [
        request["requestId"] for request in requests
    ]
    assert ledger_counts(broker.db) == (8, 8, 8, 8)


def test_escaped_control_text_is_rejected_before_any_transaction(ledger, monkeypatch):
    home, broker, token = ledger
    short = item(0, broker.grant("headroom", 300)["grantId"], "short")
    escaped = item(1, broker.grant("headroom", 300)["grantId"], "\x01" * 10_923)
    request = envelope(token, "submitBatch", requests=[short, escaped])
    raw = json_bytes(request)
    assert len(raw) < 524_288
    before = ledger_counts(broker.db)
    response = call_cli(home, raw)
    message = response["error"]["message"]

    assert response["error"]["code"] == "payload_too_large"
    assert "item 2" in message
    assert "65538 serialized JSON bytes" in message
    assert "10923 decoded UTF-8 bytes" in message
    assert ledger_counts(broker.db) == before == (0, 2, 0, 0)
    uninitialized = home / "uninitialized"
    assert call_cli(uninitialized, raw) == response
    assert not uninitialized.exists()

    def unexpected_connection(*args, **kwargs):
        pytest.fail("An oversized batch reached SQLite.")

    monkeypatch.setattr(execution.sqlite3, "connect", unexpected_connection)
    with pytest.raises(execution.ExecutionError) as error:
        broker.call(request)
    assert error.value.code == "payload_too_large"


def test_single_submit_preserves_decoded_limit(ledger):
    home, broker, token = ledger
    entry = item(0, broker.grant("headroom", 300)["grantId"], "a" * 65_536)
    response = call_cli(home, json_bytes(envelope(token, "submit", **entry)))
    assert response["result"]["state"] == "queued"
    assert ledger_counts(broker.db) == (1, 1, 1, 1)
