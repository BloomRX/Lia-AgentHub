"""Agenda local de higiene no Agendador de Tarefas do Windows."""
from __future__ import annotations

import csv
import ctypes
import getpass
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

from .atomic import atomic_write_bytes, dir_lock
from .higiene_windows import _sistema

NOME_PADRAO = "Lia-AgentHub-Higiene"
INTERVALO_PADRAO = 5
MARCADOR = "lia-agenthub-higiene:v1"
NAMESPACE = "http://schemas.microsoft.com/windows/2004/02/mit/task"
TIMEOUT = 15


class FalhaAgenda(RuntimeError):
    """Falha de consulta ou alteração, sem saída bruta do Agendador."""


def _usuario_atual():
    if os.name != "nt":
        return getpass.getuser()
    # NameSamCompatible identifica a conta do token como DOMÍNIO\usuário.
    from ctypes import wintypes

    tamanho = wintypes.ULONG(512)
    usuario = ctypes.create_unicode_buffer(tamanho.value)
    obter = ctypes.WinDLL("secur32", use_last_error=True).GetUserNameExW
    obter.argtypes = (ctypes.c_int, wintypes.LPWSTR, ctypes.POINTER(wintypes.ULONG))
    obter.restype = ctypes.c_ubyte
    if not obter(2, usuario, ctypes.byref(tamanho)):
        raise ValueError("Não foi possível identificar a conta do usuário atual.")
    return usuario.value


def _caminho(caminho, opcao):
    try:
        existe = caminho.is_file()
    except OSError:
        existe = False
    if not caminho.is_absolute() or not existe:
        raise ValueError(f"{opcao} exige um arquivo existente com caminho absoluto.")
    return Path(os.path.normpath(caminho))


def _plano(nome, intervalo, pythonw, script, pasta):
    try:
        minutos = int(intervalo) if intervalo is not None else INTERVALO_PADRAO
    except (TypeError, ValueError):
        minutos = 0
    if not 1 <= minutos <= 60:
        raise ValueError("--intervalo-min exige um inteiro de 1 a 60.")
    if pythonw is None:
        pythonw = Path(sys._base_executable).with_name("pythonw.exe")
    if pythonw.name.lower() != "pythonw.exe":
        raise ValueError("--pythonw exige pythonw.exe.")
    pythonw = _caminho(pythonw, "--pythonw")
    if script is None:
        script = Path(__file__).resolve().parents[3] / "scripts" / "higiene_run.pyw"
    script = _caminho(script, "--script")

    # Os caminhos são absolutos e ficam entre aspas, inclusive sem espaços.
    # O backslash final de uma raiz precisa ser dobrado antes da aspa final.
    diretorio = str(pasta)
    if diretorio.endswith("\\"):
        diretorio += "\\"
    argumentos = f'"{script}" --once --json --limpar --dir-higiene "{diretorio}"'

    tarefa = ET.Element("Task", {"version": "1.2", "xmlns": NAMESPACE})
    registro = ET.SubElement(tarefa, "RegistrationInfo")
    ET.SubElement(registro, "Description").text = f"Higiene operacional do Lia Agent Hub ({MARCADOR})"
    gatilho = ET.SubElement(ET.SubElement(tarefa, "Triggers"), "TimeTrigger")
    repeticao = ET.SubElement(gatilho, "Repetition")
    ET.SubElement(repeticao, "Interval").text = f"PT{minutos}M"
    inicio = datetime.now() + timedelta(minutes=minutos)
    ET.SubElement(gatilho, "StartBoundary").text = inicio.isoformat(timespec="seconds")
    ET.SubElement(gatilho, "Enabled").text = "true"
    principal = ET.SubElement(ET.SubElement(tarefa, "Principals"), "Principal", id="Usuario")
    ET.SubElement(principal, "UserId").text = _usuario_atual()
    ET.SubElement(principal, "LogonType").text = "InteractiveToken"
    ET.SubElement(principal, "RunLevel").text = "LeastPrivilege"
    config = ET.SubElement(tarefa, "Settings")
    for chave, valor in (
        ("MultipleInstancesPolicy", "IgnoreNew"),
        ("DisallowStartIfOnBatteries", "false"),
        ("StopIfGoingOnBatteries", "false"),
        ("StartWhenAvailable", "true"),
        ("Hidden", "true"),
        ("ExecutionTimeLimit", "PT2M"),
    ):
        ET.SubElement(config, chave).text = valor
    acao = ET.SubElement(ET.SubElement(tarefa, "Actions", Context="Usuario"), "Exec")
    ET.SubElement(acao, "Command").text = str(pythonw)
    ET.SubElement(acao, "Arguments").text = argumentos
    ET.indent(tarefa)
    return {
        "nome": nome,
        "comando": f'"{pythonw}" {argumentos}',
        "xml": ET.tostring(tarefa, encoding="utf-16", xml_declaration=True).decode("utf-16"),
        "intervalo_min": minutos,
        "efeitos": [
            "Consulta o XML da tarefa de mesmo nome e recusa a instalação se faltar o marcador de higiene.",
            "Salva o XML anterior no diretório de higiene antes de substituir uma tarefa marcada.",
            "Registra ou atualiza uma tarefa para a conta atual.",
            "Consulta o estado da tarefa após o registro.",
            "Executa um passe de higiene com limpeza elegível na sessão interativa.",
        ],
        "aplicado": False,
    }


def _schtasks(*args, runner):
    if runner is None and os.name != "nt":
        raise FalhaAgenda("O Agendador de Tarefas requer Windows.")
    rodar = subprocess.run if runner is None else runner
    try:
        return rodar(
            [_sistema("schtasks.exe"), *args], capture_output=True,
            stdin=subprocess.DEVNULL, timeout=TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        raise FalhaAgenda(f"Não foi possível executar schtasks {args[0]}.") from None


def _decodificar(saida):
    if saida.startswith((b"\xff\xfe", b"\xfe\xff")):
        return saida.decode("utf-16", errors="replace")
    fallback = "oem" if os.name == "nt" else "utf-8"
    try:
        return saida.decode("utf-8-sig")
    except UnicodeDecodeError:
        return saida.decode(fallback, errors="replace")


def _nao_encontrada(resultado):
    # schtasks devolve 1 tanto para ausência quanto para falhas de consulta.
    mensagens = ["The system cannot find the file specified",
                 "The system cannot find the path specified",
                 "O sistema não pode encontrar o arquivo especificado",
                 "O sistema não pode encontrar o caminho especificado"]
    if os.name == "nt":
        mensagens.extend(ctypes.FormatError(codigo).strip().rstrip(".") for codigo in (2, 3))
    erro = _decodificar(resultado.stderr).casefold()
    return resultado.returncode == 1 and any(m and m.casefold() in erro for m in mensagens)


def _consultar(nome, formato, *, runner):
    resultado = _schtasks("/Query", "/TN", nome, *formato, runner=runner)
    if resultado.returncode == 0:
        return resultado.stdout
    if _nao_encontrada(resultado):
        return None
    raise FalhaAgenda(f"Falha em schtasks /Query (código {resultado.returncode}).")


def _estado(nome, *, runner):
    saida = _consultar(nome, ("/FO", "CSV", "/V", "/NH"), runner=runner)
    estado = dict(existe=saida is not None, estado=None, proxima_execucao=None, ultimo_resultado=None)
    if saida is None:
        return estado
    # As posições do formato CSV são fixas. Os cabeçalhos, estados e datas
    # são localizados pelo Windows. Não repassar as colunas de conta e ação.
    try:
        linha, = (row for row in csv.reader(_decodificar(saida).splitlines(), strict=True) if row)
        if len(linha) < 7 or linha[1].casefold() != ("\\" + nome).casefold():
            raise ValueError
    except (csv.Error, ValueError):
        raise FalhaAgenda("Resposta inesperada de schtasks /Query.") from None
    ultimo = linha[6].strip()
    if re.fullmatch(r"-?[0-9]+|0x[0-9a-fA-F]+", ultimo):
        estado["ultimo_resultado"] = int(ultimo, 16 if ultimo.startswith("0x") else 10)
    estado.update(estado=linha[3], proxima_execucao=linha[2])
    return estado


def _descricao_tarefa(xml):
    try:
        tarefa = ET.fromstring(_decodificar(xml))
    except ET.ParseError:
        raise FalhaAgenda("XML inválido em schtasks /Query.") from None
    if tarefa.tag != f"{{{NAMESPACE}}}Task":
        raise FalhaAgenda("XML inesperado em schtasks /Query.")
    return tarefa.findtext("t:RegistrationInfo/t:Description", "", {"t": NAMESPACE})


def _salvar_anterior(pasta, xml):
    backup = pasta / f"agenda-anterior-{datetime.now():%Y%m%d-%H%M%S}.xml"
    try:
        with dir_lock(backup.with_suffix(".lock")) as adquirido:
            if not adquirido or os.path.lexists(backup):
                raise FalhaAgenda("Já existe um backup para este horário. Tente novamente.")
            atomic_write_bytes(backup, xml)
    except OSError:
        raise FalhaAgenda("Falha ao gravar o backup do XML anterior.") from None
    return backup.name


def executar(operacao, *, nome=None, aplicar=False, intervalo=None, pythonw=None,
             script=None, pasta=None, runner=None):
    """Retorna (resposta, código). O runner pode ser injetado nos testes."""
    nome = NOME_PADRAO if nome is None else nome
    resposta = {"operacao": operacao, "nome": nome}
    if operacao != "estado":
        resposta["aplicado"] = False
    try:
        if (not nome.strip() or len(nome) > 238 or nome != nome.strip()
                or nome in {".", ".."} or re.search(r'[\\/:"<>|?*\x00-\x1f]', nome)):
            raise ValueError("--nome exige um nome de tarefa na raiz do Agendador.")
        if operacao == "estado":
            resposta.update(_estado(nome, runner=runner))
        elif operacao == "instalar":
            if not pasta.is_absolute() or (pasta.exists() and not pasta.is_dir()):
                raise ValueError("--dir-higiene exige um caminho absoluto de diretório.")
            pasta = Path(os.path.normpath(pasta))
            resposta.update(_plano(nome, intervalo, pythonw, script, pasta))
            if aplicar:
                anterior = _consultar(nome, ("/XML",), runner=runner)
                opcoes_criacao = ()
                if anterior is None:
                    resposta["anterior"] = "inexistente"
                else:
                    descricao = _descricao_tarefa(anterior)
                    if not re.search(rf"(?<![\w:-]){re.escape(MARCADOR)}(?![\w:-])", descricao):
                        return resposta | {"erro": "nome_ocupado"}, 1
                    arquivo = _salvar_anterior(pasta, anterior)
                    resposta.update(anterior="salvo", arquivo_anterior=arquivo)
                    opcoes_criacao = ("/F",)
                with tempfile.TemporaryDirectory(prefix="lia-higiene-agenda-") as temporario:
                    xml = Path(temporario) / "tarefa.xml"
                    xml.write_text(resposta["xml"], encoding="utf-16", newline="\n")
                    retorno = _schtasks(
                        "/Create", "/TN", nome, "/XML", str(xml), *opcoes_criacao, runner=runner,
                    )
                    if retorno.returncode:
                        raise FalhaAgenda(f"Falha em schtasks /Create (código {retorno.returncode}).")
                    resposta["aplicado"] = True
                resposta.update(_estado(nome, runner=runner))
                if not resposta["existe"]:
                    raise FalhaAgenda("A tarefa recém-registrada não foi encontrada na consulta.")
        else:
            resposta["efeitos"] = ["Remove do Agendador a tarefa que contém o marcador de higiene."]
            if aplicar:
                xml = _consultar(nome, ("/XML",), runner=runner)
                resposta["existe"] = xml is not None
                if xml is None:
                    return resposta, 0
                if MARCADOR not in _descricao_tarefa(xml):
                    resposta["erro"] = "nao_e_nossa"
                    return resposta, 1
                retorno = _schtasks("/Delete", "/TN", nome, "/F", runner=runner)
                if retorno.returncode:
                    raise FalhaAgenda(f"Falha em schtasks /Delete (código {retorno.returncode}).")
                resposta.update(aplicado=True, existe=False)
        return resposta, 0
    except ValueError as erro:
        return resposta | {"erro": str(erro)}, 1
    except (OSError, FalhaAgenda) as erro:
        mensagem = str(erro) if isinstance(erro, FalhaAgenda) else "Falha ao preparar o XML temporário."
        return resposta | {"erro": mensagem}, 2
