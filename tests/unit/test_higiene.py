from dataclasses import replace
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pytest

from lia_agenthub.adapters import higiene as h
from lia_agenthub.adapters import higiene_windows as win


def proc(pid=100, ppid=40, nome="python.exe", criacao=None, **kw):
    return h.Processo(pid, ppid, nome, pid * 100 if criacao is None else criacao,
                      **({"cpu": 0, "memoria": 1024 ** 2, "cmdline": "python worker.py"} | kw))


def snap(ts=1000, *processos, **kw):
    return h.Snapshot(ts, {p.pid: p for p in processos}, **kw)


def reg(**kw):
    return h.Registro(**({"id": "worker", "raiz_pid": 100, "raiz_criacao": 10000,
                          "lancador_pid": None, "lancador_criacao": None,
                          "dono": "alethe", "estado": "concluida", "concluida_em": 1,
                          "limpeza_autorizada": True} | kw))


def codigos(resumo):
    return {a["codigo"]: a["severidade"] for a in resumo["anomalias"]}


@pytest.mark.parametrize(("categoria", "nome"), list(zip(h.CONSOLES, ["openconsole.exe", "conhost.exe"])))
def test_consoles_observam_e_opt_in_exige_duas_amostras(categoria, nome):
    console = proc(nome=nome, janela=True)
    inicial = snap(1000, console, consoles={100: categoria})
    resumo, ordem, estado = h.avaliar(inicial)
    assert codigos(resumo)[categoria] == "aviso" and not ordem
    cfg = h.configuracao({"consoles_sem_dono": "limpar"})
    _, ordem, estado = h.avaliar(inicial, cfg=cfg)
    assert not ordem
    for outro in (replace(inicial, ts=1119), replace(inicial, ts=1120, processos_sem_consulta=1),
                  snap(1120, replace(console, criacao=10001), consoles={100: categoria})):
        assert not h.avaliar(outro, anterior=estado, cfg=cfg)[1]
    final = replace(inicial, ts=1120)
    assert h.avaliar(final, anterior=estado, cfg=cfg)[1][0].registro is None
    assert not h.avaliar(final, (reg(limpeza_autorizada=False),), estado, cfg)[1]


def test_console_registrado_associado_ao_cliente():
    raiz, console = proc(), proc(102, 8, "conhost.exe")
    registro = reg(estado="em_execucao", concluida_em=None)
    inicial = snap(1000, raiz, console, console_clientes={102: {100}})
    _, _, estado = h.avaliar(inicial, (registro,))
    final = snap(1300, console, consoles={102: h.CONSOLES[1]}, processos_sem_consulta=1)
    assert h.avaliar(final, (registro,), estado)[1][0].processo.pid == 102


def test_worker_concluido_descendentes_primeiro_e_graca():
    atual = snap(1000, proc(), proc(101, 100), proc(102, 101))
    resumo, candidatos, _ = h.avaliar(atual, (reg(),))
    assert codigos(resumo)[h.CONCLUIDO] == "aviso"
    assert [c.processo.pid for c in candidatos] == [102, 101, 100]
    assert not h.avaliar(atual, (reg(concluida_em=880),))[1]


@pytest.mark.parametrize("perde_raiz", [True, False])
def test_orfao_prova_descendencia_e_exige_cpu_e_saida_estaveis(perde_raiz):
    raiz, filho, neto = proc(), proc(101, 100), proc(102, 101)
    registro = reg(estado="em_execucao", concluida_em=None, lancador_pid=40, lancador_criacao=4000,
                   saida_path="worker.log")
    inicial = snap(1000, raiz, filho, neto, proc(40), saidas={"worker": [1, 2, 3, 4]})
    _, _, estado = h.avaliar(inicial, (registro,))
    processos = (filho, neto) if perde_raiz else (raiz, filho, neto)
    final = snap(1100, *processos, saidas=inicial.saidas)
    _, ordem, estado = h.avaliar(final, (registro,), estado)
    assert not ordem
    final = replace(final, ts=1400)
    resumo, ordem, novo = h.avaliar(final, (registro,), estado)
    assert codigos(resumo)[h.ORFAO] == "aviso"
    assert [c.processo.pid for c in ordem] == ([102, 101] if perde_raiz else [102, 101, 100])
    assert h.revalidar(ordem[0], final, final, novo, h.PADROES)
    variacoes = [replace(final, saidas={"worker": [1, 2, 3, 9]}), replace(final, saidas={"worker": None}),
                 replace(final, processos=final.processos | {101: replace(filho, cpu=1)}),
                 replace(final, processos=final.processos | {102: replace(neto, cpu=None)}),
                 replace(final, processos=final.processos | {103: proc(103, 102)})]
    for mudou in variacoes:
        assert not h.avaliar(mudou, (registro,), estado)[1]
        assert not h.revalidar(ordem[0], mudou, final, novo, h.PADROES)


def test_ppid_sem_pai_observado_nao_prova_descendencia():
    resumo, candidatos, _ = h.avaliar(snap(1000, proc(101, 100)), (reg(),))
    assert not candidatos and h.CONCLUIDO not in codigos(resumo)


def test_sessao_sem_progresso_apenas_relata():
    registro = reg(estado="em_execucao", concluida_em=None)
    _, _, estado = h.avaliar(snap(1000, proc()), (registro,))
    resumo, candidatos, _ = h.avaliar(snap(2801, proc()), (registro,), estado)
    assert codigos(resumo)["sessao_sem_progresso"] == "aviso" and not candidatos


@pytest.mark.parametrize(("nome", "familia"), [
    ("pythonw.exe", "python"), ("electron.exe", "electron"), ("node.exe", "node"),
    ("codex-x86_64.exe", "codex"), ("claude.exe", "claude"), ("UnrealEditor.exe", "unreal"),
])
def test_duplicatas_agrupam_por_comando_sem_valores_de_segredo(nome, familia):
    cfg = h.configuracao({"duplicatas": {familia: 1}})
    atual = snap(1000, proc(nome=nome, cmdline=f"{nome} app --token=ABC"),
                 proc(101, nome=nome, cmdline=f'"C:/bin/{nome}" app  --token=DEF'),
                 proc(102, nome=nome, cmdline=None), proc(103, nome=nome, cmdline=f"{nome} outro"))
    resumo, ordem, _ = h.avaliar(atual, cfg=cfg)
    assert resumo["contagens"][f"duplicata_{familia}"] == 2 and not ordem
    assert codigos(resumo)["cmdline_indisponivel"] == "info"


def test_servidor_consumidor_e_reinicio_da_janela_ociosa():
    porto = (100, "127.0.0.1", 8080)
    atual = snap(1000, proc(), escutas={porto})
    _, _, estado = h.avaliar(atual)
    resumo, candidatos, _ = h.avaliar(replace(atual, ts=1901), anterior=estado)
    assert codigos(resumo)["servidor_sem_consumidor"] == "aviso" and not candidatos
    _, _, estado = h.avaliar(replace(atual, ts=1902, consumidas={porto}), anterior=estado)
    assert "servidor_sem_consumidor" not in codigos(h.avaliar(replace(atual, ts=1903), anterior=estado)[0])


def test_tcp_apenas_conexao_estabelecida_de_outro_pid():
    raw = """  TCP 127.0.0.1:8080 0.0.0.0:0 LISTENING 100
  TCP 127.0.0.1:8080 127.0.0.1:1234 ESTABLISHED 100
  TCP 127.0.0.1:1234 127.0.0.1:8080 ESTABLISHED 111
  TCP [::1]:3389 [::]:0 ESCUTANDO 102
  TCP [::1]:1234 [::1]:3389 TIME_WAIT 0
  TCP 0.0.0.0:80 0.0.0.0:0 LISTENING 103"""
    escutas, consumidas = win._tcp(raw)
    assert escutas == {(100, "127.0.0.1", 8080), (102, "::1", 3389)}
    assert consumidas == {(100, "127.0.0.1", 8080)}


def test_recursos_e_cpu_consecutiva_apenas_relata():
    estado = None
    for i in range(4):
        atual = snap(1000 + i, proc(cpu=i * 9_000_000, memoria=5 * h.GIB),
                     cpu_pct=95, ram_livre_gb=0.5, ram_uso_pct=99, vram_gb=7.5,
                     disco={"C:": 4, "D:": 13})
        resumo, ordem, estado = h.avaliar(atual, anterior=estado)
        assert not ordem
        if i < 2:
            assert "cpu_total_alta" not in codigos(resumo)
        if i < 3:
            assert "proc_cpu_alta" not in codigos(resumo)
    assert codigos(resumo) == {
        "ram_livre_baixa": "critico", "ram_uso_alto": "aviso", "vram_alta": "aviso",
        "disco_livre_baixo": "critico", "cpu_total_alta": "aviso", "proc_cpu_alta": "aviso",
        "proc_ram_alta": "aviso",
    }


def test_vram_ausente_e_inventario_somente_relato():
    inv = {"temporarios": [{"antigos": 1}], "caches": [{"bytes": 2 * h.GIB}], "worktrees": [{}]}
    resumo, ordem, estado = h.avaliar(snap(1000, inventario=inv, vram_motivo="contador_indisponivel"))
    assert not ordem and resumo["host_ok"]
    assert resumo["recursos"]["vram_gb"] is None
    assert codigos(resumo) == {"temporarios_antigos": "info", "caches_grandes": "info",
                              "worktrees_abandonadas": "info"}
    assert h.avaliar(snap(1001), anterior=estado)[0]["relatado_apenas"] == inv


@pytest.mark.parametrize("mudanca", [
    {"reg": {"limpeza_autorizada": False}}, {"reg": {"dono": "desconhecido"}},
    {"reg": {"raiz_criacao": 1}}, {"proc": {"janela": True}}, {"proc": {"janela": None}},
    {"proc": {"critico": True}}, {"proc": {"critico": None}}, {"proc": {"criacao": None}},
    {"proc": {"nome": "svchost.exe"}}, {"proc": {"nome": "Explorer.EXE"}},
    {"proc": {"nome": "RuntimeBroker.exe"}}, {"reg": {"concluida_em": 999}},
])
def test_vetos_de_encerramento(mudanca):
    registro = reg(**mudanca.get("reg", {}))
    candidato = replace(proc(), **mudanca.get("proc", {}))
    assert not h.avaliar(snap(1000, candidato), (registro,))[1]


@pytest.mark.parametrize("pid", [0, 4, 100, 101, 102])
def test_pids_reservados_proprio_e_ancestrais(pid):
    alvo = proc(pid, 8, criacao=9000)
    origens = (alvo, proc(103, 106, criacao=12000), proc(106, pid, criacao=11000))
    registro = reg(raiz_pid=pid, raiz_criacao=9000)
    assert not h.avaliar(snap(1000, *origens, pid_atual=103), (registro,))[1]


def test_sem_registro_sem_condicao_e_com_cliente_externo():
    raiz, console = proc(), proc(101, 100, "conhost.exe")
    atual = snap(1000, raiz, console, console_clientes={101: {100, 200}})
    assert not h.avaliar(atual)[1]
    assert not h.avaliar(atual, (reg(estado="em_execucao", concluida_em=None),))[1]
    assert [c.processo.pid for c in h.avaliar(atual, (reg(),))[1]] == [100]


def test_sobreposicao_com_registro_sem_autorizacao():
    atual = snap(1000, proc(), proc(101, 100))
    outro = reg(id="outro", raiz_pid=101, raiz_criacao=10100, limpeza_autorizada=False)
    assert [c.processo.pid for c in h.avaliar(atual, (reg(), outro))[1]] == [100]


def test_historico_nao_autoriza_pid_reutilizado():
    _, _, estado = h.avaliar(snap(1000, proc(), proc(101, 100)), (reg(),))
    assert not h.avaliar(snap(2000, proc(101, 100, criacao=90_000)), (reg(),), estado)[1]


def test_revalidacao_veta_pid_reutilizado_janela_e_fim_da_condicao():
    atual = snap(1000, proc())
    _, candidatos, estado = h.avaliar(atual, (reg(),))
    candidato = candidatos[0]
    assert h.revalidar(candidato, atual, atual, estado, h.PADROES)
    for outro in (snap(1000), snap(1000, proc(criacao=10001)), snap(1000, proc(janela=True)), snap(120, proc())):
        assert not h.revalidar(candidato, outro, atual, estado, h.PADROES)


def test_limite_veta_toda_a_limpeza():
    cfg = h.configuracao({"max_encerramentos": 1})
    resumo, candidatos, _ = h.avaliar(snap(1000, proc(), proc(101, 100)), (reg(),), cfg=cfg, limpar=True)
    assert codigos(resumo)["limite_de_limpeza_excedido"] == "critico"
    assert not h.aplicar(resumo, candidatos, cfg, lambda _: pytest.fail("encerramento indevido"))


def test_sanitizacao_e_filetime():
    texto = h.sanitizar(r'C:\Users\Eu --token abc --key="dois valores" password=def secret ghi Bearer xyz',
                        r"C:\Users\Eu")
    assert texto.startswith("%USERPROFILE%")
    for segredo in ("abc", "dois valores", "def", "ghi", "xyz"):
        assert segredo not in texto
    assert h.filetime("1970-01-01T01:00:00.0000001+01:00") == h.FILETIME_EPOCH + 1


@pytest.mark.parametrize("tipo_raiz", [str, Path])
def test_varrer_contabiliza_arquivos_em_subpastas(tmp_path, tipo_raiz):
    subpasta = tmp_path / "um" / "dois"
    subpasta.mkdir(parents=True)
    (tmp_path / "raiz.bin").write_bytes(b"12")
    (subpasta / "dados.bin").write_bytes(b"345")

    tamanho, entradas, _, _, parcial = win._varrer(
        tipo_raiz(tmp_path), time.monotonic() + 5, [10], time.time())

    assert (tamanho, entradas, parcial) == (5, 4, False)


def test_inventario_limitado_preserva_destino_de_junction(tmp_path, monkeypatch):
    base = tmp_path / "temp"
    base.mkdir()
    antigo = base / "antigo.bin"
    antigo.write_bytes(b"123")
    os.utime(antigo, (1000, 1000))
    destino = base / "junction"
    destino.mkdir()
    importante = destino / "preservar.bin"
    importante.write_bytes(b"nao tocar")
    os.utime(destino, (1234, 1234))
    marcador = destino.stat().st_mtime_ns
    real_reparse = win._reparse
    monkeypatch.setattr(win, "_reparse", lambda s: s.st_mtime_ns == marcador or real_reparse(s))
    saldo = [2]
    tamanho, entradas, antigos, _, parcial = win._varrer(base, time.monotonic() + 1, saldo, time.time())
    assert (tamanho, entradas, antigos, parcial) == (3, 2, 1, False)
    assert importante.read_bytes() == b"nao tocar"


@pytest.mark.parametrize(("etapa", "resultado"), [
    ("abrir", "acesso_negado"), ("reuso", "condicao_mudou"),
    ("janela", "condicao_mudou"), ("encerrar", "acesso_negado"),
    ("sucesso", "encerrado"),
])
def test_executor_so_usa_handle_apos_reconfirmacao(monkeypatch, etapa, resultado):
    chamadas = []

    class AcessoNegado(OSError):
        winerror = 5

    def abrir(direitos, herdar, pid):
        chamadas.append(("abrir", pid))
        assert direitos & 1 and not herdar
        if etapa == "abrir":
            raise AcessoNegado()
        return 555

    def encerrar(handle, codigo):
        chamadas.append(("encerrar", handle))
        assert handle == 555 and codigo == 1
        if etapa == "encerrar":
            raise AcessoNegado()

    espera = iter([258, 0])
    api = SimpleNamespace(OpenProcess=abrir, TerminateProcess=encerrar, SYNCHRONIZE=0x100000,
                          WAIT_TIMEOUT=258, WAIT_OBJECT_0=0,
                          WaitForSingleObject=lambda *_: next(espera),
                          CloseHandle=lambda handle: chamadas.append(("fechar", handle)))
    monkeypatch.setitem(sys.modules, "_winapi", api)
    monkeypatch.setattr(win.C, "WinDLL", lambda *_, **kw: None, raising=False)
    monkeypatch.setattr(win, "_windows_process_times_reader",
                        lambda _: (lambda _: (10001 if etapa == "reuso" else 10000, 0)))
    monkeypatch.setattr(win, "_critico", lambda _: (lambda _: False))
    monkeypatch.setattr(win, "_janelas", lambda: {100} if etapa == "janela" else set())
    atual = snap(1000, proc())
    monkeypatch.setattr(win, "_processos", lambda: atual)
    registro = reg()
    _, candidatos, estado = h.avaliar(atual, (registro,))
    assert win.terminar(candidatos[0], atual, estado, h.PADROES, (registro,)) == resultado
    assert (("encerrar", 555) in chamadas) == (etapa in ("encerrar", "sucesso"))
    assert (("fechar", 555) in chamadas) == (etapa != "abrir")
