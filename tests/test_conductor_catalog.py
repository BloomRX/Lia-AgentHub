import json
from hashlib import sha256
from pathlib import Path

from lia_agenthub.adapters.index_builder import validate_index
from lia_agenthub.adapters.skill_consumer import read_context


def test_official_conductor_capability_is_data_only_and_selective():
    catalog = Path(__file__).resolve().parents[1] / "catalog/lia-conductor"
    index = json.loads((catalog / "index.json").read_bytes())
    descriptor = json.loads((catalog / "runtime.json").read_bytes())
    assert not validate_index(index)
    entry, = index["capabilities"]
    assert (entry["id"], entry["package"], entry["version"]) == (
        descriptor["capability_id"], descriptor["package"], descriptor["version"])
    assert entry["containsScripts"] is False
    lock = catalog / "skill-lock.json"
    package = catalog / entry["package"]
    selected = read_context(lock, package, descriptor["member"], max_bytes=4096)
    assert selected["sha256"] == descriptor["member_sha256"]
    assert sha256(selected["text"].encode()).hexdigest() == selected["sha256"]
    reference = json.loads(selected["text"].split("\n" + chr(96)*3 + "json\n", 1)[1].rsplit(chr(96)*3, 1)[0])
    assert reference["sha256"] == descriptor["sha256"]
    assert reference["repository"] == "BloomRX/Lia-Conductor"
    assert selected["bytes"] < 4096
