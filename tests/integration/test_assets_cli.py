import base64
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lia_agenthub.__main__ import main
from lia_agenthub.adapters import asset_bank_gateway


def _json_line(stdout):
    lines = stdout.splitlines()
    assert len(lines) == 1, "esperada uma linha de JSON"
    return json.loads(lines[0])


def _run_cli(home, args, request=None):
    result = subprocess.run(
        [sys.executable, "-m", "lia_agenthub", "--home", str(home), *args],
        input=json.dumps(request) if request is not None else "",
        text=True, encoding="utf-8", capture_output=True, timeout=20, check=False,
    )
    assert not result.stderr, result.stderr
    reply = _json_line(result.stdout) if args[0] == "assets" else json.loads(result.stdout)
    return result.returncode, reply


def _credentials(home):
    exit_code, result = _run_cli(home, ["execution", "init"])
    assert exit_code == 0
    operator = result["result"]
    exit_code, result = _run_cli(home, ["execution", "provision", "fixture"], operator)
    assert exit_code == 0
    return operator, result["result"]["token"]


def test_assets_dispatch_operator_commands_and_strict_json(tmp_path, monkeypatch, capsys):
    operator, token = _credentials(tmp_path)
    grant_cmd = ["assets", "grant", "fixture", "--scope", "query", "--ttl", "60"]
    assert _run_cli(tmp_path, grant_cmd, {"operatorToken": token}) == (
        1, {"ok": False, "error": {"code": "unauthorized"}})
    code, result = _run_cli(tmp_path, grant_cmd, operator)
    assert code == 0
    grant_id = result["result"]["grantId"]
    code, status = _run_cli(tmp_path, ["assets", "status"], operator)
    assert code == 0
    assert [(item["grantId"], item["scope"]) for item in status["result"]["grants"]] == [
        (grant_id, "assets.query")]
    assert _run_cli(tmp_path, ["assets", "revoke", grant_id], operator) == (
        0, {"ok": True, "result": {"grantId": grant_id, "revoked": True}})
    assert _run_cli(tmp_path, ["assets", "status"], operator) == (0, {"ok": True, "result": {"grants": []}})

    raw = b'{"schemaVersion":1,"token":"duplicate","token":"duplicate","op":"search","req":{}}'
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw)))
    assert main(["--home", str(tmp_path), "assets", "call"]) == 1
    assert _json_line(capsys.readouterr().out) == {"ok": False, "error": {"code": "invalid-request"}}
    audit = tmp_path / "cache" / "logs" / "asset-bank.log"
    assert _json_line(audit.read_text())["code"] == "invalid-request"


@pytest.mark.parametrize("flag", ["--config", "--forge-dir"])
def test_assets_call_rejects_config_override(tmp_path, monkeypatch, capsys, flag):
    def unexpected_io(*args, **kwargs):
        pytest.fail("a recusa tentou ler a configuração ou iniciar um processo")

    monkeypatch.setattr(asset_bank_gateway.ForgeConfig, "load", unexpected_io)
    monkeypatch.setattr(asset_bank_gateway.subprocess, "Popen", unexpected_io)
    path = str(tmp_path / "override")
    for args in ([flag, path, "call"], ["call", flag, path],
                 [f"{flag}={path}", "call"], ["call", f"{flag}={path}"], ["call", flag]):
        assert main(["--home", str(tmp_path), "assets", *args]) == 1
        output = capsys.readouterr()
        assert not output.err
        assert _json_line(output.out) == {"ok": False, "error": {"code": "config_override_not_allowed"}}


@pytest.mark.windows_only
@pytest.mark.skipif(os.name != "nt", reason="Forge real no Windows")
def test_real_forge_local_query_and_defensive_denials(tmp_path, monkeypatch, capsys):
    forge = Path(os.environ.get("LIA_FORGE_DIR", r"J:\Lia\Lia-Forge"))
    node = shutil.which(os.environ.get("LIA_NODE", "node"))
    script = forge / "scripts" / "asset-bank.mjs"
    if not script.is_file() or not node:
        pytest.skip("CLI do Forge ou Node indisponível no caminho local configurado")

    hub = tmp_path / "hub"
    project = tmp_path / "project"
    bank = tmp_path / "forge-home"
    catalog = tmp_path / "absent-catalog.sqlite"
    inputs = project / "input"
    inputs.mkdir(parents=True)
    # Fixture PNG 1×1, sem licenças, cache ou dados de projetos do host.
    (inputs / "rocha.png").write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO"
        "+XHioAAAAASUVORK5CYII="))
    config = hub / "config" / "asset-bank.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"forge_dir": str(forge), "node": node, "catalog": str(catalog),
                                  "project_root": str(project), "forge_home": str(bank)}), encoding="utf-8")
    operator, token = _credentials(hub)
    assert _run_cli(hub, ["assets", "grant", "fixture", "--scope", "query", "--ttl", "60"], operator)[0] == 0

    def direct_acquire(scope, ref):
        # Use somente o provedor local, com diretórios temporários e sem ambiente Node herdado.
        result = subprocess.run(
            [node, str(script), "acquire", "--allow", scope, "--project", str(project),
             "--home", str(bank), "--catalog", str(catalog), "--json", json.dumps({"ref": ref})],
            env={key: value for key, value in os.environ.items()
                 if key.upper() in asset_bank_gateway.INHERITED_ENV},
            cwd=project, stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
            capture_output=True, timeout=20, check=False,
        )
        return result.returncode, _json_line(result.stdout)

    def request(op, req):
        return {"schemaVersion": 1, "token": token, "op": op, "req": req}

    args = ["assets", "call", "--compact"]
    code, search = _run_cli(hub, args, request("search", {"filters": {"provider": "forge-local"}}))
    assert code == 0, search
    ref = search["result"]["items"][0]["ref"]
    assert ref == "forge-local:input/rocha.png"

    denied_code, denied_reply = direct_acquire("query", ref)
    assert denied_code == 2 and denied_reply["error"]["code"] == "PERMISSION_DENIED"

    def unexpected_process(*args, **kwargs):
        pytest.fail("uma aquisição sem assets.download tentou iniciar um processo")

    with monkeypatch.context() as denied_hub:
        denied_hub.setattr(asset_bank_gateway.subprocess, "Popen", unexpected_process)
        denied_hub.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(
            json.dumps(request("acquire", {"ref": ref})).encode("utf-8"))))
        assert main(["--home", str(hub), *args]) == 1
    assert _json_line(capsys.readouterr().out) == {"ok": False, "error": {
        "code": "permission_denied", "required": "assets.download", "op": "acquire",
    }}

    # Prepare uma entrada por meio do próprio Forge, para testar get com query apenas no Hub.
    seeded_code, seeded = direct_acquire("download", ref)
    assert seeded_code == 0, seeded
    code, fetched = _run_cli(hub, args, request("get", {"ref": ref}))
    assert code == 0, fetched
    assert fetched["result"]["sha256"] == seeded["sha256"]
    assert fetched["result"]["state"] == "cached"
    assert fetched["result"]["provenance"][0]["bytes"] == seeded["bytes"]

    sha256 = seeded["sha256"]
    receipt_request = {"sha256": sha256}
    code, before = _run_cli(hub, args, request("receipt", receipt_request))
    assert code == 0, before
    assert before["result"]["schema"] == "lia.asset-bank.receipt/1"
    assert before["result"]["v"] == 1
    assert before["result"]["content"]["sha256"] == sha256
    assert "consumption" not in before["result"]

    confirmation = {
        "sha256": sha256, "consumer": "unreal", "engineVersion": "5.9.0",
        "importConfig": {
            "summary": {"pipeline": "Interchange", "combine": False},
            "config": {"pipeline": "Interchange", "options": {"combine": False, "scale": 1}},
        },
        "result": "imported", "counts": {"textures": 1},
    }
    assert _run_cli(hub, args, request("recordConsumption", confirmation)) == (
        1, {"ok": False, "error": {
            "code": "permission_denied", "required": "assets.import", "op": "recordConsumption",
        }},
    )
    assert _run_cli(hub, ["assets", "grant", "fixture", "--scope", "import", "--ttl", "60"], operator)[0] == 0
    code, first = _run_cli(hub, args, request("recordConsumption", confirmation))
    assert code == 0, first
    recorded = first["result"]["consumption"]
    assert first["result"]["authority"]["scopesUsed"] == ["import"]
    assert recorded["confirmedBy"] == "studio"
    assert recorded["counts"] == confirmation["counts"]
    assert recorded["importConfig"]["summary"] == confirmation["importConfig"]["summary"]
    assert "config" not in recorded["importConfig"]

    reordered = {
        **confirmation, "importConfig": {
            **confirmation["importConfig"], "config": {"options": {"scale": 1, "combine": False},
                                                       "pipeline": "Interchange"},
        },
    }
    assert _run_cli(hub, args, request("recordConsumption", reordered)) == (0, first)
    assert _run_cli(hub, args, request("recordConsumption", {**confirmation, "result": "failed"})) == (
        1, {"ok": False, "error": {
            "code": "consumption_conflict", "op": "recordConsumption", "forgeCode": "CONSUMPTION_CONFLICT",
        }},
    )
    code, after = _run_cli(hub, args, request("receipt", {
        **receipt_request, "importConfigHash": recorded["importConfig"]["sha256"],
    }))
    assert code == 0, after
    assert after["result"]["consumption"] == recorded
    assert after["result"]["authority"]["scopesUsed"] == ["query", "import"]
