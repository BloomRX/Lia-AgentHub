"""Coleta local do Windows e encerramento por handle com reconfirmação."""
from __future__ import annotations

import csv
import ctypes as C
import ctypes.wintypes as W
import ipaddress
import json
import math
import os
import shutil
import stat
import subprocess
import time
from dataclasses import replace
from pathlib import Path

from .higiene import (CONSOLES, FILETIME_EPOCH, GIB, ORFAO, Processo, Snapshot, avaliar, permitido,
                      revalidar, sanitizar)
from .platform_check import (_PROCESS_QUERY_LIMITED_INFORMATION, _console_suspect_pids,
                             _windows_console_snapshot, _windows_creation_time_reader,
                             _windows_process_times_reader, _windows_ram)


class _MemoriaProcesso(C.Structure):
    _fields_ = [("cb", W.DWORD), ("falhas", W.DWORD), ("pico_working_set", C.c_size_t),
                ("working_set", C.c_size_t), ("pico_paginada", C.c_size_t),
                ("paginada", C.c_size_t), ("pico_nao_paginada", C.c_size_t),
                ("nao_paginada", C.c_size_t), ("paginacao", C.c_size_t),
                ("pico_paginacao", C.c_size_t)]


def _rodar(args, timeout=10, *, git=False):
    env = (os.environ | {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
                        "GIT_NO_LAZY_FETCH": "1", "GIT_PAGER": "cat"}) if git else None
    return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                          timeout=timeout, check=True, env=env).stdout


def _sistema(nome):
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / nome)


def _cmdlines():
    comando = "Get-CimInstance Win32_Process | Select ProcessId,CommandLine | ConvertTo-Json -Compress"
    raw = _rodar([_sistema(r"WindowsPowerShell\v1.0\powershell.exe"),
                  "-NoProfile", "-NonInteractive", "-Command", comando])
    dados = json.loads(raw.decode("utf-8-sig", errors="replace"))
    if isinstance(dados, dict):
        dados = [dados]
    if not isinstance(dados, list) or not dados:
        raise ValueError("CIM sem dados")
    return {d["ProcessId"]: d["CommandLine"] for d in dados if isinstance(d, dict)
            and type(d.get("ProcessId")) is int and isinstance(d.get("CommandLine"), str)
            and d["CommandLine"].strip()}


def _janelas():
    user = C.WinDLL("user32", use_last_error=True)
    enumerar, visivel, pid_da_janela = user.EnumWindows, user.IsWindowVisible, user.GetWindowThreadProcessId
    tipo_callback = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    enumerar.argtypes, enumerar.restype = (tipo_callback, W.LPARAM), W.BOOL
    visivel.argtypes, visivel.restype = (W.HWND,), W.BOOL
    pid_da_janela.argtypes, pid_da_janela.restype = (W.HWND, C.POINTER(W.DWORD)), W.DWORD
    pids = set()

    @tipo_callback
    def registrar(hwnd, _):
        if visivel(hwnd):
            pid = W.DWORD()
            if pid_da_janela(hwnd, C.byref(pid)):
                pids.add(pid.value)
        return True

    if not enumerar(registrar, 0):
        raise C.WinError(C.get_last_error())
    return pids


def _critico(kernel):
    func = kernel.IsProcessCritical
    func.argtypes, func.restype = (W.HANDLE, C.POINTER(W.BOOL)), W.BOOL

    def consultar(handle):
        valor = W.BOOL()
        return bool(valor.value) if func(handle, C.byref(valor)) else None

    return consultar


def _sessao(kernel):
    func = kernel.ProcessIdToSessionId
    func.argtypes, func.restype = (W.DWORD, C.POINTER(W.DWORD)), W.BOOL

    def consultar(pid):
        valor = W.DWORD()
        return valor.value if func(pid, C.byref(valor)) else None

    return consultar


def _processos():
    agora = time.time()
    falhas = []
    try:
        janelas = _janelas()
    except OSError:
        janelas = None
        falhas.append("janelas_indisponiveis")
    kernel = C.WinDLL("kernel32", use_last_error=True)
    tempos = _windows_process_times_reader(kernel)
    critico = _critico(kernel)
    sessao = _sessao(kernel)
    sessao_atual = sessao(os.getpid())
    memoria = kernel.K32GetProcessMemoryInfo
    memoria.argtypes = (W.HANDLE, C.POINTER(_MemoriaProcesso), W.DWORD)
    memoria.restype = W.BOOL
    metricas = {}
    clientes = {}

    def amostrar(proc, handle, criacao):
        sample = tempos(handle)
        uso = _MemoriaProcesso(cb=C.sizeof(_MemoriaProcesso))
        bytes_ram = uso.working_set if memoria(handle, C.byref(uso), uso.cb) else None
        ticks = sample[1] if sample and sample[0] == criacao else None
        alvo = sessao(proc.pid)
        protegido = True if not sessao_atual or alvo != sessao_atual else critico(handle)
        metricas[proc.pid] = ticks, bytes_ram, protegido

    corte = time.time_ns() // 100 + FILETIME_EPOCH
    try:
        entradas, criacoes, com_clientes, consultados = _windows_console_snapshot(amostrar, clientes)
    except OSError:
        return Snapshot(agora, pid_atual=os.getpid(), falhas=(*falhas, "processos_indisponiveis"))
    processos = {}
    criacoes = {pid: criacao for pid, criacao in criacoes.items() if criacao <= corte}
    for proc in entradas:
        cpu, ram, protegido = metricas.get(proc.pid, (None, None, None))
        janela = proc.pid in janelas if janelas is not None else None
        processos[proc.pid] = Processo(proc.pid, proc.parent_pid, proc.name, criacoes.get(proc.pid),
                                       cpu, ram, janela, critico=protegido)
    openconsole, conhost = _console_suspect_pids(entradas, criacoes, com_clientes)
    suspeitos = {pid: CONSOLES[0] for pid in openconsole} | {pid: CONSOLES[1] for pid in conhost}
    sem_consulta = max(len(set(processos) - {0}) - consultados,
                       len(set(processos) - {0} - criacoes.keys()))
    return Snapshot(agora, processos, os.getpid(), sem_consulta, suspeitos, clientes,
                    falhas=tuple(falhas))


def _cpu_host():
    kernel = C.WinDLL("kernel32", use_last_error=True)
    func = kernel.GetSystemTimes
    func.argtypes, func.restype = (C.POINTER(W.FILETIME),) * 3, W.BOOL
    dados = [W.FILETIME() for _ in range(3)]
    if not func(*(C.byref(d) for d in dados)):
        raise C.WinError(C.get_last_error())
    ocioso, kernel_time, usuario = ((v.dwHighDateTime << 32) | v.dwLowDateTime for v in dados)
    total = kernel_time + usuario
    return total - ocioso, total


def _discos():
    kernel = C.WinDLL("kernel32", use_last_error=True)
    tipo = kernel.GetDriveTypeW
    tipo.argtypes, tipo.restype = (W.LPCWSTR,), W.UINT
    unidades = kernel.GetLogicalDrives()
    if not unidades:
        raise C.WinError(C.get_last_error())
    discos, erros = {}, False
    for i in range(26):
        unidade = f"{chr(ord('A') + i)}:\\"
        if unidades & (1 << i) and tipo(unidade) == 3:  # DRIVE_FIXED
            try:
                discos[unidade] = round(shutil.disk_usage(unidade).free / GIB, 2)
            except OSError:
                erros = True
    return discos, erros


def _vram():
    try:
        raw = _rodar([_sistema("typeperf.exe"), r"\GPU Adapter Memory(*)\Dedicated Usage",
                      "-sc", "1"], timeout=15)
        linhas = list(csv.reader(raw.decode("utf-8-sig", errors="replace").splitlines()))
        for linha in reversed(linhas):
            if len(linha) < 2:
                continue
            try:
                valores = [float(v.replace(",", ".")) for v in linha[1:]]
            except ValueError:
                continue
            validos = [v for v in valores if math.isfinite(v) and v >= 0]
            if validos:
                return round(max(validos) / GIB, 2), None
        return None, "contador_sem_amostra"
    except subprocess.TimeoutExpired:
        return None, "contador_timeout"
    except (OSError, subprocess.SubprocessError):
        return None, "contador_indisponivel"


def _endpoint(texto):
    ip, porta = texto.rsplit(":", 1)
    return ipaddress.ip_address(ip.strip("[]").split("%", 1)[0]), int(porta)


def _tcp(raw):
    escutas, conexoes = set(), set()
    for linha in raw.splitlines():
        partes = linha.split()
        if len(partes) != 5 or partes[0].upper() != "TCP":
            continue
        _, local, remoto, estado, pid = partes
        ip, porta = _endpoint(local)
        ip_remoto, porta_remota = _endpoint(remoto)
        if estado.upper() in {"LISTENING", "ESCUTANDO"} and ip.is_loopback:
            escutas.add((int(pid), str(ip), porta))
        if estado.upper() in {"ESTABLISHED", "ESTABELECIDA", "ESTABELECIDO"} and ip_remoto.is_loopback:
            conexoes.add((int(pid), str(ip_remoto), porta_remota))
    clientes = {}
    for pid, ip, porta in conexoes:
        clientes.setdefault((ip, porta), set()).add(pid)
    consumidas = {(pid, ip, porta) for pid, ip, porta in escutas if clientes.get((ip, porta), set()) - {pid}}
    return escutas, consumidas


def _saidas(registros):
    amostras = {}
    for reg in registros:
        if not reg.saida_path:
            continue
        try:
            info = Path(reg.saida_path).stat()
            amostras[reg.id] = [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size]
        except FileNotFoundError:
            amostras[reg.id] = []
        except (OSError, ValueError):
            amostras[reg.id] = None
    return amostras


def _reparse(info):
    return (stat.S_ISLNK(info.st_mode) or
            bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _varrer(raiz, prazo, saldo, agora, *, git=False):
    tamanho, entradas, antigos, recente, parcial = 0, 0, 0, 0.0, False
    pilha: list[Path] = [Path(raiz)]
    while pilha and saldo[0] > 0 and time.monotonic() < prazo:
        pasta = pilha.pop()
        try:
            metadados = pasta.lstat()
            if _reparse(metadados) or not stat.S_ISDIR(metadados.st_mode):
                parcial = True
                continue
            recente = max(recente, metadados.st_mtime)
            with os.scandir(pasta) as itens:
                for item in itens:
                    if saldo[0] <= 0 or time.monotonic() >= prazo:
                        parcial = True
                        break
                    saldo[0] -= 1
                    entradas += 1
                    if git and item.name == ".git":
                        continue
                    try:
                        info = item.stat(follow_symlinks=False)
                    except OSError:
                        parcial = True
                        continue
                    if _reparse(info):
                        continue
                    recente = max(recente, info.st_mtime)
                    if stat.S_ISDIR(info.st_mode):
                        pilha.append(Path(item.path))
                    elif stat.S_ISREG(info.st_mode):
                        tamanho += info.st_size
                        antigos += agora - info.st_mtime >= 86400
        except OSError:
            parcial = True
    return tamanho, entradas, antigos, recente, parcial or bool(pilha)


def _git(repo, *args, timeout=5):
    return _rodar(["git", "--no-optional-locks", "-c", "core.fsmonitor=false",
                   "-c", "core.untrackedCache=false", "-C", str(repo), *args],
                  timeout=timeout, git=True)


def _inventario(cfg, agora, perfil):
    prazo, saldo = time.monotonic() + 5, [20_000]
    info = {"temporarios": [], "caches": [], "worktrees": []}
    falhas = set()
    for chave, dirs in (("temporarios", [os.environ.get("TEMP") or os.environ.get("TMP") or _sistema("..\\Temp"),
                                        *cfg["temporarios_dirs"]]), ("caches", cfg["caches_dirs"])):
        for pasta in dict.fromkeys(os.path.expandvars(p) for p in dirs):
            tamanho, entradas, antigos, recente, parcial = _varrer(pasta, prazo, saldo, agora)
            info[chave].append({"caminho": sanitizar(pasta, perfil), "bytes": tamanho,
                                "entradas": entradas, "antigos": antigos, "parcial": parcial,
                                "idade_dias": round(max(0, agora - recente) / 86400, 2) if recente else None})
    for repo in cfg["repositorios"]:
        if time.monotonic() >= prazo or saldo[0] <= 0:
            falhas.add("worktrees_coleta_incompleta")
            break
        try:
            raw = _git(os.path.expandvars(repo), "worktree", "list", "--porcelain", "-z",
                       timeout=max(0.1, prazo - time.monotonic()))
            for campo in raw.decode("utf-8", errors="replace").split("\0"):
                if time.monotonic() >= prazo or saldo[0] <= 0:
                    falhas.add("worktrees_coleta_incompleta")
                    break
                if not campo.startswith("worktree "):
                    continue
                pasta = campo.removeprefix("worktree ")
                _, _, _, recente, parcial = _varrer(pasta, prazo, saldo, agora, git=True)
                if parcial:
                    falhas.add("worktrees_coleta_incompleta")
                    continue
                idade = (agora - recente) / 86400
                if idade >= cfg["worktree_idade_dias"]:
                    status = _git(pasta, "status", "--porcelain", "-z",
                                  timeout=max(0.1, prazo - time.monotonic()))
                    # Um rename/copy em -z ocupa um campo adicional com o nome de origem.
                    campos = iter(status.rstrip(b"\0").split(b"\0"))
                    alteracoes = 0
                    for entrada in campos:
                        if entrada:
                            alteracoes += 1
                            if b"R" in entrada[:2] or b"C" in entrada[:2]:
                                next(campos, None)
                    info["worktrees"].append({"caminho": sanitizar(pasta, perfil),
                                              "idade_dias": round(idade, 2), "alteracoes": alteracoes})
        except (OSError, subprocess.SubprocessError):
            falhas.add("worktrees_coleta_incompleta")
    return info, sorted(falhas)


def coletar(registros, cfg, anterior):
    if os.name != "nt":
        return Snapshot(time.time(), vram_motivo="plataforma_indisponivel",
                        falhas=("windows_necessario", "processos_indisponiveis"))
    snap = _processos()
    falhas = list(snap.falhas)
    perfil = os.environ.get("USERPROFILE", "")
    processos = snap.processos
    try:
        linhas = _cmdlines()
        processos = {pid: replace(p, cmdline=linhas.get(pid)) for pid, p in processos.items()}
    except (OSError, subprocess.SubprocessError, ValueError):
        falhas.append("cmdline_indisponivel")
    escutas, consumidas = set(), set()
    try:
        escutas, consumidas = _tcp(_rodar([_sistema("netstat.exe"), "-ano", "-p", "TCP"]).decode(
            "utf-8", errors="replace"))
    except (OSError, subprocess.SubprocessError, ValueError):
        falhas.append("tcp_indisponivel")
    livre = uso = cpu = None
    disco = {}
    try:
        livre, uso = _windows_ram()
    except OSError:
        falhas.append("ram_indisponivel")
    try:
        cpu = _cpu_host()
    except OSError:
        falhas.append("cpu_indisponivel")
    try:
        disco, erros = _discos()
        if erros:
            falhas.append("disco_indisponivel")
    except OSError:
        falhas.append("disco_indisponivel")
    vram, motivo = _vram()
    inventario = None
    ultima = anterior.get("inventario", {}).get("ts")
    if ultima is None or snap.ts < ultima or snap.ts - ultima >= cfg["varredura_min"] * 60:
        inventario, erros = _inventario(cfg, snap.ts, perfil)
        falhas.extend(erros)
    saidas = _saidas(registros)
    if None in saidas.values():
        falhas.append("saida_indisponivel")
    return replace(snap, processos=processos, ram_livre_gb=livre, ram_uso_pct=uso, cpu_host=cpu,
                   cpu_logicos=os.cpu_count() or 1, vram_gb=vram, vram_motivo=motivo, disco=disco,
                   escutas=escutas, consumidas=consumidas, saidas=saidas, inventario=inventario,
                   falhas=tuple(falhas), perfil=perfil)


def ler_criacao(pid):
    if os.name != "nt":
        raise ValueError("Registro de processos requer Windows")
    import _winapi

    kernel = C.WinDLL("kernel32", use_last_error=True)
    handle = _winapi.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    try:
        criacao = _windows_creation_time_reader(kernel)(handle)
        if criacao is None:
            raise OSError("Criação do processo indisponível")
        return criacao
    finally:
        _winapi.CloseHandle(handle)


def terminar(candidato, original, estado, cfg, registros):
    import _winapi

    proc = candidato.processo
    kernel = C.WinDLL("kernel32", use_last_error=True)
    tempos = _windows_process_times_reader(kernel)
    critico = _critico(kernel)
    try:
        direitos = _PROCESS_QUERY_LIMITED_INFORMATION | 0x0001 | _winapi.SYNCHRONIZE
        handle = _winapi.OpenProcess(direitos, False, proc.pid)
    except OSError as exc:
        if exc.winerror == 87:  # PID já saiu.
            return "condicao_mudou"
        return "acesso_negado" if exc.winerror == 5 else "erro"
    try:
        atual = replace(_processos(), saidas=_saidas(registros))
        if atual.falhas:
            return "erro"
        if candidato.registro is None:
            # Um registro recém-gravado tem precedência sobre a política sem dono.
            _, atuais, _ = avaliar(atual, registros, estado, cfg)
            if not any(c.processo.identidade == proc.identidade and c.registro is None for c in atuais):
                return "condicao_mudou"
        if not revalidar(candidato, atual, original, estado, cfg):
            return "condicao_mudou"
        sample = tempos(handle)
        recente = atual.processos[proc.pid]
        if (sample is None or sample[0] != proc.criacao or critico(handle) is not False
                or (candidato.categoria == ORFAO and sample[1] != recente.cpu)):
            return "condicao_mudou"
        if candidato.categoria == ORFAO:
            reg = candidato.registro
            if _saidas([reg]).get(reg.id) != atual.saidas.get(reg.id):
                return "condicao_mudou"
        # A última checagem de janela ocorre com o handle do mesmo processo aberto.
        recente = replace(recente, janela=proc.pid in _janelas())
        if not permitido(recente, atual):
            return "condicao_mudou"
        if _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_TIMEOUT:
            return "condicao_mudou"
        _winapi.TerminateProcess(handle, 1)
        return ("encerrado" if _winapi.WaitForSingleObject(handle, 2000) == _winapi.WAIT_OBJECT_0
                else "erro")
    except OSError as exc:
        return "acesso_negado" if getattr(exc, "winerror", None) == 5 else "erro"
    finally:
        _winapi.CloseHandle(handle)
