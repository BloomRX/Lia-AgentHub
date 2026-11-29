"""Compare two paths through the real supervised CLI using synthetic Skills."""

from __future__ import annotations

from argparse import ArgumentParser
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter


REPO = Path(__file__).resolve().parents[2]
CONSUMER = "benchmark"
TASK_COUNT = 8


def invoke(root, args, payload=None):
    input_bytes = b"" if payload is None else json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    start = perf_counter()
    proc = subprocess.run(
        [sys.executable, "-m", "lia_agenthub", "--home", str(root), *args],
        input=input_bytes,
        capture_output=True,
        cwd=REPO,
        env={**os.environ, "PYTHONPATH": str(REPO / "src")},
        timeout=40,
        check=False,
    )
    duration = perf_counter() - start
    response = json.loads(proc.stdout)
    if proc.returncode or response.get("ok") is not True:
        raise RuntimeError(f"Falha na CLI ({proc.returncode}).")
    return response["result"], (len(input_bytes), len(proc.stdout), duration)


def measure(batch, *, compact=False):
    with TemporaryDirectory(prefix="lia-hub-batch-") as directory:
        root = Path(directory)
        operator, _ = invoke(root, ["execution", "init"])
        consumer, _ = invoke(root, ["execution", "provision", CONSUMER], operator)
        samples = []
        requests = []
        for i in range(TASK_COUNT):
            grant, _ = invoke(root, ["execution", "grant", CONSUMER, "--ttl", "300"], operator)
            text = (
                f"---\nname: bench-{i}\ndescription: Validação sintética número {i}\n---\n# Tarefa\n"
                if i % 2 == 0 else f"# Texto sem cabeçalho {i}\n"
            )
            requests.append({
                "requestId": f"bench-{i}",
                "grantId": grant["grantId"],
                "capability": "skill.validate",
                "context": {"text": text},
            })

        def call(action, *, measured=True, **fields):
            request = {"schemaVersion": 1, "action": action, "token": consumer["token"], **fields}
            args = ["execution", "call"]
            if compact and measured:
                args.append("--compact")
            result, sample = invoke(root, args, request)
            if measured:
                samples.append(sample)
            return result

        if batch:
            queued = call("submitBatch", requests=requests)["tasks"]
        else:
            queued = [call("submit", **item) for item in requests]
        for task in queued:
            call("start", measured=False, taskId=task["taskId"])
        if batch:
            completed = call("statusBatch", taskIds=[task["taskId"] for task in queued])["tasks"]
        else:
            completed = [call("status", taskId=task["taskId"]) for task in queued]
        if [task["requestId"] for task in completed] != [item["requestId"] for item in requests]:
            raise RuntimeError("A ordem dos resultados mudou.")
        if any(task["state"] != "completed" or task["error"] is not None for task in completed):
            raise RuntimeError("O validador não concluiu todas as tarefas.")
        quality = [task["result"]["counts"] for task in completed]
        if any((counts["error"] > 0) != (index % 2 == 1) for index, counts in enumerate(quality)):
            raise RuntimeError("O resultado esperado da validação mudou.")

    return {
        "calls": len(samples),
        "requestBytes": sum(item[0] for item in samples),
        "responseBytes": sum(item[1] for item in samples),
        "wallMs": round(sum(item[2] for item in samples) * 1000, 2),
    }, quality


def main():
    parser = ArgumentParser()
    parser.add_argument("--repetitions", type=int, choices=range(1, 11), default=3)
    parser.add_argument("--compare-compact", action="store_true")
    args = parser.parse_args()

    individual = []
    batch = []
    compact = []
    for i in range(args.repetitions):
        if i % 2 == 0:
            baseline, expected = measure(batch=False)
            trial, found = measure(batch=True)
        else:
            trial, found = measure(batch=True)
            baseline, expected = measure(batch=False)
        if found != expected:
            raise RuntimeError("As contagens do validador diferem.")
        individual.append(baseline)
        batch.append(trial)
        if args.compare_compact:
            trial, found = measure(batch=True, compact=True)
            if found != expected:
                raise RuntimeError("As contagens do validador diferem no modo compacto.")
            compact.append(trial)

    def summary(runs):
        return {"runs": runs, "medianWallMs": median(item["wallMs"] for item in runs)}

    report = {
        "scope": "submit + status; preparação e start individual fora da medição",
        "tasksPerRun": TASK_COUNT,
        "repetitions": args.repetitions,
        "individual": summary(individual),
        "batch": summary(batch),
        "validationCountsEquivalent": True,
        "llmTokensMeasured": False,
        "billingCostMeasured": False,
    }
    if compact:
        report["batchCompact"] = summary(compact)
    print(json.dumps(report, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
