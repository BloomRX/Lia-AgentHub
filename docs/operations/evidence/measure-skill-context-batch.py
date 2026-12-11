"""Measure repeated reads and batch reads against the same local Skill pin."""

import json
import platform
import random
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from lia_agenthub.adapters import skill_consumer as consumer


REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO / "docs" / "examples"), str(REPO / "tests" / "integration")]
from selective_skill_context_benchmark import MEMBER, digest
from test_skill_context_batch import CONTENTS, pack_context_fixture


REPETITIONS = 9


def measure(lock, package, members, mode):
    calls = 0

    def counted_read(*args, **kwargs):
        nonlocal calls
        calls += 1
        return reader(*args, **kwargs)

    reader = consumer.read_context if mode == "before" else consumer.read_contexts
    with (
        patch.object(consumer, "_available_package", wraps=consumer._available_package) as available,
        patch.object(consumer, "_pinned_package", wraps=consumer._pinned_package) as verify,
    ):
        start = perf_counter_ns()
        if mode == "before":
            responses = [counted_read(lock, package, member) for member in members]
            items = responses
        else:
            batch = counted_read(lock, package, members)
            responses = [batch]
            items = batch["items"]
        elapsed = perf_counter_ns() - start

    if mode == "after":
        assert not batch["skipped"]
        assert batch["totalBytes"] == sum(item["bytes"] for item in items)
    return items, {
        "calls": calls,
        "availabilityChecks": available.call_count,
        "packageVerifications": verify.call_count,
        "contextBytesReturned": sum(item["bytes"] for item in items),
        "jsonBytesReturned": sum(len(json.dumps(result, ensure_ascii=True, indent=2)) + 1 for result in responses),
        "wallMs": elapsed / 1_000_000,
    }


def compare(lock, package, members, contents):
    samples = {"before": [], "after": []}
    for index in range(REPETITIONS):
        order = ("before", "after") if index % 2 == 0 else ("after", "before")
        for mode in order:
            items, sample = measure(lock, package, members, mode)
            assert [item["path"] for item in items] == members
            for member, item in zip(members, items):
                content = contents[member]
                assert item["text"].encode() == content
                assert item["bytes"] == len(content) and item["sha256"] == digest(content)
            expected_calls = len(members) if mode == "before" else 1
            assert sample["calls"] == sample["availabilityChecks"] == sample["packageVerifications"] == expected_calls
            samples[mode].append(sample)

    result = {"members": members}
    for mode, runs in samples.items():
        metrics = {key: value for key, value in runs[0].items() if key != "wallMs"}
        assert all(all(run[key] == value for key, value in metrics.items()) for run in runs)
        result[mode] = {**metrics, "medianWallMs": round(median(run["wallMs"] for run in runs), 3),
                        "wallMsSamples": [round(run["wallMs"], 3) for run in runs]}
    return result


def main():
    contents = {"SKILL.md": CONTENTS["SKILL.md"], MEMBER: CONTENTS[MEMBER]}
    for index in range(6):
        contents[f"references/trecho-{index}.txt"] = f"Trecho {index} para inspeção local.\n".encode()
    members = list(contents)
    random_bytes = random.Random(6)
    for index in range(6):
        contents[f"assets/fixture-{index}.bin"] = random_bytes.randbytes(512 * 1024)

    with TemporaryDirectory(prefix=".m3-skill-context-", dir=REPO) as temporary:
        lock, package, pin = pack_context_fixture(Path(temporary), contents)
        report = {
            "evidence": "EXECUTED",
            "measuredAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "baseCommit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip(),
            "revision": "working tree on top of baseCommit",
            "python": platform.python_version(),
            "platform": platform.platform(),
            "repetitionsPerMode": REPETITIONS,
            "scope": "API calls in one process, alternating order; fixture setup, process startup and JSON encoding excluded from timings",
            "jsonByteScope": "ASCII JSON with CLI formatting and one LF per response, computed outside timings",
            "packageBytes": package.stat().st_size,
            "packageSha256": pin["packageSha256"],
            "treeSha256": pin["treeSha256"],
            "runs": {count: compare(lock, package, members[:count], contents) for count in (1, 3, 8)},
        }
    output = Path(__file__).with_name("skill-context-batch-measure.json")
    output.write_text(json.dumps(report, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    print(f"Evidence written to {output.name}")


if __name__ == "__main__":
    main()
