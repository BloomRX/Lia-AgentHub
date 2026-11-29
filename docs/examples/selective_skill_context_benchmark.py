"""Compare materializing a synthetic Skill with reading one pinned member."""

from argparse import ArgumentParser
import hashlib
import json
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch
from zipfile import ZipExtFile, ZipFile

from lia_agenthub.adapters.skill_consumer import materialize, read_context


REPO = Path(__file__).resolve().parents[2]
MEMBER = "references/guia.md"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def prepare(root):
    def cli(*args):
        child = subprocess.run(
            [sys.executable, "-m", "lia_agenthub", "--home", str(root / "hub"), "skill", *map(str, args)],
            env={**os.environ, "PYTHONPATH": str(REPO / "src")},
            capture_output=True, timeout=30, check=False,
        )
        if child.returncode:
            raise RuntimeError(f"Falha ao preparar a Skill sintética ({child.returncode}).")
        return json.loads(child.stdout)

    source = root / "source"
    (source / "references").mkdir(parents=True)
    (source / "assets").mkdir()
    (source / "SKILL.md").write_bytes(
        "---\nname: selecao\ndescription: Skill sintética de medição\n---\n\n[Guia](references/guia.md)\n".encode()
    )
    guide = ("## Validação\n\nFaça a inspeção local e registre a decisão.\n" * 6).encode()
    (source / MEMBER).write_bytes(guide)
    (source / "references/outro.md").write_bytes(b"Referencias nao selecionadas.\n" * 32)
    random_bytes = random.Random(6)
    for index in range(6):
        (source / "assets" / f"fixture-{index}.bin").write_bytes(random_bytes.randbytes(512 * 1024))
    skill = cli("create", source)["id"]
    cli("publish", skill, 1)
    packed = cli("pack", skill, 1, "--profile", "benchmark")
    pinned = root / "pin.json"
    pinned.write_text(json.dumps(packed["lock"]), encoding="utf-8")
    return pinned, Path(packed["path"]), guide


def measure(lock, package, mode, destination):
    inflated = {}
    original_read = ZipExtFile.read

    def count_read(stream, *args, **kwargs):
        data = original_read(stream, *args, **kwargs)
        if stream.name.startswith("payload/"):
            inflated[stream.name] = inflated.get(stream.name, 0) + len(data)
        return data

    with patch.object(ZipExtFile, "read", count_read):
        start = perf_counter()
        if mode == "selective":
            result = read_context(lock, package, MEMBER)
            picked = result["text"].encode()
            assert result["sha256"] == digest(picked)
        else:
            materialize(lock, package, destination)
            picked = (destination / MEMBER).read_bytes()
        wall = (perf_counter() - start) * 1000
    return picked, {
        "membersInflated": len(inflated),
        "payloadBytesInflated": sum(inflated.values()),
        "contextBytesReturned": len(picked),
        "filesMaterialized": sum(path.is_file() for path in destination.rglob("*")) if destination.exists() else 0,
        "wallMs": round(wall, 2),
    }


def main():
    parser = ArgumentParser()
    parser.add_argument("--repetitions", type=int, choices=range(1, 11), default=5)
    args = parser.parse_args()
    samples = {"materialize": [], "selective": []}

    with TemporaryDirectory(prefix="lia-skill-context-") as temporary:
        root = Path(temporary)
        lock, package, guide = prepare(root)
        with ZipFile(package) as archive:
            members = [entry for entry in archive.infolist() if entry.filename.startswith("payload/")]
        payload_bytes = sum(entry.file_size for entry in members)
        for index in range(args.repetitions):
            order = ["materialize", "selective"] if index % 2 == 0 else ["selective", "materialize"]
            for mode in order:
                picked, sample = measure(lock, package, mode, root / f"{mode}-{index}")
                assert picked == guide, "O conteúdo selecionado mudou."
                expected = (len(members), payload_bytes) if mode == "materialize" else (1, len(guide))
                assert (sample["membersInflated"], sample["payloadBytesInflated"]) == expected
                assert sample["filesMaterialized"] == (len(members) if mode == "materialize" else 0)
                samples[mode].append(sample)

        report = {
            "python": sys.version.split()[0],
            "repetitionsPerMode": args.repetitions,
            "scope": "mesmo processo; configuração da fixture e inicialização Python excluídas",
            "packageBytesReadForIntegrityPerMode": package.stat().st_size,
            "packageSha256": digest(package.read_bytes()),
            "sameContextSha256": digest(guide),
            "llmTokensMeasured": False,
            "billingCostMeasured": False,
            **{mode: {"runs": runs, "medianWallMs": median(run["wallMs"] for run in runs)}
               for mode, runs in samples.items()},
        }
    print(json.dumps(report, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
