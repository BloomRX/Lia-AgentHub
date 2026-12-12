import json
import re
import runpy
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from lia_agenthub import cli
from lia_agenthub.adapters import higiene, higiene_windows
from lia_agenthub.adapters import higiene_agenda as agenda

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
NOME = agenda.NOME_PADRAO


@pytest.fixture(autouse=True)
def bloquear_schtasks_real(monkeypatch):
    def proibido(*args, **kwargs):
        pytest.fail("Este teste requer um runner injetado ou uma operação simulada.")

    monkeypatch.setattr(agenda.subprocess, "run", proibido)


@pytest.fixture
def caminhos(tmp_path):
    pasta = tmp_path / "Higiene & revisão"
    pasta.mkdir()
    pythonw = pasta / "pythonw.exe"
    pythonw.touch()
    script = pasta / "executar higiene.pyw"
    script.touch()
    return {"pythonw": pythonw, "script": script, "pasta": pasta}


def _retorno(args, codigo=0, *, saida=b"", erro=b""):
    return subprocess.CompletedProcess(args, codigo, stdout=saida, stderr=erro)


def _estado_json(proxima="2026-12-12T12:00:00", ultimo=0):
    return json.dumps({"estado": 3, "proxima_execucao": proxima,
                       "ultimo_resultado": ultimo}).encode("utf-8")


def _consulta_xml(descricao):
    return (f'<Task xmlns="{NS["t"]}"><RegistrationInfo><Description>{descricao}'
            '</Description></RegistrationInfo></Task>').encode("utf-16")


def _tarefa_inexistente(args):
    return _retorno(args, 1, erro=b"ERROR: The system cannot find the file specified.")


def test_instalacao_simulada_gera_plano_e_xml(caminhos, capsys, monkeypatch):
    monkeypatch.setattr(agenda, "_usuario_atual", lambda: "DOMÍNIO\\conta")
    codigo = cli.main([
        "higiene", "--instalar-agenda", "--json", "--intervalo-min", "7",
        "--pythonw", str(caminhos["pythonw"]), "--script", str(caminhos["script"]),
        "--dir-higiene", str(caminhos["pasta"]),
    ])
    assert codigo == 0
    plano = json.loads(capsys.readouterr().out)
    assert plano["nome"] == NOME
    assert plano["aplicado"] is False
    assert plano["efeitos"] and plano["intervalo_min"] == 7
    assert any("Consulta o XML" in efeito for efeito in plano["efeitos"])
    assert any("Salva o XML anterior" in efeito for efeito in plano["efeitos"])
    assert "anterior" not in plano
    assert not list(caminhos["pasta"].glob("agenda-anterior-*"))
    assert "&amp;" in plano["xml"]
    assert "Higiene & revisão" in plano["comando"]
    xml = ET.fromstring(plano["xml"])
    assert xml.tag == f'{{{NS["t"]}}}Task'

    def campo(nome):
        return xml.findtext("/".join(f"t:{parte}" for parte in nome.split("/")), namespaces=NS)

    assert agenda.MARCADOR in campo("RegistrationInfo/Description")
    assert campo("Triggers/TimeTrigger/Repetition/Interval") == "PT7M"
    assert campo("Triggers/TimeTrigger/Repetition/Duration") is None
    assert campo("Triggers/TimeTrigger/StartBoundary")
    assert campo("Principals/Principal/UserId") == "DOMÍNIO\\conta"
    assert campo("Principals/Principal/LogonType") == "InteractiveToken"
    assert campo("Principals/Principal/RunLevel") == "LeastPrivilege"
    for chave, valor in {
        "Hidden": "true", "MultipleInstancesPolicy": "IgnoreNew", "ExecutionTimeLimit": "PT2M",
        "DisallowStartIfOnBatteries": "false", "StopIfGoingOnBatteries": "false",
        "StartWhenAvailable": "true",
    }.items():
        assert campo(f"Settings/{chave}") == valor
    argumentos = f'"{caminhos["script"]}" --once --json --limpar --dir-higiene "{caminhos["pasta"]}"'
    assert campo("Actions/Exec/Command") == str(caminhos["pythonw"])
    assert campo("Actions/Exec/Arguments") == argumentos
    assert plano["comando"] == f'"{caminhos["pythonw"]}" {argumentos}'


def test_instalar_aplicado_cria_e_consulta(caminhos):
    chamadas = []
    temporarios = []

    def runner(args, **opcoes):
        assert opcoes["timeout"] == agenda.TIMEOUT
        assert opcoes["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
        chamadas.append(args[1:])
        if args[1:] == ["/Query", "/TN", NOME, "/XML"]:
            return _tarefa_inexistente(args)
        if args[1] == "/Create":
            xml = Path(args[5])
            temporarios.append(xml)
            tarefa = ET.parse(xml)
            assert agenda.MARCADOR in tarefa.findtext("t:RegistrationInfo/t:Description", namespaces=NS)
            assert str(caminhos["script"]) in tarefa.findtext("t:Actions/t:Exec/t:Arguments", namespaces=NS)
            return _retorno(args)
        assert not temporarios[0].exists()
        return _retorno(args, saida=_estado_json())

    resultado, codigo = agenda.executar("instalar", aplicar=True, runner=runner, **caminhos)
    assert codigo == 0
    assert resultado["aplicado"] and resultado["existe"]
    assert resultado["intervalo_min"] == 5
    assert resultado["anterior"] == "inexistente"
    assert "arquivo_anterior" not in resultado
    assert not list(caminhos["pasta"].glob("agenda-anterior-*"))
    assert chamadas == [
        ["/Query", "/TN", NOME, "/XML"],
        ["/Create", "/TN", NOME, "/XML", str(temporarios[0])],
        ["-NoProfile", "-NonInteractive", "-Command", agenda._CONSULTA_ESTADO],
    ]
    assert not temporarios[0].parent.exists()


def test_instalacao_reporta_registro_se_consulta_falhar(caminhos):
    def runner(args, **_):
        if args[1:] == ["/Query", "/TN", NOME, "/XML"]:
            return _tarefa_inexistente(args)
        if args[1] == "-NoProfile":
            raise subprocess.TimeoutExpired(args, agenda.TIMEOUT)
        assert args[1] == "/Create"
        return _retorno(args)

    resumo, codigo = agenda.executar("instalar", aplicar=True, runner=runner, **caminhos)
    assert codigo == 2 and resumo["aplicado"] is True and "consultar o estado" in resumo["erro"]


@pytest.mark.parametrize("descricao", ["Tarefa externa", f"{agenda.MARCADOR}0"])
def test_instalacao_recusa_nome_ocupado(caminhos, descricao):
    def runner(args, **_):
        assert args[1:] == ["/Query", "/TN", NOME, "/XML"]
        return _retorno(args, saida=_consulta_xml(descricao))

    resumo, codigo = agenda.executar("instalar", aplicar=True, runner=runner, **caminhos)
    assert codigo == 1 and resumo["erro"] == "nome_ocupado" and not resumo["aplicado"]
    assert not list(caminhos["pasta"].glob("agenda-anterior-*"))


def test_instalacao_salva_xml_anterior_antes_de_atualizar(caminhos):
    anterior = _consulta_xml(f"Higiene anterior ({agenda.MARCADOR})")
    caminhos["pasta"] = caminhos["pasta"] / "dados"
    chamadas = []
    backups = []

    def runner(args, **_):
        chamadas.append(args[1:])
        if args[1:] == ["/Query", "/TN", NOME, "/XML"]:
            assert not caminhos["pasta"].exists()
            return _retorno(args, saida=anterior)
        if args[1] == "/Create":
            backups.extend(caminhos["pasta"].iterdir())
            backup, = backups
            assert backup.read_bytes() == anterior
            assert args[6:] == ["/F"]
            return _retorno(args)
        return _retorno(args, saida=_estado_json())

    resumo, codigo = agenda.executar("instalar", aplicar=True, runner=runner, **caminhos)
    assert codigo == 0 and resumo["anterior"] == "salvo" and resumo["aplicado"]
    assert [chamada[0] for chamada in chamadas] == ["/Query", "/Create", "-NoProfile"]
    assert resumo["arquivo_anterior"] == backups[0].name
    assert re.fullmatch(r"agenda-anterior-\d{8}-\d{6}\.xml", resumo["arquivo_anterior"])


def test_instalacao_aborta_se_backup_falhar(caminhos, monkeypatch):
    anterior = _consulta_xml(agenda.MARCADOR)

    def runner(args, **_):
        assert args[1:] == ["/Query", "/TN", NOME, "/XML"]
        return _retorno(args, saida=anterior)

    def falhar(arquivo, dados):
        assert arquivo.parent == caminhos["pasta"] and dados == anterior
        raise PermissionError(str(arquivo))

    monkeypatch.setattr(agenda, "atomic_write_bytes", falhar)
    resumo, codigo = agenda.executar("instalar", aplicar=True, runner=runner, **caminhos)
    assert codigo == 2 and not resumo["aplicado"] and "backup" in resumo["erro"]
    assert str(caminhos["pasta"]) not in resumo["erro"]
    assert "arquivo_anterior" not in resumo
    assert not list(caminhos["pasta"].glob("agenda-anterior-*"))


@pytest.mark.parametrize("intervalo", ["1", "60"])
def test_aceita_limites_do_intervalo(caminhos, intervalo):
    plano, codigo = agenda.executar("instalar", intervalo=intervalo, **caminhos)
    assert codigo == 0 and plano["intervalo_min"] == int(intervalo)


@pytest.mark.parametrize("intervalo", ["0", "61", "3.5", "cedo"])
def test_recusa_intervalo_invalido(caminhos, intervalo):
    resumo, codigo = agenda.executar("instalar", intervalo=intervalo, aplicar=True, **caminhos)
    assert codigo == 1 and "--intervalo-min" in resumo["erro"]


def test_recusa_python_de_console(caminhos):
    console = caminhos["pythonw"].with_name("python.exe")
    console.touch()
    caminhos["pythonw"] = console
    resumo, codigo = agenda.executar("instalar", aplicar=True, **caminhos)
    assert codigo == 1 and "pythonw.exe" in resumo["erro"]


@pytest.mark.parametrize(("chave", "caminho"), [("pasta", "higiene"), ("script", "lançar.pyw")])
def test_recusa_caminho_relativo(caminhos, chave, caminho):
    caminhos[chave] = Path(caminho)
    assert agenda.executar("instalar", aplicar=True, **caminhos)[1] == 1


def test_remover_simulado():
    def runner(*args, **kwargs):
        pytest.fail("A remoção simulada não deve consultar nem excluir a tarefa.")

    resumo, codigo = agenda.executar("remover", runner=runner)
    assert codigo == 0 and resumo["nome"] == NOME and not resumo["aplicado"]
    assert resumo["efeitos"]


@pytest.mark.parametrize(("descricao", "esperado"), [("Tarefa externa", 1), (agenda.MARCADOR, 0)])
def test_remover_so_exclui_tarefa_marcada(descricao, esperado):
    chamadas = []

    def runner(args, **_):
        chamadas.append(args[1:])
        return _retorno(args, saida=_consulta_xml(descricao) if args[1] == "/Query" else b"")

    resumo, codigo = agenda.executar("remover", aplicar=True, runner=runner)
    assert codigo == esperado
    assert chamadas[0] == ["/Query", "/TN", NOME, "/XML"]
    if esperado:
        assert resumo["erro"] == "nao_e_nossa" and not resumo["aplicado"]
        assert len(chamadas) == 1
    else:
        assert resumo["aplicado"] and not resumo["existe"]
        assert chamadas[1:] == [["/Delete", "/TN", NOME, "/F"]]


def test_estado_existente_independe_do_csv_localizado_e_omite_perfil():
    nome = "Higiene d'ação $teste"
    csv_localizado = (
        '\r\n"Nome do host","Nome da tarefa","Próxima execução","Status"\r\n'
        f'"MÁQUINA","\\{nome}","12/12/2026 12:00:00","Pronto",'
        '"Interativo","12/12/2026 11:55:00","0","DOMÍNIO\\conta"\r\n'
    ).encode("cp850")

    def runner(args, **opcoes):
        if args[1:] == ["/Query", "/TN", nome, "/FO", "CSV", "/V", "/NH"]:
            return _retorno(args, saida=csv_localizado)
        assert args[0].endswith("powershell.exe")
        assert args[1:4] == ["-NoProfile", "-NonInteractive", "-Command"]
        assert opcoes["env"]["LIA_HIGIENE_NOME_CONSULTA"] == nome
        assert nome not in args[-1]
        return _retorno(args, saida=b"\r\n" + _estado_json() + b"\r\n")

    assert agenda.executar("estado", nome=nome, runner=runner) == ({
        "operacao": "estado", "nome": nome, "existe": True, "estado": "Pronto",
        "proxima_execucao": "2026-12-12T12:00:00", "ultimo_resultado": 0,
    }, 0)


def test_estado_existente_sem_proxima_execucao():
    def runner(args, **_):
        return _retorno(args, saida=_estado_json(None, 267011))

    resumo, codigo = agenda.executar("estado", runner=runner)
    assert codigo == 0 and resumo["existe"]
    assert resumo["proxima_execucao"] is None and resumo["ultimo_resultado"] == 267011


@pytest.mark.parametrize(("retorno", "saida", "esperado"), [(3, b"", 0), (1, b"", 2), (0, b"{}", 2)])
def test_estado_distingue_ausencia_de_falha(retorno, saida, esperado):
    def runner(args, **_):
        return _retorno(args, retorno, saida=saida, erro=b"C:\\Users\\conta")

    resumo, codigo = agenda.executar("estado", runner=runner)
    assert codigo == esperado
    if esperado == 0:
        assert resumo["existe"] is False
        assert all(resumo[campo] is None for campo in ("estado", "proxima_execucao", "ultimo_resultado"))
    else:
        assert "existe" not in resumo and "conta" not in resumo["erro"]


@pytest.mark.parametrize("mensagem", [
    "ERROR: The system cannot find the file specified.",
    "ERRO: O sistema não pode encontrar o caminho especificado.",
])
def test_tarefa_ausente_tem_sucesso_sem_excluir(mensagem):
    def runner(args, **_):
        assert args[1] == "/Query"
        return _retorno(args, 1, erro=mensagem.encode("utf-8"))

    resumo, codigo = agenda.executar("remover", aplicar=True, runner=runner)
    assert codigo == 0 and resumo["existe"] is False
    assert resumo["aplicado"] is False


def test_falha_de_consulta_nao_causa_exclusao():
    def runner(args, **_):
        assert args[1] == "/Query"
        return _retorno(args, 1, erro=b"ERROR: Access denied to C:\\Users\\conta")

    resumo, codigo = agenda.executar("remover", aplicar=True, runner=runner)
    assert codigo == 2 and not resumo["aplicado"]
    assert "conta" not in json.dumps(resumo)


def test_xml_com_raiz_inesperada_nao_autoriza_exclusao():
    xml = _consulta_xml(agenda.MARCADOR).decode("utf-16").replace("Task", "Outro", 2)

    def runner(args, **_):
        assert args[1] == "/Query"
        return _retorno(args, saida=xml.encode("utf-16"))

    resumo, codigo = agenda.executar("remover", aplicar=True, runner=runner)
    assert codigo == 2 and not resumo["aplicado"]
    assert "XML inesperado" in resumo["erro"]


@pytest.mark.parametrize("opcoes", [
    ("--estado-agenda", "--aplicar"),
    ("--remover-agenda", "--limpar"),
    ("--remover-agenda", "--intervalo-min", "5"),
    ("--aplicar",),
])
def test_cli_recusa_opcoes_incompativeis(opcoes, capsys):
    assert cli.main(["higiene", "--json", *opcoes]) == 1
    assert json.loads(capsys.readouterr().out)["erro"]


@pytest.mark.parametrize("opcoes", [
    ("--instalar-agenda", "--estado-agenda"),
    ("--instalar-agenda", "--intervalo-min"),
    ("--remover-agenda", "--apli"),
])
def test_cli_recusa_uso_invalido_da_agenda(opcoes, capsys):
    assert cli.main(["higiene", *opcoes]) == 1
    assert capsys.readouterr().err


def test_lancador_roda_passe_sem_streams(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[2] / "scripts" / "higiene_run.pyw"
    monkeypatch.setattr(sys, "argv", [str(script), "--once", "--json", "--limpar",
                                    "--dir-higiene", str(tmp_path)])
    monkeypatch.setattr(higiene_windows, "coletar", lambda *_: higiene.Snapshot(1000))
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", None)
        patch.setattr(sys, "stderr", None)
        with pytest.raises(SystemExit) as saida:
            runpy.run_path(str(script), run_name="__main__")
    assert saida.value.code == 0
    assert json.loads((tmp_path / "logs/higiene.log").read_text(encoding="utf-8"))["estado"] == "ok"


def test_conclusao_com_limpeza_roda_passe_apos_atualizar_registro(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(higiene_windows, "ler_criacao", lambda _: 1000)
    base = ["higiene", "--json", "--dir-higiene", str(tmp_path)]
    assert cli.main([*base, "--registrar", "--id", "worker", "--dono", "alethe",
                     "--raiz-pid", "100", "--autorizar-limpeza"]) == 0
    capsys.readouterr()

    def coletar(registros, *_):
        registro, = registros
        assert registro.estado == "concluida"
        instante = registro.concluida_em + 200
        processo = higiene.Processo(100, 90, "worker.exe", 1000, 0, 1024 ** 2)
        return higiene.Snapshot(instante, {100: processo})

    monkeypatch.setattr(higiene_windows, "coletar", coletar)
    monkeypatch.setattr(higiene_windows, "terminar", lambda *_: "encerrado")
    assert cli.main([*base, "--concluir", "worker", "--limpar"]) == 0
    resumo = json.loads(capsys.readouterr().out)
    assert resumo["recuperado"]["processos"] == 1
