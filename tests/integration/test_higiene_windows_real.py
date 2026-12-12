"""Consulta real da agenda e gate manual de limpeza na sessão interativa."""
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import pytest

from lia_agenthub import cli
from lia_agenthub.adapters import higiene_windows as win

pytestmark = [pytest.mark.windows_only,
              pytest.mark.skipif(os.name != "nt", reason="Requer desktop interativo do Windows")]


def test_agenda_real_somente_consulta_e_simulacao(tmp_path):
    from lia_agenthub.adapters.higiene_agenda import NOME_PADRAO

    script = Path(__file__).resolve().parents[2] / "scripts" / "higiene_run.pyw"

    def cli_local(*args):
        resultado = subprocess.run(
            [sys._base_executable, "-B", "-X", "utf8", str(script), "--json", *args],
            capture_output=True, stdin=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=20,
        )
        dados = json.loads(resultado.stdout)
        assert resultado.returncode == 0, dados
        return dados

    def consultar_xml():
        resultado = subprocess.run(
            [win._sistema("schtasks.exe"), "/Query", "/TN", NOME_PADRAO, "/XML"],
            capture_output=True, stdin=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=15,
        )
        return resultado.returncode, resultado.stdout

    xml_anterior = consultar_xml()
    estado = cli_local("--estado-agenda")
    assert estado["existe"] == (xml_anterior[0] == 0)
    if estado["existe"]:
        assert estado["estado"] and isinstance(estado["ultimo_resultado"], int)
        if estado["proxima_execucao"] is not None:
            datetime.fromisoformat(estado["proxima_execucao"])
    assert cli_local("--estado-agenda", "--nome", f"Lia-teste-ausente-{uuid4()}")["existe"] is False
    plano = cli_local("--instalar-agenda", "--dir-higiene", str(tmp_path))
    assert plano["nome"] == NOME_PADRAO and plano["aplicado"] is False
    assert "pythonw.exe" in plano["comando"]
    assert not list(tmp_path.iterdir())
    assert consultar_xml() == xml_anterior


def test_limpa_apenas_arvore_supervisionada_e_consoles_proprios(tmp_path, capsys):
    import _winapi
    from ctypes import WinDLL

    from lia_agenthub.adapters.platform_check import (
        _PROCESS_QUERY_LIMITED_INFORMATION, _windows_creation_time_reader,
    )

    script = tmp_path / "worker.py"
    script.write_text(
        """
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from lia_agenthub.adapters.higiene_windows import ler_criacao

pasta, papel, *filho = sys.argv[1:]
arquivo = Path(pasta) / (papel + ".pid")
parcial = arquivo.with_suffix(".tmp")
parcial.write_text(json.dumps([os.getpid(), ler_criacao(os.getpid())]), encoding="utf-8")
parcial.replace(arquivo)
if filho:
    startup = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)
    subprocess.Popen([sys._base_executable, "-B", __file__, pasta, *filho],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup)
time.sleep(120)
""", encoding="utf-8")
    dados = tmp_path / "higiene"
    config = tmp_path / "config.json"
    config.write_text('{"graca_orfao_s":0}', encoding="utf-8")
    startup = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)
    env = os.environ | {"PYTHONPATH": str(Path(__file__).parents[2] / "src")}
    inicial = []
    proprios = {}
    ler_criacao = _windows_creation_time_reader(WinDLL("kernel32", use_last_error=True))
    papeis = ("raiz", "neto", "solto", "sem-autorizacao", "outro-dono")

    def abrir_proprio(papel):
        recibo = tmp_path / (papel + ".pid")
        pid, criacao = json.loads(recibo.read_text(encoding="utf-8"))
        handle = _winapi.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | 1 | _winapi.SYNCHRONIZE,
                                     False, pid)
        if ler_criacao(handle) != criacao:
            _winapi.CloseHandle(handle)
            raise RuntimeError("A identidade do processo de teste mudou")
        proprios[papel] = (pid, handle)

    def cli_local(*args):
        codigo = cli.main(["higiene", "--dir-higiene", str(dados), "--json", *args])
        saida = capsys.readouterr()
        return codigo, json.loads(saida.out)

    def vivo(handle):
        return _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT

    try:
        # Use o interpretador base em toda a árvore para evitar que o launcher do venv compartilhe o console.
        for cadeia in (("lancador", "raiz", "neto"), ("solto",), ("sem-autorizacao",), ("outro-dono",)):
            inicial.append(subprocess.Popen(
                [sys._base_executable, "-B", str(script), str(tmp_path), *cadeia], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, startupinfo=startup,
                creationflags=subprocess.CREATE_NEW_CONSOLE))
        prazo = time.monotonic() + 15
        while not all((tmp_path / f"{papel}.pid").exists() for papel in papeis):
            assert time.monotonic() < prazo, "Os workers de teste não iniciaram"
            time.sleep(0.05)
        for papel in papeis:
            abrir_proprio(papel)
        for id_, dono, extra in (
            ("raiz", "teste-higiene", ["--lancador-pid", str(inicial[0].pid), "--autorizar-limpeza"]),
            ("sem-autorizacao", "teste-higiene", []), ("outro-dono", "externo", ["--autorizar-limpeza"]),
        ):
            assert cli_local("--registrar", "--id", id_, "--dono", dono,
                             "--raiz-pid", str(proprios[id_][0]), *extra)[0] == 0
        observacao = win._processos()
        assert not observacao.falhas, observacao.falhas
        alvo = {proprios[p][0] for p in ("raiz", "neto")}
        consoles = {pid: observacao.processos[pid].identidade for pid, clientes in observacao.console_clientes.items()
                    if clientes and clientes <= alvo and pid in observacao.processos
                    and observacao.processos[pid].identidade}
        assert consoles, "O teste precisa observar console dedicado às crianças próprias"
        assert cli_local("--once", "--config", str(config))[0] in (0, 1)
        inicial[0].terminate()
        inicial[0].wait(timeout=5)
        for _ in range(3):
            codigo, resumo = cli_local("--limpar", "--config", str(config))
            assert codigo in (0, 1), resumo["anomalias"]
            assert all(a["pid"] in alvo | consoles.keys() for a in resumo["acoes"])
            if all(not vivo(proprios[p][1]) for p in ("raiz", "neto")):
                break
        assert all(not vivo(proprios[p][1]) for p in ("raiz", "neto"))
        atual = win._processos()
        if any(pid in atual.processos and atual.processos[pid].identidade == ident
               for pid, ident in consoles.items()):
            cli_local("--limpar", "--config", str(config))
            atual = win._processos()
        assert all(pid not in atual.processos or atual.processos[pid].identidade != ident
                   for pid, ident in consoles.items())
        assert all(vivo(proprios[p][1]) for p in ("solto", "sem-autorizacao", "outro-dono"))
    finally:
        for papel in papeis:
            if papel not in proprios and (tmp_path / f"{papel}.pid").exists():
                try:
                    abrir_proprio(papel)
                except (OSError, RuntimeError):
                    pass
        for _, handle in proprios.values():
            try:
                if vivo(handle):
                    _winapi.TerminateProcess(handle, 1)
                    _winapi.WaitForSingleObject(handle, 2000)
            finally:
                _winapi.CloseHandle(handle)
        for processo in inicial:
            if processo.poll() is None:
                processo.terminate()
            processo.wait(timeout=5)
