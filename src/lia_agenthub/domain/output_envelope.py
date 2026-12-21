"""Compactação de saídas com orçamento UTF-8 e retenção de linhas críticas."""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from uuid import UUID

from .context_receipts import (
    ContextOrigin, InvalidBatch, parse_batch, verify_batch,
)
from .integrity import sha256_bytes

MAX_BYTES = 65_536
DEFAULT_MAX_BYTES = 16_384
CRITICAL_LINE = re.compile(
    r"error|erro|fail|falh|warn(?:ing)?|aviso|alerta|traceback|exception|assert|"
    r"deprecat|fatal|panic|denied|negad|timeout|critical|crítico|"
    r"não encontrado|not found",
    re.IGNORECASE,
)
_CUT = "[...]"
_EDGE_LINES = 3


class MissingRequiredRefs(ValueError):
    code = "missing_required_refs"
    exit_status = 4

    def __init__(self, missing: list[str]):
        self.missing_refs = missing
        super().__init__("Reenvie o conteúdo com as referências ausentes: " + ", ".join(missing))


class EnvelopeBudgetExceeded(ValueError):
    code = "insufficient_budget"
    exit_status = 5


InvalidReceiptBatch = InvalidBatch
Origin = ContextOrigin | Callable[[], ContextOrigin] | None


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def render_json(envelope: dict) -> str:
    """JSON compacto em UTF-8 com LF final, usado para medir o limite."""
    return _json(envelope) + "\n"


def render_text(envelope: dict) -> str:
    """Metadados legíveis seguidos do corpo, com LF final."""
    metadata = "\n".join(f"{key}: {_json(value)}" for key, value in envelope.items()
                         if key != "body")
    body = envelope["body"]
    return metadata + "\n" + (body + "\n" if body else "")


def _excerpt(line: str, width: int, signal: tuple[int, int] | None = None) -> str:
    """Preserva as pontas e o trecho que disparou o sinal, mesmo no meio."""
    if len(line) <= 2 * width:
        return line
    spans = [(0, width), (len(line) - width, len(line))]
    if signal is not None:
        left, right = signal
        spans.append((max(0, left - width // 2), min(len(line), right + width // 2)))
    parts = []
    start, end = 0, 0
    for left, right in sorted(spans):
        if left > end:
            parts.append(line[start:end])
            start = left
        end = max(end, right)
    parts.append(line[start:end])
    excerpt = _CUT.join(parts)
    # Em linhas curtas, o marcador pode ocupar mais espaço que o trecho omitido.
    if len(line) <= len(excerpt) * 6:
        if len(_json(line).encode("utf-8")) <= len(_json(excerpt).encode("utf-8")):
            return line
    return excerpt


def _expand_context(
    candidate: Callable[[int], dict], best: dict, limit: int, *, start: int, stop: int,
) -> dict:
    """Expande contexto com um limite de tentativas logarítmico."""
    while start <= stop:
        width = (start + stop) // 2
        result = candidate(width)
        if len(render_json(result).encode("utf-8")) <= limit:
            best = result
            start = width + 1
        else:
            stop = width - 1
    return best


def build_envelope(text: str, *, exit_code: int | None, max_bytes: int,
                   required_refs: tuple[str, ...] | None = (), run_id: UUID | None = None,
                   origin: Origin = None, batch: bool = False, log: bool = False) -> dict:
    """Mede e identifica o texto original codificado em UTF-8."""
    return build_envelope_from_bytes(text.encode("utf-8"), exit_code=exit_code,
                                     max_bytes=max_bytes, required_refs=required_refs, run_id=run_id,
                                     origin=origin, batch=batch, log=log)


def build_envelope_from_bytes(
    data: bytes, *, exit_code: int | None, max_bytes: int, kept_path: str | None = None,
    required_refs: tuple[str, ...] | None = (), run_id: UUID | None = None,
    origin: Origin = None, batch: bool = False, log: bool = False,
) -> dict:
    """Audita os bytes exatos. Só logs sem referências permitem UTF-8 com substituição.

    O limite inclui metadados, corpo e LF final nas duas renderizações. Um
    orçamento que não comporta cada número e sinal crítico gera ValueError.
    log=True é uma escolha explícita do host, exclusiva de entradas sem recibos.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes deve ser positivo")
    if log and (batch or required_refs != () or origin is not None or run_id is not None):
        raise ValueError("O modo log exige uma entrada sem contrato de recibos.")
    limit = min(max_bytes, MAX_BYTES)
    # Mesmo sem cobertura declarada, um lote de recibos não é um log livre.
    candidate = data.lstrip()
    structured = candidate.startswith((b"{", b"\xef\xbb\xbf")) or (
        candidate.startswith(b"[") and not re.match(rb"\[[A-Za-z0-9: ._-]+\]\s", candidate)
    )
    if not log and (batch or required_refs or origin is not None or run_id is not None or structured):
        text, items = parse_batch(data)
        verified = verify_batch(items, run_id, origin() if callable(origin) else origin)
    else:
        text = data.decode("utf-8", errors="replace")
    if required_refs:
        if any(not isinstance(ref, str) or not re.fullmatch("[0-9a-f]{64}", ref)
               for ref in required_refs):
            raise ValueError("Referência de recibo inválida.")
        refs = list(dict.fromkeys(required_refs))
        present = {r["ref"] for r in verified}
        missing = [ref for ref in refs if ref not in present]
        if missing:
            raise MissingRequiredRefs(missing)
    lines = text.splitlines()
    count = len(lines)
    metadata = {
        "exitCode": exit_code,
        "originalBytes": len(data),
        "originalLines": count,
        "originalSha256": sha256_bytes(data),
    }
    if kept_path is not None:
        metadata["keptPath"] = kept_path
    if log:
        metadata["inputKind"] = "log"
    if required_refs is None:
        metadata["coverage"] = "unknown"
    elif required_refs:
        metadata["requiredRefs"] = refs

    critical = {}
    for i, line in enumerate(lines):
        match = CRITICAL_LINE.search(line)
        if match:
            critical[i] = match.span()
    metadata["critical"] = len(critical)

    def assemble(selection: dict[int, str]) -> dict:
        body = []
        next_line = 0
        shortened = False
        for i, line in sorted(selection.items()):
            if i > next_line:
                body.append(f"[... {i - next_line} linhas omitidas ...]")
            body.append(f"{i + 1}: {line}" if i in critical else line)
            shortened |= line != lines[i]
            next_line = i + 1
        if count > next_line:
            body.append(f"[... {count - next_line} linhas omitidas ...]")
        kept = len(selection)
        return {**metadata, "keptLines": kept, "droppedLines": count - kept,
                "truncated": kept < count or shortened, "body": "\n".join(body)}

    def fits(envelope: dict) -> bool:
        # JSON inclui o escape do corpo e tem mais overhead que o texto.
        return len(render_json(envelope).encode("utf-8")) <= limit

    if count <= limit and sum(map(len, lines)) <= limit:
        full = assemble(dict(enumerate(lines)))
        if fits(full):
            return full

    selection = {i: lines[i] for i in critical}
    clip_critical = sum(len(line) for line in selection.values()) > limit
    if not clip_critical:
        clip_critical = not fits(assemble(selection))
    if clip_critical:
        selection = {i: _excerpt(lines[i], 0, signal) for i, signal in critical.items()}
    best = assemble(selection)

    # Ao preencher as pontas, intercale início e fim para dar espaço ao resumo.
    edges = []
    for offset in range(min(_EDGE_LINES, count)):
        for i in (offset, count - 1 - offset):
            if i not in selection:
                selection[i] = _excerpt(lines[i], 1)
                candidate = assemble(selection)
                if fits(candidate):
                    best = candidate
                    edges.append(i)
                else:
                    del selection[i]

    if not fits(best):
        raise EnvelopeBudgetExceeded(
            f"max_bytes={limit} insuficiente para metadados, referências e todos os sinais críticos"
        )

    if clip_critical and critical:
        def with_critical_context(width: int) -> dict:
            return assemble({**selection, **{
                i: _excerpt(lines[i], width, signal) for i, signal in critical.items()
            }})

        return _expand_context(with_critical_context, best, limit,
                               start=1, stop=min(limit, max(len(lines[i]) for i in critical)))

    if edges:
        def with_edge_context(width: int) -> dict:
            return assemble({**selection, **{i: _excerpt(lines[i], width) for i in edges}})

        return _expand_context(with_edge_context, best, limit,
                               start=2, stop=min(limit, max(len(lines[i]) for i in edges)))
    return best
