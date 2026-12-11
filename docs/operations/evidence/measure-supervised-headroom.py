"""Measure the same inputs through the baseline and working-tree CLIs."""

from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[3]
BASELINE = "58c5afe5c05f38d7d89b061d08d3b95e84510c58"
OUTPUT = Path(__file__).with_name("supervised-headroom-measure.json")
CONSUMER = "measure-headroom"
MAX_ENVELOPE_BYTES = 524_288
BATCH_MAX_ITEMS = 8


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def materialize_baseline(directory):
    paths = git("ls-tree", "-rz", "--name-only", BASELINE, "--", "src/lia_agenthub")
    for name in paths.decode("utf-8").rstrip("\0").split("\0"):
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(git("show", f"{BASELINE}:{name}"))
    return directory / "src"


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def envelope(token, action, **fields):
    return {"schemaVersion": 1, "token": token, "action": action, **fields}


def submission(index, grant_id, text):
    return {
        "requestId": f"{index:064d}",
        "grantId": grant_id,
        "capability": "skill.validate",
        "context": {"text": text},
    }


def framing_bytes():
    requests = [submission(index, f"{index:064d}", "") for index in range(BATCH_MAX_ITEMS)]
    return len(encode(envelope("a" * 43, "submitBatch", requests=requests)))


def cli(source, home, *args, raw=b""):
    completed = subprocess.run(
        [sys.executable, "-m", "lia_agenthub", "--home", str(home), "execution", *args],
        input=raw, capture_output=True, cwd=ROOT, timeout=15, check=False,
        env={**os.environ, "PYTHONPATH": str(source), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"},
    )
    response = json.loads(completed.stdout)
    if completed.stderr or response.get("schemaVersion") != 1 or completed.returncode != (0 if response["ok"] else 1):
        raise RuntimeError(f"Unexpected execution {args[0]} response or exit status.")
    return completed.returncode, response


def counts(home):
    db_path = home / "SupervisedExecution" / "supervised-execution-v1.sqlite3"
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        tasks, grants, consumed = db.execute(
            """SELECT (SELECT count(*) FROM tasks),
                      (SELECT count(*) FROM grants),
                      (SELECT count(*) FROM grants JOIN tasks ON grants.id = tasks.grant_id)"""
        ).fetchone()
    return {"tasks": tasks, "grantsIssued": grants, "grantsConsumed": consumed}


def measure(source, directory, cases):
    results = {}
    for name, action, item_count, text in cases:
        home = directory / name
        _, initialized = cli(source, home, "init")
        admin = encode(initialized["result"])
        _, provisioned = cli(source, home, "provision", CONSUMER, raw=admin)
        token = provisioned["result"]["token"]
        if not results:
            _, discovered = cli(
                source, home, "call", "--compact", raw=encode(envelope(token, "discoverBatch")),
            )
        requests = []
        for index in range(item_count):
            _, granted = cli(source, home, "grant", CONSUMER, "--ttl", "300", raw=admin)
            requests.append(submission(index, granted["result"]["grantId"], text))
        fields = requests[0] if action == "submit" else {"requests": requests}
        raw = encode(envelope(token, action, **fields))
        before = counts(home)
        exit_code, response = cli(source, home, "call", "--compact", raw=raw)
        results[name] = {
            "accepted": response["ok"],
            "exitCode": exit_code,
            "error": response.get("error"),
            "envelopeBytes": len(raw),
            "countsBefore": before,
            "countsAfter": counts(home),
        }
    return {"discoverBatch": discovered["result"], "cases": results}


def source_hashes(source):
    paths = ("lia_agenthub/cli.py", "lia_agenthub/adapters/supervised_execution.py")
    return {path: sha256((source / path).read_bytes()).hexdigest() for path in paths}


def main():
    reserve = framing_bytes()
    limit = (MAX_ENVELOPE_BYTES - reserve) // BATCH_MAX_ITEMS
    cases = [
        ("batch_ascii_decoded_limit", "submitBatch", BATCH_MAX_ITEMS, "a" * 65_536),
        ("batch_at_serialized_limit", "submitBatch", BATCH_MAX_ITEMS, "a" * limit),
        ("batch_escaped_controls", "submitBatch", 1, "\x01" * 10_923),
        ("individual_decoded_limit", "submit", 1, "a" * 65_536),
    ]
    with TemporaryDirectory(prefix="lia-headroom-") as temp:
        directory = Path(temp)
        baseline_source = materialize_baseline(directory / "baseline")
        current_source = ROOT / "src"
        before = measure(baseline_source, directory / "before", cases)
        after = measure(current_source, directory / "after", cases)
        report = {
            "measuredAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "environment": {
                "platform": platform.platform(),
                "python": platform.python_version(),
                "sqlite": sqlite3.sqlite_version,
            },
            "maxEnvelopeBytes": MAX_ENVELOPE_BYTES,
            "framingReserveBytes": reserve,
            "batchItemMaxBytes": limit,
            "inputs": {
                name: {
                    "action": action,
                    "items": item_count,
                    "decodedUtf8BytesPerItem": len(text.encode("utf-8")),
                    "serializedJsonBytesPerItem": len(encode(text)) - 2,
                } for name, action, item_count, text in cases
            },
            "before": {"commit": BASELINE, "sourceSha256": source_hashes(baseline_source), **before},
            "after": {
                "baseCommit": git("rev-parse", "HEAD").decode("ascii").strip(),
                "sourceSha256": source_hashes(current_source),
                **after,
            },
        }
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(OUTPUT.relative_to(ROOT))


if __name__ == "__main__":
    main()
