"""CLI de desenvolvimento — `validate`, `pack`, `export`, `diagnostico`, `index`,
`inventory`.

Existe porque nem todo fluxo do produto precisa de janela. O `.exe` abre a
interface; a CLI serve a quem está automatizando ou depurando. As duas usam o
mesmo `AgentHub`, então não há dois comportamentos para manter.

**O que a CLI NÃO faz:** conectar MCP, executar Skill, instalar coisa alguma.
É a mesma fronteira da interface, verificada pelos mesmos testes.

Códigos de saída (contrato estável, usado por scripts):
    0  sucesso
    1  o recurso tem erro bloqueante / a operação foi recusada
    2  uso incorreto, caminho inexistente ou falha de leitura
    3–6  envelope: cobertura desconhecida, referência ausente, orçamento insuficiente, lote inválido
    7  conflito entre recibos ou com a origem verificada
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from uuid import UUID

from .app import AgentHub


def _json(obj, *, compact: bool = False) -> None:
    if sys.stdout is None:
        return
    # Redirecionamentos no Windows podem usar uma página de código legada.
    print(json.dumps(
        obj, ensure_ascii=True, indent=None if compact else 2,
        separators=(",", ":") if compact else None,
    ))


def _erro(msg: str, codigo: int = 2) -> int:
    if sys.stderr is not None:
        print(f"erro: {msg}", file=sys.stderr)
    return codigo


def _hub(args) -> AgentHub:
    from .adapters.paths_resolver import resolve_locations
    return AgentHub(resolve_locations(Path(args.home) if args.home else None))


# --------------------------------------------------------------------------
def _parse_console_limit(value: str) -> int:
    try:
        limit = int(value)
    except ValueError:
        limit = -1
    if limit < 0:
        raise argparse.ArgumentTypeError("informe um número inteiro não negativo.")
    return limit


def cmd_diagnostico(args) -> int:
    from dataclasses import asdict

    from .adapters.platform_check import (
        probe_agent_smoke, probe_consoles, probe_env_presence, probe_local_ports,
    )
    from .adapters.paths_resolver import resolve_locations

    if args.agent_args and (not args.agent_smoke or args.agent_args[0] != "--"):
        return _erro("use --agent-smoke EXE -- antes dos argumentos do executável")
    if args.agent_smoke == "":
        return _erro("--agent-smoke exige um executável")
    if any(not name or "=" in name or "\0" in name for name in args.env):
        return _erro("--env exige somente o nome da variável")
    ports = []
    if args.ports is not None:
        try:
            ports = [int(port) for port in args.ports.split(",")]
        except ValueError:
            return _erro("--ports exige uma lista de portas de 1 a 65535 separadas por vírgula")
        if not all(1 <= port <= 65535 for port in ports):
            return _erro("--ports exige portas de 1 a 65535")

    probes = {}
    if ports:
        probes["ports"] = probe_local_ports(ports)
    if args.env:
        probes["env"] = probe_env_presence(args.env)
    if args.agent_smoke:
        probes["agent_smoke"] = asdict(probe_agent_smoke(args.agent_smoke, args.agent_args[1:]))
    consoles = probe_consoles(args.limite_consoles) if args.consoles else None
    if consoles is not None:
        probes["consoles"] = asdict(consoles)
        if consoles.available:
            del probes["consoles"]["reason"]
    status = 0
    if consoles is not None:
        if consoles.acima_do_limite is True:
            status = 1
        elif consoles.available and consoles.acima_do_limite is None:
            status = 2
    if probes:
        if args.json:
            _json(probes)
            return status
        for port, opened in probes.get("ports", {}).items():
            print(f"TCP 127.0.0.1:{port} {'aberta' if opened else 'fechada'}")
        for name, present in probes.get("env", {}).items():
            print(f"{name} {'presente' if present else 'ausente'}")
        if smoke := probes.get("agent_smoke"):
            timeout = "sim" if smoke["timed_out"] else "não"
            exit_code = smoke["exit_code"] if smoke["exit_code"] is not None else "indisponível"
            print(f"Smoke de subagente [{smoke['category']}] {smoke['label']} "
                  f"(código de saída {exit_code}, timeout {timeout}, {smoke['duration_ms']:.1f} ms)")
        if consoles is not None:
            if consoles.available:
                dcom = consoles.openconsole_dcom if consoles.openconsole_dcom is not None else "indisponível"
                above_limit = {True: "sim", False: "não", None: "indeterminado"}[consoles.acima_do_limite]
                without_client = (consoles.openconsole_sem_cliente if consoles.openconsole_sem_cliente is not None
                                  else "indeterminado")
                orphans = consoles.conhost_orfao if consoles.conhost_orfao is not None else "indeterminado"
                print(f"Consoles | processos {consoles.processes} | OpenConsole {consoles.openconsole} "
                      f"(DcomLaunch {dcom}, sem cliente {without_client}) | "
                      f"conhost {consoles.conhost} (órfãos {orphans}) | "
                      f"consultados {consoles.processos_consultados} | sem consulta {consoles.processos_sem_consulta} | "
                      f"suspeitos {consoles.suspeitos} | RAM livre {consoles.ram_livre_gb:.2f} GiB | "
                      f"limite {consoles.limite} "
                      f"(excedido {above_limit})")
            else:
                print(f"Consoles indisponível. {consoles.reason}")
        return status

    locs = resolve_locations(Path(args.home) if args.home else None)
    print("Caminhos resolvidos (fonte da verdade: arquivos em disco)")
    for chave, valor in locs.as_dict().items():
        p = Path(str(valor))
        marca = "OK " if p.exists() else "-- "
        print(f"  {marca}{chave:12} {valor}")
    if args.json:
        _json(locs.as_dict())
    return 0


def cmd_validate(args) -> int:
    """Valida um caminho ANTES de importar, ou um id já na biblioteca."""
    alvo = args.alvo
    hub = _hub(args)
    caminho = Path(alvo)

    if not caminho.exists():
        # Pode ser um id da biblioteca.
        try:
            detalhe = hub.detail(alvo)
        except Exception:
            return _erro(f"não é caminho existente nem id na biblioteca: {alvo}")
        rel = hub.validate(alvo)
        return _imprimir_validacao(rel, nome=detalhe.get("name", alvo))

    if caminho.is_dir():
        skill = caminho / "SKILL.md"
        if not skill.is_file():
            return _erro(f"diretório sem SKILL.md: {caminho}")
        texto = skill.read_text(encoding="utf-8", errors="replace")
        from .domain.skills import check_references, folder_name_do_recurso, validate_skill
        arquivos = {str(p.relative_to(caminho)).replace("\\", "/")
                    for p in caminho.rglob("*") if p.is_file()}
        pasta = folder_name_do_recurso(str(caminho), list(arquivos))
        issues = validate_skill(texto, folder_name=pasta)
        issues.extend(check_references(texto, arquivos, folder_name=pasta))
        rel = _relatorio(issues)
        return _imprimir_validacao(rel, nome=caminho.name)

    if caminho.suffix.lower() in (".zip", ".lia-capability"):
        return _erro("validação de pacote usa `lia-agenthub verify-package <arquivo>`")

    return _erro(f"não sei validar: {caminho}")


def _relatorio(issues) -> dict:
    return {
        "issues": [i.as_dict() for i in issues],
        "summary": {s: sum(1 for i in issues if i.severity.value == s)
                    for s in ("error", "warning", "info", "review")},
        "note": "Validação estrutural. Não avalia se o conteúdo é seguro.",
    }


def _imprimir_validacao(rel: dict, *, nome: str) -> int:
    s = rel["summary"]
    print(f"Validação de `{nome}`")
    print(f"  erros: {s.get('error', 0)}  avisos: {s.get('warning', 0)}  "
          f"info: {s.get('info', 0)}  revisão: {s.get('review', 0)}")
    for i in rel["issues"]:
        print(f"  [{i['severity']:7}] {i['code']}: {i['message']}")
    if rel.get("note"):
        print(f"\n{rel['note']}")
    return 1 if s.get("error", 0) else 0


def cmd_pack(args) -> int:
    """Empacota em `.lia-capability` (é o `export` com destino explícito)."""
    hub = _hub(args)
    destino = args.dest or None
    r = hub.export(args.id, target=args.target, destination=destino)
    if not r.get("ok"):
        print(f"recusado: {r.get('refusedReason', r.get('reason', 'motivo não informado'))}",
              file=sys.stderr)
        if r.get("hint"):
            print(f"dica: {r['hint']}", file=sys.stderr)
        return 1
    print(f"pacote: {r['path']}")
    for chave in ("contentHash", "treeHash"):
        if r.get(chave):
            print(f"  {chave}: {r[chave]}")
    for aviso in r.get("warnings") or []:
        print(f"  aviso: {aviso}")
    return 0


def cmd_export(args) -> int:
    return cmd_pack(args)


def cmd_index(args) -> int:
    hub = _hub(args)
    if args.publish:
        r = hub.publish_index()
        if not r.get("ok"):
            print(f"publicação recusada: {r.get('reason', '')}", file=sys.stderr)
            return 1
        print(f"índice: {r['path']} ({r['count']} capacidade(s))")
        return 0
    idx = hub.read_index()
    if args.json:
        _json(idx)
        return 0
    caps = (idx or {}).get("capabilities") or []
    print(f"{len(caps)} capacidade(s) no índice")
    for c in caps:
        lic = c.get("license") or "desconhecida"
        print(f"  {c.get('id'):32} {c.get('trust'):16} {lic}")
    return 0


def cmd_verify_package(args) -> int:
    hub = _hub(args)
    r = hub.verify_package(args.arquivo)
    if args.json:
        _json(r)
    else:
        estado = "íntegro" if r.get("ok") else "ALTERADO ou inválido"
        print(f"{args.arquivo}: {estado}")
        # `verify_package` explica a recusa em `problems`, não em `reason`.
        # Ler a chave errada fazia a CLI dizer apenas "ALTERADO" sem por quê.
        for problema in r.get("problems") or []:
            print(f"  - {problema}")
        if r.get("treeHashOk") is not None:
            print(f"  treeHash confere: {'sim' if r['treeHashOk'] else 'não'}")
        print("  Isto prova integridade, não autoria.")
    return 0 if r.get("ok") else 1


def cmd_inventory(args) -> int:
    """Recebe inventário v1. `--preview` é o padrão; gravar exige `--commit`.

    O padrão ser dry-run não é detalhe de ergonomia: sem `--commit` nada é
    gravado, então um comando errado não deixa recibo nem índice.
    """
    from .adapters.inventory_intake import IntakeError

    acao = args.inventory_cmd
    hub = _hub(args)

    if acao == "state":
        estado = hub.inventory_state()
        if args.json:
            _json(estado)
        elif not estado.get("ok"):
            print(f"erro: {estado.get('error')}", file=sys.stderr)
        else:
            print(f"{estado['count']} identidade(s) conhecida(s) — teto: inventoried")
            for r in estado["records"]:
                print(f"  {r['id']:46} {r['kind'] or '-':14} "
                      f"{r['issuerProject'] or '-':16} {r['lastRevision']}")
        return 0 if estado.get("ok") else 1

    if acao == "receipts":
        recibos = hub.inventory_receipts()
        if args.json:
            _json({"ok": True, "receipts": recibos})
        else:
            print(f"{len(recibos)} recibo(s)")
            for r in recibos:
                print(f"  {r.get('receiptId','')}  {r.get('state',''):12} "
                      f"{r.get('issuerProject',''):14} {r.get('revision','')}")
        return 0

    if acao == "receipt":
        try:
            recibo = hub.inventory_receipt(args.recibo_id)
        except IntakeError as e:
            return _erro(str(e))
        if args.json:
            _json(recibo)
        else:
            print(f"Recibo {recibo.get('receiptId')} — estado {recibo.get('state')}")
            print(f"  emissor   {recibo.get('issuerProject')}")
            print(f"  inventário {recibo.get('inventoryId')} rev {recibo.get('revision')}")
            print(f"  arquivo   {recibo.get('fileName')} sha256 {recibo.get('fileDigest')}")
            print(f"  recebido  {recibo.get('receivedAt')}")
            print(f"  registros {recibo.get('recordCount')} "
                  f"(admitidos {recibo.get('admitted')}, "
                  f"em quarentena {recibo.get('quarantined')})")
            for a in recibo.get("findings") or []:
                print(f"    [{a.get('severity')}] {a.get('code')}: {a.get('message')}")
            print(f"  {recibo.get('note','')}")
        return 0

    # preview / receive
    try:
        plano = (hub.inventory_receive(args.arquivo) if args.commit
                 else hub.inventory_preview(args.arquivo))
    except IntakeError as e:
        return _erro(str(e))

    if args.json:
        _json(plano)
    else:
        if plano["committed"]:
            marca = "RECEBIDO"
        elif args.commit:
            # Pediu para gravar e não gravou: dizer "pré-visualização" aqui
            # esconderia que o recebimento foi recusado.
            marca = "RECUSADO (nada gravado)"
        else:
            marca = "PRÉ-VISUALIZAÇÃO (nada gravado)"
        print(f"{marca} — estado: {plano['state']}")
        env = plano.get("envelope")
        if env:
            print(f"  emissor   {env['issuer'].get('project')}")
            print(f"  inventário {env['inventoryId']} rev {env['revision']}")
            print(f"  gerado em {env['generatedAt']} | completo: {env['complete']}")
            print(f"  arquivo   sha256 {env['fileDigest']}")
        if plano.get("classifications"):
            print("  classificação:")
            for classe, qtd in sorted(plano["classifications"].items()):
                print(f"    {classe:20} {qtd}")
        for a in plano.get("findings") or []:
            local = f" ({a['where']})" if a.get("where") else ""
            print(f"  [{a['severity']}] {a['code']}: {a['message']}{local}")
            if a.get("hint"):
                print(f"      -> {a['hint']}")
        if plano.get("feedProblem"):
            print(f"  conflito de feed: {plano['feedProblem']}")
        if plano.get("receiptPath"):
            print(f"  recibo    {plano['receiptPath']}")
        if plano.get("quarantinePath"):
            print(f"  retenção  {plano['quarantinePath']}")
            print("            registros não admitidos ficam retidos para revisão; "
                  "o estado do documento é o acima")
        print("  Fronteira: nada foi executado, instalado ou conectado. "
              "Teto de estado: inventoried.")

    if not plano["ok"]:
        return 1
    return 0


# --------------------------------------------------------------------------
def cmd_skill(args) -> int:
    from .adapters.paths_resolver import resolve_locations
    import stat

    from .adapters.safe_extract import MAX_FILES, MAX_SINGLE, inspect_directory, stat_import_path
    from .domain.unicode_policy import has_bom
    from .adapters.skill_workshop import SkillWorkshop
    from .domain.errors import SecurityError

    locations = resolve_locations(Path(args.home) if args.home else None)
    workshop = SkillWorkshop(locations.home / "Oficina" / "skills.sqlite3")
    parameters = {}
    for name in ("skill_id", "generation", "revision", "reason"):
        if hasattr(args, name):
            parameters[name] = getattr(args, name)
    try:
        if hasattr(args, "arquivo"):
            source = Path(args.arquivo)
            metadata = stat_import_path(source)
            if stat.S_ISDIR(metadata.st_mode):
                entries = inspect_directory(source).files
                if len(entries) > MAX_FILES:
                    return _erro("A pasta excede o limite de arquivos.", 1)
                files = {entry.path: entry.data for entry in entries}
                if "SKILL.md" not in files:
                    return _erro("A pasta precisa de um SKILL.md na raiz.", 1)
                seen_paths = {}
                for path, data in files.items():
                    parts = path.split("/")
                    if has_bom(data):
                        return _erro(f"Arquivo começa com BOM: {path}", 1)
                    for length in range(1, len(parts) + 1):
                        prefix = "/".join(parts[:length])
                        if seen_paths.setdefault(prefix.casefold(), prefix) != prefix:
                            return _erro(f"Colisão de caminhos na pasta: {path}", 1)
                parameters["text"] = files.pop("SKILL.md").decode("utf-8")
                parameters["files"] = files
            else:
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_SINGLE:
                    return _erro("SKILL.md inválido ou grande demais.", 1)
                with source.open("rb") as stream:
                    data = stream.read(MAX_SINGLE + 1)
                if len(data) > MAX_SINGLE or has_bom(data):
                    return _erro("SKILL.md excede o limite ou começa com BOM.", 1)
                parameters["text"] = data.decode("utf-8")
        if getattr(args, "origin", None):
            origin_path = Path(args.origin)
            metadata = stat_import_path(origin_path)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 65536:
                return _erro("O manifesto de origem precisa ser um JSON de até 64 KiB.", 1)
            parameters["origin"] = json.loads(origin_path.read_bytes())
        if args.skill_cmd == "fork":
            from .domain.integrity import sha256_bytes

            evidence = Path(args.copy_evidence)
            metadata = stat_import_path(evidence)
            if not stat.S_ISREG(metadata.st_mode) or not 0 < metadata.st_size <= 65536:
                return _erro("A evidência de cópia precisa ser um arquivo de até 64 KiB.", 1)
            with evidence.open("rb") as stream:
                content = stream.read(65537)
            if not content.strip() or len(content) > 65536:
                return _erro("A evidência de cópia está vazia ou excede 64 KiB.", 1)
            parameters["copy_basis_sha256"] = sha256_bytes(content)
        if args.skill_cmd == "pack":
            from tempfile import TemporaryDirectory
            from .adapters.safe_extract import Extraction, ExtractedFile
            from .domain.paths import looks_like_script
            from .adapters.skill_consumer import dependency_pin, read_lock

            if len(args.requires) > 100:
                return _erro("O manifesto aceita no máximo 100 dependências.", 1)
            if args.requires and not args.profile:
                return _erro("--requires precisa de --profile para gerar o manifesto.", 1)
            pins = [read_lock(Path(path)) for path in args.requires]
            if any(pin["profile"] != args.profile for pin in pins):
                return _erro("O manifesto de dependência precisa usar o mesmo perfil.", 1)
            if len({pin["skillId"] for pin in pins}) != len(pins):
                return _erro("Manifesto de dependência repetido.", 1)
            record = workshop.read_revision(**parameters)
            if any(pin["skillId"] == f"urn:lia:cap:{record['id']}" for pin in pins):
                return _erro("A Skill não pode depender dela mesma.", 1)
            destination = Path(args.dest).resolve() if args.dest else locations.exports
            with TemporaryDirectory(prefix="lia-skill-") as temporary:
                hub = AgentHub(resolve_locations(Path(temporary)))
                files = workshop.payload(**parameters)
                archive = Extraction(files=[
                    ExtractedFile(path, data, looks_like_script(tuple(path.split("/"))))
                    for path, data in files.items()
                ])
                upstream = f"urn:lia:cap:{record['id']}:{record['revision']}"
                origin = record["origin"]
                source_extra = {"workshopOrigin": origin} if origin is not None else None
                report = hub.importer.from_extraction(archive, upstream=upstream,
                                                       source_extra=source_extra)
                if not report.ok:
                    return _erro(report.blocked_reason, 1)
                hub.promote(report.capability_id)
                result = hub.export(report.capability_id, destination=str(destination))
                if not result["ok"]:
                    return _erro(result["refusedReason"], 1)
                if args.profile:
                    verified = hub.verify_package(result["path"])
                    result["lock"] = {
                        "lockVersion": 1,
                        "skillId": f"urn:lia:cap:{record['id']}",
                        "revision": record["revision"],
                        "capabilityId": report.capability_id,
                        "version": verified["manifest"]["version"],
                        "packageSha256": result["packageHash"],
                        "treeSha256": verified["computedTreeHash"],
                        "profile": args.profile,
                        "dependencies": [dependency_pin(pin) for pin in pins],
                    }
            _json(result)
            return 0
        operation = getattr(workshop, args.skill_cmd)
        result = operation(**parameters)
    except (ValueError, SecurityError) as error:
        return _erro(str(error), 1)
    _json(result)
    return 0


def cmd_materialize_skill(args) -> int:
    import zipfile

    from .adapters.skill_consumer import materialize
    from .domain.errors import SecurityError

    try:
        sources = tuple((Path(pin), Path(directory)) for pin, directory in args.dependency)
        revocations = Path(args.revocations) if args.revocations else None
        result = materialize(Path(args.lock), Path(args.package), Path(args.dest),
                             dependencies=sources, revocations=revocations)
    except (ValueError, KeyError, TypeError, SecurityError, zipfile.BadZipFile) as error:
        return _erro(str(error), 1)
    _json(result)
    return 0


def _parse_context_max_bytes(value: str) -> int:
    from .adapters.skill_consumer import MAX_CONTEXT_BYTES

    try:
        limit = int(value)
    except ValueError:
        limit = -1
    if not 0 <= limit <= MAX_CONTEXT_BYTES:
        raise argparse.ArgumentTypeError("informe um número inteiro entre 0 e 65.536 bytes.")
    return limit


def _context_run_id(run_id, ids):
    from .domain.context_receipts import scoped_run_id

    if ids is None:
        return run_id
    if run_id is None:
        raise ValueError("--context-ids exige --run-id.")
    return scoped_run_id(run_id, *ids)


def cmd_read_skill_context(args) -> int:
    import zipfile

    from .adapters.skill_consumer import (
        ContextBudgetExceeded, MAX_CONTEXT_BYTES, read_context, read_contexts, read_receipts,
    )
    from .domain.context_receipts import ContextReceipts, InvalidBatch, ReceiptConflict
    from .domain.errors import SecurityError

    try:
        sources = tuple((Path(pin), Path(directory)) for pin, directory in args.dependency)
        revocations = Path(args.revocations) if args.revocations else None
        max_bytes = MAX_CONTEXT_BYTES if args.max_bytes is None else args.max_bytes
        members = args.member or ["SKILL.md"]
        lock, package = Path(args.lock), Path(args.package)
        if args.delivered and not args.run_id:
            return _erro("--delivered exige --run-id.")
        receipts = None
        delivered = read_receipts(args.delivered) if args.delivered else None
        extra = tuple(tuple(pair) for pair in args.delivered_lines)
        if args.delivered_whole:
            extra += (None,)
        if extra and delivered is None:
            return _erro("Pedidos de restauração exigem --delivered.")
        if args.run_id is not None or args.context_ids is not None:
            try:
                run_id = UUID(args.run_id) if args.run_id is not None else None
            except ValueError:
                return _erro("invalid_run_id: --run-id exige um UUID válido.", 1)
            receipts = ContextReceipts(_context_run_id(run_id, args.context_ids))
        lines = tuple(args.lines) if args.lines else None
        if len(members) == 1:
            result = read_context(lock, package, members[0], dependencies=sources, revocations=revocations,
                                  max_bytes=min(max_bytes, args.max_total_bytes), lines=lines,
                                  receipts=receipts, delivered=delivered, extra_requests=extra)
        else:
            result = read_contexts(lock, package, members, dependencies=sources, revocations=revocations,
                                   max_bytes_per_item=max_bytes, max_total_bytes=args.max_total_bytes,
                                   lines=lines, receipts=receipts, delivered=delivered,
                                   extra_requests=extra)
    except (InvalidBatch, ReceiptConflict) as exc:
        return _erro(f"{exc.code}: {exc}", exc.exit_status)
    except ContextBudgetExceeded as exc:
        return _erro(str(exc), 1)
    except (OSError, ValueError, KeyError, TypeError, SecurityError, zipfile.BadZipFile):
        if args.delivered:
            return _erro(f"{ReceiptConflict.code}: {ReceiptConflict()}", ReceiptConflict.exit_status)
        return _erro("Não foi possível verificar a revisão e o texto selecionado.", 1)
    _json(result)
    return 0


def _skill_parser(sub) -> None:
    skill = sub.add_parser("skill", help="edita e versiona Skills na oficina local")
    actions = skill.add_subparsers(dest="skill_cmd", required=True)
    for action in ("create", "edit", "preview", "publish", "history", "diff", "restore", "read_revision", "pack"):
        command = actions.add_parser(action)
        if action != "create":
            command.add_argument("skill_id")
        if action in ("edit", "publish", "restore"):
            command.add_argument("generation", type=int)
        if action in ("diff", "restore", "read_revision", "pack"):
            command.add_argument("revision", type=int)
        if action in ("create", "edit"):
            command.add_argument("arquivo", help="SKILL.md em UTF-8 ou pasta de Skill com anexos")
        if action == "create":
            command.add_argument("--origin", help="manifesto JSON de procedência do snapshot Git")
        if action == "pack":
            command.add_argument("--dest", help="diretório de destino do backup privado")
            command.add_argument("--profile", help="perfil do host para gerar manifesto de consumo")
            command.add_argument("--requires", action="append", default=[],
                                 help="fixa uma dependência pelo manifesto de consumo local")
        command.set_defaults(func=cmd_skill)

    fork = actions.add_parser("fork", help="deriva um rascunho de uma revisão publicada")
    fork.add_argument("skill_id")
    fork.add_argument("revision", type=int)
    fork.add_argument("--copy-evidence", required=True, help="documento local de autorização de cópia")
    fork.set_defaults(func=cmd_skill)

    listing = actions.add_parser("list", help="lista rascunhos e revisões da oficina")
    listing.set_defaults(func=cmd_skill, skill_cmd="list_skills")

    revoke = actions.add_parser("revoke", help="retira uma revisão de circulação")
    revoke.add_argument("skill_id")
    revoke.add_argument("revision", type=int)
    revoke.add_argument("--reason", required=True)
    revoke.set_defaults(func=cmd_skill)

    revocations = actions.add_parser("revocations", help="exporta a lista local de revogações")
    revocations.set_defaults(func=cmd_skill)

    materialize = actions.add_parser("materialize", help="materializa uma revisão local fixada")
    materialize.add_argument("lock", help="manifesto de consumo JSON")
    materialize.add_argument("package", help="pacote .lia-capability local")
    materialize.add_argument("dest", help="novo diretório de destino")
    materialize.add_argument("--dependency", action="append", nargs=2, default=[],
                             metavar=("LOCK", "DIRETORIO"), help="dependência local já materializada")
    materialize.add_argument("--revocations", help="lista local de revisões revogadas")
    materialize.set_defaults(func=cmd_materialize_skill)

    from .adapters.skill_consumer import MAX_CONTEXT_BYTES, MAX_CONTEXT_TOTAL_BYTES

    def parse_total_bytes(value: str) -> int:
        try:
            limit = int(value)
        except ValueError:
            limit = -1
        if not 0 <= limit <= MAX_CONTEXT_TOTAL_BYTES:
            raise argparse.ArgumentTypeError("informe um número inteiro entre 0 e 262.144 bytes.")
        return limit

    context = actions.add_parser("read-context", help="lê textos de uma Skill local fixada")
    context.add_argument("lock", help="manifesto de consumo JSON")
    context.add_argument("package", help="pacote .lia-capability local")
    context.add_argument("--member", action="append",
                         help="SKILL.md ou arquivo .md/.txt em references/ (repetível até 16 vezes)")
    context.add_argument("--lines", nargs=2, type=int, metavar=("INÍCIO", "FIM"),
                         help="intervalo inclusivo de linhas de um único membro, a partir de 1")
    context.add_argument("--run-id", metavar="UUID", help="emite recibos para esta execução")
    context.add_argument("--context-ids", type=UUID, nargs=3, metavar=("TAREFA", "PERMISSOES", "WORKSPACE"),
                         help="UUIDs do contexto atual do host")
    context.add_argument("--delivered", type=Path, metavar="ARQ",
                         help="lista JSON de recibos confirmados pelo host nesta execução")
    context.add_argument("--delivered-lines", action="append", default=[], type=int, nargs=2,
                         metavar=("INÍCIO", "FIM"), help="outro pedido confirmado pelo host (repetível)")
    context.add_argument("--delivered-whole", action="store_true",
                         help="aceita também o pedido integral na restauração")
    context.add_argument("--max-bytes", type=_parse_context_max_bytes, metavar="N",
                         help="franquia do membro em bytes UTF-8 (0 a 65536, padrão 65536)")
    context.add_argument("--max-total-bytes", type=parse_total_bytes, default=MAX_CONTEXT_BYTES, metavar="N",
                         help="franquia total em bytes UTF-8 (0 a 262144, padrão 65536)")
    context.add_argument("--dependency", action="append", nargs=2, default=[],
                         metavar=("LOCK", "DIRETORIO"), help="dependência local já materializada")
    context.add_argument("--revocations", help="lista local de revisões revogadas")
    context.set_defaults(func=cmd_read_skill_context)


def build_parser(prog: str = "lia-agenthub") -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog=prog,
        description="CLI de desenvolvimento do Lia Agent Hub. "
                    "Conteúdo importado permanece passivo.")
    ap.add_argument("--home", help="raiz de dados alternativa")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("diagnostico", help="imprime caminhos resolvidos ou executa sondas locais")
    p.add_argument("--json", action="store_true")
    p.add_argument("--ports", metavar="PORTAS", help="portas TCP em 127.0.0.1 separadas por vírgula")
    p.add_argument("--env", metavar="NOME", action="append", default=[],
                   help="verifica a presença da variável no ambiente do processo (repetível)")
    p.add_argument("--agent-smoke", metavar="EXE",
                   help="executa um smoke de subagente que pode consumir cota (argumentos após --)")
    p.add_argument("--consoles", action="store_true",
                   help="conta hosts de console sem clientes e mede a RAM livre no Windows")
    p.add_argument("--limite-consoles", metavar="N", type=_parse_console_limit, default=20,
                   help="limite não negativo (padrão 20); código 2 se a cobertura não permitir confirmar o excesso")
    p.add_argument("agent_args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_diagnostico)
    _higiene_parser(sub)

    p = sub.add_parser("validate", help="valida um caminho ou um id da biblioteca")
    p.add_argument("alvo")
    p.set_defaults(func=cmd_validate)

    for nome, funcao, ajuda in (
            ("pack", cmd_pack, "empacota em .lia-capability"),
            ("export", cmd_export, "igual a pack; nome usado pela interface")):
        p = sub.add_parser(nome, help=ajuda)
        p.add_argument("id")
        p.add_argument("--target", default="private",
                       choices=("private", "shared", "public"))
        p.add_argument("--dest", help="diretório de destino")
        p.set_defaults(func=funcao)

    p = sub.add_parser("index", help="lê ou publica o índice")
    p.add_argument("--publish", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_index)

    p = sub.add_parser("inventory", help="recebe inventário de capacidades v1")
    p.add_argument("inventory_cmd", choices=("preview", "receive", "state",
                                             "receipts", "receipt"))
    p.add_argument("arquivo", nargs="?", help="arquivo .json do inventário")
    p.add_argument("recibo_id", nargs="?", help="id do recibo, para `receipt`")
    p.add_argument("--commit", action="store_true",
                   help="grava o recebimento; sem esta flag é só pré-visualização")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_inventory)

    _skill_parser(sub)
    _execution_parser(sub)
    from .cli_assets import _assets_parser

    _assets_parser(sub)

    from .domain.output_envelope import DEFAULT_MAX_BYTES

    p = sub.add_parser("envelope", help="compacta a saída de um comando para despacho")
    p.add_argument("--file", type=Path, help="lê o arquivo em vez do stdin")
    p.add_argument("--exit-code", type=int, help="código de saída do comando original")
    p.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES,
                   help="orçamento UTF-8 (padrão: %(default)s; teto: 65536)")
    p.add_argument("--json", action="store_true", help="emite JSON compacto")
    refs = p.add_mutually_exclusive_group()
    refs.add_argument("--required-ref", action="append", default=[], metavar="SHA256",
                      help="exige um recibo completo no JSON de read-context (repetível)")
    p.add_argument("--context-ids", type=UUID, nargs=3, metavar=("TAREFA", "PERMISSOES", "WORKSPACE"),
                   help="UUIDs do contexto atual do host")
    input_kind = p.add_mutually_exclusive_group()
    input_kind.add_argument("--batch", action="store_true", help="exige lote JSON em UTF-8")
    input_kind.add_argument("--log", action="store_true",
                            help="compacta log sem recibos (inclui JSONL e prefixos de progresso)")
    p.add_argument("--run-id", type=UUID, metavar="UUID", help="execução esperada pelo host")
    p.add_argument("--origin", nargs=3, metavar=("LOCK", "PACOTE", "MEMBRO"),
                   help="origem fixada dos recibos, exige --run-id")
    p.add_argument("--lines", action="append", default=[], type=int, nargs=2,
                   metavar=("INÍCIO", "FIM"), help="pedido do host para --origin (repetível)")
    p.add_argument("--whole", action="store_true", help="inclui o pedido integral junto dos intervalos")
    refs.add_argument("--refs-unknown", action="store_true",
                      help="metadados de referências indisponíveis (coverage=unknown, saída 3)")
    p.add_argument("--keep", type=Path, metavar="ARQ", help="grava os bytes originais em ARQ")
    p.set_defaults(func=cmd_envelope)

    p = sub.add_parser("verify-package", help="verifica integridade de um pacote")
    p.add_argument("arquivo")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_verify_package)

    return ap


def _higiene_parser(sub) -> None:
    p = sub.add_parser("higiene", allow_abbrev=False,
                       help="executa um passe local de higiene operacional")
    p.add_argument("--once", action="store_true", help="executa um único passe (padrão)")
    p.add_argument("--json", action="store_true", help="emite uma linha de JSON")
    p.add_argument("--limpar", action="store_true", help="encerra processos elegíveis")
    p.add_argument("--dry-run", action="store_true", help="simula o encerramento")
    p.add_argument("--dir-higiene", type=Path)
    p.add_argument("--config", type=Path)
    operacoes = p.add_mutually_exclusive_group()
    operacoes.add_argument("--registrar", action="store_true")
    operacoes.add_argument("--concluir", metavar="ID")
    p.add_argument("--id")
    p.add_argument("--dono")
    p.add_argument("--raiz-pid", type=int)
    p.add_argument("--lancador-pid", type=int)
    p.add_argument("--saida")
    p.add_argument("--autorizar-limpeza", action="store_true")
    agenda = p.add_mutually_exclusive_group()
    agenda.add_argument("--instalar-agenda", dest="agenda", action="store_const", const="instalar",
                        help="planeja o registro no Agendador de Tarefas")
    agenda.add_argument("--remover-agenda", dest="agenda", action="store_const", const="remover",
                        help="planeja a remoção da tarefa de higiene")
    agenda.add_argument("--estado-agenda", dest="agenda", action="store_const", const="estado",
                        help="consulta a tarefa de higiene no Agendador")
    p.add_argument("--aplicar", action="store_true", help="aplica a instalação ou remoção da agenda")
    p.add_argument("--intervalo-min", metavar="N", help="intervalo da agenda (1 a 60, padrão 5)")
    p.add_argument("--pythonw", type=Path, metavar="EXE")
    p.add_argument("--script", type=Path, metavar="ARQ")
    p.add_argument("--nome", metavar="NOME", help="nome da tarefa (padrão Lia-AgentHub-Higiene)")
    p.set_defaults(func=cmd_higiene)


def cmd_higiene(args) -> int:
    import os
    import time

    from .adapters.paths_resolver import resolve_locations

    pasta = args.dir_higiene
    if pasta is None:
        env = os.environ.get("LIA_HIGIENE_DIR")
        pasta = (Path(env) if env else
                 resolve_locations(Path(args.home) if args.home else None).cache / "higiene")
    if (args.agenda or args.aplicar or any(arg is not None for arg in
                                          (args.intervalo_min, args.pythonw, args.script, args.nome))):
        return _cmd_higiene_agenda(args, pasta)

    from .adapters import higiene, higiene_windows

    try:
        with higiene.trava(pasta):
            if args.registrar:
                if args.limpar or args.dry_run or args.config:
                    raise ValueError("Registro deve ser uma operação separada")
                higiene.registrar(pasta, args.id, args.dono, args.raiz_pid, args.lancador_pid,
                                   args.saida, args.autorizar_limpeza, higiene_windows.ler_criacao)
            elif (any(arg is not None for arg in (args.id, args.dono, args.raiz_pid,
                                                  args.lancador_pid, args.saida))
                  or args.autorizar_limpeza):
                raise ValueError("Opções de registro exigem --registrar")
            elif args.concluir is not None:
                if args.config:
                    raise ValueError("Conclusão usa a configuração do diretório de higiene")
                higiene.concluir(pasta, args.concluir)
            if not args.registrar and (args.concluir is None or args.limpar):
                resumo, codigo = higiene.executar(
                    pasta, args.config, higiene_windows.coletar, higiene_windows.terminar,
                    limpar=args.limpar, dry_run=args.dry_run)
                return _higiene_saida(args, resumo, codigo)
            resumo, _, _ = higiene.avaliar(higiene.Snapshot(time.time()))
            resumo["contagens"]["registros_atualizados"] = 1
            higiene.gravar_log(pasta, resumo)
            return _higiene_saida(args, resumo, 0)
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        snap = higiene.Snapshot(time.time(), falhas=("higiene_indisponivel",))
        resumo, _, _ = higiene.avaliar(snap, limpar=args.limpar, dry_run=args.dry_run)
        higiene.decidir_alerta(resumo, {}, higiene.PADROES)
        # Um erro externo à trava não abre o log de outro passe.
        if not args.json and sys.stderr is not None:
            _erro("Não foi possível executar a higiene. Verifique a trava, os argumentos e os arquivos locais")
        return _higiene_saida(args, resumo, 2)


def _higiene_saida(args, resumo, codigo):
    if args.json:
        _json(resumo, compact=True)
    elif sys.stdout is not None:
        print(f"Higiene {resumo['estado']}, "
              f"{resumo['contagens']['candidatos_limpeza']} candidato(s), "
              f"{resumo['recuperado']['processos']} processo(s) encerrado(s)")
    return codigo


def _cmd_higiene_agenda(args, pasta):
    from .adapters import higiene_agenda

    opcoes_instalacao = (args.intervalo_min, args.pythonw, args.script, args.dir_higiene)
    opcoes_passe = (args.registrar, args.once, args.limpar, args.dry_run, args.autorizar_limpeza)
    opcoes_registro = (args.concluir, args.config, args.id, args.dono,
                       args.raiz_pid, args.lancador_pid, args.saida)
    if not args.agenda:
        erro = "Selecione uma operação de agenda."
    elif any(opcoes_passe) or any(arg is not None for arg in opcoes_registro):
        erro = "Combine opções de agenda somente com outras opções de agenda."
    elif args.agenda != "instalar" and any(arg is not None for arg in opcoes_instalacao):
        erro = "Opções de instalação exigem --instalar-agenda."
    elif args.agenda == "estado" and args.aplicar:
        erro = "--estado-agenda é somente leitura."
    else:
        erro = None
    if erro:
        resumo, codigo = {"operacao": args.agenda, "erro": erro}, 1
    else:
        resumo, codigo = higiene_agenda.executar(
            args.agenda, nome=args.nome, aplicar=args.aplicar, intervalo=args.intervalo_min,
            pythonw=args.pythonw, script=args.script, pasta=pasta,
        )
    if args.json:
        _json(resumo, compact=True)
    elif sys.stdout is not None:
        for chave, valor in resumo.items():
            if isinstance(valor, list):
                valor = "\n".join(f"  - {item}" for item in valor)
            if chave in {"xml", "efeitos"}:
                print(f"{chave}\n{valor}")
            else:
                print(f"{chave} = {valor}")
    return codigo


def _execution_parser(sub) -> None:
    command = sub.add_parser("execution", help="contrato local de execução supervisionada")
    actions = command.add_subparsers(dest="execution_cmd", required=True)
    call = actions.add_parser("call", help="lê uma chamada JSON pelo stdin")
    call.add_argument("--compact", action="store_true", help="emite JSON em uma linha")
    actions.add_parser("init", help="operador: inicializa a autoridade local uma vez")
    actions.add_parser("provision", help="operador: registra um consumidor").add_argument("consumer")
    grant = actions.add_parser("grant", help="operador: emite autorização temporária")
    grant.add_argument("consumer")
    grant.add_argument("--ttl", required=True, type=int)
    command.set_defaults(func=cmd_execution)


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def cmd_execution(args) -> int:
    import sqlite3

    from .adapters.paths_resolver import resolve_locations
    from .adapters.supervised_execution import MAX_ENVELOPE_BYTES, Broker, ExecutionError

    compact = getattr(args, "compact", False)
    try:
        locations = resolve_locations(Path(args.home) if args.home else None)
        broker = Broker(locations.home / "SupervisedExecution")
        if args.execution_cmd == "init":
            result = broker.initialize()
        else:
            raw = sys.stdin.buffer.read(MAX_ENVELOPE_BYTES + 1)
            if len(raw) > MAX_ENVELOPE_BYTES:
                if args.execution_cmd == "call":
                    raise ExecutionError(
                        "payload_too_large",
                        f"O envelope JSON serializado excede {MAX_ENVELOPE_BYTES} bytes de transporte. "
                        "O texto UTF-8 decodificado tem um limite próprio.",
                    )
                raise ExecutionError("invalid-request", "Solicitação excede o limite de transporte.")
            try:
                request = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json_object)
            except (ValueError, RecursionError) as exc:
                raise ExecutionError("invalid-request", "JSON de solicitação inválido.") from exc
            if args.execution_cmd == "call":
                result = broker.call(request)
            else:
                if not isinstance(request, dict) or set(request) != {"operatorToken"}:
                    raise ExecutionError("invalid-request", "Informe apenas operatorToken pelo stdin.")
                broker.authorize_operator(request["operatorToken"])
                if args.execution_cmd == "provision":
                    result = broker.provision(args.consumer)
                else:
                    result = broker.grant(args.consumer, args.ttl)
    except ExecutionError as exc:
        _json({"schemaVersion": 1, "ok": False, "error": {"code": exc.code, "message": exc.message}},
              compact=compact)
        return 1
    except (OSError, sqlite3.Error):
        _json({"schemaVersion": 1, "ok": False, "error": {
            "code": "unavailable", "message": "Armazenamento de execução indisponível."}},
            compact=compact)
        return 1
    _json({"schemaVersion": 1, "ok": True, "result": result}, compact=compact)
    return 0


def cmd_envelope(args) -> int:
    import zipfile

    from .adapters.atomic import atomic_write_bytes
    from .adapters.skill_consumer import read_context_origin
    from .domain.context_receipts import ReceiptConflict
    from .domain.errors import SecurityError
    from .domain.output_envelope import (
        EnvelopeBudgetExceeded, InvalidReceiptBatch, MissingRequiredRefs,
        build_envelope_from_bytes, render_json, render_text,
    )

    try:
        if args.log and (args.required_ref or args.refs_unknown or args.run_id is not None
                         or args.context_ids is not None or args.origin is not None
                         or args.lines or args.whole):
            return _erro("--log exige uma entrada sem contrato de recibos.")
        run_id = _context_run_id(args.run_id, args.context_ids)
        origin = None
        if (args.lines or args.whole) and not args.origin:
            return _erro("--lines e --whole exigem --origin.")
        if args.origin:
            lock, package, member = args.origin
            requests = tuple(tuple(pair) for pair in args.lines)
            if args.whole or not requests:
                requests += (None,)

            def origin():
                try:
                    return read_context_origin(Path(lock), Path(package), member, requests=requests)
                except (OSError, ValueError, KeyError, TypeError, SecurityError, zipfile.BadZipFile):
                    raise ReceiptConflict() from None
        data = args.file.read_bytes() if args.file else sys.stdin.buffer.read()
        envelope = build_envelope_from_bytes(
            data, exit_code=args.exit_code, max_bytes=args.max_bytes,
            kept_path=str(args.keep) if args.keep else None,
            required_refs=None if args.refs_unknown else tuple(args.required_ref),
            run_id=run_id, origin=origin, batch=args.batch, log=args.log,
        )
        if args.keep:
            atomic_write_bytes(args.keep, data)
        render = render_json if args.json else render_text
        sys.stdout.buffer.write(render(envelope).encode("utf-8"))
    except (MissingRequiredRefs, EnvelopeBudgetExceeded, InvalidReceiptBatch, ReceiptConflict) as exc:
        if args.json:
            error = {"code": exc.code, "message": str(exc)}
            if isinstance(exc, MissingRequiredRefs):
                error["missingRefs"] = exc.missing_refs
            print(json.dumps(error), file=sys.stderr)
        else:
            _erro(f"{exc.code}: {exc}")
        return exc.exit_status
    except (OSError, ValueError) as exc:
        return _erro(str(exc))
    return 3 if envelope.get("coverage") == "unknown" else 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as erro:
        comando = argv[2:] if argv[:1] == ["--home"] else argv
        if comando and comando[0].startswith("--home="):
            comando = comando[1:]
        if (erro.code == 2 and comando[:1] == ["higiene"]
                and {"--instalar-agenda", "--remover-agenda", "--estado-agenda"}.intersection(comando[1:])):
            return 1
        raise
    try:
        return args.func(args)
    except FileNotFoundError as e:
        return _erro(f"arquivo não encontrado: {e}")
    except PermissionError as e:
        return _erro(f"sem permissão: {e}")
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
