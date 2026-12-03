"""Exercise concurrent reads and revocation against the existing Hub API."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import platform
from tempfile import TemporaryDirectory
from threading import Barrier, Lock

from selective_skill_context_benchmark import MEMBER, prepare
from lia_agenthub.adapters.skill_consumer import ContextBudgetExceeded, read_context


def run_threads(read):
    ready = Barrier(3)

    def worker(_):
        ready.wait(timeout=5)
        return read()

    with ThreadPoolExecutor(max_workers=3) as executor:
        return list(executor.map(worker, range(3)))


def probe(root):
    pin, package, text = prepare(root)
    expected_sha = hashlib.sha256(text).hexdigest()
    allowance = 1024
    balance = allowance
    lock = Lock()

    def selected(max_bytes):
        receipt = read_context(pin, package, MEMBER, max_bytes=max_bytes)
        assert receipt["text"].encode() == text and receipt["sha256"] == expected_sha
        return receipt["bytes"]

    def serialized():
        nonlocal balance
        # Simulated host turn. Hold the lock through validation and debit.
        with lock:
            try:
                size = selected(balance)
            except ContextBudgetExceeded:
                return 0
            balance -= size
            return size

    independent = run_threads(lambda: selected(allowance))
    turn = sorted(run_threads(serialized), reverse=True)
    assert independent == [384, 384, 384]
    assert turn == [384, 384, 0] and balance == 256

    pin_data = json.loads(pin.read_bytes())
    revoked = {key: pin_data[key] for key in ("skillId", "revision", "treeSha256")}
    revocations = root / "revocations.json"
    revocations.write_text(json.dumps({"revocationVersion": 1, "revisions": [revoked]}), encoding="utf-8")
    modified_package = root / "modified.lia-capability"
    modified_package.write_bytes(package.read_bytes() + b"\x00")
    failures = {}
    for name, candidate, options, diagnostic in [
        ("revocation", package, {"revocations": revocations}, "revogada"),
        ("package_change", modified_package, {}, "SHA-256 do pacote diverge"),
    ]:
        try:
            read_context(pin, candidate, MEMBER, max_bytes=balance, **options)
        except ValueError as error:
            assert diagnostic in str(error), str(error)
            failures[name] = str(error)
        else:
            raise AssertionError(name)
    return {
        "python": platform.python_version(),
        "budgetBytes": allowance,
        "independentConcurrentBytes": independent,
        "serializedTurnBytes": turn,
        "remainingBytes": balance,
        "memberSha256": expected_sha,
        "diagnosticsPreserved": failures,
        "persistentCacheTested": False,
        "llmTokensMeasured": False,
    }


if __name__ == "__main__":
    with TemporaryDirectory(prefix="lia-hub-context-concurrency-") as temporary:
        print(json.dumps(probe(Path(temporary)), indent=2, ensure_ascii=True))
