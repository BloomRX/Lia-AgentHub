"""Recibos de texto entregues pelo host em uma única execução."""
from __future__ import annotations

import json
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass, field
from uuid import UUID

from .integrity import sha256_bytes

MAX_CONTEXT_BYTES = 64 * 1024
_IDENTITY = ("runSha256", "pinSha256", "revision", "pathSha256")
Lines = tuple[int, int] | None


class ReceiptConflict(ValueError):
    code = "receipt_conflict"
    exit_status = 7

    def __init__(self):
        super().__init__("Recibos conflitantes. Descarte os recibos divergentes e releia a origem.")


def _digest(value: object) -> str:
    return sha256_bytes(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def scoped_run_id(run_id: UUID, task: UUID, permissions: UUID, workspace: UUID) -> UUID:
    """Vincula a execução aos identificadores opacos atuais do host."""
    return UUID(hex=_digest([run_id.hex, task.hex, permissions.hex, workspace.hex])[:32])


def validate_lines(lines: tuple[int, int] | None) -> None:
    if lines is not None and (
        not isinstance(lines, tuple) or len(lines) != 2
        or any(type(n) is not int for n in lines) or not 1 <= lines[0] <= lines[1] <= MAX_CONTEXT_BYTES
    ):
        raise ValueError("Intervalo de linhas inválido.")


class InvalidBatch(ValueError):
    code = "invalid_batch"
    exit_status = 6

    def __init__(self):
        super().__init__("Lote inválido. Reenvie o JSON completo em UTF-8 sem BOM.")


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidBatch()
    return result


def _invalid_constant(value: str) -> None:
    raise InvalidBatch()


def parse_batch(data: bytes, *, delivered: bool = False) -> tuple[str, list[dict]]:
    """Um documento UTF-8 estrito, inclusive nas chaves dos objetos aninhados."""
    try:
        text = data.decode("utf-8")
        value = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        raise InvalidBatch() from None
    if not delivered and isinstance(value, dict):
        if "items" in value and ("receipt" in value or _is_receipt(value)):
            raise InvalidBatch()
        value = value.get("items", [value])
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise InvalidBatch()
    return text, value


def _is_receipt(item: dict) -> bool:
    return any(k in item for k in ("pinSha256", "runSha256", "fileSha256", "pathSha256"))


def pin_digest(lock: dict) -> str:
    keys = ("skillId", "revision", "capabilityId", "version", "packageSha256",
            "treeSha256", "profile", "dependencies")
    return _digest({key: lock[key] for key in keys})


def _identity(host: UUID, lock: dict, path: str) -> tuple:
    return sha256_bytes(host.bytes), pin_digest(lock), lock["revision"], sha256_bytes(path.encode())


def _position(receipt: dict) -> tuple:
    lines = receipt["lines"]
    return tuple(receipt[k] for k in _IDENTITY) + (None if lines is None else tuple(lines),)


@dataclass(frozen=True)
class ContextMember:
    """Caminho canônico e bytes lidos pelo adaptador do ZIP fixado."""

    path: str = field(repr=False)
    content: bytes = field(repr=False)
    pin: str = field(repr=False)

    def select(self, lines: Lines) -> dict:
        validate_lines(lines)
        data = self.content
        if len(data) > MAX_CONTEXT_BYTES:
            raise ValueError("O contexto excede o limite de 64 KiB.")
        text = data.decode("utf-8")
        if lines is None:
            return {"text": text, "bytes": len(data), "sha256": sha256_bytes(data)}
        first, last = lines
        offsets = [0]
        for part in text.splitlines(keepends=True):
            offsets.append(offsets[-1] + len(part.encode("utf-8")))
        if last >= len(offsets):
            raise ValueError("O intervalo ultrapassa o fim do arquivo.")
        start, end = offsets[first - 1], offsets[last]
        region = data[start:end]
        return {
            "text": region.decode("utf-8"), "bytes": len(region), "sha256": sha256_bytes(region),
            "lines": list(lines), "lineCount": last - first + 1, "fileLineCount": len(offsets) - 1,
            "prefixBytes": start, "prefixSha256": sha256_bytes(data[:start]),
        }


@dataclass(frozen=True)
class ContextOrigin:
    """O host escolhe os membros e pedidos independentemente do JSON recebido."""

    lock: dict = field(repr=False)
    members: tuple[ContextMember, ...]
    requests: tuple[Lines, ...] = (None,)


def _emit(host: UUID, lock: dict, member: ContextMember, request: Lines) -> tuple[dict, str]:
    fields = dict(zip(_IDENTITY, _identity(host, lock, member.path), strict=True))
    if member.pin != fields["pinSha256"]:
        raise ReceiptConflict()
    selection = member.select(request)
    text = selection.pop("text")
    fields.update(fileSha256=sha256_bytes(member.content), lines=None)
    fields.update(selection)
    return {**fields, "ref": _digest(fields)}, text


def _same(value, expected) -> bool:
    if type(value) is not type(expected) or value != expected:
        return False
    return not isinstance(expected, list) or all(type(n) is int for n in value)


def _compare(receipt: dict, expected: dict) -> None:
    if (type(receipt) is not dict or receipt.keys() != expected.keys()
            or any(not _same(receipt[k], v) for k, v in expected.items())):
        raise ReceiptConflict()


def verify_receipt(receipt: dict, host: UUID, lock: dict, member: ContextMember,
                   request: Lines, *, item: dict | None = None) -> dict:
    """Reproduza a emissão do pedido externo usando somente a origem verificada."""
    if not isinstance(host, UUID) or not isinstance(member, ContextMember) or not lock:
        raise ReceiptConflict()
    try:
        expected, text = _emit(host, lock, member, request)
    except (ValueError, KeyError, TypeError):
        raise ReceiptConflict() from None
    _compare(receipt, expected)
    if item is not None:
        available = {**expected, "text": text, "path": member.path,
                     "skillId": lock["skillId"], "treeSha256": lock["treeSha256"]}
        for key in item.keys() & (available.keys() | {"prefixBytes", "prefixSha256",
                                                     "lineCount", "fileLineCount"}):
            if key not in available or not _same(item[key], available[key]):
                raise ReceiptConflict()
    return expected


def verify_batch(items: Iterable[dict], host: UUID | None, origin: ContextOrigin | None,
                 *, delivered: bool = False) -> list[dict]:
    """Apenas pedidos do host podem selecionar uma prova. Valide inclusive recibos avulsos."""
    requests = {}
    if origin is not None:
        if not isinstance(origin, ContextOrigin):
            raise ReceiptConflict()
        for request in origin.requests:
            try:
                validate_lines(request)
            except ValueError:
                raise ReceiptConflict() from None
            for member in origin.members:
                requests[sha256_bytes(member.path.encode()), request] = member, request

    verified = []
    for item in items:
        if type(item) is not dict:
            raise ReceiptConflict()
        wrapped = not delivered and "receipt" in item
        if not delivered and not wrapped and not _is_receipt(item):
            continue
        receipt = item["receipt"] if wrapped else item
        if origin is None or host is None or type(receipt) is not dict:
            raise ReceiptConflict()
        # Localize o pedido externo. Nunca use o intervalo declarado para recortar o arquivo.
        try:
            lines = receipt["lines"]
            member, request = requests[receipt["pathSha256"], None if lines is None else tuple(lines)]
        except (KeyError, TypeError):
            raise ReceiptConflict() from None
        expected = verify_receipt(receipt, host, origin.lock, member, request,
                                  item=item if wrapped else None)
        verified.append((expected, delivered or wrapped))

    by_key, by_ref = {}, {}
    for receipt, _ in verified:
        for index, key in ((by_key, _position(receipt)), (by_ref, receipt["ref"])):
            _compare(receipt, index.setdefault(key, receipt))
    return [receipt for receipt, counts in verified if counts]


class ContextReceipts:
    """Só recibos reproduzidos e confirmados pelo host permitem omitir texto."""

    def __init__(self, run_id: UUID, delivered: Iterable[dict] = (), *, origin: ContextOrigin | None = None):
        self._host = run_id
        self._issued: dict[str, dict] = {}
        self._confirmed: dict[tuple, dict] = {}
        self.restore(delivered, origin)

    pin_digest = staticmethod(pin_digest)

    def restore(self, delivered: Iterable[dict], origin: ContextOrigin | None) -> None:
        verified = verify_batch(delivered, self._host, origin, delivered=True)
        self._confirmed.update((_position(r), r) for r in verified)

    def reference(self, lock: dict, path: str, lines: Lines) -> str | None:
        validate_lines(lines)
        receipt = self._confirmed.get((*_identity(self._host, lock, path), lines))
        return receipt["ref"] if receipt else None

    def read_item(self, lock: dict, member: ContextMember, lines: Lines, *, budget: int) -> dict:
        receipt, text = _emit(self._host, lock, member, lines)
        if receipt["bytes"] > budget:
            return {"bytes": receipt["bytes"]}
        self._issued[receipt["ref"]] = deepcopy(receipt)
        item = {"text": text, "bytes": receipt["bytes"], "sha256": receipt["sha256"]}
        if lines is not None:
            item["lines"] = list(lines)
        return {**item, "receipt": receipt}

    def confirm(self, receipt: dict, delivered_text: str) -> None:
        """Compare com a emissão independente guardada durante a leitura do ZIP."""
        if type(receipt) is not dict or type(receipt.get("ref")) is not str:
            raise ReceiptConflict()
        expected = self._issued.get(receipt["ref"])
        if expected is None:
            raise ReceiptConflict()
        _compare(receipt, expected)
        if type(delivered_text) is not str or sha256_bytes(delivered_text.encode()) != expected["sha256"]:
            raise ReceiptConflict()
        self._confirmed[_position(expected)] = expected

    def snapshot(self) -> list[dict]:
        return deepcopy(list(self._confirmed.values()))
