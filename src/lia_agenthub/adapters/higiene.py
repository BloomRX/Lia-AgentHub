"""Política determinística de higiene e contrato local de persistência."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import ntpath
import os
import re
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .atomic import atomic_write_json, read_json

GIB = 1024 ** 3
FILETIME_EPOCH = 116444736000000000
CONSOLES = ("console_openconsole_sem_cliente", "console_conhost_pai_morto")
CONCLUIDO = "worker_concluido_vivo"
ORFAO = "descendente_orfao"
PADROES = {
    "consoles_sem_dono": "relatar", "confirmacao_s": 120,
    "graca_concluida_s": 120, "graca_orfao_s": 300, "sem_progresso_s": 1800,
    "servidor_ocioso_s": 900, "persistencia_alerta": 3, "max_encerramentos": 50,
    "ram_livre_min_gb": 2.0, "ram_livre_critico_gb": 1.0, "ram_uso_max_pct": 90,
    "vram_max_gb": 7.0, "cpu_total_max_pct": 90, "proc_ram_max_gb": 4.0,
    "proc_cpu_max_pct": 85, "cpu_passes": 3,
    "disco_livre_min_gb": 15, "disco_livre_critico_gb": 5,
    "duplicatas": {"claude": 25, "electron": 12, "node": 20, "python": 15,
                   "codex": 8, "unreal": 2},
    "donos_permitidos": ["alethe", "studio", "teste-higiene"],
    "varredura_min": 60, "temporarios_dirs": [], "caches_dirs": [],
    "repositorios": [], "worktree_idade_dias": 14, "cache_grande_gb": 1.0,
}
SISTEMA = frozenset("""
    csrss wininit winlogon services lsass svchost explorer dwm smss sihost fontdrvhost
    runtimebroker ctfmon registry system idle secure systemsettings securityhealthservice
    securityhealthsystray logonui taskhostw shellexperiencehost startmenuexperiencehost
    searchhost searchapp searchui textinputhost applicationframehost userinit audiodg
    spoolsv dllhost winlogon consent win32k memcompression memorycompression
""".split()) | {"system idle process", "secure system", "memory compression"}
MOTIVOS = {
    CONSOLES[0]: "OpenConsole sem cliente observado",
    CONSOLES[1]: "conhost sem cliente e com pai ausente",
    CONCLUIDO: "Processo vivo após a graça de uma execução concluída",
    ORFAO: "Execução perdeu raiz ou lançador e ficou sem progresso",
}


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def instante(valor: str) -> float:
    data = datetime.fromisoformat(valor)
    if data.tzinfo is None:
        raise ValueError("O horário precisa incluir fuso")
    return data.timestamp()


def filetime(valor: int | str) -> int:
    if type(valor) is int and valor > 0:
        return valor
    if isinstance(valor, str):
        # datetime preserva microssegundos. O sétimo dígito ISO mantém os 100 ns.
        data = datetime.fromisoformat(valor)
        if data.tzinfo is None:
            raise ValueError("A criação precisa incluir fuso")
        fracao = re.search(r"[T ]\d\d:\d\d:\d\d[.,](\d+)", valor)
        if fracao and len(fracao[1]) > 7:
            raise ValueError("Precisão de criação inválida")
        delta = data.astimezone(timezone.utc) - datetime(1601, 1, 1, tzinfo=timezone.utc)
        ticks = (delta.days * 86400 + delta.seconds) * 10_000_000 + delta.microseconds * 10
        if fracao and len(fracao[1]) == 7:
            ticks += int(fracao[1][-1])
        if ticks > 0:
            return ticks
    raise ValueError("Criação inválida")


def sanitizar(texto: str, perfil: str = "") -> str:
    if perfil:
        padrao = r"[\\/]".join(map(re.escape, re.split(r"[\\/]", perfil)))
        texto = re.sub(padrao, lambda _: "%USERPROFILE%", texto, flags=re.I)
    return re.sub(
        r'(?i)(?<!\w)(--token|--key|password|secret|bearer)(["\']?)(\s*[:=]\s*|\s+)'
        r'(?:"(?:\\.|[^"])*"|\'(?:\\.|[^\'])*\'|\S+)',
        r"\1\2\3<omitido>", texto,
    )


def _nome(nome: str) -> str:
    return ntpath.basename(nome).lower()


def _familia(nome: str) -> str | None:
    nome = _nome(nome).removesuffix(".exe")
    if re.fullmatch(r"python(?:\d+(?:\.\d+)?)?w?", nome):
        return "python"
    if nome.startswith(("unrealeditor", "ue4editor")) and not nome.endswith("-cmd"):
        return "unreal"
    for familia in ("codex", "claude"):
        if nome == familia or nome.startswith(f"{familia}-"):
            return familia
    return nome if nome in {"electron", "node"} else None


def chave_comando(nome: str, comando: str, perfil: str) -> str:
    # Retém somente o hash e normaliza o primeiro argumento, que é o executável.
    args = re.sub(r'^\s*(?:"[^"]*"|\S+)\s*', "", comando, count=1)
    args = sanitizar(args, perfil)
    partes = re.findall(r'"(?:\\.|[^"])*"|[^\s"]+', args)
    normalizado = " ".join([_nome(nome), *partes])
    return hashlib.sha256(normalizado.encode("utf-8", errors="replace")).hexdigest()[:16]


@dataclass(frozen=True)
class Processo:
    pid: int
    ppid: int
    nome: str
    criacao: int | None
    cpu: int | None = None  # ticks de 100 ns, kernel + usuário
    memoria: int | None = None  # working set em bytes
    janela: bool | None = False
    cmdline: str | None = field(default=None, repr=False)
    critico: bool | None = False

    @property
    def identidade(self) -> str | None:
        return f"{self.pid}:{self.criacao}" if self.criacao is not None else None


@dataclass(frozen=True)
class Snapshot:
    ts: float
    processos: dict[int, Processo] = field(default_factory=dict)
    pid_atual: int = 0
    processos_sem_consulta: int = 0
    consoles: dict[int, str] = field(default_factory=dict)
    console_clientes: dict[int, set[int]] = field(default_factory=dict)
    ram_livre_gb: float | None = None
    ram_uso_pct: float | None = None
    cpu_pct: float | None = None
    cpu_host: tuple[int, int] | None = None  # ocupado e total, cumulativos
    cpu_logicos: int = 1
    vram_gb: float | None = None
    vram_motivo: str | None = None
    disco: dict[str, float] = field(default_factory=dict)
    escutas: set[tuple[int, str, int]] = field(default_factory=set)
    consumidas: set[tuple[int, str, int]] = field(default_factory=set)
    saidas: dict[str, list[int] | None] = field(default_factory=dict)
    inventario: dict | None = None
    falhas: tuple[str, ...] = ()
    perfil: str = ""


@dataclass(frozen=True)
class Registro:
    id: str
    dono: str
    raiz_pid: int
    raiz_criacao: int
    lancador_pid: int | None
    lancador_criacao: int | None
    estado: str
    concluida_em: float | None
    limpeza_autorizada: bool
    saida_path: str | None = None
    criado_em: float = 0

    @property
    def raiz(self) -> str:
        return f"{self.raiz_pid}:{self.raiz_criacao}"


@dataclass(frozen=True)
class Candidato:
    processo: Processo
    categoria: str
    registro: Registro | None
    profundidade: int
    console: str | None = None


def configuracao(dados: dict) -> dict:
    if not isinstance(dados, dict) or dados.keys() - PADROES.keys():
        raise ValueError("Configuração de higiene inválida")
    cfg = PADROES | dados
    limites = cfg["duplicatas"]
    if not isinstance(limites, dict) or limites.keys() - PADROES["duplicatas"].keys():
        raise ValueError("Limites de duplicatas inválidos")
    cfg["duplicatas"] = PADROES["duplicatas"] | limites
    inteiros = {"persistencia_alerta", "max_encerramentos", "cpu_passes"}
    listas = {"donos_permitidos", "temporarios_dirs", "caches_dirs", "repositorios"}
    for chave, valor in cfg.items():
        if chave in inteiros:
            valido = type(valor) is int and valor >= (0 if chave == "max_encerramentos" else 1)
        elif chave in listas:
            valido = isinstance(valor, list) and all(isinstance(v, str) and v for v in valor)
        elif chave == "consoles_sem_dono":
            valido = valor in ("relatar", "limpar")
        elif chave == "duplicatas":
            valido = all(type(v) is int and v >= 0 for v in valor.values())
        else:
            valido = type(valor) in (int, float) and 0 <= valor < math.inf
        if not valido:
            raise ValueError("Valor inválido na configuração de higiene")
    return cfg


def _id_valido(id_: str) -> bool:
    return (isinstance(id_, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", id_) is not None
            and id_.lower() not in {"con", "prn", "aux", "nul", "conin", "conout"}
            and re.fullmatch(r"(com|lpt)[1-9]", id_.lower()) is None)


def registro_de_json(dados: dict, id_: str) -> Registro:
    if (not isinstance(dados, dict) or type(dados.get("v")) is not int or dados["v"] != 1
            or not _id_valido(id_) or dados.get("id") != id_
            or type(dados.get("limpeza_autorizada")) is not bool
            or not isinstance(dados.get("dono"), str) or not dados["dono"].strip()
            or dados.get("estado") not in ("em_execucao", "concluida")):
        raise ValueError("Registro de higiene inválido")
    raiz, lancador = dados.get("raiz_pid"), dados.get("lancador_pid")
    lancador_criacao = dados.get("lancador_criacao")
    concluida = dados.get("concluida_em")
    saida = dados.get("saida_path")
    if (type(raiz) is not int or raiz <= 0
            or (lancador is not None and (type(lancador) is not int or lancador <= 0))
            or (lancador is None) != (lancador_criacao is None)
            or (concluida is None) != (dados["estado"] == "em_execucao")
            or (saida is not None and (not isinstance(saida, str) or not saida))
            or not isinstance(dados.get("criado_em"), str)
            or (concluida is not None and not isinstance(concluida, str))):
        raise ValueError("Identidade ou estado inválido no registro")
    return Registro(id_, dados["dono"], raiz, filetime(dados.get("raiz_criacao")),
                    lancador, filetime(lancador_criacao) if lancador is not None else None,
                    dados["estado"], instante(concluida) if concluida is not None else None,
                    dados["limpeza_autorizada"], saida, instante(dados["criado_em"]))


def _chave_registro(reg: Registro) -> str:
    return f"{reg.id}:{reg.raiz}:{reg.criado_em}"


def _vivo(snapshot: Snapshot, pid: int, criacao: int) -> bool | None:
    proc = snapshot.processos.get(pid)
    if proc is None:
        return False if "processos_indisponiveis" not in snapshot.falhas else None
    return proc.criacao == criacao if proc.criacao is not None else None


def arvore(snapshot: Snapshot, reg: Registro, anterior: dict) -> tuple[dict, dict, bool]:
    """Amplia a árvore só por arestas com pai e filho consultáveis no mesmo passe."""
    historico = {reg.raiz: 0} | anterior.get("arvore", {})
    vivos = {p.identidade: p for p in snapshot.processos.values() if p.identidade}
    filhos = defaultdict(list)
    for p in snapshot.processos.values():
        filhos[p.ppid].append(p)
    fila = [vivos[ident] for ident in historico if ident in vivos]
    incerta = False
    for pai in fila:
        for filho in filhos[pai.pid]:
            if filho.criacao is None:
                incerta = True
            elif filho.criacao >= pai.criacao and filho.identidade not in historico:
                historico[filho.identidade] = historico[pai.identidade] + 1
                fila.append(filho)
    pids_vivos = {p.pid for p in fila}
    for host_pid, clientes in snapshot.console_clientes.items():
        host = snapshot.processos.get(host_pid)
        if (host and host.identidade and host.identidade not in historico and clientes
                and clientes <= pids_vivos and _nome(host.nome) in ("conhost.exe", "openconsole.exe")):
            historico[host.identidade] = -1
            fila.append(host)
    for ident in historico:
        pid, criacao = map(int, ident.split(":"))
        if _vivo(snapshot, pid, criacao) is None:
            incerta = True
        if ident not in vivos:
            # Um PPID gravado sem pai vivo não prova a identidade do pai.
            incerta |= any(p.identidade not in historico and
                           (p.criacao is None or p.criacao >= criacao) and
                           (p.ppid not in snapshot.processos or
                            snapshot.processos[p.ppid].criacao is None or
                            p.criacao is None or p.criacao < snapshot.processos[p.ppid].criacao)
                           for p in filhos[pid])
    return historico, {p.identidade: p for p in fila}, incerta


def _protegidos(snapshot: Snapshot) -> set[int]:
    proibidos = {0, 4}
    pid = snapshot.pid_atual
    while pid not in proibidos:
        proibidos.add(pid)
        proc = snapshot.processos.get(pid)
        if proc is None:
            break
        pai = snapshot.processos.get(proc.ppid)
        if pai and pai.criacao and proc.criacao and pai.criacao > proc.criacao:
            break
        pid = proc.ppid
    return proibidos


def permitido(proc: Processo, snapshot: Snapshot) -> bool:
    return (
        proc.identidade is not None and proc.pid not in _protegidos(snapshot)
        and _nome(proc.nome).removesuffix(".exe") not in SISTEMA and proc.critico is False
        and (proc.janela is False or
             (proc.janela is True and proc.pid in snapshot.consoles
              and not snapshot.processos_sem_consulta
              and _nome(proc.nome) in ("conhost.exe", "openconsole.exe")))
    )


def _avaliar_execucoes(snap, registros, antigo, cfg, avisar):
    arvores, autorizados, ocupados, candidatos = {}, defaultdict(list), set(), {}
    vetados = set()
    for reg in registros:
        chave = _chave_registro(reg)
        anterior = antigo.get(chave, {})
        historico, vivos, incerta = arvore(snap, reg, anterior)
        amostras = {ident: p.cpu for ident, p in vivos.items()}
        saida = snap.saidas.get(reg.id)
        observado = (bool(vivos) and not incerta and None not in amostras.values()
                     and (reg.saida_path is None or saida is not None))
        estavel = (observado and amostras == anterior.get("cpu")
                   and saida == anterior.get("saida"))
        parada = anterior.get("parada", snap.ts) if estavel else snap.ts
        raiz = _vivo(snap, reg.raiz_pid, reg.raiz_criacao)
        lancador = (True if reg.lancador_pid is None else
                    _vivo(snap, reg.lancador_pid, reg.lancador_criacao))
        orfao = reg.estado == "em_execucao" and (raiz is False or lancador is False)
        desde_orfao = anterior.get("desde_orfao") if orfao else None
        if orfao and desde_orfao is None:
            desde_orfao = snap.ts
        if vivos or incerta:
            arvores[chave] = {"arvore": historico, "cpu": amostras, "saida": saida,
                              "parada": parada, "desde_orfao": desde_orfao}
        categoria = None
        if (reg.estado == "concluida" and reg.concluida_em is not None
                and snap.ts - reg.concluida_em > cfg["graca_concluida_s"]):
            categoria = CONCLUIDO
        if (orfao and observado and estavel
                and snap.ts - max(parada, desde_orfao) >= cfg["graca_orfao_s"]):
            categoria = ORFAO
        if (reg.estado == "em_execucao" and estavel
                and snap.ts - parada > cfg["sem_progresso_s"]):
            avisar("sessao_sem_progresso", "aviso", "Execuções sem progresso", 1)
        if categoria:
            avisar(categoria, "aviso", MOTIVOS[categoria], len(vivos))
        ocupados.update(historico)
        autorizado = reg.limpeza_autorizada and reg.dono in cfg["donos_permitidos"]
        if not autorizado:
            vetados.update(vivos)
        for ident, proc in vivos.items():
            if autorizado:
                autorizados[ident].append((reg, historico[ident]))
                if categoria and permitido(proc, snap) and _clientes_da_arvore(proc, snap, vivos):
                    candidatos.setdefault(ident, Candidato(proc, categoria, reg, historico[ident]))
    for ident in vetados:
        autorizados.pop(ident, None)
        candidatos.pop(ident, None)
    return arvores, autorizados, ocupados, candidatos


def _clientes_da_arvore(proc, snap, vivos):
    clientes = snap.console_clientes.get(proc.pid)
    return not clientes or clientes <= {p.pid for p in vivos.values()}


def _avaliar_consoles(snap, antigo, cfg, autorizados, ocupados, candidatos, avisar):
    vistos = {}
    for pid, categoria in sorted(snap.consoles.items()):
        avisar(categoria, "aviso", MOTIVOS[categoria], 1)
        proc = snap.processos.get(pid)
        if proc is None or not permitido(proc, snap):
            continue
        ident = proc.identidade
        nome_esperado = "openconsole.exe" if categoria == CONSOLES[0] else "conhost.exe"
        if _nome(proc.nome) != nome_esperado:
            continue
        donos = autorizados.get(ident, ())
        if donos:
            reg, profundidade = donos[0]
            if not snap.console_clientes.get(pid):
                candidatos.setdefault(ident, Candidato(proc, categoria, reg, profundidade))
            continue
        if ident in ocupados or snap.processos_sem_consulta:
            continue
        chave = f"{categoria}:{ident}"
        primeiro = antigo.get(chave, snap.ts)
        vistos[chave] = primeiro
        if (cfg["consoles_sem_dono"] == "limpar" and chave in antigo
                and snap.ts - primeiro >= cfg["confirmacao_s"]):
            candidatos[ident] = Candidato(proc, categoria, None, 0)
    return vistos


def _pct(ocupado, total):
    return round(min(100, 100 * ocupado / total), 2) if total > 0 and ocupado >= 0 else None


def _avaliar_recursos(snap, antigo, cfg, avisar):
    cpu = snap.cpu_pct
    if cpu is None and snap.cpu_host and antigo.get("cpu_host"):
        atual, total = snap.cpu_host
        anterior, total_anterior = antigo["cpu_host"]
        cpu = _pct(atual - anterior, total - total_anterior)
    cpu_alta = antigo.get("cpu_alta", 0) + 1 if cpu is not None and cpu > cfg["cpu_total_max_pct"] else 0
    if cpu_alta >= cfg["cpu_passes"]:
        avisar("cpu_total_alta", "aviso", "CPU total acima do limite em passes consecutivos", 1)
    if snap.ram_livre_gb is not None and snap.ram_livre_gb < cfg["ram_livre_min_gb"]:
        severidade = "critico" if snap.ram_livre_gb < cfg["ram_livre_critico_gb"] else "aviso"
        avisar("ram_livre_baixa", severidade, "RAM física livre abaixo do limite", 1)
    if snap.ram_uso_pct is not None and snap.ram_uso_pct > cfg["ram_uso_max_pct"]:
        avisar("ram_uso_alto", "aviso", "Uso de RAM acima do limite", 1)
    if snap.vram_gb is not None and snap.vram_gb > cfg["vram_max_gb"]:
        avisar("vram_alta", "aviso", "Uso de VRAM dedicada acima do limite", 1)
    for livre in snap.disco.values():
        if livre < cfg["disco_livre_min_gb"]:
            severidade = "critico" if livre < cfg["disco_livre_critico_gb"] else "aviso"
            avisar("disco_livre_baixo", severidade, "Unidades fixas abaixo do limite de espaço", 1)
    amostras, grupos, nomes = {}, Counter(), {}
    for proc in snap.processos.values():
        if proc.memoria is not None and proc.memoria > cfg["proc_ram_max_gb"] * GIB:
            avisar("proc_ram_alta", "aviso", "Processos acima do limite de RAM", 1)
        if proc.identidade and proc.cpu is not None:
            prev = antigo.get("cpu_processos", {}).get(proc.identidade)
            pct = _pct(proc.cpu - prev[0], (snap.ts - antigo["ts"]) * 10_000_000
                       * snap.cpu_logicos) if prev else None
            seguidos = prev[1] + 1 if pct is not None and pct > cfg["proc_cpu_max_pct"] else 0
            amostras[proc.identidade] = [proc.cpu, seguidos]
            if seguidos >= cfg["cpu_passes"]:
                avisar("proc_cpu_alta", "aviso", "Processos acima do limite de CPU em passes consecutivos", 1)
        familia = _familia(proc.nome)
        if familia and proc.cmdline:
            chave = familia, chave_comando(proc.nome, proc.cmdline, snap.perfil)
            grupos[chave] += 1
            nomes[chave] = _nome(proc.nome)
    duplicatas = []
    for (familia, hash_comando), qtd in sorted(grupos.items()):
        if qtd > cfg["duplicatas"][familia]:
            avisar(f"duplicata_{familia}", "aviso", "Processos em grupos com comandos equivalentes", qtd)
            duplicatas.append({"familia": familia, "hash": hash_comando, "qtd": qtd,
                               "nome": sanitizar(nomes[familia, hash_comando])})
    recursos = {"ram_livre_gb": snap.ram_livre_gb, "ram_uso_pct": snap.ram_uso_pct, "cpu_pct": cpu,
                "vram_gb": snap.vram_gb,
                "vram_motivo": (snap.vram_motivo or "sem_amostra") if snap.vram_gb is None else None,
                "disco": [{"unidade": unidade, "livre_gb": livre}
                          for unidade, livre in sorted(snap.disco.items())]}
    return recursos, cpu_alta, amostras, duplicatas


def _avaliar_servidores(snap, antigo, cfg, avisar):
    inicio = {}
    for pid, ip, porta in sorted(snap.escutas - snap.consumidas):
        proc = snap.processos.get(pid)
        if proc is None or proc.identidade is None:
            continue
        chave = f"{proc.identidade}:{ip}:{porta}"
        inicio[chave] = antigo.get(chave, snap.ts)
        if snap.ts - inicio[chave] > cfg["servidor_ocioso_s"]:
            avisar("servidor_sem_consumidor", "aviso", "Escutas locais sem consumidor observado", 1)
    return inicio


def avaliar(snap: Snapshot, registros=(), anterior=None, cfg=None, *, limpar=False, dry_run=False):
    """Calcula o resumo, os candidatos ordenados e o próximo estado sem I/O."""
    cfg = PADROES if cfg is None else cfg
    anterior = anterior or {}
    if snap.ts < anterior.get("ts", 0):
        anterior = {"execucoes": {chave: {"arvore": item["arvore"]}
                                 for chave, item in anterior.get("execucoes", {}).items()}}
    anomalias = {}

    def avisar(codigo, severidade, resumo, qtd):
        if qtd:
            item = anomalias.setdefault(codigo, {"codigo": codigo, "severidade": severidade,
                                                 "resumo": resumo, "qtd": 0})
            item["qtd"] += qtd
            if severidade == "critico":
                item["severidade"] = severidade

    recursos, cpu_alta, amostras, duplicatas = _avaliar_recursos(snap, anterior, cfg, avisar)
    execucoes, donos, ocupados, candidatos = _avaliar_execucoes(
        snap, registros, anterior.get("execucoes", {}), cfg, avisar)
    consoles = _avaliar_consoles(snap, anterior.get("consoles", {}), cfg, donos, ocupados,
                                 candidatos, avisar)
    escutas = _avaliar_servidores(snap, anterior.get("escutas", {}), cfg, avisar)
    inventario = anterior.get("inventario", {})
    if snap.inventario is not None:
        inventario = {"ts": snap.ts, "dados": snap.inventario}
    relatado = inventario.get("dados", {chave: [] for chave in ("temporarios", "caches", "worktrees")})
    avisar("temporarios_antigos", "info", "Diretórios com temporários antigos observados",
           sum(item["antigos"] > 0 for item in relatado["temporarios"]))
    avisar("caches_grandes", "info", "Caches acima do limite observado",
           sum(item["bytes"] >= cfg["cache_grande_gb"] * GIB for item in relatado["caches"]))
    avisar("worktrees_abandonadas", "info", "Worktrees com idade acima do limite",
           len(relatado["worktrees"]))
    cmdlines_ausentes = sum(not p.cmdline for p in snap.processos.values() if p.pid not in (0, 4))
    if "cmdline_indisponivel" in snap.falhas or cmdlines_ausentes:
        avisar("cmdline_indisponivel", "info", "Linhas de comando indisponíveis",
               cmdlines_ausentes or 1)
    for falha in sorted(set(snap.falhas) - {"cmdline_indisponivel"}):
        avisar(falha, "info", "Coleta ou leitura local incompleta", 1)
    if len(candidatos) > cfg["max_encerramentos"]:
        avisar("limite_de_limpeza_excedido", "critico", "Total de candidatos acima do limite por passe",
               len(candidatos))
    contagens = {codigo: item["qtd"] for codigo, item in anomalias.items()}
    contagens.update(processos=len(snap.processos), processos_sem_consulta=snap.processos_sem_consulta,
                     candidatos_limpeza=len(candidatos))
    resumo = {"v": 1, "ts": iso(snap.ts), "host_ok": not snap.falhas, "estado": "ok",
              "modo": {"limpar": limpar, "dry_run": dry_run}, "recursos": recursos,
              "contagens": contagens, "acoes": [], "recuperado": {"processos": 0, "ram_mb": 0},
              "anomalias": [anomalias[codigo] for codigo in sorted(anomalias)], "relatado_apenas": relatado}
    ordem = sorted((replace(c, console=snap.consoles.get(c.processo.pid)) for c in candidatos.values()),
                   key=lambda c: (-c.profundidade, c.processo.pid))
    novo = {"v": 1, "ts": snap.ts, "execucoes": execucoes, "consoles": consoles,
            "escutas": escutas, "cpu_host": snap.cpu_host, "cpu_alta": cpu_alta,
            "cpu_processos": amostras, "inventario": inventario, "duplicatas_log": duplicatas}
    return resumo, ordem, novo


def revalidar(candidato, atual, original, estado, cfg):
    """Reconfere vínculo, proteção, condição e progresso no snapshot pré-encerramento."""
    proc = atual.processos.get(candidato.processo.pid)
    if (proc is None or proc.identidade != candidato.processo.identidade
            or _nome(proc.nome) != _nome(candidato.processo.nome) or not permitido(proc, atual)):
        return False
    reg = candidato.registro
    if candidato.categoria in CONSOLES:
        if atual.consoles.get(proc.pid) != candidato.categoria or atual.console_clientes.get(proc.pid):
            return False
        if reg is None:
            return cfg["consoles_sem_dono"] == "limpar" and not atual.processos_sem_consulta
    if reg is None or not reg.limpeza_autorizada or reg.dono not in cfg["donos_permitidos"]:
        return False
    anterior = estado["execucoes"][_chave_registro(reg)]
    _, vivos, incerta = arvore(atual, reg, anterior)
    if proc.identidade not in vivos or not _clientes_da_arvore(proc, atual, vivos):
        return False
    if candidato.categoria == CONCLUIDO:
        return reg.estado == "concluida" and atual.ts - reg.concluida_em > cfg["graca_concluida_s"]
    if candidato.categoria == ORFAO:
        raiz = _vivo(atual, reg.raiz_pid, reg.raiz_criacao)
        lancador = (True if reg.lancador_pid is None else
                    _vivo(atual, reg.lancador_pid, reg.lancador_criacao))
        return (reg.estado == "em_execucao" and (raiz is False or lancador is False)
                and not incerta and atual.saidas.get(reg.id) == original.saidas.get(reg.id)
                and all(p.cpu is not None and p.cpu == anterior["cpu"].get(ident)
                        for ident, p in vivos.items()))
    return True


def aplicar(resumo, candidatos, cfg, encerrar=None):
    """Gera ações de observação/simulação ou chama somente pelo caminho autorizado."""
    modo = resumo["modo"]
    excedeu = len(candidatos) > cfg["max_encerramentos"]
    for candidato in candidatos[:cfg["max_encerramentos"]] if excedeu else candidatos:
        proc = candidato.processo
        acao = "candidato"
        resultado = "limite_excedido" if excedeu else "observado"
        mb = 0
        if not excedeu and modo["limpar"]:
            acao = "simular" if modo["dry_run"] else "encerrar"
            resultado = "encerraria" if modo["dry_run"] else encerrar(candidato)
        if resultado == "encerrado":
            mb = round((proc.memoria or 0) / 1024 ** 2, 2)
            resumo["recuperado"]["processos"] += 1
            resumo["recuperado"]["ram_mb"] += mb
            categorias = {candidato.categoria, candidato.console}
            for anomalia in resumo["anomalias"]:
                if anomalia["codigo"] in categorias and anomalia["qtd"]:
                    anomalia["qtd"] -= 1
        resumo["acoes"].append({"categoria": candidato.categoria, "pid": proc.pid,
                                "nome": sanitizar(_nome(proc.nome)), "acao": acao, "resultado": resultado,
                                "justificativa": MOTIVOS[candidato.categoria], "recuperado_mb": mb})
    resumo["anomalias"] = [a for a in resumo["anomalias"] if a["qtd"]]
    falhas = Counter(a["resultado"] for a in resumo["acoes"])
    if falhas["encerrado"]:
        resumo["anomalias"].append({"codigo": "limpeza_concluida", "severidade": "info",
                                   "resumo": "Processos encerrados com identidade confirmada",
                                   "qtd": falhas["encerrado"]})
    if falhas["acesso_negado"]:
        resumo["anomalias"].append({"codigo": "acesso_negado", "severidade": "info",
                                   "resumo": "Acesso negado durante a limpeza", "qtd": falhas["acesso_negado"]})
    if falhas["erro"]:
        resumo["host_ok"] = False
        resumo["anomalias"].append({"codigo": "falha_limpeza", "severidade": "info",
                                   "resumo": "Falha durante a limpeza", "qtd": falhas["erro"]})
    resumo["recuperado"]["ram_mb"] = round(resumo["recuperado"]["ram_mb"], 2)
    return bool(falhas["acesso_negado"] or falhas["erro"])


def decidir_alerta(resumo, anterior, cfg, falha=False):
    avisos = [a["codigo"] for a in resumo["anomalias"] if a["severidade"] == "aviso"]
    contadores = {codigo: anterior.get(codigo, 0) + 1 for codigo in avisos}
    alerta = (falha or any(a["severidade"] == "critico" for a in resumo["anomalias"])
              or any(n >= cfg["persistencia_alerta"] for n in contadores.values()))
    resumo["estado"] = "alerta" if alerta else "atencao" if avisos or not resumo["host_ok"] else "ok"
    return contadores


def _ler_objeto(caminho: Path, padrao: dict | None = None) -> dict:
    invalido = object()
    dados = read_json(caminho, invalido)
    if dados is invalido and padrao is not None and not caminho.exists():
        return padrao
    if not isinstance(dados, dict):
        raise ValueError("Arquivo JSON ausente ou inválido")
    return dados


def _caminho_registro(pasta: Path, id_: str) -> Path:
    if not _id_valido(id_):
        raise ValueError("ID de registro inválido")
    return pasta / "registro" / f"{id_}.json"


def ler_registros(pasta: Path) -> tuple[list[Registro], bool]:
    registros, invalido = [], False
    for caminho in sorted((pasta / "registro").glob("*.json")):
        try:
            reg = registro_de_json(_ler_objeto(caminho), caminho.stem)
            if reg.saida_path and not Path(reg.saida_path).is_absolute():
                reg = replace(reg, saida_path=str((pasta / reg.saida_path).absolute()))
            registros.append(reg)
        except (OSError, ValueError):
            invalido = True
    return registros, invalido


def registrar(pasta, id_, dono, raiz, lancador, saida, autorizar, ler_criacao):
    caminho = _caminho_registro(pasta, id_)
    if caminho.exists() or type(raiz) is not int or raiz <= 0 or (lancador is not None and lancador <= 0):
        raise ValueError("ID já registrado ou PID inválido")
    dados = {"v": 1, "id": id_, "dono": dono, "raiz_pid": raiz,
             "raiz_criacao": ler_criacao(raiz), "lancador_pid": lancador,
             "lancador_criacao": ler_criacao(lancador) if lancador is not None else None,
             "criado_em": iso(time.time()), "estado": "em_execucao",
             "concluida_em": None, "limpeza_autorizada": autorizar}
    if saida:
        dados["saida_path"] = str(Path(saida).absolute())
    registro_de_json(dados, id_)
    atomic_write_json(caminho, dados)


def concluir(pasta, id_):
    caminho = _caminho_registro(pasta, id_)
    dados = _ler_objeto(caminho)
    reg = registro_de_json(dados, id_)
    if reg.estado != "concluida":
        dados.update(estado="concluida", concluida_em=iso(time.time()))
        atomic_write_json(caminho, dados)


@contextmanager
def trava(pasta):
    """Trava o arquivo persistente antes de ler ou renovar o recibo da posse."""
    pasta.mkdir(parents=True, exist_ok=True)
    with (pasta / "higiene.lock").open("a+b") as arquivo:
        arquivo.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(arquivo.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise ValueError("Outro passe de higiene está em execução") from exc
        else:
            import fcntl
            try:
                fcntl.flock(arquivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("Outro passe de higiene está em execução") from exc
        try:
            # Uma trava do SO ativa nunca é tomada, mesmo após os 10 min do recibo.
            arquivo.truncate(0)
            arquivo.write(f'{{"pid":{os.getpid()},"hora":"{iso(time.time())}","validade_s":600}}'.encode())
            arquivo.flush()
            yield
        finally:
            if os.name == "nt":
                arquivo.seek(0)
                msvcrt.locking(arquivo.fileno(), msvcrt.LK_UNLCK, 1)


def gravar_log(pasta, dados):
    logs = pasta / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    class Handler(RotatingFileHandler):
        def handleError(self, record):
            raise

    handler = Handler(logs / "higiene.log", maxBytes=512 * 1024, backupCount=5, encoding="utf-8")
    try:
        linha = json.dumps(dados, ensure_ascii=False, separators=(",", ":"))
        handler.emit(logging.makeLogRecord({"msg": linha, "levelno": logging.INFO}))
    finally:
        handler.close()


def _gravar_alerta(pasta, resumo):
    caminho = pasta / "ALERTA.json"
    anterior = _ler_objeto(caminho, {})
    if resumo["estado"] == "alerta":
        atomic_write_json(caminho, resumo | {"desde": anterior.get("desde", resumo["ts"])})
    elif resumo["estado"] == "ok" and anterior:
        resolvido = pasta / "ALERTA.resolvido.json"
        os.replace(caminho, resolvido)
        atomic_write_json(resolvido, anterior | {"resolvido_em": resumo["ts"]})


def executar(pasta, caminho_cfg, coletar, terminar, *, limpar=False, dry_run=False):
    """Executa um passe sob a trava. O coletor e o executor são injetáveis."""
    cfg = configuracao(_ler_objeto(caminho_cfg) if caminho_cfg is not None
                       else _ler_objeto(pasta / "higiene.json", {}))
    anterior = _ler_objeto(pasta / "estado.json", {})
    if anterior and anterior.get("v") != 1:
        raise ValueError("Versão de estado de higiene inválida")
    registros, invalido = ler_registros(pasta)
    snap = coletar(registros, cfg, anterior)
    if invalido:
        snap = replace(snap, falhas=(*snap.falhas, "registro_invalido"))
    resumo, candidatos, novo = avaliar(snap, registros, anterior, cfg, limpar=limpar, dry_run=dry_run)
    duplicatas = novo.pop("duplicatas_log")
    # Preserva as identidades observadas antes de fechar qualquer processo.
    atomic_write_json(pasta / "estado.json", novo | {"avisos": anterior.get("avisos", {})})

    def verificar_e_encerrar(candidato):
        if invalido or "processos_indisponiveis" in snap.falhas:
            return "condicao_mudou"
        atuais, registros_invalidos = ler_registros(pasta)
        if registros_invalidos or registros != atuais:
            return "condicao_mudou"
        return terminar(candidato, snap, novo, cfg, atuais)

    falha = aplicar(resumo, candidatos, cfg, verificar_e_encerrar)
    novo["avisos"] = decidir_alerta(resumo, anterior.get("avisos", {}), cfg, falha)
    gravar_log(pasta, resumo | ({"duplicatas": duplicatas} if duplicatas else {}))
    _gravar_alerta(pasta, resumo)
    atomic_write_json(pasta / "estado.json", novo)
    return resumo, 2 if not resumo["host_ok"] else int(resumo["estado"] == "alerta")
