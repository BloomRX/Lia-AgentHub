"""Exercise the external execution protocol through separate CLI processes."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from lia_agenthub.adapters import supervised_execution as execution


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def invoke_process(root, *args, payload=None):
    completed = subprocess.run(
        [sys.executable, "-m", "lia_agenthub", "--home", str(root), "execution", *args],
        input=json.dumps(payload).encode("utf-8") if payload is not None else b"",
        env={**os.environ, "PYTHONPATH": str(PROJECT_ROOT / "src")},
        capture_output=True, timeout=15, check=False,
    )
    assert not completed.stderr, completed.stderr
    return completed


def invoke(root, *args, payload=None):
    completed = invoke_process(root, *args, payload=payload)
    response = json.loads(completed.stdout)
    assert response["schemaVersion"] == 1
    assert completed.returncode == (0 if response["ok"] else 1)
    return response


def test_external_execution_validate_cancel_and_isolate(tmp_path):
    operator = invoke(tmp_path, "init")["result"]
    admin = {"operatorToken": operator["operatorToken"]}
    token = invoke(tmp_path, "provision", "lia-project", payload=admin)["result"]["token"]
    other = invoke(tmp_path, "provision", "other-host", payload=admin)["result"]["token"]
    assert not invoke(tmp_path, "grant", "lia-project", "--ttl", "60",
                      payload={"operatorToken": token})["ok"]
    assert not invoke(tmp_path, "init")["ok"]

    def call(action, bearer=token, **fields):
        return invoke(tmp_path, "call", payload={
            "schemaVersion": 1, "token": bearer, "action": action, **fields,
        })

    discovery = call("discover")["result"]
    assert discovery["capabilities"][0]["id"] == "skill.validate"
    data = {"requestId": "request-1", "capability": "skill.validate",
            "grantId": "unknown", "context": {
                "text": "---\nname: sample\ndescription: Safe test skill\n---\n\nBody.\n",
            }}
    assert not call("submit", **data)["ok"]
    data["grantId"] = invoke(tmp_path, "grant", "lia-project", "--ttl", "60",
                             payload=admin)["result"]["grantId"]
    queued = call("submit", **data)["result"]
    task = queued["taskId"]
    assert queued["state"] == "queued"
    assert call("submit", **data)["result"]["taskId"] == task
    assert not call("submit", **{**data, "context": {"text": "different"}})["ok"]
    assert not call("status", bearer=other, taskId=task)["ok"]
    assert not call("audit", bearer=other, taskId=task)["ok"]
    done = call("start", taskId=task)["result"]
    assert done["state"] in {"completed", "succeeded"}
    assert isinstance(done["result"], dict)
    assert call("status", taskId=task)["result"] == done
    audit = call("audit", taskId=task)["result"]
    assert len(audit["events"]) >= 3
    assert "Safe test skill" not in json.dumps(audit)

    second = invoke(tmp_path, "grant", "lia-project", "--ttl", "60",
                    payload=admin)["result"]["grantId"]
    cancelled = call("submit", **{**data, "requestId": "request-2", "grantId": second})["result"]
    assert call("cancel", taskId=cancelled["taskId"])["result"]["state"] == "cancelled"
    after = call("start", taskId=cancelled["taskId"])
    assert not after["ok"] or after["result"]["state"] == "cancelled"


def test_unavailable_storage_is_redacted(tmp_path):
    (tmp_path / "SupervisedExecution").touch()
    response = invoke(tmp_path, "call", payload={
        "schemaVersion": 1, "token": "x" * 43, "action": "discover",
    })
    assert response["error"]["code"] == "unavailable"
    assert str(tmp_path) not in response["error"]["message"]


@pytest.fixture
def batch_cli(tmp_path):
    admin = invoke(tmp_path, "init")["result"]
    consumers = {
        name: invoke(tmp_path, "provision", name, payload=admin)["result"]["token"]
        for name in ("lia-project", "other-host")
    }

    def call(action, consumer="lia-project", **fields):
        response = invoke(tmp_path, "call", payload={
            "schemaVersion": 1, "token": consumers[consumer], "action": action, **fields,
        })
        output = json.dumps(response)
        assert admin["operatorToken"] not in output
        assert all(token not in output for token in consumers.values())
        assert "Private batch payload" not in output
        return response

    def submission(request_id, consumer="lia-project"):
        grant = invoke(tmp_path, "grant", consumer, "--ttl", "300", payload=admin)["result"]
        return {
            "requestId": request_id,
            "grantId": grant["grantId"],
            "capability": "skill.validate",
            "context": {
                "text": "---\nname: sample\ndescription: Safe validation\n---\n\nPrivate batch payload.\n",
            },
        }

    return call, submission


def assert_execution_error(response, code):
    assert set(response) == {"schemaVersion", "ok", "error"}
    assert response["ok"] is False
    assert response["error"]["code"] == code


def test_compact_cli_preserves_status_batch_and_reduces_bytes(tmp_path):
    admin = invoke(tmp_path, "init")["result"]
    token = invoke(tmp_path, "provision", "lia-project", payload=admin)["result"]["token"]
    envelope = {"schemaVersion": 1, "token": token}
    requests = []
    for index in range(3):
        grant = invoke(tmp_path, "grant", "lia-project", "--ttl", "300", payload=admin)["result"]
        requests.append({
            "requestId": f"compact-{index}",
            "grantId": grant["grantId"],
            "capability": "skill.validate",
            "context": {"text": "Private compact payload"},
        })
    submitted = invoke(tmp_path, "call", payload={**envelope, "action": "submitBatch", "requests": requests})
    tasks = submitted["result"]["tasks"]
    assert len(tasks) == 3
    request = {**envelope, "action": "statusBatch", "taskIds": [task["taskId"] for task in tasks]}

    pretty = invoke_process(tmp_path, "call", payload=request)
    compact = invoke_process(tmp_path, "call", "--compact", payload=request)
    assert pretty.returncode == compact.returncode == 0
    assert json.loads(pretty.stdout) == json.loads(compact.stdout) == submitted
    assert b"\n  " in pretty.stdout
    assert len(compact.stdout.splitlines()) == 1
    assert len(compact.stdout) < len(pretty.stdout)


def test_compact_cli_preserves_redacted_error_with_ascii_stdio(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONIOENCODING", "ascii")
    (tmp_path / "SupervisedExecution").touch()
    token = "x" * 43
    private_task_id = "private-task-not-for-output"
    request = {
        "schemaVersion": 1, "token": token, "action": "statusBatch", "taskIds": [private_task_id],
    }

    pretty = invoke_process(tmp_path, "call", payload=request)
    compact = invoke_process(tmp_path, "call", "--compact", payload=request)
    assert pretty.returncode == compact.returncode == 1
    assert pretty.stdout.isascii() and compact.stdout.isascii()
    response = json.loads(compact.stdout)
    assert json.loads(pretty.stdout) == response
    assert_execution_error(response, "unavailable")
    assert "indisponível" in response["error"]["message"]
    assert len(compact.stdout.splitlines()) == 1
    assert len(compact.stdout) < len(pretty.stdout)
    for private in (token, private_task_id, str(tmp_path)):
        assert private not in response["error"]["message"]


def test_batch_cli_preserves_order_authorization_and_replay(batch_cli):
    call, submission = batch_cli
    discovery = call("discover")["result"]
    assert set(discovery) == {"capabilities"}
    assert discovery["capabilities"][0]["id"] == "skill.validate"
    assert call("discoverBatch")["result"] == {
        "maxItems": 8,
        "actions": ["submitBatch", "statusBatch"],
        "maxEnvelopeBytes": 524_288,
        "framingReserveBytes": 1_789,
        "batchItemMaxBytes": 65_312,
    }

    requests = [submission("first"), submission("second")]
    queued = call("submitBatch", requests=requests)["result"]
    tasks = queued["tasks"]
    assert [task["requestId"] for task in tasks] == ["first", "second"]
    assert all(task["state"] == "queued" and task["result"] is None for task in tasks)
    assert all(request["grantId"] not in json.dumps(queued) for request in requests)
    first, second = (task["taskId"] for task in tasks)
    assert first != second
    assert call("submitBatch", requests=requests)["result"] == queued
    assert [event["state"] for event in call("events", taskId=first)["result"]["events"]] == ["queued"]

    completed = call("start", taskId=first)["result"]
    assert completed["state"] == "completed"
    assert completed["result"]["counts"]["error"] == 0
    cancelled = call("cancel", taskId=second)["result"]
    assert cancelled["state"] == "cancelled"
    assert call("statusBatch", taskIds=[second, first])["result"] == {"tasks": [cancelled, completed]}
    assert call("submitBatch", requests=requests)["result"] == {"tasks": [completed, cancelled]}
    assert [event["state"] for event in call("audit", taskId=first)["result"]["events"]] == [
        "queued", "running", "completed",
    ]
    assert [event["state"] for event in call("audit", taskId=second)["result"]["events"]] == [
        "queued", "cancelled",
    ]


def test_submit_batch_rolls_back_prior_item_when_later_item_is_refused(batch_cli):
    call, submission = batch_cli
    first = submission("own")
    foreign = submission("foreign", consumer="other-host")
    denied = call("submitBatch", requests=[first, foreign])
    assert_execution_error(denied, "forbidden")
    assert all(item["grantId"] not in json.dumps(denied) for item in (first, foreign))

    second = submission("second")
    malformed = {**second, "context": {**second["context"], "extra": "must be refused"}}
    assert_execution_error(call("submitBatch", requests=[first, malformed]), "invalid-request")

    # A new fingerprint can use the original request ID and grant after rollback.
    updated = {**first, "context": {"text": "Different validation context"}}
    queued = call("submit", **updated)["result"]
    assert queued["requestId"] == first["requestId"]
    assert queued["state"] == "queued"
    assert call("submit", consumer="other-host", **foreign)["result"]["state"] == "queued"
    assert call("submit", **second)["result"]["state"] == "queued"


def test_batch_cli_rejects_duplicates_and_enforces_the_size_limit(batch_cli):
    call, submission = batch_cli
    requests = [submission(f"request-{index}") for index in range(8)]
    first, second = requests[:2]
    duplicate_request = {**second, "requestId": first["requestId"]}
    duplicate_grant = {**second, "grantId": first["grantId"]}
    too_many = requests + [{**first, "requestId": "request-8", "grantId": "unassigned-grant"}]
    for invalid in ([], too_many, [first, duplicate_request], [first, duplicate_grant]):
        assert_execution_error(call("submitBatch", requests=invalid), "invalid-request")

    tasks = call("submitBatch", requests=requests)["result"]["tasks"]
    assert [task["requestId"] for task in tasks] == [item["requestId"] for item in requests]
    task_ids = [task["taskId"] for task in tasks]
    assert call("statusBatch", taskIds=task_ids)["result"] == {"tasks": tasks}
    for invalid in ([], task_ids + ["unassigned-task"], [task_ids[0], task_ids[0]]):
        assert_execution_error(call("statusBatch", taskIds=invalid), "invalid-request")


def test_status_batch_refuses_foreign_task_without_releasing_partial_data(batch_cli):
    call, submission = batch_cli
    own = call("submit", **submission("own"))["result"]
    foreign = call("submit", consumer="other-host", **submission("foreign", consumer="other-host"))["result"]

    for consumer, task_ids in [
        ("lia-project", [own["taskId"], foreign["taskId"]]),
        ("other-host", [foreign["taskId"], own["taskId"]]),
    ]:
        assert_execution_error(call("statusBatch", consumer=consumer, taskIds=task_ids), "not-found")

    assert call("statusBatch", taskIds=[own["taskId"]])["result"] == {"tasks": [own]}
    assert call("statusBatch", consumer="other-host", taskIds=[foreign["taskId"]])["result"] == {"tasks": [foreign]}


@pytest.fixture
def broker_calls(tmp_path):
    broker = execution.Broker(tmp_path)
    token = broker.provision("lia-project")["token"]

    def call(action, **fields):
        return broker.call({"schemaVersion": 1, "token": token, "action": action, **fields})

    def submit():
        grant = broker.grant("lia-project", 60)
        return call("submit", requestId="example", grantId=grant["grantId"],
                    capability="skill.validate", context={"text": "bound context"})["taskId"]

    return call, submit


def test_expired_grant_cannot_start(broker_calls, monkeypatch):
    call, submit = broker_calls
    time_at_submit = execution.time.time()
    task_id = submit()
    monkeypatch.setattr(execution.time, "time", lambda: time_at_submit + 61)
    task = call("start", taskId=task_id)
    assert task["state"] == "failed"
    assert task["error"] == {"code": "grant-expired"}
    assert task["result"] is None


def test_validator_failure_does_not_expose_details(broker_calls, monkeypatch):
    call, submit = broker_calls

    def failing_validator(_):
        raise RuntimeError("private failure detail")

    monkeypatch.setattr(execution, "validate_skill", failing_validator)
    task_id = submit()
    task = call("start", taskId=task_id)
    assert task["state"] == "failed"
    assert task["error"] == {"code": "execution-failed"}
    assert task["result"] is None
    assert "private failure detail" not in json.dumps(call("events", taskId=task_id))


def test_running_cancel_discards_validator_result(broker_calls, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    call, submit = broker_calls
    running, release = Event(), Event()

    def wait_in_validator(_):
        running.set()
        assert release.wait(5)
        return []

    monkeypatch.setattr(execution, "validate_skill", wait_in_validator)
    task_id = submit()
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(call, "start", taskId=task_id)
        try:
            assert running.wait(5)
            assert call("status", taskId=task_id)["state"] == "running"
            assert call("cancel", taskId=task_id)["state"] == "cancelled"
        finally:
            release.set()
        cancelled = result.result(timeout=5)
    assert cancelled["state"] == "cancelled"
    assert cancelled["result"] is None
    assert [event["state"] for event in call("events", taskId=task_id)["events"]] == [
        "queued", "running", "cancelled",
    ]


@pytest.fixture
def recovery_cli(tmp_path):
    broker = execution.Broker(tmp_path / "SupervisedExecution")
    token = broker.provision("lia-project")["token"]
    other = broker.provision("other-host")["token"]
    grant = broker.grant("lia-project", 60)
    text = "---\nname: sample\ndescription: Recovery test\n---\n\nPrivate recovery sentinel.\n"

    def payload(action, bearer=token, **fields):
        return {"schemaVersion": 1, "token": bearer, "action": action, **fields}

    def call(action, **fields):
        response = invoke(tmp_path, "call", payload=payload(action, **fields))
        output = json.dumps(response)
        assert all(secret not in output for secret in (token, other, "Private recovery sentinel"))
        return response

    queued = call("submit", requestId="recovery-request", grantId=grant["grantId"],
                  capability="skill.validate", context={"text": text})["result"]
    return broker, call, payload, other, text, queued


def test_recovers_same_task_after_real_executor_process_is_terminated(tmp_path, recovery_cli):
    import sqlite3
    import time
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing

    broker, call, payload, other, text, queued = recovery_cli
    task_id = queued["taskId"]
    discovery = call("discoverRecovery")["result"]
    assert discovery == {
        "leaseSeconds": 5, "maxAttempts": 2,
        "actions": ["lookupRequest", "startRecoverable", "recover"],
    }
    assert call("lookupRequest", requestId="recovery-request")["result"] == queued

    # A real second process holds the same SQLite-backed task in the validator.
    # Its readiness line comes only after the running transaction commits.
    worker = """
import json
from pathlib import Path
import sys
from lia_agenthub.adapters import supervised_execution as execution

def await_parent(_text):
    print('validator-entered', flush=True)
    sys.stdin.buffer.readline()
    raise RuntimeError('parent should have terminated the process')

execution.validate_skill = await_parent
execution.Broker(Path(sys.argv[1])).call(json.loads(sys.stdin.buffer.readline()))
"""
    process = subprocess.Popen(
        [sys.executable, "-c", worker, str(broker.db.parent)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env={**os.environ, "PYTHONPATH": str(PROJECT_ROOT / "src")},
    )
    try:
        process.stdin.write(json.dumps(payload("startRecoverable", taskId=task_id)).encode() + b"\n")
        process.stdin.flush()
        with ThreadPoolExecutor(max_workers=1) as reader:
            ready = reader.submit(process.stdout.readline)
            try:
                assert ready.result(timeout=10).strip() == b"validator-entered"
            finally:
                if process.poll() is None:
                    process.kill()
        assert process.wait(timeout=10) != 0
        assert process.stderr.read() == b""
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        for stream in (process.stdin, process.stdout, process.stderr):
            stream.close()

    with closing(sqlite3.connect(broker.db)) as db:
        state, context, deadline = db.execute(
            "SELECT state,context,deadline FROM tasks WHERE id=?", (task_id,),
        ).fetchone()
        last_event_at = db.execute("SELECT MAX(at) FROM events WHERE task_id=?", (task_id,)).fetchone()[0]
    assert (state, context) == ("running", None)
    assert last_event_at < deadline
    assert_execution_error(call("lookupRequest", bearer=other, requestId="recovery-request"), "not-found")
    assert_execution_error(call("recover", bearer=other, taskId=task_id, context={"text": text}), "not-found")
    assert_execution_error(call("recover", taskId=task_id, context={"text": "changed"}), "conflict")
    assert_execution_error(call("recover", taskId=task_id, context={"text": text, "path": "elsewhere"}),
                           "invalid-request")
    # The audit clock is integral. Its next second bounds when the five-second
    # lease can end, so the real CLI below can claim without a test clock.
    time.sleep(max(0, last_event_at + 1 + discovery["leaseSeconds"] - time.time()))
    done = call("recover", taskId=task_id, context={"text": text})["result"]
    assert done["state"] == "completed"
    assert done["taskId"] == task_id
    assert done["result"] == {"counts": execution.summarize(execution.validate_skill(text))}
    assert call("lookupRequest", requestId="recovery-request")["result"] == done
    assert call("recover", taskId=task_id, context={"text": text})["result"] == done
    audit = call("audit", taskId=task_id)["result"]["events"]
    assert [event["state"] for event in audit] == ["queued", "running", "running", "completed"]
    assert [event["sequence"] for event in audit] == [1, 2, 3, 4]
    assert all(event["code"] is None for event in audit)


def test_recovery_fences_original_worker_and_limits_attempts(broker_calls, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Lock
    from types import SimpleNamespace

    call, submit = broker_calls
    now = [execution.time.time()]
    monkeypatch.setattr(execution, "time", SimpleNamespace(time=lambda: now[0]))
    original_entered, recovery_entered = Event(), Event()
    release_original, release_recovery = Event(), Event()
    invoked, guard = [], Lock()
    validator = execution.validate_skill

    def wait_in_validator(text):
        with guard:
            invoked.append(text)
            attempt = len(invoked)
        if attempt == 1:
            original_entered.set()
            if release_original.wait(10):
                raise ValueError("discarded original result")
        elif attempt == 2:
            recovery_entered.set()
            if release_recovery.wait(10):
                return validator(text)
        raise AssertionError("unexpected validation attempt or unreleased test barrier")

    monkeypatch.setattr(execution, "validate_skill", wait_in_validator)
    task_id = submit()
    fields = {"taskId": task_id, "context": {"text": "bound context"}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        original = pool.submit(call, "startRecoverable", taskId=task_id)
        try:
            assert original_entered.wait(5)
            with pytest.raises(execution.ExecutionError) as before:
                call("recover", **fields)
            assert before.value.code == "lease-active"
            now[0] += 6
            recovering = pool.submit(call, "recover", **fields)
            assert recovery_entered.wait(5)
            with pytest.raises(execution.ExecutionError) as duplicate:
                call("recover", **fields)
            assert duplicate.value.code == "lease-active"
            now[0] += 6
            with pytest.raises(execution.ExecutionError) as exhausted:
                call("recover", **fields)
            assert exhausted.value.code == "recovery-exhausted"
            release_original.set()
            stale = original.result(timeout=5)
            assert stale["state"] == "running"
            assert stale["result"] is None and stale["error"] is None
        finally:
            release_original.set()
            release_recovery.set()
        recovered = recovering.result(timeout=5)
    assert recovered["state"] == "completed"
    assert call("status", taskId=task_id) == recovered
    assert invoked == ["bound context", "bound context"]


@pytest.mark.parametrize("terminal_reason", ["cancel", "original-deadline", "grant-deadline"])
def test_recovery_preserves_original_deadline_and_cancellation(tmp_path, monkeypatch, terminal_reason):
    from types import SimpleNamespace

    broker = execution.Broker(tmp_path)
    token = broker.provision("lia-project")["token"]
    now = [execution.time.time()]
    monkeypatch.setattr(execution, "time", SimpleNamespace(time=lambda: now[0]))
    grant = broker.grant("lia-project", 12 if terminal_reason == "grant-deadline" else 120)
    context = {"text": "bound context"}

    def call(action, **fields):
        return broker.call({"schemaVersion": 1, "action": action, "token": token, **fields})

    task_id = call("submit", requestId="request", grantId=grant["grantId"],
                   capability=execution.CAPABILITY, context=context)["taskId"]
    original_start = now[0]
    invocations = []

    def simulate_worker(text):
        invocations.append(text)
        if len(invocations) == 1:
            # BaseException interrupts the executor with running state committed.
            raise KeyboardInterrupt
        if terminal_reason == "cancel":
            assert call("cancel", taskId=task_id)["state"] == "cancelled"
        elif terminal_reason == "grant-deadline":
            now[0] = grant["expiresAt"]
        else:
            now[0] = original_start + 30
        return []

    monkeypatch.setattr(execution, "validate_skill", simulate_worker)
    with pytest.raises(KeyboardInterrupt):
        call("startRecoverable", taskId=task_id)
    now[0] += 6
    expired = call("recover", taskId=task_id, context=context)
    expected = ("cancelled", "cancelled") if terminal_reason == "cancel" else ("failed", "execution-timeout")
    assert (expired["state"], expired["error"]["code"]) == expected
    assert expired["result"] is None
    assert call("recover", taskId=task_id, context=context) == expired
    assert call("lookupRequest", requestId="request") == expired
    assert invocations == ["bound context", "bound context"]


def test_recovery_does_not_enable_legacy_start_or_accept_extra_fields(recovery_cli):
    _, call, _, _, text, queued = recovery_cli
    task_id = queued["taskId"]
    assert_execution_error(call("recover", taskId=task_id, context={"text": text}), "not-recoverable")
    assert_execution_error(call("recover", taskId=task_id, context={"text": text}, path="elsewhere"),
                           "invalid-request")
    assert_execution_error(call("startRecoverable", taskId=task_id, shell="unexpected"), "invalid-request")
    assert_execution_error(call("lookupRequest", requestId="../other"), "invalid-request")
    assert call("start", taskId=task_id)["result"]["state"] == "completed"
    assert_execution_error(call("recover", taskId=task_id, context={"text": text}), "not-recoverable")
