import io
import json
from contextlib import redirect_stdout
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import pytest

from lia_agenthub.__main__ import main
from lia_agenthub.adapters import skill_consumer


CONTENTS = {
    "SKILL.md": "---\nname: lote\ndescription: Skill de teste\n---\n\nContexto.\n".encode(),
    "references/guia.md": "Inspeção → decisão.\n".encode(),
    "references/curto.txt": b"Fim.",
    "references/grande.txt": b"z" * 65537,
}


def pack_context_fixture(root, contents):
    """Publish and pin a local Skill through the same CLI flow as the workshop tests."""
    source = root / "source"
    for member, content in contents.items():
        path = source / member
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def run(*args):
        with redirect_stdout(io.StringIO()) as output:
            assert main(["--home", str(root / "hub"), "skill", *map(str, args)]) == 0
        return json.loads(output.getvalue())

    skill_id = run("create", source)["id"]
    run("publish", skill_id, 1)
    packed = run("pack", skill_id, 1, "--profile", "lia-studio")
    lock = root / "pin.json"
    lock.write_text(json.dumps(packed["lock"]), encoding="utf-8")
    return lock, Path(packed["path"]), packed["lock"]


@pytest.fixture
def pinned(tmp_path):
    return pack_context_fixture(tmp_path, CONTENTS)


def read_command(pinned, *members):
    lock, package, _ = pinned
    return ["skill", "read-context", str(lock), str(package),
            *(arg for member in members for arg in ("--member", member))]


def expected_item(member):
    content = CONTENTS[member]
    return {"path": member, "sha256": sha256(content).hexdigest(),
            "text": content.decode(), "bytes": len(content)}


@pytest.mark.parametrize(("members", "selected"), [
    ((), "SKILL.md"), (("references/guia.md",), "references/guia.md"),
])
def test_single_member_preserves_legacy_json(pinned, capsys, members, selected):
    assert main(read_command(pinned, *members)) == 0
    output = capsys.readouterr()
    legacy = {**skill_consumer.dependency_pin(pinned[2]), **expected_item(selected)}
    assert not output.err
    assert output.out == json.dumps(legacy, ensure_ascii=True, indent=2) + "\n"


def test_three_members_share_one_package_verification(pinned, capsys):
    members = ["references/curto.txt", "SKILL.md", "references/guia.md"]
    with (
        patch.object(skill_consumer, "_available_package", wraps=skill_consumer._available_package) as available,
        patch.object(skill_consumer, "_pinned_package", wraps=skill_consumer._pinned_package) as verify,
    ):
        assert main(read_command(pinned, *members)) == 0
    available.assert_called_once()
    verify.assert_called_once()
    output = capsys.readouterr()
    assert not output.err
    assert json.loads(output.out) == {
        **skill_consumer.dependency_pin(pinned[2]), "items": [expected_item(member) for member in members],
        "skipped": [], "totalBytes": sum(len(CONTENTS[member]) for member in members),
    }


@pytest.mark.parametrize(("member", "limit"), [("references/guia.md", 4), ("references/grande.txt", 65536)])
def test_item_budget_skips_without_reading(pinned, capsys, member, limit):
    kept = "references/curto.txt"
    with patch.object(skill_consumer, "_verified_member", wraps=skill_consumer._verified_member) as verified:
        assert main([*read_command(pinned, member, kept), "--max-bytes", str(limit)]) == 0
    verified.assert_called_once()
    assert verified.call_args.args[1].filename == f"payload/{kept}"
    result = json.loads(capsys.readouterr().out)
    assert result["items"] == [expected_item(kept)]
    assert result["skipped"] == [{"path": member, "reason": "item_budget", "bytes": len(CONTENTS[member])}]
    assert result["totalBytes"] == len(CONTENTS[kept])


def test_total_budget_stops_even_when_a_later_member_would_fit(pinned, capsys):
    kept, large, small = "references/guia.md", "SKILL.md", "references/curto.txt"
    limit = len(CONTENTS[kept]) + len(CONTENTS[small])
    with patch.object(skill_consumer, "_verified_member", wraps=skill_consumer._verified_member) as verified:
        assert main([*read_command(pinned, kept, large, small), "--max-total-bytes", str(limit)]) == 0
    verified.assert_called_once()
    result = json.loads(capsys.readouterr().out)
    assert result["items"] == [expected_item(kept)]
    assert result["skipped"] == [
        {"path": member, "reason": "total_budget", "bytes": len(CONTENTS[member])} for member in (large, small)
    ]
    assert result["totalBytes"] == len(CONTENTS[kept])


@pytest.mark.parametrize("members", [
    ["SKILL.md", "references/absent.md"], ["SKILL.md", "references/*.md"], ["SKILL.md", "SKILL.md"],
    [f"references/{index}.md" for index in range(17)],
])
def test_invalid_batch_fails_without_reading_or_printing_partial_output(pinned, capsys, members):
    with patch.object(skill_consumer, "_verified_member") as verified:
        assert main(read_command(pinned, *members)) == 1
    verified.assert_not_called()
    output = capsys.readouterr()
    assert not output.out
    assert "Não foi possível verificar" in output.err


def test_revocation_blocks_batch(pinned, tmp_path, capsys):
    revocations = tmp_path / "revocations.json"
    revocations.write_text(json.dumps({
        "revocationVersion": 1, "revisions": [skill_consumer.dependency_pin(pinned[2])],
    }), encoding="utf-8")
    with patch.object(skill_consumer, "_verified_member") as verified:
        assert main([*read_command(pinned, "SKILL.md", "references/guia.md"),
                     "--revocations", str(revocations)]) == 1
    verified.assert_not_called()
    output = capsys.readouterr()
    assert not output.out
    assert "Não foi possível verificar" in output.err


@pytest.mark.parametrize("limit", ["-1", "262145", "invalido"])
def test_cli_rejects_invalid_total_budget(limit, capsys):
    with pytest.raises(SystemExit) as error:
        main(["skill", "read-context", "pin.json", "package.zip", "--max-total-bytes", limit])
    output = capsys.readouterr()
    assert error.value.code == 2 and not output.out
    assert "informe um número inteiro entre 0 e 262.144 bytes" in output.err
