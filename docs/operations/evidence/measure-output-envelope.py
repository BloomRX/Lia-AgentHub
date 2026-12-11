"""Mede saídas locais e grava somente métricas, sem reter as saídas brutas."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from lia_agenthub.adapters.atomic import atomic_write_json
from lia_agenthub.domain.output_envelope import (
    CRITICAL_LINE, DEFAULT_MAX_BYTES, build_envelope_from_bytes, render_text,
)

ROOT = Path(__file__).resolve().parents[3]
EVIDENCE = Path(__file__).with_name("output-envelope-measure.json")
CATALOG_TOOL = Path("J:/Lia/_worktrees/Lia-Research-resource-catalog/tools/resource_catalog.py")
CATALOG_DB = Path("J:/Lia/Resource-Catalog/catalog.sqlite")
ALETHE_RUN = "20261211-065737-m3-agent-hub-integracao"


def token_counter():
    def offline(event, _args):
        if event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.connect"}:
            raise OSError("Medição offline: tabela o200k_base precisa estar em cache")

    # tiktoken pode tentar baixar a tabela mesmo quando o pacote está instalado.
    sys.addaudithook(offline)
    try:
        import tiktoken

        encoding = tiktoken.get_encoding("o200k_base")
    except (ImportError, OSError, ValueError):
        return "ceil(chars/4)", lambda text: (len(text) + 3) // 4
    return "tiktoken:o200k_base", lambda text: len(encoding.encode_ordinary(text))


def unavailable(name, reason, *, exit_code=None):
    return {"sample": name, "status": "NÃO EXECUTADO", "reason": reason, "exitCode": exit_code}


def measure(name, data, exit_code, count_tokens):
    text = data.decode("utf-8", errors="replace")
    before = [i for i, line in enumerate(text.splitlines(), 1) if CRITICAL_LINE.search(line)]
    started = perf_counter_ns()
    envelope = build_envelope_from_bytes(data, exit_code=exit_code, max_bytes=DEFAULT_MAX_BYTES)
    rendered = render_text(envelope)
    elapsed = perf_counter_ns() - started

    after = [int(line.split(": ", 1)[0]) for line in envelope["body"].splitlines()
             if CRITICAL_LINE.search(line)]
    if before != after:
        raise RuntimeError(f"{name}: números de linha crítica divergiram")
    return {
        "sample": name, "status": "EXECUTED", "exitCode": exit_code,
        "originalSha256": envelope["originalSha256"],
        "bytesBefore": len(data), "bytesAfter": len(rendered.encode("utf-8")),
        "tokensBefore": count_tokens(text), "tokensAfter": count_tokens(rendered),
        "criticalLinesBefore": len(before), "criticalLinesAfter": len(after),
        "compressionMs": round(elapsed / 1_000_000, 3),
    }


def command_sample(name, command, env, count_tokens, *, require_success=False):
    try:
        result = subprocess.run(command, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=180, check=False)
    except OSError:
        return unavailable(name, "Não foi possível iniciar o comando local")
    except subprocess.TimeoutExpired:
        return unavailable(name, "Comando local excedeu 180 segundos")
    if require_success and result.returncode != 0:
        return unavailable(name, "Comando local terminou com falha", exit_code=result.returncode)
    return measure(name, result.stdout, result.returncode, count_tokens)


def worker_samples(count_tokens):
    appdata = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
    run = appdata / "Alethe/orchestrations" / ALETHE_RUN
    logs = sorted(run.glob("*/workers/*/stdout.log"))
    if not logs:
        yield unavailable("alethe-workers", "Nenhum stdout de worker disponível")
    for i, log in enumerate(logs, 1):
        name = f"alethe-worker-{i:02d}"
        try:
            data = log.read_bytes()
        except OSError:
            yield unavailable(name, "Stdout do worker indisponível para leitura")
        else:
            yield measure(name, data, None, count_tokens)


def main():
    method, count_tokens = token_counter()
    python = sys.executable
    pythonpath = os.environ.get("PYTHONPATH", "src")
    if pythonpath != "src":
        pythonpath = os.pathsep.join(("src", pythonpath))
    with TemporaryDirectory(prefix=".envelope-measure-", dir=ROOT) as temporary:
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": pythonpath, "PYTHONDONTWRITEBYTECODE": "1",
               "TEMP": temporary, "TMP": temporary, "TMPDIR": temporary, "GIT_NO_LAZY_FETCH": "1",
               "GIT_PAGER": "cat"}
        samples = [
            command_sample("pytest-unit", [python, "-m", "pytest", "-v", "-p", "no:cacheprovider",
                                           "tests/unit"], env, count_tokens),
            command_sample("git-log", ["git", "log", "-p", "-n", "30"], env, count_tokens,
                           require_success=True),
            command_sample("verify-consistency", [python, "docs/research/verify-consistency.py"],
                           env, count_tokens),
            *worker_samples(count_tokens),
        ]
        for name, options in (("resource-catalog-50", ["--limit", "50"]),
                              ("resource-catalog-collapsed-10", ["--collapsed", "--limit", "10"])):
            if not (CATALOG_TOOL.is_file() and CATALOG_DB.is_file()):
                samples.append(unavailable(name, "Ferramenta ou banco do catálogo indisponível"))
                continue
            command = [python, "-B", str(CATALOG_TOOL), "--db", str(CATALOG_DB),
                       "query", "anime personagens", *options]
            samples.append(command_sample(name, command, env, count_tokens, require_success=True))

    atomic_write_json(EVIDENCE, {"tokenMethod": method, "maxBytes": DEFAULT_MAX_BYTES,
                                 "rendering": "text", "samples": samples})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
