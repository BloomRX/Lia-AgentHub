import json
import zipfile
from pathlib import Path

import pytest

from lia_agenthub.adapters.packager import verify_package

from lia_agenthub.__main__ import main


def test_preview_json_round_trips_unicode_with_legacy_stdout(tmp_path, capsys):
    source = tmp_path / "SKILL.md"
    text = "---\nname: piloto\ndescription: Skill de teste\n---\n\nOrigem → destino.\n"
    source.write_bytes(text.encode("utf-8"))
    command = ["--home", str(tmp_path / "hub"), "skill"]
    assert main([*command, "create", str(source)]) == 0
    skill_id = json.loads(capsys.readouterr().out)["id"]

    assert main([*command, "preview", skill_id]) == 0
    output = capsys.readouterr().out
    assert output.isascii()
    assert json.loads(output)["text"] == text


def test_oficina_versoes_e_edicao_concorrente(tmp_path, capsys):
    source = tmp_path / "SKILL.md"
    source.write_bytes(b"---\r\nname: teste\r\ndescription: Skill sintetica\r\n---\r\n\r\nPrimeira.\r\n")

    def run(*args, status=0):
        assert main(["--home", str(tmp_path / "hub"), "skill", *args]) == status
        output = capsys.readouterr()
        return json.loads(output.out) if status == 0 else output.err

    draft = run("create", str(source))
    skill_id = draft["id"]
    listed, = run("list")
    assert listed == {"id": skill_id, "generation": 1, "name": "teste",
                      "latestRevision": None, "origin": None}
    assert run("preview", skill_id)["validation"]["ok"]
    first = run("publish", skill_id, "1")
    assert first["text"].encode() == source.read_bytes()
    assert run("publish", skill_id, "1") == first
    source.write_bytes(source.read_bytes().replace(b"Primeira", b"Segunda"))
    assert run("edit", skill_id, "1", str(source))["generation"] == 2
    assert "Gera" in run("edit", skill_id, "1", str(source), status=1)
    assert run("diff", skill_id, "1")["body"]
    second = run("publish", skill_id, "2")
    assert second["digest"] != first["digest"]
    assert run("restore", skill_id, "2", "1")["generation"] == 3
    assert run("publish", skill_id, "3")["digest"] == first["digest"]
    assert [r["revision"] for r in run("history", skill_id)] == [3, 2, 1]
    assert run("list")[0]["latestRevision"] == 3
    assert run("read_revision", skill_id, "1") == first
    package = run("pack", skill_id, "1")
    assert package["ok"]
    assert verify_package(package["path"])["ok"]
    with zipfile.ZipFile(package["path"]) as bundle:
        assert bundle.read("payload/SKILL.md") == first["text"].encode("utf-8")


def test_oficina_recusa_publicar_rascunho_invalido(tmp_path, capsys):
    source = tmp_path / "SKILL.md"
    source.write_text("sem frontmatter", encoding="utf-8")
    command = ["--home", str(tmp_path / "hub"), "skill"]
    assert main([*command, "create", str(source)]) == 0
    skill_id = json.loads(capsys.readouterr().out)["id"]
    assert main([*command, "publish", skill_id, "1"]) == 1
    assert main([*command, "history", skill_id]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_materializa_revisao_local_sem_banco_da_oficina(tmp_path, capsys):
    package_home = tmp_path / "hub"
    source = tmp_path / "SKILL.md"
    source.write_text(
        "---\nname: piloto\ndescription: Skill sintetica\n---\n\nConteudo.\n",
        encoding="utf-8",
    )

    def run(home, *args, status=0):
        assert main(["--home", str(home), "skill", *map(str, args)]) == status
        output = capsys.readouterr()
        return json.loads(output.out) if status == 0 else output.err

    drafted = run(package_home, "create", source)
    run(package_home, "publish", drafted["id"], 1)
    packed = run(package_home, "pack", drafted["id"], 1, "--profile", "lia-studio")
    lock = tmp_path / "skill-lock.json"
    lock.write_text(json.dumps(packed["lock"]), encoding="utf-8")
    host_home = tmp_path / "host-home"
    destination = tmp_path / "materialized"
    materialized = run(host_home, "materialize", lock, packed["path"], destination)
    assert materialized["treeSha256"] == packed["lock"]["treeSha256"]
    assert (destination / "SKILL.md").read_bytes() == source.read_bytes()
    assert not host_home.exists()
    assert "destino já existe" in run(
        host_home, "materialize", lock, packed["path"], destination, status=1,
    )
    invalid_package = tmp_path / "invalid.lia-capability"
    invalid_package.write_bytes(Path(packed["path"]).read_bytes() + b"changed")
    rejected_destination = tmp_path / "rejected"
    assert "SHA-256" in run(
        host_home, "materialize", lock, invalid_package, rejected_destination, status=1,
    )
    assert not rejected_destination.exists()

    source.write_bytes(source.read_bytes().replace(b"Conteudo", b"Atualizado"))
    run(package_home, "edit", drafted["id"], 1, source)
    run(package_home, "publish", drafted["id"], 2)
    updated = run(package_home, "pack", drafted["id"], 2, "--profile", "lia-studio")
    updated_lock = tmp_path / "updated.json"
    updated_lock.write_text(json.dumps(updated["lock"]), encoding="utf-8")
    next_destination = tmp_path / "updated"
    run(host_home, "materialize", updated_lock, updated["path"], next_destination)
    assert (next_destination / "SKILL.md").read_bytes() == source.read_bytes()
    rollback = tmp_path / "rollback"
    run(host_home, "materialize", lock, packed["path"], rollback)
    assert (rollback / "SKILL.md").read_bytes() == (destination / "SKILL.md").read_bytes()


def test_anexos_sao_versionados_e_restaurados(tmp_path, capsys):
    skill = tmp_path / "fonte"
    skill.mkdir()
    (skill / "SKILL.md").write_text(
        "---\nname: anexos\ndescription: Skill com anexos\n---\n\n[Guia](guia.md)\n",
        encoding="utf-8",
    )
    guide = skill / "guia.md"
    guide.write_bytes(b"original")

    def run(*args, status=0):
        assert main(["--home", str(tmp_path / "hub"), "skill", *map(str, args)]) == status
        output = capsys.readouterr()
        return json.loads(output.out) if status == 0 else output.err

    skill_id = run("create", skill)["id"]
    assert run("preview", skill_id)["files"] == ["guia.md"]
    run("publish", skill_id, 1)
    guide.write_bytes(b"alterado")
    run("edit", skill_id, 1, skill)
    assert run("diff", skill_id, 1)["files"] == {"guia.md": "changed"}
    run("publish", skill_id, 2)
    run("restore", skill_id, 2, 1)
    run("publish", skill_id, 3)
    packed = run("pack", skill_id, 3, "--profile", "lia-studio")
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps(packed["lock"]), encoding="utf-8")
    destination = tmp_path / "consumo"
    run("materialize", lock, packed["path"], destination)
    assert (destination / "guia.md").read_bytes() == b"original"

    internal = skill / ".lia"
    internal.mkdir()
    (internal / "capability.json").write_text("{}", encoding="utf-8")
    assert "Entrada proibida" in run("edit", skill_id, 3, skill, status=1)
    assert run("preview", skill_id)["generation"] == 3


def test_procedencia_git_fica_vinculada_ao_snapshot_e_ao_pacote(tmp_path, capsys):
    from lia_agenthub.domain.integrity import sha256_file, tree_hash

    source = tmp_path / "SKILL.md"
    source.write_text(
        "---\nname: origem\ndescription: Skill de origem sintetica\n---\n\nCorpo.\n",
        encoding="utf-8",
    )
    origin = {
        "repository": "https://example.invalid/lia/studio",
        "commit": "a" * 40,
        "path": ".agents/skills/origem/SKILL.md",
        "author": None,
        "maintainer": "Studio",
        "licensePath": "LICENSE",
        "licenseSha256": "b" * 64,
        "treeSha256": "c" * 64,
    }
    evidence = tmp_path / "origin.json"
    command = ["--home", str(tmp_path / "hub"), "skill"]

    def run(*args, status=0):
        assert main([*command, *map(str, args)]) == status
        output = capsys.readouterr()
        return json.loads(output.out) if status == 0 else output.err

    evidence.write_text(json.dumps(origin), encoding="utf-8")
    assert "hash de origem" in run("create", source, "--origin", evidence, status=1)
    origin["treeSha256"] = tree_hash({"SKILL.md": sha256_file(source)})
    evidence.write_text(json.dumps(origin), encoding="utf-8")
    skill_id = run("create", source, "--origin", evidence)["id"]
    assert run("publish", skill_id, 1)["origin"] == {"kind": "git-snapshot", **origin}
    package = run("pack", skill_id, 1)
    with zipfile.ZipFile(package["path"]) as bundle:
        provenance = json.loads(bundle.read("provenance.json"))
        manifest = json.loads(bundle.read("manifest.json"))
    assert provenance["source"]["workshopOrigin"] == {"kind": "git-snapshot", **origin}
    assert not manifest["license"]["redistributable"]


def test_fork_preserva_atribuicao_e_anexos_sem_conceder_redistribuicao(tmp_path, capsys):
    from lia_agenthub.domain.integrity import sha256_file, tree_hash

    source = tmp_path / "source"
    source.mkdir()
    text = source / "SKILL.md"
    guide = source / "guia.md"
    text.write_text(
        "---\nname: origem\ndescription: Skill de origem sintetica\n---\n\n[Guia](guia.md)\n",
        encoding="utf-8",
    )
    guide.write_bytes(b"Anexo")
    tree = tree_hash({path.name: sha256_file(path) for path in (text, guide)})
    origin = tmp_path / "origin.json"
    origin.write_text(json.dumps({
        "repository": "https://example.invalid/lia/studio",
        "commit": "a" * 40,
        "path": ".agents/skills/origem/SKILL.md",
        "author": "Equipe de origem",
        "maintainer": "Studio",
        "licensePath": "LICENSE",
        "licenseSha256": "b" * 64,
        "treeSha256": tree,
    }), encoding="utf-8")
    command = ["--home", str(tmp_path / "hub"), "skill"]

    def run(*args, status=0):
        assert main([*command, *map(str, args)]) == status
        output = capsys.readouterr()
        return json.loads(output.out) if status == 0 else output.err

    upstream = run("create", source, "--origin", origin)["id"]
    run("publish", upstream, 1)
    evidence = tmp_path / "autorizacao.txt"
    evidence.touch()
    assert "evidência" in run("fork", upstream, 1, "--copy-evidence", evidence, status=1)
    assert len(run("list")) == 1
    evidence.write_text("Autorizacao de copia para este teste sintetico.", encoding="utf-8")
    fork = run("fork", upstream, 1, "--copy-evidence", evidence)["id"]
    assert fork != upstream
    assert run("preview", fork)["files"] == ["guia.md"]
    lineage = run("publish", fork, 1)["origin"]
    assert lineage["parentOrigin"]["author"] == "Equipe de origem"
    assert lineage["parentSkillId"] == f"urn:lia:cap:{upstream}"
    assert lineage["parentRevision"] == 1
    assert lineage["parentTreeSha256"] == tree
    assert lineage["copyBasisSha256"] == sha256_file(evidence)
    package = run("pack", fork, 1)
    with zipfile.ZipFile(package["path"]) as bundle:
        assert json.loads(bundle.read("provenance.json"))["source"]["workshopOrigin"] == lineage
        assert not json.loads(bundle.read("manifest.json"))["license"]["redistributable"]
        assert bundle.read("payload/guia.md") == b"Anexo"


def test_materializacao_verifica_dependencias_transitivas_locais(tmp_path, capsys):
    command = ["--home", str(tmp_path / "hub"), "skill"]

    def run(*args, status=0):
        assert main([*command, *map(str, args)]) == status
        output = capsys.readouterr()
        return json.loads(output.out) if status == 0 else output.err

    def pack(name, dependency=None):
        source = tmp_path / f"{name}.md"
        source.write_text(f"---\nname: {name}\ndescription: Skill de teste\n---\n\nTexto.\n", encoding="utf-8")
        skill_id = run("create", source)["id"]
        run("publish", skill_id, 1)
        arguments = ("--requires", dependency) if dependency else ()
        package = run("pack", skill_id, 1, "--profile", "lia-studio", *arguments)
        lock = tmp_path / f"{name}.json"
        lock.write_text(json.dumps(package["lock"]), encoding="utf-8")
        return lock, package["path"], tmp_path / name

    leaf = pack("folha")
    middle = pack("intermediaria", leaf[0])
    top = pack("principal", middle[0])
    run("materialize", *leaf)
    run("materialize", *middle, "--dependency", leaf[0], leaf[2])
    assert "ausente" in run("materialize", *top, "--dependency", middle[0], middle[2], status=1)
    assert not top[2].exists()

    dependency_args = ("--dependency", middle[0], middle[2], "--dependency", leaf[0], leaf[2])
    guide = leaf[2] / "SKILL.md"
    original = guide.read_bytes()
    guide.write_bytes(original + b"Alterado")
    assert "rvore da depend" in run("materialize", *top, *dependency_args, status=1)
    assert not top[2].exists()
    guide.write_bytes(original)
    run("materialize", *top, *dependency_args)
    assert (top[2] / "SKILL.md").is_file()


def test_revogacao_preserva_historico_e_bloqueia_consumo_offline(tmp_path, capsys):
    command = ["--home", str(tmp_path / "hub"), "skill"]

    def run(*args, status=0):
        assert main([*command, *map(str, args)]) == status
        output = capsys.readouterr()
        return json.loads(output.out) if status == 0 else output.err

    def pack(name, dependency=None):
        source = tmp_path / f"{name}.md"
        source.write_text(f"---\nname: {name}\ndescription: Skill de teste\n---\n\nTexto.\n", encoding="utf-8")
        skill_id = run("create", source)["id"]
        run("publish", skill_id, 1)
        arguments = ("--requires", dependency) if dependency else ()
        bundle = run("pack", skill_id, 1, "--profile", "lia-studio", *arguments)
        lock = tmp_path / f"{name}.json"
        lock.write_text(json.dumps(bundle["lock"]), encoding="utf-8")
        return skill_id, lock, bundle["path"]

    identity, pin, package = pack("origem")
    destination = tmp_path / "existente"
    run("materialize", pin, package, destination)
    _, child_pin, child_package = pack("dependente", pin)
    first = run("revoke", identity, 1, "--reason", "Retirada de teste")
    assert run("revoke", identity, 1, "--reason", "Nova tentativa") == first
    assert run("history", identity)[0]["revoked_at"]
    assert run("read_revision", identity, 1)["revision"] == 1
    assert "revogada" in run("pack", identity, 1, status=1)
    assert "revogada" in run("restore", identity, 1, 1, status=1)
    assert (destination / "SKILL.md").is_file()

    revoked = tmp_path / "revoked.json"
    revoked.write_text(json.dumps(run("revocations")), encoding="utf-8")
    denied = tmp_path / "recusada"
    assert "revogada" in run("materialize", pin, package, denied, "--revocations", revoked, status=1)
    assert "revogada" in run("materialize", child_pin, child_package, denied,
                             "--dependency", pin, destination, "--revocations", revoked, status=1)
    assert not denied.exists()


def test_leitura_seletiva_verifica_pin_sem_descompactar_anexos(tmp_path, capsys, monkeypatch):
    from hashlib import sha256

    source = tmp_path / "fonte"
    references = source / "references"
    assets = source / "assets"
    references.mkdir(parents=True)
    assets.mkdir()
    body = "---\nname: seletiva\ndescription: Skill com referências\n---\n\n[Guia](references/guia.md)\n"
    guide = "Referência selecionável → decisão.\n"
    (source / "SKILL.md").write_bytes(body.encode())
    (references / "guia.md").write_bytes(guide.encode())
    (references / "outro.md").write_text("Outro trecho privado.", encoding="utf-8")
    (references / "vazio.txt").write_bytes(b"")
    (references / "grande.txt").write_bytes(b"z" * 65537)
    (assets / "fixture.bin").write_bytes(b"\x00\x01" * 262144)

    def run(home, *args, status=0):
        assert main(["--home", str(home), "skill", *map(str, args)]) == status
        output = capsys.readouterr()
        if status == 0:
            assert not output.err
            return json.loads(output.out)
        assert not output.out
        return output.err

    hub = tmp_path / "hub"
    pack = run(hub, "create", source)
    skill_id = pack["id"]
    run(hub, "publish", skill_id, 1)
    package = run(hub, "pack", skill_id, 1, "--profile", "lia-studio")
    pin = package["lock"]
    lock = tmp_path / "pin.json"
    lock.write_text(json.dumps(pin), encoding="utf-8")
    host = tmp_path / "host"
    opened = []
    read_sizes = []
    original_open = zipfile.ZipFile.open
    original_read = zipfile.ZipExtFile.read

    def observe(package, member, *args, **kwargs):
        opened.append(member.filename if isinstance(member, zipfile.ZipInfo) else member)
        return original_open(package, member, *args, **kwargs)

    def observe_read(stream, size=-1):
        read_sizes.append(size)
        return original_read(stream, size)

    with monkeypatch.context() as check:
        check.setattr(zipfile.ZipFile, "open", observe)
        check.setattr(zipfile.ZipExtFile, "read", observe_read)
        for path, expected in [("SKILL.md", body), ("references/guia.md", guide)]:
            opened.clear()
            selected = run(host, "read-context", lock, package["path"], "--member", path)
            assert selected == {
                "skillId": pin["skillId"], "revision": 1, "treeSha256": pin["treeSha256"],
                "path": path, "text": expected, "bytes": len(expected.encode()),
                "sha256": sha256(expected.encode()).hexdigest(),
            }
            assert {name for name in opened if name.startswith("payload/")} == {f"payload/{path}"}
        for invalid in ("../SKILL.md", "references/*.md", "references/grande.txt", "assets/fixture.bin",
                        "references/ausente.md", "references/Guia.md"):
            opened.clear()
            error = run(host, "read-context", lock, package["path"], "--member", invalid, status=1)
            assert "Não foi possível verificar" in error and str(tmp_path) not in error
            assert not any(name.startswith("payload/") for name in opened)
        guide_size = len(guide.encode("utf-8"))
        assert guide_size > len(guide)
        command = ("read-context", lock, package["path"], "--member", "references/guia.md")
        opened.clear()
        result = run(host, *command, "--max-bytes", guide_size)
        assert result["text"] == guide
        assert result["bytes"] == guide_size
        assert result["sha256"] == sha256(guide.encode("utf-8")).hexdigest()
        assert {name for name in opened if name.startswith("payload/")} == {"payload/references/guia.md"}
        for budget in (0, guide_size - 1):
            opened.clear()
            error = run(host, *command, "--max-bytes", budget, status=1)
            assert error.strip() == "erro: O texto selecionado excede a franquia de leitura em bytes."
            assert not any(name.startswith("payload/") for name in opened)
        empty = run(host, "read-context", lock, package["path"], "--member", "references/vazio.txt",
                    "--max-bytes", 0)
        assert empty["bytes"] == 0 and empty["text"] == ""
        assert empty["sha256"] == sha256(b"").hexdigest()
        assert read_sizes and all(0 < size <= 65536 for size in read_sizes)

    assert run(host, "read-context", lock, package["path"])["text"] == body
    assert run(host, "read-context", lock, package["path"], "--max-bytes", 65536)["text"] == body
    assert not host.exists()

    changed_package = tmp_path / "alterado.zip"
    with zipfile.ZipFile(package["path"]) as original, zipfile.ZipFile(changed_package, "w") as changed:
        for entry in original.infolist():
            content = original.read(entry)
            changed.writestr(entry, b"Nota alterada." if entry.filename == "payload/SKILL.md" else content)
    integrity_error = run(host, "read-context", lock, changed_package, "--max-bytes", 0, status=1)
    assert integrity_error.strip() == "erro: Não foi possível verificar a revisão e o texto selecionado."

    changed_lock = tmp_path / "alterado.json"
    changed_lock.write_text(json.dumps({**pin, "packageSha256": sha256(changed_package.read_bytes()).hexdigest()}),
                            encoding="utf-8")
    assert "Não foi possível verificar" in run(host, "read-context", changed_lock, changed_package, status=1)

    invalid_lock = tmp_path / "invalido.json"
    invalid_lock.write_text("[" * 2048 + "]" * 2048, encoding="utf-8")
    error = run(host, "read-context", invalid_lock, package["path"], status=1)
    assert "Não foi possível verificar" in error and "Traceback" not in error and str(tmp_path) not in error

    run(hub, "revoke", skill_id, 1, "--reason", "QA")
    revoked = tmp_path / "retiradas.json"
    revoked.write_text(json.dumps(run(hub, "revocations")), encoding="utf-8")
    assert "Não foi possível verificar" in run(host, "read-context", lock, package["path"],
                                                 "--revocations", revoked, status=1)
    revocation_error = run(host, "read-context", lock, package["path"], "--revocations", revoked,
                           "--max-bytes", 0, status=1)
    assert revocation_error.strip() == "erro: Não foi possível verificar a revisão e o texto selecionado."
    assert not host.exists()


@pytest.mark.parametrize("value", [True, False, None, "1", 1.0, -1, 65537])
def test_api_recusa_franquia_invalida_antes_de_acessar_pacote(value):
    from lia_agenthub.adapters.skill_consumer import read_context

    with pytest.raises(ValueError, match=r"número inteiro entre 0 e 65\.536"):
        read_context(Path("pin-inexistente.json"), Path("pacote-inexistente.zip"), max_bytes=value)


@pytest.mark.parametrize("value", ["-1", "65537", "1.5", "segredo-ficticio"])
def test_cli_recusa_franquia_invalida_sem_reproduzir_argumento(value, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["skill", "read-context", "pin.json", "pacote.zip", "--max-bytes", value])
    output = capsys.readouterr()
    assert exc.value.code == 2 and not output.out
    assert "informe um número inteiro entre 0 e 65.536 bytes" in output.err
    assert value not in output.err
