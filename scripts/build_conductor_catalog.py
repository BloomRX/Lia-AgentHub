"""Publish Conductor metadata with the existing Hub packer and catalog schema."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from uuid import NAMESPACE_URL, uuid5

from lia_agenthub.app import AgentHub
from lia_agenthub.adapters.index_builder import publish
from lia_agenthub.adapters.paths_resolver import resolve_locations
from lia_agenthub.adapters.skill_consumer import read_context

REPO = "BloomRX/Lia-Conductor"
SKILL = f"urn:lia:cap:{uuid5(NAMESPACE_URL, 'https://github.com/' + REPO + '/skill')}"


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build(release, destination, revision):
    manifest = json.loads((release / "release.json").read_bytes())
    version = manifest["version"]
    archive = release / f"lia-conductor-{version}.zip"
    checksum = sha256(archive.read_bytes()).hexdigest()
    if f"{checksum}  {archive.name}" not in (release / "SHA256SUMS").read_text().splitlines():
        raise ValueError("runtime archive differs from release checksum")
    if revision < 1 or manifest["protocol"] != 1:
        raise ValueError("invalid catalog revision")
    destination.mkdir(parents=True, exist_ok=True)
    packages = destination / "packages"
    packages.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        source = root / "source"
        refs = source / "references"
        refs.mkdir(parents=True)
        descriptor = dict(protocol=1, repository=REPO, version=version, artifact=archive.name,
                          release_url=f"https://github.com/{REPO}/releases/tag/v{version}",
                          sha256=checksum, compatibility=manifest["compatibility"])
        (source / "SKILL.md").write_text(
            f"---\nname: lia-conductor\nversion: {version}\nauthor: BloomRX\n"
            "description: Descubra e use o runtime compartilhado de orquestração do Conductor.\n---\n\n"
            "Trabalhe diretamente quando for suficiente. Delegue somente quando útil e autorizado.\n"
            "Consulte a [referência do runtime](references/runtime.md) para localizar uma versão fixada.\n"
            "Use a instalação compartilhada do host e preserve a fila existente. O Agent Hub distribui "
            "esta referência e não executa o runtime.\n", encoding="utf-8", newline="\n")
        guidance = ("Use a instalação compartilhada existente. Delegue somente se agregar valor. "
                    "Fixe as fontes, escolha o menor contexto necessário e respeite orçamento e revogações.\n")
        (refs / "runtime.md").write_text(guidance + "\n" + chr(96)*3 + "json\n" +
                                        json.dumps(descriptor, indent=2) + "\n" + chr(96)*3 + "\n",
                                        encoding="utf-8", newline="\n")
        hub = AgentHub(resolve_locations(root / "hub"))
        imported = hub.importer.from_path(source, upstream=f"{SKILL}:{revision}")
        if not imported.ok:
            raise ValueError(imported.blocked_reason)
        hub.promote(imported.capability_id)
        exported = hub.export(imported.capability_id, destination=str(packages))
        if not exported["ok"]:
            raise ValueError(exported["refusedReason"])
        path = Path(exported["path"])
        verified = hub.verify_package(str(path))
        lock = dict(lockVersion=1, skillId=SKILL, revision=revision, capabilityId=imported.capability_id,
                    version=verified["manifest"]["version"], packageSha256=exported["packageHash"],
                    treeSha256=verified["computedTreeHash"], profile="lia-conductor", dependencies=[])
        write(destination / "skill-lock.json", lock)
        selection = read_context(destination / "skill-lock.json", path, "references/runtime.md")
        index = publish(hub.repo, packages_dir=packages)
        write(destination / "index.json", index)
        write(destination / "runtime.json", dict(descriptor, capability_id=imported.capability_id,
                                                 package=f"packages/{path.name}", member=selection["path"],
                                                 member_sha256=selection["sha256"]))
        return imported.capability_id


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--revision", type=int, required=True)
    args = parser.parse_args()
    print(build(args.release, args.dest.resolve(), args.revision))
