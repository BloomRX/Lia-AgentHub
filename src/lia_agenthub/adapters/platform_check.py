"""Detecção de plataforma e WebView2. NUNCA baixa nem instala nada.

WebView2 vem no Windows 11; no Windows 10 "na maioria" das máquinas elegíveis,
mas NÃO em instalações limpas antigas, LTSC, Server ou máquinas gerenciadas.
Por isso: detectar, avisar, e cair para o navegador do sistema.
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

# Chaves do registro onde o runtime Evergreen se registra (por-máquina e por-usuário).
WV2_REGISTRY_KEYS = (
    r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
    r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
)

MIN_WINDOWS = (10, 0, 0)


@dataclass(frozen=True)
class WebView2Status:
    available: bool
    version: str = ""
    reason: str = ""
    how_to_fix: str = ""

    def as_dict(self) -> dict:
        return {"available": self.available, "version": self.version,
                "reason": self.reason, "howToFix": self.how_to_fix}


def _read_registry_pv(key: str) -> str:
    """Lê o valor `pv` por winreg. Retorna "" se não existir/sem acesso."""
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return ""
    for raiz in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(raiz, key) as k:
                valor, _ = winreg.QueryValueEx(k, "pv")
                if valor and valor != "0.0.0.0":
                    return str(valor)
        except OSError:
            continue
    return ""


def detect_webview2() -> WebView2Status:
    """Detecta o runtime WebView2 sem instalar nada."""
    if sys.platform != "win32":
        return WebView2Status(
            False, reason="WebView2 só existe no Windows.",
            how_to_fix="No Linux/macOS o Hub abre no navegador padrão. "
                       "Para janela nativa, instale o pywebview com GTK/Qt.")

    versao = platform.version()
    try:
        if tuple(int(x) for x in versao.split(".")[:3]) < MIN_WINDOWS:
            return WebView2Status(
                False, reason=f"Windows {versao} é anterior ao mínimo (10.0.0).",
                how_to_fix="Atualize o Windows. O Hub funciona no navegador.")
    except ValueError:
        pass

    for chave in WV2_REGISTRY_KEYS:
        pv = _read_registry_pv(chave)
        if pv:
            return WebView2Status(True, version=pv)

    # Fallback: pastas de instalação conhecidas do Edge/EdgeWebView.
    for raiz in (r"C:\Program Files (x86)\Microsoft\EdgeWebView\Application",
                 r"C:\Program Files\Microsoft\EdgeWebView\Application"):
        try:
            from pathlib import Path
            base = Path(raiz)
            if base.is_dir():
                versoes = sorted((d.name for d in base.iterdir() if d.is_dir()),
                                 reverse=True)
                if versoes:
                    return WebView2Status(True, version=versoes[0])
        except OSError:
            continue

    return WebView2Status(
        False,
        reason="O runtime WebView2 não foi encontrado nesta máquina.",
        how_to_fix=(
            "O Hub vai abrir no seu navegador padrão — funciona igual. "
            "Para a janela nativa, instale o 'Evergreen WebView2 Runtime' "
            "da Microsoft (procure por 'WebView2 Runtime download'). "
            "O Hub NÃO baixa nem instala isso por você."))


def system_info() -> dict:
    """Resumo honesto do ambiente. Sem telemetria: nada sai da máquina."""
    from .paths_resolver import is_frozen
    wv2 = detect_webview2()
    return {
        "platform": platform.platform(),
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
        "frozen": is_frozen(),
        "webview2": wv2.as_dict(),
        "browser_fallback": True,
        "webview2_network": {
            "envVar": ENV_BROWSER_ARGS,
            # `controle_ativo()` verifica se os NOSSOS argumentos estão na
            # variável. Um `bool(os.environ.get(...))` responderia "ativo"
            # para qualquer valor — inclusive um `--remote-debugging-port`
            # deixado por depuração, que é o oposto de controle.
            "active": controle_ativo(),
            "scope": "runtime do navegador (WebView2), não a rede do app",
            "notAFirewall": True,
        },
        "notes": (
            "O Hub não envia dados para fora. Sem conta, sem telemetria, "
            "sem atualização automática. O controle de rede do WebView2 reduz "
            "o tráfego do runtime do navegador; não substitui medição em "
            "Windows nem funciona como firewall."
        ),
    }


def has_browser() -> bool:
    """Há um navegador utilizável para o fallback?"""
    import webbrowser
    try:
        return webbrowser.get() is not None
    except webbrowser.Error:
        for nome in ("xdg-open", "open", "start"):
            if shutil.which(nome):
                return True
        return False


def explain_launch(use_browser: bool) -> str:
    """Mensagem única e clara sobre COMO a janela vai abrir."""
    if use_browser:
        return ("Abrindo no seu navegador padrão. A interface é a mesma; "
                "o Hub roda localmente na sua máquina.")
    wv2 = detect_webview2()
    if wv2.available:
        return f"Janela integrada (WebView2 {wv2.version})."
    return wv2.how_to_fix


def probe_local_ports(ports: Iterable[int]) -> dict[int, bool]:
    """Verifica se cada porta aceita uma conexão TCP em 127.0.0.1."""
    results = {}
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
            client.settimeout(0.2)
            results[port] = client.connect_ex(("127.0.0.1", port)) == 0
    return results


def probe_env_presence(names: Iterable[str]) -> dict[str, bool]:
    """Consulta apenas as chaves do ambiente do processo."""
    keys = set(os.environ)
    if os.name == "nt":
        return {name: name.upper() in keys for name in names}
    return {name: name in keys for name in names}


# A ordem segue Classify-ProbeFailure do experimento AgentToLia.
_PROBE_FAILURE_RULES = (
    ("401|unauthorized|authentication|invalid api key",
     "authentication", "Autenticação rejeitada"),
    ("402|insufficient credits|quota exceeded|billing|payment required",
     "quota", "Cota ou crédito insuficiente ou limite de cobrança"),
    ("429|rate.?limit|too many requests",
     "rate_limit", "Limite de requisições do provedor"),
    ("ECONNREFUSED|connection refused|connectex|failed to connect|could not connect",
     "connection_refused", "Endpoint recusou ou não aceitou conexão"),
    ("ENOTFOUND|EAI_AGAIN|name resolution|DNS",
     "dns", "Falha de resolução DNS"),
    ("404|model.{0,30}(not found|unavailable)|unknown model|no available channel",
     "model_unavailable", "Modelo ou rota não encontrado ou indisponível"),
    ("agent.{0,30}(not found|unknown|disabled|not available)|subagent.{0,30}(not found|unavailable)",
     "subagent_unavailable", "Subagente não reconhecido ou indisponível no modelo ou roteador"),
    ("400|bad request|invalid request|unsupported.*tool|tool.?use.{0,30}(not supported|unsupported)",
     "tool_protocol", "Modelo ou roteador pode não suportar o protocolo de ferramentas"),
    ("unknown option|unrecognized option|invalid option|unknown argument|invalid tool|tools.{0,30}(invalid|unknown)",
     "cli_argument", "Argumento ou ferramenta CLI não reconhecido"),
    ("502|503|504|upstream|provider error|server error",
     "provider_error", "Erro temporário no gateway ou provedor"),
)


def classify_probe_failure(output: str) -> tuple[str, str]:
    """Retorna somente o código e o rótulo da primeira categoria aplicável."""
    for pattern, code, label in _PROBE_FAILURE_RULES:
        if re.search(pattern, output, re.IGNORECASE):
            return code, label
    if not output.strip():
        return "empty_output", "Processo não retornou diagnóstico textual"
    return "unclassified", "Erro não classificado"


@dataclass(frozen=True)
class AgentSmokeResult:
    exit_code: int | None
    timed_out: bool
    duration_ms: float
    category: str
    label: str


def _agent_smoke_command(executable: str, arguments: Sequence[str]) -> str | list[str]:
    command = [executable, *arguments]
    if os.name != "nt":
        return command
    extension = os.path.splitext(executable)[1].lower()
    if extension == ".ps1":
        return ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
                "-File", *command]
    if extension in (".cmd", ".bat"):
        # cmd.exe expande % mesmo entre aspas e não usa o escape de aspas do CRT.
        if any(re.search('["%\r\n\0]', arg) for arg in command):
            raise ValueError("Argumento incompatível com cmd.exe")
        comspec = os.environ.get("ComSpec") or "cmd.exe"
        quoted = " ".join(f'"{arg}"' for arg in command)
        return f'{subprocess.list2cmdline([comspec])} /d /v:off /s /c "{quoted}"'
    return command


@dataclass(frozen=True)
class ConsoleProbeResult:
    available: bool
    processes: int | None = None
    openconsole: int | None = None
    openconsole_dcom: int | None = None
    openconsole_sem_cliente: int | None = None
    conhost: int | None = None
    conhost_orfao: int | None = None
    processos_consultados: int | None = None
    processos_sem_consulta: int | None = None
    suspeitos: int | None = None
    ram_livre_gb: float | None = None
    limite: int = 20
    acima_do_limite: bool | None = None
    reason: str = ""


@dataclass(frozen=True)
class _WindowsProcess:
    pid: int
    parent_pid: int
    name: str


_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _windows_process_snapshot(kernel) -> list[_WindowsProcess]:
    import _winapi
    from ctypes import (POINTER, Structure, WinError, byref, c_size_t, c_void_p,
                        get_last_error, sizeof)
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LONG, MAX_PATH, WCHAR

    class ProcessEntry(Structure):
        _fields_ = [("dwSize", DWORD), ("cntUsage", DWORD), ("th32ProcessID", DWORD),
                    ("th32DefaultHeapID", c_size_t), ("th32ModuleID", DWORD),
                    ("cntThreads", DWORD), ("th32ParentProcessID", DWORD),
                    ("pcPriClassBase", LONG), ("dwFlags", DWORD), ("szExeFile", WCHAR * MAX_PATH)]

    snapshot_processes = kernel.CreateToolhelp32Snapshot
    snapshot_processes.argtypes = (DWORD, DWORD)
    snapshot_processes.restype = HANDLE
    first, next_entry = kernel.Process32FirstW, kernel.Process32NextW
    for read_entry in (first, next_entry):
        read_entry.argtypes = (HANDLE, POINTER(ProcessEntry))
        read_entry.restype = BOOL

    snapshot = snapshot_processes(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if snapshot == c_void_p(-1).value:  # INVALID_HANDLE_VALUE
        raise OSError(f"CreateToolhelp32Snapshot: {WinError(get_last_error())}")

    processes = []
    entry = ProcessEntry(dwSize=sizeof(ProcessEntry))
    try:
        if not first(snapshot, byref(entry)):
            raise OSError(f"Process32FirstW: {WinError(get_last_error())}")
        while True:
            processes.append(_WindowsProcess(entry.th32ProcessID, entry.th32ParentProcessID,
                                             entry.szExeFile.lower()))
            if not next_entry(snapshot, byref(entry)):
                error = get_last_error()
                if error != 18:  # ERROR_NO_MORE_FILES
                    raise OSError(f"Process32NextW: {WinError(error)}")
                return processes
    finally:
        _winapi.CloseHandle(snapshot)


def _windows_process_times_reader(kernel):
    from ctypes import POINTER, byref
    from ctypes.wintypes import BOOL, FILETIME, HANDLE

    process_times = kernel.GetProcessTimes
    filetime_pointer = POINTER(FILETIME)
    process_times.argtypes = (HANDLE, filetime_pointer, filetime_pointer,
                              filetime_pointer, filetime_pointer)
    process_times.restype = BOOL

    def ticks(value: FILETIME) -> int:
        return (value.dwHighDateTime << 32) | value.dwLowDateTime

    def read_times(handle: int) -> tuple[int, int] | None:
        created, exited, kernel_time, user_time = (FILETIME() for _ in range(4))
        if process_times(handle, byref(created), byref(exited), byref(kernel_time), byref(user_time)):
            return ticks(created), ticks(kernel_time) + ticks(user_time)
        return None

    return read_times


def _windows_creation_time_reader(kernel):
    read_times = _windows_process_times_reader(kernel)

    def created_at(handle: int) -> int | None:
        times = read_times(handle)
        return times[0] if times is not None else None

    return created_at


def _windows_console_snapshot(amostrar=None, clientes=None) -> tuple[list[_WindowsProcess], dict[int, int], set[int], int]:
    import _winapi
    from ctypes import POINTER, WinDLL, byref, c_size_t, c_void_p, sizeof
    from ctypes.wintypes import HANDLE, LONG, ULONG

    kernel = WinDLL("kernel32", use_last_error=True)
    processes = _windows_process_snapshot(kernel)
    created_at = _windows_creation_time_reader(kernel)
    query_info = WinDLL("ntdll").NtQueryInformationProcess
    query_info.argtypes = (HANDLE, ULONG, c_void_p, ULONG, POINTER(ULONG))
    query_info.restype = LONG  # NTSTATUS

    creation_times = {}
    hosts_with_clients = set()
    queried = 0
    for process in processes:
        if process.pid == 0:  # Processo ocioso do sistema.
            continue
        try:
            handle = _winapi.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, process.pid)
        except OSError:
            continue
        try:
            if (created := created_at(handle)) is not None:
                creation_times[process.pid] = created
                if amostrar is not None:
                    amostrar(process, handle, created)
            host = c_size_t()  # ULONG_PTR
            if query_info(handle, 49, byref(host), sizeof(host), None) >= 0:
                queried += 1
                host_pid = host.value & ~3  # ProcessConsoleHostProcess traz flags nos 2 bits baixos.
                if host_pid:
                    hosts_with_clients.add(host_pid)
                    if clientes is not None:
                        clientes.setdefault(host_pid, set()).add(process.pid)
        finally:
            _winapi.CloseHandle(handle)
    return processes, creation_times, hosts_with_clients, queried


def _windows_dcomlaunch_pid() -> int | None:
    sc = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "sc.exe")
    try:
        result = subprocess.run(
            [sc, "queryex", "DcomLaunch"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, check=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(rb"^[ \t]*PID[ \t]*:[ \t]*([0-9]+)[ \t\r]*$", result.stdout, re.MULTILINE)
    return (int(match[1]) or None) if match else None


def _windows_ram() -> tuple[float, float]:
    from ctypes import (POINTER, Structure, WinDLL, WinError, byref, c_ulonglong,
                        get_last_error, sizeof)
    from ctypes.wintypes import BOOL, DWORD

    class MemoryStatus(Structure):
        _fields_ = [("dwLength", DWORD), ("dwMemoryLoad", DWORD),
                    ("ullTotalPhys", c_ulonglong), ("ullAvailPhys", c_ulonglong),
                    ("ullTotalPageFile", c_ulonglong), ("ullAvailPageFile", c_ulonglong),
                    ("ullTotalVirtual", c_ulonglong), ("ullAvailVirtual", c_ulonglong),
                    ("ullAvailExtendedVirtual", c_ulonglong)]

    memory_status = WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx
    memory_status.argtypes = (POINTER(MemoryStatus),)
    memory_status.restype = BOOL
    memory = MemoryStatus(dwLength=sizeof(MemoryStatus))
    if not memory_status(byref(memory)):
        raise OSError(f"GlobalMemoryStatusEx: {WinError(get_last_error())}")
    return memory.ullAvailPhys / (1024 ** 3), float(memory.dwMemoryLoad)


def _console_suspect_pids(processes, creation_times, hosts_with_clients) -> tuple[set[int], set[int]]:

    def parent_pid_reused(process: _WindowsProcess) -> bool:
        parent_created = creation_times.get(process.parent_pid)
        child_created = creation_times.get(process.pid)
        return (parent_created is not None and child_created is not None
                and parent_created > child_created)

    pids = {process.pid for process in processes}
    parents = {process.parent_pid for process in processes if not parent_pid_reused(process)}
    without_client = {process.pid for process in processes
                      if process.name == "openconsole.exe"
                      and process.pid not in hosts_with_clients and process.pid not in parents}
    orphans = {process.pid for process in processes if process.name == "conhost.exe"
               and process.pid not in hosts_with_clients
               and (process.parent_pid not in pids or parent_pid_reused(process))}
    return without_client, orphans


def _windows_free_ram_gb() -> float:
    return _windows_ram()[0]


def probe_consoles(limit: int = 20) -> ConsoleProbeResult:
    """Conta hosts de console pelo snapshot e pelos vínculos de clientes consultáveis."""
    if sys.platform != "win32":
        return ConsoleProbeResult(False, limite=limit, reason="Sonda disponível somente no Windows.")
    try:
        processes, creation_times, hosts_with_clients, queried = _windows_console_snapshot()
        free_ram = _windows_free_ram_gb()
    except OSError as exc:
        return ConsoleProbeResult(False, limite=limit, reason=str(exc))
    dcom_pid = _windows_dcomlaunch_pid()
    openconsoles = [process for process in processes if process.name == "openconsole.exe"]
    conhosts = [process for process in processes if process.name == "conhost.exe"]
    console_pids, orphan_pids = _console_suspect_pids(processes, creation_times, hosts_with_clients)
    without_client, orphans = len(console_pids), len(orphan_pids)
    pids = {process.pid for process in processes}
    unqueried = len(pids - {0}) - queried
    suspects = without_client + orphans
    exceeds = suspects > limit
    return ConsoleProbeResult(
        available=True,
        processes=len(processes),
        openconsole=len(openconsoles),
        openconsole_dcom=(sum(process.parent_pid == dcom_pid for process in openconsoles)
                          if dcom_pid is not None else None),
        openconsole_sem_cliente=without_client if not unqueried or without_client == 0 else None,
        conhost=len(conhosts),
        conhost_orfao=orphans if not unqueried or orphans == 0 else None,
        processos_consultados=queried,
        processos_sem_consulta=unqueried,
        suspeitos=suspects,
        ram_livre_gb=free_ram,
        limite=limit,
        acima_do_limite=exceeds if not unqueried or not exceeds else None,
    )


def _kill_windows_descendants(root_pid: int) -> None:
    """Encerra descendentes locais quando o taskkill está indisponível."""
    import _winapi
    from contextlib import ExitStack
    from ctypes import WinDLL

    kernel = WinDLL("kernel32", use_last_error=True)
    try:
        processes = _windows_process_snapshot(kernel)
    except OSError:
        return

    children: dict[int, list[int]] = {}
    for process in processes:
        children.setdefault(process.parent_pid, []).append(process.pid)

    created_at = _windows_creation_time_reader(kernel)
    query = _PROCESS_QUERY_LIMITED_INFORMATION
    terminate = 0x0001  # PROCESS_TERMINATE
    with ExitStack() as handles:
        try:
            root = _winapi.OpenProcess(query, False, root_pid)
        except OSError:
            return
        handles.callback(_winapi.CloseHandle, root)
        root_created = created_at(root)
        if root_created is None:
            return

        tree = [(root_pid, root, root_created)]
        seen = {root_pid}
        for parent, _, parent_created in tree:
            for pid in children.get(parent, ()):
                if pid in seen:
                    continue
                seen.add(pid)
                try:
                    handle = _winapi.OpenProcess(query | terminate, False, pid)
                except OSError:
                    continue
                handles.callback(_winapi.CloseHandle, handle)
                created = created_at(handle)
                # Um órfão mais antigo pode referenciar um PID reutilizado.
                if created is not None and created >= parent_created:
                    tree.append((pid, handle, created))
        for _, handle, _ in reversed(tree[1:]):
            try:
                _winapi.TerminateProcess(handle, 1)
            except OSError:
                continue


def _capture_agent_smoke(command: str | list[str], timeout_seconds: float) -> tuple[int, bytes]:
    windows = os.name == "nt"
    process = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        start_new_session=not windows,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout_seconds)
    except BaseException:
        if windows:
            taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                                    "System32", "taskkill.exe")
            try:
                subprocess.run(
                    [taskkill, "/T", "/F", "/PID", str(process.pid)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW, timeout=5, check=True,
                )
            except (OSError, subprocess.SubprocessError):
                _kill_windows_descendants(process.pid)
                process.kill()
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait()
        # No Windows os leitores fecham os pipes no EOF. Esperar por eles aqui
        # pode prender o timeout se algum descendente sobreviveu ao encerramento.
        if not windows:
            process.stdout.close()
            process.stderr.close()
        raise
    return process.returncode, b"\n".join((stdout, stderr))


def probe_agent_smoke(executable: str, arguments: Sequence[str], *,
                      timeout_seconds: float = 90) -> AgentSmokeResult:
    """Executa somente o comando solicitado e resume a saída em memória."""
    started = time.perf_counter()
    exit_code = None
    timed_out = False
    try:
        command = _agent_smoke_command(executable, arguments)
        exit_code, output = _capture_agent_smoke(command, timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        code, label = "timeout", "Tempo limite excedido"
    except OSError:
        code, label = "launch_error", "Falha ao iniciar o executável"
    except ValueError:
        code, label = "invalid_arguments", "Argumentos incompatíveis com o executável"
    else:
        if exit_code == 0:
            code, label = "success", "Processo concluído com sucesso"
        else:
            code, label = classify_probe_failure(output.decode("utf-8", errors="replace"))
    return AgentSmokeResult(exit_code, timed_out, (time.perf_counter() - started) * 1000,
                            code, label)


# ---------------------------------------------------------------------------
# Controle de rede do WebView2
# ---------------------------------------------------------------------------
#: Recursos do Chromium que o Hub desliga na janela nativa.
#:
#: O Hub é uma UI local que serve arquivos de `127.0.0.1`. Nenhum destes
#: recursos tem função aqui, e todos geram tráfego de saída que o produto não
#: pediu. A medição em Windows (D-09 do relatório de validação) viu conexões
#: externas de processos `msedgewebview2.exe` com o Hub aberto; estes são os
#: candidatos documentados, desligados por nome.
#:
#: `msWebOOUI`/`msPdfOOUI` = barras de ferramentas do Edge; `OptimizationHints`
#: = download de modelo de otimização; `Translate` = tradução; `AutofillServer
#: Communication` = preenchimento; `InterestFeedContentSuggestions`/`Optimization
#: GuideOnboarding` = sugestões; `SafeBrowsing*` consulta listas remotas a cada
#: navegação; `MetricsReporting`/`UMA` = telemetria do Chromium.
#:
#: DESLIGAR TEM CUSTO: sem Safe Browsing, a janela não consulta listas de
#: reputação — o Hub só carrega a própria UI de `127.0.0.1`, então o risco é
#: baixo, mas é uma decisão que fica registrada aqui.
_ARGUMENTOS_REDE = (
    "--disable-features=" + ",".join((
        "AutofillServerCommunication",
        "CalculateNativeWinOcclusion",
        "InterestFeedContentSuggestions",
        "MetricsReportingEnabled",
        "OptimizationHints",
        "OptimizationGuideOnboarding",
        "msPdfOOUI",
        "msWebOOUI",
        "Translate",
        "SafeBrowsingEnhancedProtection",
    )),
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-domain-reliability",
    "--disable-sync",
    "--no-first-run",
    "--no-default-browser-check",
)

#: Nome da variável que o WebView2 lê ao criar o processo de navegador.
#: Documentado pela Microsoft: os argumentos são ANEXADOS aos que o host
#: passa via `CoreWebView2EnvironmentOptions` — não os substituem.
#: É por isso que este caminho funciona com o pywebview, que fixa os seus.
ENV_BROWSER_ARGS = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"


def argumentos_windows_rede() -> str:
    """String única de argumentos, pronta para a variável de ambiente."""
    return " ".join(_ARGUMENTOS_REDE)


def aplicar_controle_de_rede(env: dict | None = None) -> dict:
    """Define `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` antes da janela abrir.

    Devolve um resumo do que foi feito, para o log. Nunca sobrescreve um valor
    já presente: se alguém (suporte, depuração) definiu argumentos, misturar
    os dois poderia quebrar a janela de forma difícil de diagnosticar. Nesse
    caso, registra e respeita.

    Retorna `{"applied": bool, "reason": str, "arguments": str}`.
    """
    import os

    alvo = os.environ if env is None else env

    if sys.platform != "win32":
        return {"applied": False,
                "reason": "controle de rede do WebView2 só se aplica no Windows",
                "arguments": ""}

    existente = alvo.get(ENV_BROWSER_ARGS, "").strip()
    if existente:
        return {"applied": False,
                "reason": (f"{ENV_BROWSER_ARGS} já estava definida; "
                           "valor preservado em vez de sobrescrito"),
                "arguments": existente}

    novos = argumentos_windows_rede()
    alvo[ENV_BROWSER_ARGS] = novos
    return {"applied": True,
            "reason": "aplicado antes da criação da janela",
            "arguments": novos}


def controle_ativo(env: dict | None = None) -> bool:
    """Os argumentos de controle do Hub estão presentes no ambiente?

    Distingue três situações que um `bool()` não distingue:
      - variável ausente          -> False (não configurado)
      - variável nossa            -> True  (controle aplicado)
      - variável de outra origem  -> False (controle NÃO aplicado; alguém
                                     definiu outra coisa e o Hub preservou)
    """
    alvo = os.environ if env is None else env
    valor = alvo.get(ENV_BROWSER_ARGS, "")
    # A marca inconfundível é o disable-features com o primeiro recurso da
    # nossa lista; comparar a string inteira quebraria se um cliente anexasse.
    return "AutofillServerCommunication" in valor


def resumo_controle_de_rede(controle: dict) -> str:
    """Texto para o log/Diagnóstico: o que foi desligado e o que fica aberto."""
    if not controle.get("applied"):
        return f"Controle de rede do WebView2 não aplicado: {controle.get('reason', '')}"
    return (
        "Controle de rede do WebView2 aplicado (recursos desligados por nome). "
        "Isto reduz o tráfego do RUNTIME do navegador; NÃO é firewall e não "
        "garante zero egress. A prova de zero egress continua sendo medição "
        "de rede em Windows — ver D-09 do relatório de validação."
    )
