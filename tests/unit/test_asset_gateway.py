import json
import sys
import time
from dataclasses import replace

import pytest

from lia_agenthub.adapters import asset_bank_gateway as assets
from lia_agenthub.adapters.supervised_execution import Broker

SHA = "a" * 64
REF = "forge-local:input/rocha.png"
STUB = """
import json
import os
import subprocess
import sys
import time
from pathlib import Path

op = sys.argv[1]
args = dict(zip(sys.argv[2::2], sys.argv[3::2]))
req = json.loads(args["--json"])
with Path("invocations").open("a", encoding="utf-8") as f:
    f.write(json.dumps({"op": op, "flags": args, "env": sorted(os.environ)}) + "\\n")
code = Path("exit-code")
response = Path("response")
if response.exists():
    print(response.read_text(encoding="utf-8"))
    sys.exit(int(code.read_text()) if code.exists() else 0)
if req.get("text") == "slow":
    child = subprocess.Popen([sys.executable, "-c",
        "import time; from pathlib import Path; time.sleep(1.8); Path('child-survived').touch()"])
    Path("child-started").touch()
    time.sleep(1.8)
    Path("parent-survived").touch()
elif req.get("text") == "flood":
    print("x" * 200_000)
    time.sleep(10)
else:
    results = {
        "search": {"items": []}, "providers": {"providers": []},
        "preview": {"ref": req.get("ref"), "name": "Rocha", "kind": "texture", "licenseStatus": "unknown"},
        "get": {"sha256": "a" * 64, "state": "cached", "provenance": [], "revisions": []},
        "acquire": {"ref": req.get("ref"), "sha256": "a" * 64, "bytes": 40, "state": "cached",
                    "revision": {"assetKey": req.get("ref"), "number": 1}},
        "validate": {"sha256": "a" * 64, "state": "validated", "passed": 4, "checks": []},
        "promote": {"sha256": "a" * 64, "assetId": "ab-1", "version": "v1", "path": "input/rocha.png"},
    }
    print(json.dumps({"v": 1, **results[op]}))
"""


@pytest.fixture
def gateway(tmp_path):
    folder = tmp_path / "scripts"
    folder.mkdir()
    (folder / "asset-bank.mjs").write_text(STUB, encoding="utf-8")
    root = tmp_path / "ledger"
    broker = Broker(root)
    operator = broker.initialize()["operatorToken"]
    broker.authorize_operator(operator)
    token = broker.provision("agent")["token"]
    authority = assets.AssetAuthority(root)
    config = assets.ForgeConfig(tmp_path, sys.executable, tmp_path / "catalog.sqlite",
                                tmp_path / "project", tmp_path / "bank")
    logs = tmp_path / "logs"

    class Fixture:
        def grant(self, *scopes, ttl=60, remote=None):
            return authority.grant_assets(operator, "agent", scopes, ttl, remote)

        def call(self, op, req=None, **envelope):
            return self.gateway.call(lambda: {
                "schemaVersion": 1, "op": op, "token": token,
                "req": {} if req is None else req, **envelope,
            })

        def invocations(self):
            p = tmp_path / "invocations"
            return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []

        def respond(self, response, code=0):
            (tmp_path / "response").write_text(
                response if isinstance(response, str) else assets.compact(response), encoding="utf-8")
            (tmp_path / "exit-code").write_text(str(code))

    fixture = Fixture()
    fixture.config = config
    fixture.gateway = assets.AssetGateway(authority, logs, lambda: fixture.config)
    fixture.authority = authority
    fixture.operator = operator
    fixture.token = token
    fixture.tmp = tmp_path
    fixture.logs = logs
    return fixture


def denied(op, scope):
    return {"ok": False, "error": {"code": "permission_denied", "required": "assets." + scope, "op": op}}


def test_receipt_operations_require_operator_grants(gateway):
    read = {"sha256": SHA}
    record = {
        **read, "consumer": "unreal", "engineVersion": "5.9.0",
        "importConfig": {"summary": {}, "config": {}}, "result": "imported", "counts": {},
    }
    assert gateway.call("receipt", read) == denied("receipt", "query")
    assert gateway.call("recordConsumption", record) == denied("recordConsumption", "import")
    query = gateway.grant("query")
    assert gateway.call("recordConsumption", record) == denied("recordConsumption", "import")
    gateway.authority.revoke_assets(gateway.operator, query["grantId"])
    gateway.grant("import")
    assert gateway.call("receipt", read) == denied("receipt", "query")

    for reply in (
        gateway.call("receipt", {**read, "grant": "query"}),
        gateway.call("recordConsumption", {**record, "scopes": ["import"]}),
        gateway.call("recordConsumption", {
            **record, "importConfig": {"summary": {}, "config": {"steps": [{"authority": "host"}]}},
        }),
    ):
        assert reply == {"ok": False, "error": {"code": "invalid-request"}}
    assert gateway.invocations() == []


def test_query_grant_does_not_start_node_for_acquire(gateway):
    gateway.grant("query")
    assert gateway.call("acquire", {"ref": REF}) == denied("acquire", "download")
    assert gateway.invocations() == []
    assert gateway.call("search")["ok"]
    assert [entry["flags"]["--allow"] for entry in gateway.invocations()] == ["query"]
    log = (gateway.logs / "asset-bank.log").read_text()
    first, second = map(json.loads, log.splitlines())
    assert (first["consumer"], first["op"], first["scope"], first["decision"], first["code"]) == (
        "agent", "acquire", "assets.download", "denied", "permission_denied")
    assert second["decision"] == "allowed"
    assert gateway.token not in log and gateway.operator not in log and REF not in log


@pytest.mark.parametrize("scope, allowed, denied_ops", [
    ("download", {"acquire": {"ref": REF}, "validate": {"sha256": SHA}},
     {"search": {}, "get": {"ref": REF}, "promote": {"sha256": SHA}}),
    ("import", {"promote": {"sha256": SHA}},
     {"acquire": {"ref": REF}, "validate": {"sha256": SHA}, "search": {}}),
])
def test_independent_scopes(gateway, scope, allowed, denied_ops):
    gateway.grant(scope)
    for op, req in denied_ops.items():
        assert gateway.call(op, req) == denied(op, assets.SCOPES[op])
    assert gateway.invocations() == []
    for op, req in allowed.items():
        assert gateway.call(op, req)["ok"]
    assert [entry["flags"]["--allow"] for entry in gateway.invocations()] == [scope] * len(allowed)


def test_expiry_and_revocation(gateway, monkeypatch):
    now = time.time()
    monkeypatch.setattr(assets.time, "time", lambda: now)
    gateway.grant("download", ttl=1)
    now += 1
    assert gateway.call("acquire", {"ref": REF}) == denied("acquire", "download")
    active = gateway.grant("query", "download", "import")
    status = gateway.authority.status_assets(gateway.operator)
    assert {row["scope"] for row in status["grants"]} == {"assets.query", "assets.download", "assets.import"}
    assert {row["grantId"] for row in status["grants"]} == {active["grantId"]}
    gateway.authority.revoke_assets(gateway.operator, active["grantId"])
    assert gateway.authority.status_assets(gateway.operator) == {"grants": []}
    assert gateway.call("acquire", {"ref": REF}) == denied("acquire", "download")
    assert gateway.invocations() == []


@pytest.mark.parametrize("field", ["allow", "scope", "grant", "project", "catalog", "forge", "path", "remote"])
def test_no_agent_authority_fields(gateway, field):
    gateway.grant("query")
    for reply in (gateway.call("search", {field: "x"}), gateway.call("search", filters={field: "x"}),
                  gateway.call("search", {"filters": {field: "x"}})):
        assert reply == {"ok": False, "error": {"code": "invalid-request"}}
    assert gateway.invocations() == []


def test_invalid_token_and_wrong_operator(gateway):
    wrong = "z" * 43
    for method, args in [
        (gateway.authority.grant_assets, ("agent", ("query",), 10, None)),
        (gateway.authority.revoke_assets, ("some-grant",)),
        (gateway.authority.status_assets, ()),
    ]:
        with pytest.raises(assets.ExecutionError, match="Invalid operator credential"):
            method(wrong, *args)
    gateway.grant("query")
    for token in ("bad", wrong):
        assert gateway.call("search", token=token) == {"ok": False, "error": {"code": "unauthorized"}}
    assert gateway.invocations() == []


def test_search_limit_and_minimal_process_environment(gateway, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("LIA_OPERATOR_TOKEN", "test-token")
    monkeypatch.setenv("NODE_OPTIONS", "--require=bad")
    gateway.grant("query", "download")
    for req in ({}, {"limit": 80}):
        assert gateway.call("search", req)["ok"]
    assert gateway.call("search", {"limit": True})["error"]["code"] == "invalid-request"
    assert gateway.call("validate", {"sha256": SHA})["ok"]
    assert gateway.call("validate", {"sha256": SHA, "verbosity": "full"})["ok"]
    entries = gateway.invocations()
    assert [json.loads(entry["flags"]["--json"]) for entry in entries] == [
        {"limit": 10}, {"limit": 25}, {"sha256": SHA}, {"sha256": SHA, "verbosity": "full"},
    ]
    assert not {"GEMINI_API_KEY", "LIA_OPERATOR_TOKEN", "NODE_OPTIONS"} & set(entries[0]["env"])
    assert entries[0]["flags"]["--catalog"] == str(gateway.config.catalog)
    assert entries[0]["flags"]["--project"] == str(gateway.config.project_root)
    assert entries[0]["flags"]["--home"] == str(gateway.config.forge_home)


def test_response_whitelist_and_absolute_paths(gateway):
    gateway.grant("query")
    gateway.respond({"v": 1, "unknown": "remove", "sha256": SHA, "state": "cached",
                     "provenance": [{"sha256": SHA, "bytes": 32, "licenseStatus": "declared",
                                     "attribution": r"local C:\Users\private\autor",
                                     "url": "https://example.test/asset",
                                     "termsUrl": "file:///tmp/licenca",
                                     "sourceId": "/home/autor/file",
                                     "notes": r"\\server\share\private", "extra": "remove"}],
                     "revisions": [], "promoted": {"path": "//server/share/hi", "assetId": "abc"}})
    assert gateway.call("get", {"ref": REF}) == {
        "ok": True, "op": "get",
        "result": {"sha256": SHA, "state": "cached", "provenance": [{
            "sha256": SHA, "bytes": 32, "licenseStatus": "declared", "url": "https://example.test/asset",
        }], "revisions": [], "promoted": {"assetId": "abc"}},
    }


def test_truncates_reply_and_caps_raw_read(gateway):
    gateway.grant("query")
    gateway.config = replace(gateway.config, max_resposta_bytes=256)
    item = {"ref": REF, "name": "a" * 36, "licenseStatus": "declared"}
    response = {"v": 1, "items": [item, item], "next": "p2"}
    assert len(assets.compact(response)) + 1 <= 256
    gateway.respond(response)
    reply = gateway.call("search")
    assert reply == {"ok": True, "op": "search", "result": {"items": [item]},
                     "truncated": True, "omitted": 2}
    assert len(assets.compact(reply)) <= 256

    (gateway.tmp / "response").unlink()
    reply = gateway.call("search", {"text": "flood"})
    assert reply == {"ok": False, "error": {
        "code": "forge_response_too_large", "truncated": True, "bytesRead": 257,
    }}


@pytest.mark.parametrize("response, status", [("bad stdout", 0), ('{"v":1}\n{"v":1}', 0),
                                                ({"v": 2, "items": []}, 0), ({"v": 1}, 0),
                                                ({"v": 1, "items": []}, 2)])
def test_invalid_stdout(gateway, response, status):
    gateway.grant("query")
    gateway.respond(response, status)
    assert gateway.call("search") == {"ok": False, "error": {"code": "forge_response_invalid"}}


def test_forge_error_remains_a_failure(gateway):
    gateway.grant("download")
    gateway.respond({"v": 1, "error": {"code": "PERMISSION_DENIED", "cause": "/private/internal"}}, 2)
    assert gateway.call("acquire", {"ref": REF}) == {"ok": False, "error": {
        "code": "permission_denied", "op": "acquire", "required": "assets.download",
        "forgeCode": "PERMISSION_DENIED",
    }}


def test_timeout_terminates_process_tree(gateway):
    gateway.grant("query")
    gateway.config = replace(gateway.config, timeout_s=1.0)
    assert gateway.call("search", {"text": "slow"})["error"]["code"] == "forge_timeout"
    assert (gateway.tmp / "child-started").exists()
    time.sleep(1.9)
    assert not (gateway.tmp / "child-survived").exists()
    assert not (gateway.tmp / "parent-survived").exists()


def test_remote_requires_provider_allowlist_and_download_grant(gateway):
    request = {"ref": "free-game-assets:ui:plain"}
    gateway.grant("query", "download")
    assert gateway.call("acquire", request) == denied("acquire", "download")
    gateway.grant("download", remote=assets.REMOTE)
    assert gateway.call("acquire", request) == denied("acquire", "download")
    gateway.config = replace(gateway.config, remotos_permitidos=frozenset({assets.REMOTE}))
    assert gateway.call("search", {"filters": {"provider": assets.REMOTE}}) == denied("search", "query")
    assert gateway.call("preview", request) == denied("preview", "query")
    assert gateway.invocations() == []
    assert gateway.call("acquire", request)["ok"]
    assert gateway.invocations()[0]["flags"]["--remote"] == assets.REMOTE
    assert gateway.invocations()[0]["flags"]["--allow"] == "download"
