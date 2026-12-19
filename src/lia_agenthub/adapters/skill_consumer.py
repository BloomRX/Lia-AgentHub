"""Offline consumption of an explicitly pinned Skill package."""
from __future__ import annotations

import io
import json
import re
import stat
import zipfile
import zlib
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from ..domain.context_receipts import (
    MAX_CONTEXT_BYTES, ContextMember, ContextOrigin, ContextReceipts, InvalidBatch,
    Lines, ReceiptConflict, parse_batch, pin_digest, validate_lines,
)
from ..domain.integrity import sha256_bytes, tree_hash
from ..domain.paths import looks_like_script, validate_relative
from .safe_extract import MAX_FILES, MAX_SINGLE, MAX_TOTAL_BYTES, inspect_directory, stat_import_path


MAX_CONTEXT_TOTAL_BYTES = 256 * 1024
MAX_CONTEXT_MEMBERS = 16


class ContextBudgetExceeded(ValueError):
    def __init__(self) -> None:
        super().__init__("O texto selecionado excede a franquia de leitura em bytes.")


def _read_json(data: bytes) -> object:
    try:
        return json.loads(data)
    except RecursionError:
        raise ValueError("O JSON excede a profundidade aceita.") from None


def read_receipts(path: Path) -> list[dict]:
    metadata = stat_import_path(path)
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_CONTEXT_TOTAL_BYTES:
        raise InvalidBatch()
    with path.open("rb") as stream:
        data = stream.read(MAX_CONTEXT_TOTAL_BYTES + 1)
    if len(data) > MAX_CONTEXT_TOTAL_BYTES:
        raise InvalidBatch()
    return parse_batch(data, delivered=True)[1]


def read_lock(lock_path: Path) -> dict:
    lock_stat = stat_import_path(lock_path)
    if not stat.S_ISREG(lock_stat.st_mode) or lock_stat.st_size > MAX_SINGLE:
        raise ValueError("Manifesto de consumo excede o limite de tamanho.")
    lock = _read_json(lock_path.read_bytes())
    if not isinstance(lock, dict) or type(lock.get("lockVersion")) is not int or lock["lockVersion"] != 1:
        raise ValueError("Versão do manifesto de consumo desconhecida.")
    keys = ("skillId", "capabilityId", "version", "packageSha256", "treeSha256", "profile")
    if any(not isinstance(lock.get(key), str) or not lock[key].strip() for key in keys):
        raise ValueError("Manifesto de consumo incompleto.")
    if any(not re.fullmatch(r"[a-f0-9]{64}", lock[key]) for key in ("packageSha256", "treeSha256")):
        raise ValueError("Hash inválido no manifesto de consumo.")
    skill_id = lock["skillId"]
    revision = lock.get("revision")
    if not skill_id.startswith("urn:lia:cap:") or type(revision) is not int or revision < 1:
        raise ValueError("Identidade ou revisão da oficina inválida.")
    UUID(skill_id.removeprefix("urn:lia:cap:"))
    dependencies = lock.get("dependencies")
    if not isinstance(dependencies, list) or len(dependencies) > 100:
        raise ValueError("Lista de dependências inválida.")
    seen = {skill_id}
    for requirement in dependencies:
        if not isinstance(requirement, dict) or set(requirement) != {"skillId", "revision", "treeSha256"}:
            raise ValueError("Dependência precisa declarar ID, revisão e árvore.")
        identity = requirement["skillId"]
        if (not isinstance(identity, str) or not identity.startswith("urn:lia:cap:")
                or identity in seen or type(requirement["revision"]) is not int
                or requirement["revision"] < 1
                or not isinstance(requirement["treeSha256"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", requirement["treeSha256"])):
            raise ValueError("Dependência fixa inválida ou duplicada.")
        UUID(identity.removeprefix("urn:lia:cap:"))
        seen.add(identity)
    return lock


def dependency_pin(lock: dict) -> dict:
    return {name: lock[name] for name in ("skillId", "revision", "treeSha256")}


def read_revocations(path: Path) -> set[tuple[str, int]]:
    metadata = stat_import_path(path)
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_SINGLE:
        raise ValueError("Lista de revogações inválida.")
    document = _read_json(path.read_bytes())
    if (not isinstance(document, dict) or type(document.get("revocationVersion")) is not int
            or document["revocationVersion"] != 1 or not isinstance(document.get("revisions"), list)
            or len(document["revisions"]) > 10000):
        raise ValueError("Lista de revogações inválida.")
    revisions = set()
    for pin in document["revisions"]:
        if not isinstance(pin, dict) or set(pin) != {"skillId", "revision", "treeSha256"}:
            raise ValueError("Revogação inválida.")
        identity, revision, digest = pin["skillId"], pin["revision"], pin["treeSha256"]
        if (not isinstance(identity, str) or not identity.startswith("urn:lia:cap:")
                or type(revision) is not int or revision < 1 or not isinstance(digest, str)
                or not re.fullmatch(r"[a-f0-9]{64}", digest)):
            raise ValueError("Revogação inválida.")
        UUID(identity.removeprefix("urn:lia:cap:"))
        revisions.add((identity, revision))
    return revisions


def _require_available(pin: dict, revoked: set[tuple[str, int]]) -> None:
    if (pin["skillId"], pin["revision"]) in revoked:
        raise ValueError(f"Revisão revogada: {pin['skillId']} / {pin['revision']}")


def _verify_dependencies(lock: dict, sources: tuple[tuple[Path, Path], ...],
                         revoked: set[tuple[str, int]]) -> None:
    if len(sources) > 100:
        raise ValueError("O conjunto local excede 100 dependências.")
    supplied = {}
    for pin_path, directory in sources:
        pin = read_lock(pin_path)
        identity = pin["skillId"]
        if identity == lock["skillId"] or identity in supplied or pin["profile"] != lock["profile"]:
            raise ValueError("Dependência local duplicada ou de outro perfil.")
        supplied[identity] = (pin, directory)
    validated = set()
    visiting = {lock["skillId"]}

    def visit(requirement: dict) -> None:
        identity = requirement["skillId"]
        _require_available(requirement, revoked)
        if identity in visiting:
            raise ValueError(f"Ciclo de dependência: {identity}")
        local = supplied.get(identity)
        if local is None:
            raise ValueError(f"Dependência local ausente: {identity}")
        pin, directory = local
        if requirement != dependency_pin(pin):
            raise ValueError(f"Revisão de dependência divergente: {identity}")
        if identity in validated:
            return
        visiting.add(identity)
        for child in pin["dependencies"]:
            visit(child)
        files = inspect_directory(directory).files
        if not any(entry.path == "SKILL.md" for entry in files) or tree_hash({
            entry.path: sha256_bytes(entry.data) for entry in files
        }) != pin["treeSha256"]:
            raise ValueError(f"Árvore da dependência local diverge: {identity}")
        visiting.remove(identity)
        validated.add(identity)

    for requirement in lock["dependencies"]:
        visit(requirement)
    if validated != supplied.keys():
        raise ValueError("Dependência local fornecida sem referência no manifesto.")


def _available_package(lock_path: Path, package_path: Path,
                       dependencies: tuple[tuple[Path, Path], ...], revocations: Path | None) -> dict:
    lock = read_lock(lock_path)
    revoked = read_revocations(revocations) if revocations is not None else set()
    _require_available(lock, revoked)
    _verify_dependencies(lock, dependencies, revoked)
    package_stat = stat_import_path(package_path)
    if not stat.S_ISREG(package_stat.st_mode) or package_stat.st_size > MAX_TOTAL_BYTES:
        raise ValueError("Pacote inválido ou grande demais.")
    return lock


def _require_regular_entry(entry: zipfile.ZipInfo) -> None:
    mode = stat.S_IFMT(entry.external_attr >> 16)
    special_attributes = stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_REPARSE_POINT
    if entry.is_dir() or mode not in (0, stat.S_IFREG) or entry.external_attr & special_attributes:
        raise ValueError("O pacote contém link ou arquivo especial.")
    if entry.flag_bits & 0x1:
        raise ValueError("O pacote contém entrada criptografada.")


def _read_archive_entry(package: zipfile.ZipFile, entry: zipfile.ZipInfo) -> bytes:
    content = bytearray()
    try:
        with package.open(entry) as stream:
            while chunk := stream.read(min(64 * 1024, entry.file_size - len(content) + 1)):
                content.extend(chunk)
                if len(content) > entry.file_size:
                    raise ValueError("O conteúdo excede o tamanho declarado da entrada.")
    except (EOFError, OSError, RuntimeError, zipfile.BadZipFile, zlib.error) as error:
        raise ValueError("Não foi possível descompactar a entrada do pacote.") from error
    if len(content) != entry.file_size:
        raise ValueError("O conteúdo diverge do tamanho declarado da entrada.")
    return bytes(content)


def _read_metadata(package: zipfile.ZipFile, name: str, label: str) -> dict:
    try:
        entry = package.getinfo(name)
    except KeyError as error:
        raise ValueError(f"{label} ausente no pacote.") from error
    _require_regular_entry(entry)
    if entry.file_size > MAX_SINGLE:
        raise ValueError(f"{label} excede o limite.")
    result = _read_json(_read_archive_entry(package, entry))
    if not isinstance(result, dict):
        raise ValueError(f"{label} inválido.")
    return result


def _declared_payload(package: zipfile.ZipFile, lock: dict) -> dict[str, tuple[zipfile.ZipInfo, str]]:
    entries = package.infolist()
    if len(entries) > MAX_FILES or sum(item.file_size for item in entries) > MAX_TOTAL_BYTES:
        raise ValueError("O pacote excede os limites de materialização.")
    if any(entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) for entry in entries):
        raise ValueError("O pacote contém um método de compressão incompatível.")
    canonical_names = {entry.filename.casefold() for entry in entries}
    if len(canonical_names) != len(entries) or any(entry.orig_filename != entry.filename for entry in entries):
        raise ValueError("O pacote contém entradas repetidas ou caminhos ambíguos.")
    manifest = _read_metadata(package, "manifest.json", "O manifesto do pacote")
    if (type(manifest.get("formatVersion")) is not int or manifest["formatVersion"] != 1
            or (manifest.get("type"), manifest.get("id"), manifest.get("version")) != (
                "agent-skill", lock["capabilityId"], lock["version"]
            )):
        raise ValueError("O manifesto do pacote diverge da Skill fixada.")
    provenance = _read_metadata(package, "provenance.json", "A procedência")
    source = provenance.get("source")
    if not isinstance(source, dict) or source.get("upstream") != f"{lock['skillId']}:{lock['revision']}":
        raise ValueError("A procedência diverge da revisão da oficina.")

    payload_manifest = manifest.get("payload")
    if not isinstance(payload_manifest, dict) or payload_manifest.get("root") != "payload/":
        raise ValueError("Manifesto de payload inválido.")
    declared = payload_manifest.get("files")
    if not isinstance(declared, list) or not 1 <= len(declared) <= MAX_FILES:
        raise ValueError("Lista de arquivos do payload inválida.")
    declared_by_path = {}
    for item in declared:
        if (not isinstance(item, dict) or not isinstance(item.get("path"), str)
                or not isinstance(item.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", item["sha256"])
                or type(item.get("size")) is not int or not 0 <= item["size"] <= MAX_SINGLE):
            raise ValueError("Arquivo declarado com caminho, tamanho ou SHA-256 inválido.")
        declared_by_path[item["path"]] = item

    payload = {entry.filename.removeprefix("payload/"): entry for entry in entries
               if entry.filename.startswith("payload/")}
    if len(declared) != len(declared_by_path) or payload.keys() != declared_by_path.keys():
        raise ValueError("O payload diverge da lista declarada de arquivos.")

    result = {}
    directory_spellings = {}
    for rel, entry in payload.items():
        safe = validate_relative(rel)
        if safe.posix != rel:
            raise ValueError("O payload contém caminhos ambíguos.")
        for length in range(1, len(safe.parts)):
            spelling = "/".join(safe.parts[:length])
            canonical = spelling.casefold()
            if (f"payload/{canonical}" in canonical_names
                    or directory_spellings.setdefault(canonical, spelling) != spelling):
                raise ValueError("O payload contém caminhos ambíguos.")
        _require_regular_entry(entry)
        declared_entry = declared_by_path[rel]
        if entry.file_size != declared_entry["size"]:
            raise ValueError("O tamanho do arquivo diverge do manifesto.")
        result[rel] = (entry, declared_entry["sha256"])

    digest = tree_hash({rel: expected for rel, (_, expected) in result.items()})
    hashes = manifest.get("hashes")
    if ("SKILL.md" not in result or digest != lock["treeSha256"]
            or not isinstance(hashes, dict) or digest != hashes.get("treeHash")):
        raise ValueError("A árvore da Skill diverge da revisão fixada.")
    return result


@contextmanager
def _pinned_package(package_path: Path, lock: dict):
    with package_path.open("rb") as stream:
        data = stream.read(MAX_TOTAL_BYTES + 1)
    if len(data) > MAX_TOTAL_BYTES or sha256_bytes(data) != lock["packageSha256"]:
        raise ValueError("O SHA-256 do pacote diverge da revisão fixada.")
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        yield package, _declared_payload(package, lock)


def _verified_member(package: zipfile.ZipFile, entry: zipfile.ZipInfo, expected: str) -> bytes:
    content = _read_archive_entry(package, entry)
    if sha256_bytes(content) != expected:
        raise ValueError("O SHA-256 do arquivo diverge do manifesto.")
    return content


def _validate_context_budget(max_bytes: int) -> None:
    if type(max_bytes) is not int or not 0 <= max_bytes <= MAX_CONTEXT_BYTES:
        raise ValueError("A franquia deve ser um número inteiro entre 0 e 65.536 bytes.")


def _validate_context_member(member: str) -> None:
    if not isinstance(member, str) or "*" in member or "?" in member:
        raise ValueError("Selecione SKILL.md ou um arquivo .md ou .txt de references/.")
    safe = validate_relative(member)
    if safe.posix != member or (member != "SKILL.md" and (
        len(safe.parts) < 2 or safe.parts[0] != "references" or looks_like_script(safe.parts)
        or not safe.parts[-1].lower().endswith((".md", ".txt"))
    )):
        raise ValueError("Selecione SKILL.md ou um arquivo .md ou .txt de references/.")


def _context_member(package, payload, lock: dict, path: str) -> ContextMember:
    if path not in payload or payload[path][0].file_size > MAX_CONTEXT_BYTES:
        raise ReceiptConflict()
    return ContextMember(path, _verified_member(package, *payload[path]), pin_digest(lock))


def read_context_origin(lock_path: Path, package_path: Path, member: str, *,
                        requests: tuple[Lines, ...] = (None,)) -> ContextOrigin:
    """Obtenha a origem do envelope sem usar campos do lote recebido."""
    _validate_context_member(member)
    lock = _available_package(lock_path, package_path, (), None)
    with _pinned_package(package_path, lock) as (package, payload):
        return ContextOrigin(lock, (_context_member(package, payload, lock, member),), requests)


def read_context(lock_path: Path, package_path: Path, member: str = "SKILL.md", *,
                 dependencies: tuple[tuple[Path, Path], ...] = (),
                 revocations: Path | None = None,
                 max_bytes: int = MAX_CONTEXT_BYTES, lines: tuple[int, int] | None = None,
                 receipts: ContextReceipts | None = None, delivered: list[dict] | None = None,
                 extra_requests: tuple[Lines, ...] = ()) -> dict:
    """Read one pinned text member within the caller's byte budget."""
    batch = read_contexts(lock_path, package_path, [member], dependencies=dependencies,
                          revocations=revocations, max_bytes_per_item=max_bytes,
                          lines=lines, receipts=receipts, delivered=delivered,
                          extra_requests=extra_requests)
    if batch["skipped"]:
        if batch["skipped"][0]["bytes"] > MAX_CONTEXT_BYTES:
            raise ValueError("O contexto excede o limite de 64 KiB.")
        raise ContextBudgetExceeded()
    item, = batch["items"]
    if "receiptRef" in item:
        return item
    return {**dependency_pin(batch), **item}


def read_contexts(lock_path: Path, package_path: Path, members: list[str], *,
                  max_bytes_per_item: int = MAX_CONTEXT_BYTES,
                  max_total_bytes: int = MAX_CONTEXT_BYTES,
                  dependencies: tuple[tuple[Path, Path], ...] = (),
                  revocations: Path | None = None, lines: tuple[int, int] | None = None,
                  receipts: ContextReceipts | None = None, delivered: list[dict] | None = None,
                  extra_requests: tuple[Lines, ...] = ()) -> dict:
    """Read texts in request order, stopping inclusion at the first total-budget miss."""
    _validate_context_budget(max_bytes_per_item)
    validate_lines(lines)
    if lines is not None and len(members) != 1:
        raise ValueError("Selecione um único membro para ler um intervalo.")
    if type(max_total_bytes) is not int or not 0 <= max_total_bytes <= MAX_CONTEXT_TOTAL_BYTES:
        raise ValueError("A franquia total deve ser um número inteiro entre 0 e 262.144 bytes.")
    if not 1 <= len(members) <= MAX_CONTEXT_MEMBERS:
        raise ValueError("Selecione entre 1 e 16 membros.")
    for member in members:
        _validate_context_member(member)
    if len(set(members)) != len(members):
        raise ValueError("A seleção contém membros repetidos.")

    lock = _available_package(lock_path, package_path, dependencies, revocations)
    items, skipped = [], []
    total = 0
    avoided = 0
    total_blocked = False
    with _pinned_package(package_path, lock) as (package, payload):
        if any(member not in payload for member in members):
            raise ValueError("O arquivo selecionado não foi declarado no pacote.")
        loaded = {}
        if delivered:
            if receipts is None:
                raise ReceiptConflict()
            loaded = {path: _context_member(package, payload, lock, path) for path in members
                      if payload[path][0].file_size <= MAX_CONTEXT_BYTES}
            origin = ContextOrigin(lock, tuple(loaded.values()), (lines, *extra_requests))
            receipts.restore(delivered, origin)
        for member in members:
            entry, _ = payload[member]
            if receipts is not None:
                ref = receipts.reference(lock, member, lines)
                if ref is not None:
                    items.append({"receiptRef": ref})
                    avoided += 1
                    continue
            budget = min(max_bytes_per_item, max_total_bytes - total)
            size = entry.file_size
            item = None
            if not total_blocked and (size <= budget or lines is not None and size <= MAX_CONTEXT_BYTES):
                verified = loaded.get(member) or _context_member(package, payload, lock, member)
                if receipts is None:
                    selection = verified.select(lines)
                    item = {k: selection[k] for k in ("sha256", "text", "bytes", "lines") if k in selection}
                else:
                    item = receipts.read_item(lock, verified, lines, budget=budget)
                size = item["bytes"]
            if size > max_bytes_per_item:
                skipped.append({"path": member, "reason": "item_budget", "bytes": size})
            elif total_blocked or total + size > max_total_bytes:
                total_blocked = True
                skipped.append({"path": member, "reason": "total_budget", "bytes": size})
            else:
                items.append({"path": member, **item})
                total += size
    result = {**dependency_pin(lock), "items": items, "skipped": skipped, "totalBytes": total}
    if receipts is not None:
        result["avoidedRereads"] = avoided
    return result


def materialize(lock_path: Path, package_path: Path, destination: Path, *,
                dependencies: tuple[tuple[Path, Path], ...] = (),
                revocations: Path | None = None) -> dict:
    """Verify the dependency closure and package before preparing a new directory."""
    lock = _available_package(lock_path, package_path, dependencies, revocations)
    if destination.exists() or destination.is_symlink():
        raise ValueError("O destino já existe. Escolha uma pasta nova.")

    with _pinned_package(package_path, lock) as (package, payload):
        destination.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".lia-skill-", dir=destination.parent) as temporary:
            staging = Path(temporary) / "skill"
            staging.mkdir()
            for rel, (entry, expected) in payload.items():
                content = _verified_member(package, entry, expected)
                target = staging / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as output:
                    output.write(content)
            if destination.exists() or destination.is_symlink():
                raise ValueError("O destino passou a existir durante a operação.")
            staging.rename(destination)

    return {"path": str(destination), "treeSha256": lock["treeSha256"], "profile": lock["profile"]}
