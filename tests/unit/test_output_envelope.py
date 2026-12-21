"""Regressões do contrato de compactação e dos bytes originais da CLI."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID

import pytest

from lia_agenthub.domain.context_receipts import (
    ContextMember, ContextOrigin, ContextReceipts, ReceiptConflict,
)
from lia_agenthub.domain.output_envelope import (
    MAX_BYTES, EnvelopeBudgetExceeded, InvalidReceiptBatch, MissingRequiredRefs,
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


HOST = UUID(int=1)
LOCK = {
    "skillId": "urn:lia:cap:" + str(UUID(int=2)), "revision": 1, "capabilityId": "demo",
    "version": "1", "profile": "test", "packageSha256": "a" * 64, "treeSha256": "b" * 64,
    "dependencies": [],
}
PATH = "references/ação.md"
TEXT = 'ação 📚 ذ\u200cب "[]{}" \\ \ufeff\r\n' + "x" * 500


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(fields):
    return digest(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode())


MEMBER = ContextMember(PATH, TEXT.encode(), canonical(LOCK))
ORIGIN = ContextOrigin(LOCK, (MEMBER,))


def reference(fields):
    body = {k: v for k, v in fields.items() if k != "ref"}
    return {**body, "ref": canonical(body)}


@pytest.fixture
def receipt_item():
    # Oráculo independente do emissor e do verificador.
    fields = {
        "runSha256": digest(HOST.bytes), "pinSha256": canonical(LOCK), "revision": 1,
        "pathSha256": digest(PATH.encode()), "fileSha256": digest(TEXT.encode()),
        "lines": None, "bytes": len(TEXT.encode()), "sha256": digest(TEXT.encode()),
    }
    return {"text": TEXT, "bytes": fields["bytes"], "sha256": fields["sha256"],
            "path": PATH, "receipt": reference(fields)}


def test_required_ref_fits_without_critical_lines_under_tight_budget(receipt_item):
    ref = receipt_item["receipt"]["ref"]
    data = json.dumps({"items": [receipt_item]})
    args = dict(exit_code=0, required_refs=(ref,), run_id=HOST, origin=ORIGIN)
    envelope = build_envelope(data, max_bytes=300, **args)
    assert envelope["critical"] == 0
    assert envelope["requiredRefs"] == [ref]
    assert envelope["truncated"]
    assert envelope["keptLines"] == 1
    assert len(render_json(envelope).encode("utf-8")) <= 300
    assert len(render_text(envelope).encode("utf-8")) <= 300
    with pytest.raises(EnvelopeBudgetExceeded):
        build_envelope(data, max_bytes=299, **args)


def test_tight_budget_without_critical_lines_keeps_the_edge():
    result = build_envelope("x" * 1000, exit_code=0, max_bytes=216)
    assert result["critical"] == 0 and result["truncated"]
    assert result["keptLines"] == 1 and result["body"] == "x[...]x"
    assert len(render_json(result).encode()) == 216
    with pytest.raises(EnvelopeBudgetExceeded):
        build_envelope("x" * 1000, exit_code=0, max_bytes=215)


def test_log_level_in_brackets_is_still_free_text():
    assert build_envelope("[INFO] ok", exit_code=0, max_bytes=512)["body"] == "[INFO] ok"


def test_unknown_metadata_does_not_assert_coverage():
    result = build_envelope("aviso", exit_code=0, max_bytes=512, required_refs=None)
    assert result["critical"] == 1
    assert result["coverage"] == "unknown"
    assert "requiredRefs" not in result


@pytest.mark.parametrize("text", ["[]", '{"items":[]}', '{}', '{"items":[{"text":"x"}]}'])
def test_missing_required_refs_before_compaction(text):
    ref = "b" * 64
    with pytest.raises(MissingRequiredRefs) as error:
        build_envelope(text, exit_code=0, max_bytes=512, required_refs=(ref, ref))
    assert error.value.missing_refs == [ref]


def test_required_ref_larger_than_budget_is_not_missing(receipt_item):
    ref = receipt_item["receipt"]["ref"]
    with pytest.raises(EnvelopeBudgetExceeded):
        build_envelope(json.dumps(receipt_item), exit_code=0, max_bytes=63, required_refs=(ref,),
                       origin=ORIGIN, run_id=HOST)


def test_valid_receipt_shapes_unicode_and_original_bytes(receipt_item):
    ref = receipt_item["receipt"]["ref"]
    for batch in (receipt_item, [receipt_item], {"items": [receipt_item]},
                  {"receipt": receipt_item["receipt"]}):
        text = json.dumps(batch, ensure_ascii=False)
        data = text.encode()
        result = build_envelope_from_bytes(data, exit_code=0, max_bytes=4096,
                                           required_refs=(ref, ref), run_id=HOST, origin=ORIGIN)
        assert result["requiredRefs"] == [ref]
        assert result["body"] == text
        assert result["originalBytes"] == len(data)
        assert result["originalSha256"] == hashlib.sha256(data).hexdigest()


def test_every_truncated_prefix_rejected_even_after_complete_receipt(receipt_item):
    ref = receipt_item["receipt"]["ref"]
    batch = {"items": [receipt_item, {"text": ref}]}
    data = json.dumps(batch, ensure_ascii=False).encode()
    for cut in range(len(data)):
        with pytest.raises(InvalidReceiptBatch, match="Reenvie"):
            build_envelope_from_bytes(data[:cut], exit_code=0, max_bytes=4096, required_refs=(ref,))


@pytest.mark.parametrize("data", [
    b"b" * 64, b"[log] " + b"b" * 64, b'{"items":null}', b'{"items":[1]}',
    b'{"items":[],"items":[]}', b'{"items":[],"count":NaN}', b'{"items":[],"count":Infinity}',
    b'{"items":[{"text":"\xff"}]}', b'{"items":[]} trailing', b"[" * 2000,
])
def test_malformed_batches_never_fall_back_to_logs(data):
    with pytest.raises(InvalidReceiptBatch):
        build_envelope_from_bytes(data, exit_code=0, max_bytes=512, required_refs=("b" * 64,))


def test_text_skipped_and_bare_refs_never_count(receipt_item):
    receipt = receipt_item["receipt"]
    ref = receipt["ref"]
    for item in ({"receiptRef": ref}, {"sha256": ref}, {"text": json.dumps(receipt_item)},
                 {"ref": ref}, receipt):
        data = json.dumps({"items": [item], "skipped": [receipt_item]})
        with pytest.raises(MissingRequiredRefs):
            build_envelope(data, exit_code=0, max_bytes=1, required_refs=(ref,),
                           origin=ORIGIN, run_id=HOST)


@pytest.mark.parametrize("lines", [None, (1, 1), (2, 2), (1, 2)])
def test_typed_schema_and_available_item_fields(receipt_item, lines):
    origin = ContextOrigin(LOCK, (MEMBER,), (lines,))
    receipt = receipt_item["receipt"]
    if lines:
        a, b = lines
        parts = TEXT.splitlines(keepends=True)
        prefix = "".join(parts[:a - 1]).encode()
        selected = "".join(parts[a - 1:b]).encode()
        receipt = reference({
            **receipt, "lines": [a, b], "bytes": len(selected), "sha256": digest(selected),
            "lineCount": b - a + 1, "fileLineCount": 2, "prefixBytes": len(prefix),
            "prefixSha256": digest(prefix),
        })
    good = {"receipt": receipt}
    changes = [{"receipt": None}, {"receipt": {**receipt, "extra": 1}},
               {**good, "text": TEXT + "x"}, {**good, "path": "SKILL.md"}]
    for field, value in receipt.items():
        missing = {k: v for k, v in receipt.items() if k != field}
        changes.append({"receipt": missing})
        if field != "ref":
            changes.append({"receipt": reference(missing)})
        variants = [None] if value is not None else [[], [1, 2]]
        if type(value) is int:
            variants += [float(value), bool(value), str(value)]
        if field == "lines" and lines:
            variants += [[float(a), b], [a, float(b)], [True, b], [a, True], [{}, b]]
        for wrong in variants:
            edited = {**receipt, field: wrong}
            changes.extend([{"receipt": edited}, {**good, field: wrong}])
            if field != "ref":
                changes.append({"receipt": reference(edited)})
    if lines is None:
        for field in ("lineCount", "fileLineCount", "prefixBytes", "prefixSha256"):
            changes.append({"receipt": reference({**receipt, field: None})})
    for refs in ((), None, (receipt["ref"],)):
        args = dict(exit_code=0, required_refs=refs, origin=origin, run_id=HOST)
        assert build_envelope(json.dumps(good), max_bytes=4096, **args)["critical"] == 0
        for bad in changes:
            for batch in ([bad], [bad, good], [good, bad]):
                with pytest.raises(ReceiptConflict):
                    build_envelope(json.dumps(batch), max_bytes=512, **args)
    for bad in changes:
        if len(bad) == 1:
            with pytest.raises(ReceiptConflict):
                ContextReceipts(HOST, [bad["receipt"]], origin=origin)


def test_all_coverages_before_budget_and_required_ref_selection(receipt_item):
    good = receipt_item["receipt"]
    bad = reference({**good, "bytes": good["bytes"] - 1})
    for refs in (None, (), (good["ref"],), (bad["ref"],), ("f" * 64,)):
        for pair in ([bad, good], [good, bad]):
            for items in (pair, [{"receipt": r} for r in pair]):
                with pytest.raises(ReceiptConflict):
                    build_envelope(json.dumps(items), exit_code=0, max_bytes=1,
                                   required_refs=refs, origin=ORIGIN, run_id=HOST)
        for host, origin in ((None, ORIGIN), (HOST, None), (UUID(int=2), ORIGIN)):
            with pytest.raises(ReceiptConflict):
                build_envelope(json.dumps(receipt_item), exit_code=0, max_bytes=1,
                               required_refs=refs, origin=origin, run_id=host)


@pytest.mark.parametrize("data", [
    b"\xef\xbb\xbf[]", b'[{"receipt":{"lineCount":1,"lineCount":2}}]',
    b'[{"receipt":{"lineCount":2,"line\\u0043ount":2}}]', b'{"items":[{}]',
])
def test_batch_errors_precede_origin_and_coverage(data):
    for refs in (None, (), ("a" * 64,)):
        with pytest.raises(InvalidReceiptBatch):
            build_envelope_from_bytes(data, exit_code=0, max_bytes=1, required_refs=refs)


def test_cli_batch_and_free_log():
    for args, data, status in (
        (["--batch"], b'{"items":[]}', 0), (["--batch"], b"not JSON", 6),
        (["--refs-unknown"], b"aviso", 3), (["--required-ref", "b" * 64], b"[]", 4),
        (["--required-ref", "b" * 64, "--refs-unknown"], b"[]", 2),
    ):
        result = _cli("--json", *args, data=data)
        assert result.returncode == status
        if status == 6:
            assert json.loads(result.stderr)["code"] == "invalid_batch"


def test_empty_batch_exact_byte_limit():
    result = build_envelope("[]", exit_code=None, max_bytes=512)
    assert result["critical"] == 0
    limit = len(render_json(result).encode())
    assert build_envelope("[]", exit_code=None, max_bytes=limit) == result
    with pytest.raises(EnvelopeBudgetExceeded):
        build_envelope("[]", exit_code=None, max_bytes=limit - 1)


def test_impossible_budget_raises_instead_of_returning_a_partial_envelope():
    with pytest.raises(ValueError, match="todos os sinais críticos"):
        build_envelope("error\n" * 200, exit_code=2, max_bytes=256)


def test_empty_input():
    assert build_envelope("", exit_code=None, max_bytes=512) == {
        "exitCode": None, "originalBytes": 0, "originalLines": 0,
        "originalSha256": hashlib.sha256(b"").hexdigest(), "keptLines": 0,
        "critical": 0, "droppedLines": 0, "truncated": False, "body": "",
    }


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


@pytest.mark.parametrize(("log_data", "signal"), [
    (b'{"level":"info","msg":"start"}\n{"level":"error","msg":"fail"}', "error"),
    (b"[100%] PASSED\r\nERROR: falha", "ERROR"),
    (b"\xef\xbb\xbf{log}\nWARN \xff", "WARN"),
])
def test_explicit_log_preserves_signals_bytes_and_budget(log_data, signal):
    with pytest.raises(InvalidReceiptBatch):
        build_envelope_from_bytes(log_data, exit_code=1, max_bytes=1024)
    envelope = build_envelope_from_bytes(log_data, exit_code=1, max_bytes=1024, log=True)
    assert envelope["inputKind"] == "log"
    assert envelope["critical"] == 1
    assert signal in envelope["body"]
    assert envelope["originalBytes"] == len(log_data)
    assert envelope["originalSha256"] == hashlib.sha256(log_data).hexdigest()
    assert "requiredRefs" not in envelope and "coverage" not in envelope
    assert len(render_json(envelope).encode("utf-8")) <= 1024
    assert len(render_text(envelope).encode("utf-8")) <= 1024


@pytest.mark.parametrize("receipt_options", [
    {"batch": True}, {"required_refs": ("a" * 64,)}, {"required_refs": None},
    {"origin": ORIGIN}, {"run_id": HOST},
])
def test_explicit_log_cannot_bypass_receipt_contract(receipt_options):
    with pytest.raises(ValueError, match="sem contrato de recibos"):
        build_envelope("warning", exit_code=0, max_bytes=1024, log=True, **receipt_options)


def test_auto_and_batch_still_reject_invalid_structured_input():
    text = '{"items":[{"receipt":null}]} trailing'
    for options in ({}, {"batch": True}, {"required_refs": None}, {"required_refs": ("a" * 64,)}):
        with pytest.raises(InvalidReceiptBatch):
            build_envelope(text, exit_code=0, max_bytes=1024, **options)


def test_cli_explicit_log_preserves_original_bytes(tmp_path):
    data = b'{"level":"info"}\n{"level":"error","msg":"falha"}\n'
    kept = tmp_path / "original.log"
    result = _cli("--log", "--json", "--keep", str(kept), data=data)
    assert result.returncode == 0 and result.stderr == b""
    assert kept.read_bytes() == data
    envelope = json.loads(result.stdout)
    assert envelope["inputKind"] == "log"
    assert envelope["critical"] == 1
    assert envelope["originalSha256"] == hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("options", [
    ["--batch"], ["--required-ref", "a" * 64], ["--refs-unknown"],
    ["--run-id", str(HOST)], ["--context-ids", str(HOST), str(HOST), str(HOST)],
    ["--origin", "lock", "package", "SKILL.md"], ["--lines", "1", "2"], ["--whole"],
])
def test_cli_log_rejects_receipt_options_before_writing(options, tmp_path):
    kept = tmp_path / "must-not-exist"
    result = _cli("--log", "--json", "--keep", str(kept), *options, data=b"warning")
    assert result.returncode == 2, result.stderr
    assert result.stdout == b""
    assert not kept.exists()
