from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from dataclasses import asdict

import pytest

from lia_agenthub.__main__ import main
from lia_agenthub.adapters import platform_check
from lia_agenthub.adapters.platform_check import (
    classify_probe_failure,
    probe_agent_smoke,
    probe_consoles,
    probe_env_presence,
    probe_local_ports,
)


@pytest.mark.parametrize(("output", "code", "label"), [
    ("Invalid API Key", "authentication", "Autenticação rejeitada"),
    ("payment required", "quota", "Cota ou crédito insuficiente ou limite de cobrança"),
    ("429", "rate_limit", "Limite de requisições do provedor"),
    ("ECONNREFUSED", "connection_refused", "Endpoint recusou ou não aceitou conexão"),
    ("EAI_AGAIN", "dns", "Falha de resolução DNS"),
    ("model example not found", "model_unavailable", "Modelo ou rota não encontrado ou indisponível"),
    ("subagent unavailable", "subagent_unavailable",
     "Subagente não reconhecido ou indisponível no modelo ou roteador"),
    ("tool use is not supported", "tool_protocol",
     "Modelo ou roteador pode não suportar o protocolo de ferramentas"),
    ("unknown option", "cli_argument", "Argumento ou ferramenta CLI não reconhecido"),
    ("503", "provider_error", "Erro temporário no gateway ou provedor"),
    ("404 first in the text, followed by 401", "authentication", "Autenticação rejeitada"),
    ("", "empty_output", "Processo não retornou diagnóstico textual"),
    (" \r\n\t", "empty_output", "Processo não retornou diagnóstico textual"),
    ("synthetic private output", "unclassified", "Erro não classificado"),
])
def test_classify_probe_failure(output, code, label):
    assert classify_probe_failure(output) == (code, label)


@pytest.fixture
def local_ports():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener, \
            socket.socket(socket.AF_INET, socket.SOCK_STREAM) as closed:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        closed.bind(("127.0.0.1", 0))
        yield listener.getsockname()[1], closed.getsockname()[1]


def test_probe_local_ports(local_ports):
    opened, closed = local_ports
    assert probe_local_ports(local_ports) == {opened: True, closed: False}


def test_probe_env_presence_uses_only_keys(monkeypatch):
    class KeysOnly(dict):
        def __getitem__(self, key):
            raise AssertionError("O valor da variável foi lido")

    monkeypatch.setattr("lia_agenthub.adapters.platform_check.os.environ",
                        KeysOnly(M3_PROBE_PRESENT="synthetic-secret"))
    names = ["M3_PROBE_PRESENT", "M3_PROBE_ABSENT"]
    if os.name == "nt":
        names[0] = names[0].lower()
    assert probe_env_presence(names) == {names[0]: True, names[1]: False}


@pytest.fixture
def console_snapshot(monkeypatch):
    processes = [platform_check._WindowsProcess(*entry) for entry in (
        (4, 0, "svchost.exe"),
        (8, 4, "openconsole.exe"),
        (12, 4, "openconsole.exe"),
        (16, 4, "openconsole.exe"),
        (20, 100, "conhost.exe"),  # Pai que saiu.
        (24, 40, "conhost.exe"),   # PID do pai foi reutilizado.
        (28, 100, "conhost.exe"),  # Pai que saiu, cliente vivo.
        (32, 4, "conhost.exe"),    # Pai presente, sem acesso ao horário de criação.
        (36, 16, "child.exe"),
        (40, 4, "client.exe"),
        (44, 4, "client.exe"),
        (48, 8, "old-child.exe"),  # A entrada de PID 8 é mais recente que este filho.
    )]
    creation_times = {8: 12, 24: 10, 40: 15, 48: 11}
    monkeypatch.setattr(platform_check.sys, "platform", "win32")
    monkeypatch.setattr(platform_check, "_windows_console_snapshot",
                        lambda: (processes, creation_times, {12, 28}, 12))
    monkeypatch.setattr(platform_check, "_windows_dcomlaunch_pid", lambda: 4)
    monkeypatch.setattr(platform_check, "_windows_free_ram_gb", lambda: 8.5)


def test_probe_consoles_counts_snapshot(console_snapshot):
    assert asdict(probe_consoles()) == {
        "available": True, "processes": 12, "openconsole": 3, "openconsole_dcom": 3,
        "openconsole_sem_cliente": 1, "conhost": 4, "conhost_orfao": 2,
        "processos_consultados": 12, "processos_sem_consulta": 0, "suspeitos": 3,
        "ram_livre_gb": 8.5, "limite": 20, "acima_do_limite": False, "reason": "",
    }


def test_probe_consoles_non_windows(monkeypatch, capsys):
    monkeypatch.setattr(platform_check.sys, "platform", "linux")
    assert main(["diagnostico", "--consoles", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)["consoles"]
    assert result["available"] is False
    assert "Windows" in result["reason"]


@pytest.mark.parametrize(("limit_args", "limit", "status"), [
    ([], 20, 0), (["--limite-consoles", "3"], 3, 0), (["--limite-consoles", "2"], 2, 1),
])
@pytest.mark.parametrize("json_mode", [True, False])
def test_diagnostico_console_limit(console_snapshot, monkeypatch, capsys, limit_args, limit,
                                  status, json_mode):
    monkeypatch.setattr(platform_check, "_windows_dcomlaunch_pid", lambda: None)
    args = ["diagnostico", "--consoles", *limit_args]
    if json_mode:
        args.append("--json")
    assert main(args) == status
    output = capsys.readouterr()
    assert not output.err
    if json_mode:
        assert json.loads(output.out) == {"consoles": {
            "available": True, "processes": 12, "openconsole": 3, "openconsole_dcom": None,
            "openconsole_sem_cliente": 1, "conhost": 4, "conhost_orfao": 2,
            "processos_consultados": 12, "processos_sem_consulta": 0, "suspeitos": 3,
            "ram_livre_gb": 8.5, "limite": limit, "acima_do_limite": bool(status),
        }}
    else:
        assert len(output.out.splitlines()) == 1
        assert f"limite {limit} (excedido {'sim' if status else 'não'})" in output.out


@pytest.mark.parametrize(("limit", "expected_status", "above_limit"), [(2, 2, None), (3, 0, False)])
def test_diagnostico_console_incomplete_coverage(console_snapshot, monkeypatch, capsys,
                                                  limit, expected_status, above_limit):
    processes, creation_times, clients, _ = platform_check._windows_console_snapshot()
    monkeypatch.setattr(platform_check, "_windows_console_snapshot",
                        lambda: (processes, creation_times, clients, 11))
    assert main(["diagnostico", "--consoles", "--limite-consoles", str(limit), "--json"]) == expected_status
    result = json.loads(capsys.readouterr().out)["consoles"]
    assert result["processos_consultados"] == 11
    assert result["processos_sem_consulta"] == 1
    assert result["openconsole_sem_cliente"] is None
    assert result["conhost_orfao"] is None
    assert result["suspeitos"] == 3
    assert result["acima_do_limite"] is above_limit


@pytest.mark.parametrize("value", ["-1", "abc"])
def test_diagnostico_console_rejects_invalid_limit(monkeypatch, capsys, value):
    def unexpected_probe(*args):
        pytest.fail("A sonda foi executada com um limite inv\u00e1lido")

    monkeypatch.setattr(platform_check, "probe_consoles", unexpected_probe)
    with pytest.raises(SystemExit) as exc:
        main(["diagnostico", "--consoles", "--limite-consoles", value])
    assert exc.value.code == 2
    assert "inteiro" in capsys.readouterr().err


@pytest.fixture
def fake_agent(tmp_path):
    script = tmp_path / "fake agent.py"
    script.write_text(
        "import sys\n"
        "print('synthetic-private-stdout')\n"
        "print(sys.argv[2], file=sys.stderr)\n"
        "raise SystemExit(int(sys.argv[1]))\n",
        encoding="utf-8",
    )
    return str(script)


@pytest.mark.parametrize(("exit_code", "output", "category"), [
    (0, "401 private text", "success"),
    (7, "404 private text", "model_unavailable"),
])
def test_probe_agent_smoke_reports_only_summary(fake_agent, exit_code, output, category):
    result = probe_agent_smoke(sys.executable, [fake_agent, str(exit_code), output])
    assert result.exit_code == exit_code
    assert not result.timed_out
    assert result.duration_ms > 0
    assert result.category == category
    assert "private" not in json.dumps(asdict(result))


def test_probe_agent_smoke_kills_timed_out_process(tmp_path, monkeypatch):
    script = tmp_path / "sleep.py"
    script.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    launched = []
    original_popen = subprocess.Popen

    def track_popen(*args, **kwargs):
        process = original_popen(*args, **kwargs)
        launched.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", track_popen)
    result = probe_agent_smoke(sys.executable, [str(script)], timeout_seconds=0.3)
    assert result.timed_out and result.category == "timeout"
    assert result.exit_code is None
    assert result.duration_ms >= 300
    assert launched[0].poll() is not None


@pytest.mark.skipif(os.name != "nt", reason="Scripts cmd.exe requerem Windows")
def test_probe_agent_smoke_kills_child_of_timed_out_cmd(tmp_path):
    import _winapi

    pid_file = tmp_path / "child.pid"
    child = tmp_path / "child.py"
    child.write_text(
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "Path(sys.argv[1]).write_text(str(os.getpid()), encoding='ascii')\n"
        "time.sleep(60)\n",
        encoding="ascii",
    )
    wrapper = tmp_path / "fake agent.cmd"
    wrapper.write_text('@"%~1" "%~2" "%~3"\n', encoding="ascii")

    result = probe_agent_smoke(str(wrapper), [sys.executable, str(child), str(pid_file)],
                               timeout_seconds=3)
    pid = int(pid_file.read_text(encoding="ascii"))
    process_terminate = 0x0001  # Direito PROCESS_TERMINATE para limpar o filho em caso de regressão.
    try:
        handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE | process_terminate, False, pid)
    except OSError as exc:
        assert exc.winerror == 87  # ERROR_INVALID_PARAMETER: PID inexistente.
    else:
        try:
            wait_result = _winapi.WaitForSingleObject(handle, 1000)
            if wait_result == _winapi.WAIT_TIMEOUT:
                _winapi.TerminateProcess(handle, 1)
                _winapi.WaitForSingleObject(handle, 1000)
            assert wait_result == _winapi.WAIT_OBJECT_0, f"Filho {pid} continuou ativo"
        finally:
            _winapi.CloseHandle(handle)
    assert result.timed_out and result.category == "timeout"


def test_probe_agent_smoke_reports_failure_to_launch(tmp_path):
    result = probe_agent_smoke(str(tmp_path / "missing-synthetic-executable.exe"), [])
    assert result.category == "launch_error"
    assert result.exit_code is None and not result.timed_out


@pytest.mark.skipif(os.name != "nt", reason="Scripts cmd.exe requerem Windows")
@pytest.mark.parametrize("extension", [".cmd", ".bat"])
def test_probe_agent_smoke_batch(tmp_path, extension):
    script = tmp_path / ("fake agent" + extension)
    script.write_text('@echo off\nif "%~1"=="two words" echo provider error 1>&2\nexit /b 19\n',
                      encoding="ascii")
    result = probe_agent_smoke(str(script), ["two words"])
    assert result.exit_code == 19
    assert result.category == "provider_error"
    assert probe_agent_smoke(str(script), ['unmatched"']).category == "invalid_arguments"


@pytest.mark.parametrize("json_mode", [True, False])
def test_diagnostico_probes(local_ports, monkeypatch, json_mode):
    opened, closed = local_ports
    monkeypatch.setenv("M3_PROBE_PRESENT", "synthetic-env-secret")
    monkeypatch.delenv("M3_PROBE_ABSENT", raising=False)
    command = [sys.executable, "-m", "lia_agenthub", "diagnostico", "--ports", f"{opened},{closed}",
               "--env", "M3_PROBE_PRESENT", "--env", "M3_PROBE_ABSENT"]
    if json_mode:
        command.append("--json")
    result = subprocess.run(command, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0 and not result.stderr
    if json_mode:
        assert json.loads(result.stdout) == {
            "ports": {str(opened): True, str(closed): False},
            "env": {"M3_PROBE_PRESENT": True, "M3_PROBE_ABSENT": False},
        }
    else:
        assert result.stdout.splitlines() == [
            f"TCP 127.0.0.1:{opened} aberta", f"TCP 127.0.0.1:{closed} fechada",
            "M3_PROBE_PRESENT presente", "M3_PROBE_ABSENT ausente",
        ]
    assert "synthetic-env-secret" not in result.stdout


def test_diagnostico_smoke_forwards_arguments_after_separator(fake_agent):
    result = subprocess.run(
        [sys.executable, "-m", "lia_agenthub", "diagnostico", "--json",
         "--agent-smoke", sys.executable, "--", fake_agent, "7", "--env 401 private argument"],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0 and not result.stderr
    report = json.loads(result.stdout)["agent_smoke"]
    assert report["category"] == "authentication" and report["exit_code"] == 7
    assert "private" not in result.stdout
