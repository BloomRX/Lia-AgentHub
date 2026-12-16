"""Regressões do contrato de compactação e dos bytes originais da CLI."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lia_agenthub.domain.output_envelope import (
    MAX_BYTES, EnvelopeBudgetExceeded, InvalidBatch, MissingRequiredRefs,
    build_envelope, build_envelope_from_bytes, render_json, render_text,
)


@pytest.mark.parametrize("warning", [
    "WARNING: contrato de paginação mudou nesta versão",
    "AVISO: novas regras de agrupamento serão aplicadas",
    "Alerta: opção recém-adicionada está desabilitada",
    "DeprecationWarning: o parâmetro novo mudará de nome",
])
def test_buried_warning_error_and_exit_code(warning):
    noise = ["processando item " + "x" * 80] * 180
    lines = ["iniciando", *noise, warning, *noise, "ERRO: lote incompleto", *noise,
             "resumo do lote"]
    envelope = build_envelope("\n".join(lines), exit_code=17, max_bytes=900)

    assert envelope["exitCode"] == 17
    assert envelope["critical"] == 2
    assert f"182: {warning}" in envelope["body"]
    assert "363: ERRO: lote incompleto" in envelope["body"]
    assert envelope["body"].startswith("iniciando\n")
    assert envelope["body"].endswith("\nresumo do lote")
    assert "linhas omitidas ...]" in envelope["body"]
    assert envelope["keptLines"] + envelope["droppedLines"] == len(lines)
    assert envelope["truncated"]
    assert len(render_json(envelope).encode("utf-8")) <= 900


def test_all_requested_critical_terms_are_case_insensitive():
    terms = ("ERROR", "ERRO", "FAILED", "FALHOU", "WARNING", "AVISO", "ALERTA", "TRACEBACK",
             "EXCEPTION", "ASSERTION", "DEPRECATED", "FATAL", "PANIC", "DENIED", "NEGADO",
             "TIMEOUT", "CRITICAL", "CRÍTICO", "NÃO ENCONTRADO", "NOT FOUND")
    envelope = build_envelope("\n".join(terms), exit_code=1, max_bytes=4096)
    assert envelope["body"].splitlines() == [f"{i}: {term}" for i, term in enumerate(terms, 1)]
    assert not envelope["truncated"]


@pytest.mark.parametrize(("requested", "limit"), [(512, 512), (500_000, MAX_BYTES)])
def test_critical_overflow_keeps_signals_in_the_middle_with_byte_cap(requested, limit):
    left = "á🎮" * 18_000
    right = '🛠"\\\t' * 18_000
    lines = [f"{left}{signal}{right}" for signal in ("warning", "timeout", "não encontrado")]
    envelope = build_envelope("\n".join(lines), exit_code=-1, max_bytes=requested)

    assert envelope["keptLines"] == 3
    assert envelope["droppedLines"] == 0
    assert envelope["truncated"]
    for i, (line, signal) in enumerate(zip(envelope["body"].splitlines(),
                                          ("warning", "timeout", "não encontrado")), 1):
        assert line.startswith(f"{i}: ") and signal in line and "[...]" in line
    assert len(render_json(envelope).encode("utf-8")) <= limit
    assert len(render_text(envelope).encode("utf-8")) <= limit


def test_tight_budget_without_critical_lines_keeps_the_edge():
    # O marcador de linha omitida é maior que o recorte que ainda cabe.
    result = build_envelope("x" * 1000, exit_code=0, max_bytes=216)
    assert result["critical"] == 0
    assert result["truncated"]
    assert result["keptLines"] == 1
    assert result["body"] == "x[...]x"
    assert len(render_json(result).encode()) == 216
    assert len(render_text(result).encode()) <= 216
    with pytest.raises(EnvelopeBudgetExceeded):
        build_envelope("x" * 1000, exit_code=0, max_bytes=215)


def test_impossible_budget_raises_instead_of_returning_a_partial_envelope():
    with pytest.raises(EnvelopeBudgetExceeded, match="todos os sinais críticos"):
        build_envelope("error\n" * 200, exit_code=2, max_bytes=256)


def test_empty_input():
    assert build_envelope("", exit_code=None, max_bytes=512) == {
        "exitCode": None, "originalBytes": 0, "originalLines": 0,
        "originalSha256": hashlib.sha256(b"").hexdigest(), "keptLines": 0,
        "critical": 0, "droppedLines": 0, "truncated": False, "body": "",
    }


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_batch_shapes_and_original_bytes(encoding):
    item = {"text": "ação 📚"}
    for batch in (item, [item], {"items": [item]}, []):
        text = json.dumps(batch, ensure_ascii=False)
        data = text.encode(encoding)
        result = build_envelope_from_bytes(data, exit_code=0, max_bytes=512, batch=True)
        assert result["critical"] == 0
        assert result["body"] == text
        assert result["originalBytes"] == len(data)
        assert result["originalSha256"] == hashlib.sha256(data).hexdigest()


def test_every_truncated_prefix_fails_even_after_a_complete_item():
    data = '{"items":[{"text":"ok"},{"text":"ação 📚"}]}'.encode("utf-8-sig")
    for cut in range(len(data)):
        with pytest.raises(InvalidBatch, match="Reenvie"):
            build_envelope_from_bytes(data[:cut], exit_code=0, max_bytes=512, batch=True)


@pytest.mark.parametrize("data", [
    b"[log] texto", b'{"items":null}', b'{"items":[1]}', b'null',
    b'{"items":[],"items":[]}', b'[{"text":"a","text":"b"}]',
    b'{"items":[],"count":NaN}', b'{"items":[],"count":Infinity}',
    b'{"items":[{"text":"\xff"}]}', b'{"items":[]} trailing', b"[" * 2000,
])
def test_malformed_batches_never_fall_back_to_logs(data):
    with pytest.raises(InvalidBatch):
        build_envelope_from_bytes(data, exit_code=0, max_bytes=512, batch=True)


def test_required_refs_cannot_be_proved_by_any_batch_field():
    ref = "b" * 64
    for batch in ([], {}, {"items": []}, {"text": ref}, {"text": f"prefix{ref}suffix"},
                  {"items": [{"ref": ref, "sha256": ref}]}, {"skipped": [{"text": ref}]}):
        with pytest.raises(MissingRequiredRefs, match="requer recibo estruturado") as error:
            build_envelope(json.dumps(batch), exit_code=0, max_bytes=1, required_refs=(ref, ref))
        assert error.value.missing_refs == [ref]


def test_crlf_and_sha_are_preserved_independently_of_budget_and_exit_code():
    text = "introdução\r\nAvIsO: atente\r\n\r\nresumo\r\n"
    first = build_envelope(text, exit_code=1, max_bytes=512)
    second = build_envelope(text, exit_code=7, max_bytes=1024)
    assert first["originalBytes"] == len(text.encode("utf-8"))
    assert first["originalLines"] == first["keptLines"] == 4
    assert first["originalSha256"] == second["originalSha256"] == hashlib.sha256(
        text.encode("utf-8")
    ).hexdigest()
    assert first["body"] == "introdução\n2: AvIsO: atente\n\nresumo"
    assert first["droppedLines"] == 0
    assert not first["truncated"]


def _cli(*args, data=b"", module="lia_agenthub.cli"):
    src = Path(__file__).resolve().parents[2] / "src"
    return subprocess.run([sys.executable, "-m", module, "envelope", *args],
                          env={**os.environ, "PYTHONPATH": str(src)}, input=data,
                          capture_output=True, timeout=30)


def test_main_dispatches_envelope():
    result = _cli("--json", data=b"WARNING: dispatch\n", module="lia_agenthub")

    assert result.returncode == 0, result.stderr
    assert result.stderr == b""
    assert json.loads(result.stdout)["body"] == "1: WARNING: dispatch"


def test_cli_empty_batch_and_unknown_metadata_are_distinct():
    result = _cli("--json", "--batch", data=b'{"items":[]}')
    assert result.returncode == 0, result.stderr
    envelope = json.loads(result.stdout)
    assert envelope["critical"] == 0
    assert "coverage" not in envelope

    result = _cli("--json", "--refs-unknown", data=b"aviso\n")
    assert result.returncode == 3
    assert result.stderr == b""
    envelope = json.loads(result.stdout)
    assert envelope["critical"] == 1
    assert envelope["coverage"] == "unknown"
    assert "requiredRefs" not in envelope


def test_cli_required_ref_rejects_plain_text_and_unknown_coverage():
    ref = "b" * 64
    result = _cli("--required-ref", ref, data=ref.encode())
    assert result.returncode == 6
    assert result.stdout == b""
    assert b"requer recibo estruturado (capacidade suspensa)" in result.stderr

    result = _cli("--required-ref", ref, "--refs-unknown", data=b"[]")
    assert result.returncode == 2
    assert result.stdout == b""


def test_cli_required_ref_rejects_a_text_match_and_truncated_batch(tmp_path):
    ref = "b" * 64
    data = json.dumps({"items": [{"text": ref}]}).encode("utf-8-sig")
    kept = tmp_path / "kept.json"
    args = ("--json", "--required-ref", ref, "--keep", str(kept))
    result = _cli(*args, data=data)
    assert result.returncode == 4
    assert result.stdout == b""
    error = json.loads(result.stderr)
    assert error["code"] == "missing_required_refs"
    assert error["missingRefs"] == [ref]
    assert "requer recibo estruturado (capacidade suspensa)" in error["message"]
    assert not kept.exists()

    result = _cli(*args, data=data[:-1])
    assert result.returncode == 6
    assert result.stdout == b""
    assert json.loads(result.stderr)["code"] == "invalid_batch"
    assert not kept.exists()


def test_cli_batch_recoverable_errors_and_retry_preserve_bytes(tmp_path):
    path = tmp_path / "batch.json"
    kept = tmp_path / "kept.json"
    kept.write_bytes(b"anterior")
    args = ("--json", "--batch", "--file", str(path), "--keep", str(kept))
    data = '{"items":[]}'.encode("utf-8-sig")
    path.write_bytes(data[:-1])
    result = _cli(*args, "--refs-unknown")
    assert result.returncode == 6
    assert result.stdout == b""
    assert "Reenvie" in json.loads(result.stderr)["message"]
    assert kept.read_bytes() == b"anterior"

    path.write_bytes(data)
    result = _cli(*args, "--max-bytes", "1")
    assert result.returncode == 5
    assert result.stdout == b""
    assert json.loads(result.stderr)["code"] == "insufficient_budget"
    assert kept.read_bytes() == b"anterior"

    result = _cli(*args)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["body"] == '{"items":[]}'
    assert kept.read_bytes() == data


def test_cli_file_json_and_keep_preserve_invalid_utf8(tmp_path):
    path = tmp_path / "stdout.log"
    kept = tmp_path / "revisão.log"
    data = b"inicio\r\nWARN \xff\r\nresumo\r\n"
    path.write_bytes(data)
    result = _cli("--file", str(path), "--exit-code", "-5", "--json", "--keep", str(kept),
                  "--max-bytes", "1024")

    assert result.returncode == 0, result.stderr
    assert result.stderr == b""
    assert len(result.stdout) <= 1024
    envelope = json.loads(result.stdout)
    assert envelope["exitCode"] == -5
    assert envelope["originalBytes"] == len(data)
    assert envelope["originalSha256"] == hashlib.sha256(data).hexdigest()
    assert envelope["keptPath"] == str(kept)
    assert "2: WARN �" in envelope["body"]
    assert kept.read_bytes() == data


def test_cli_stdin_text_does_not_return_original_exit_code():
    result = _cli("--exit-code", "23", "--max-bytes", "300", data=b"falha\r\n")
    assert result.returncode == 0, result.stderr
    assert len(result.stdout) <= 300
    assert b"exitCode: 23\n" in result.stdout
    assert result.stdout.endswith(b"1: falha\n")
