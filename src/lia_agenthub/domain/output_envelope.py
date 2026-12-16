"""Compactação de saídas com orçamento UTF-8 e retenção de linhas críticas."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable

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
_REFS_SUSPENDED = "--required-ref requer recibo estruturado (capacidade suspensa)."


class MissingRequiredRefs(ValueError):
    code = "missing_required_refs"
    exit_status = 4

    def __init__(self, refs: tuple[str, ...]):
        self.missing_refs = list(dict.fromkeys(refs))
        super().__init__(_REFS_SUSPENDED)


class EnvelopeBudgetExceeded(ValueError):
    code = "insufficient_budget"
    exit_status = 5


class InvalidBatch(ValueError):
    code = "invalid_batch"
    exit_status = 6

    def __init__(self, *, refs_requested: bool):
        message = "Lote inválido. Reenvie o JSON completo em UTF-8."
        super().__init__(f"{message} {_REFS_SUSPENDED}" if refs_requested else message)


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Chave duplicada")
    return result


def _invalid_constant(value: str) -> None:
    # json.loads aceita NaN e Infinity por padrão.
    raise ValueError("Constante inválida")


def _read_batch(data: bytes) -> str:
    """Valida o documento inteiro antes do recorte, sem recorrer ao texto bruto."""
    text = data.decode("utf-8-sig")
    value = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    if isinstance(value, dict):
        value = value.get("items", [value])
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError("Formato de lote inválido")
    return text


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
                   required_refs: tuple[str, ...] | None = (), batch: bool = False) -> dict:
    """Mede e identifica o texto original codificado em UTF-8."""
    return build_envelope_from_bytes(text.encode("utf-8"), exit_code=exit_code,
                                     max_bytes=max_bytes, required_refs=required_refs, batch=batch)


def build_envelope_from_bytes(
    data: bytes, *, exit_code: int | None, max_bytes: int, kept_path: str | None = None,
    required_refs: tuple[str, ...] | None = (), batch: bool = False,
) -> dict:
    """Audita os bytes exatos. Apenas logs livres admitem UTF-8 com substituição.

    O limite inclui metadados, corpo e LF final nas duas renderizações. Um
    orçamento que não comporta cada número e sinal crítico gera ValueError.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes deve ser positivo")
    limit = min(max_bytes, MAX_BYTES)
    if batch or required_refs:
        try:
            text = _read_batch(data)
        except (ValueError, RecursionError):
            raise InvalidBatch(refs_requested=bool(required_refs)) from None
        # Nenhum campo do lote comprova uma referência enquanto a verificação está suspensa.
        if required_refs:
            raise MissingRequiredRefs(required_refs)
    else:
        text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    count = len(lines)
    metadata = {
        "exitCode": exit_code,
        "originalBytes": len(data),
        "originalLines": count,
        "originalSha256": hashlib.sha256(data).hexdigest(),
    }
    if kept_path is not None:
        metadata["keptPath"] = kept_path
    if required_refs is None:
        metadata["coverage"] = "unknown"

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
            f"max_bytes={limit} insuficiente para metadados e todos os sinais críticos"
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
