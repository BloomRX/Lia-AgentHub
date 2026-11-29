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
    assert call("discoverBatch")["result"] == {"maxItems": 8, "actions": ["submitBatch", "statusBatch"]}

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
