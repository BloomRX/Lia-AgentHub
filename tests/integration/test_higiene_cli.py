import json
import sys
from pathlib import Path

import pytest

from lia_agenthub import cli
from lia_agenthub.adapters import higiene as h
from lia_agenthub.adapters import higiene_windows as win


def _json_obj(caminho):
    return json.loads(caminho.read_text(encoding="utf-8"))


def _schema_confere(valor, schema):
    tipos = {"object": dict, "array": list, "string": str, "integer": int,
             "number": (int, float), "boolean": bool, "null": type(None)}
    if "type" in schema:
        nomes = schema["type"]
        nomes = [nomes] if isinstance(nomes, str) else nomes
        assert any(type(valor) in (tipos[n] if isinstance(tipos[n], tuple) else (tipos[n],)) for n in nomes)
    if "const" in schema:
        assert valor == schema["const"]
    if "enum" in schema:
        assert valor in schema["enum"]
    if schema.get("format") == "date-time":
        h.instante(valor)
    if type(valor) in (int, float):
        assert schema.get("minimum", -float("inf")) <= valor <= schema.get("maximum", float("inf"))
    if isinstance(valor, list):
        for item in valor:
            _schema_confere(item, schema["items"])
    if isinstance(valor, dict):
        assert set(schema.get("required", ())) <= valor.keys()
        for chave, item in valor.items():
            regra = schema.get("properties", {}).get(chave, schema.get("additionalProperties", True))
            assert regra is not False, chave
            if isinstance(regra, dict):
                _schema_confere(item, regra)


@pytest.fixture
def rodar(tmp_path, capsys, monkeypatch):
    pasta = tmp_path / "higiene"
    monkeypatch.setenv("LIA_HIGIENE_DIR", str(pasta))
    schema = _json_obj(Path(__file__).parents[2] / "docs/schemas/higiene-resumo-v1.schema.json")

    def chamar(*args):
        codigo = cli.main(["higiene", "--once", "--json", *args])
        captura = capsys.readouterr()
        assert not captura.err
        linha, = captura.out.splitlines()
        dados = json.loads(linha)
        _schema_confere(dados, schema)
        return codigo, dados

    return pasta, chamar, schema


def _registra(rodar, monkeypatch):
    pasta, chamar, _ = rodar
    monkeypatch.setattr(win, "ler_criacao", lambda pid: pid * 10)
    assert chamar("--registrar", "--id", "a", "--dono", "studio", "--raiz-pid", "100",
                  "--lancador-pid", "90", "--autorizar-limpeza")[0] == 0
    assert chamar("--concluir", "a")[0] == 0
    dados = _json_obj(pasta / "registro/a.json")
    assert (dados["raiz_criacao"], dados["lancador_criacao"], dados["estado"]) == (1000, 900, "concluida")
    assert chamar("--concluir", "a")[0] == 0
    assert _json_obj(pasta / "registro/a.json")["concluida_em"] == dados["concluida_em"]
    ts = h.instante(dados["concluida_em"]) + 200
    processo = h.Processo(100, 90, "worker.exe", 1000, 0, 1024 ** 2,
                          cmdline=r"worker --token TOP_SECRET --key OUTRA_CHAVE")
    monkeypatch.setattr(win, "coletar", lambda *_: h.Snapshot(ts, {100: processo}))


def test_registro_observacao_dry_run_e_limpeza(rodar, monkeypatch):
    pasta, chamar, _ = rodar
    _registra(rodar, monkeypatch)
    chamadas = []

    def encerrar(candidato, *_):
        chamadas.append(candidato.processo.pid)
        return "encerrado"

    monkeypatch.setattr(win, "terminar", encerrar)
    assert chamar()[1]["acoes"][0]["resultado"] == "observado"
    assert chamar("--limpar", "--dry-run")[1]["acoes"][0]["resultado"] == "encerraria"
    assert chamadas == []
    codigo, resumo = chamar("--limpar")
    assert codigo == 0 and chamadas == [100]
    assert resumo["recuperado"] == {"processos": 1, "ram_mb": 1.0}
    assert not (pasta / "ALERTA.json").exists()
    log = (pasta / "logs/higiene.log").read_text(encoding="utf-8")
    assert all(x not in log for x in ("TOP_SECRET", "OUTRA_CHAVE", "--token", "--key"))
    assert json.loads(log.splitlines()[-1]) == resumo


@pytest.mark.parametrize(("resultado", "codigo"), [("acesso_negado", 1), ("erro", 2)])
def test_falha_de_limpeza_alerta_imediato(rodar, monkeypatch, resultado, codigo):
    pasta, chamar, schema = rodar
    _registra(rodar, monkeypatch)
    monkeypatch.setattr(win, "terminar", lambda *_: resultado)
    recebido, resumo = chamar("--limpar")
    assert recebido == codigo and resumo["estado"] == "alerta"
    assert resumo["acoes"][0]["resultado"] == resultado
    alerta = _json_obj(pasta / "ALERTA.json")
    _schema_confere(alerta, schema)
    assert alerta == resumo | {"desde": resumo["ts"]}


def test_persistencia_alerta_resolucao_critico_e_coleta_incompleta(rodar, monkeypatch):
    pasta, chamar, schema = rodar
    amostras = iter([
        h.Snapshot(1000, ram_livre_gb=1.8), h.Snapshot(1001, ram_livre_gb=1.8),
        h.Snapshot(1002, ram_livre_gb=1.8), h.Snapshot(1003, ram_livre_gb=1.8),
        h.Snapshot(1004, falhas=("tcp_indisponivel",)), h.Snapshot(1005, ram_livre_gb=5),
        h.Snapshot(1006, ram_livre_gb=0.5),
    ])
    monkeypatch.setattr(win, "coletar", lambda *_: next(amostras))
    for _ in range(2):
        assert chamar()[0] == 0 and not (pasta / "ALERTA.json").exists()
    assert chamar()[0] == 1
    desde = _json_obj(pasta / "ALERTA.json")["desde"]
    assert chamar()[0] == 1 and _json_obj(pasta / "ALERTA.json")["desde"] == desde
    assert chamar()[0] == 2 and (pasta / "ALERTA.json").is_file()
    assert chamar()[0] == 0 and not (pasta / "ALERTA.json").exists()
    resolvido = _json_obj(pasta / "ALERTA.resolvido.json")
    _schema_confere(resolvido, schema)
    assert resolvido["desde"] == desde and resolvido["resolvido_em"] == h.iso(1005)
    assert chamar()[0] == 1


def test_config_diretorio_explicito_e_lock(rodar, monkeypatch, tmp_path):
    pasta, chamar, _ = rodar
    alternativa = tmp_path / "alt"
    cfg = tmp_path / "cfg.json"
    cfg.write_text('{"ram_livre_min_gb": 4, "persistencia_alerta": 1}', encoding="utf-8")
    monkeypatch.setattr(win, "coletar", lambda *_: h.Snapshot(1000, ram_livre_gb=3))
    assert chamar("--config", str(cfg), "--dir-higiene", str(alternativa))[0] == 1
    assert (alternativa / "ALERTA.json").is_file() and not pasta.exists()
    with h.trava(pasta):
        assert chamar()[0] == 2
    (pasta / "higiene.lock").write_text('{"pid":123,"hora":"2001-01-01T00:00:00+00:00"}', encoding="utf-8")
    assert chamar()[0] == 0


def test_pythonw_sem_streams_grava_log(tmp_path, monkeypatch):
    monkeypatch.setattr(win, "coletar", lambda *_: h.Snapshot(1000))
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", None)
        patch.setattr(sys, "stderr", None)
        assert cli.main(["higiene", "--once", "--json", "--dir-higiene", str(tmp_path)]) == 0
    assert json.loads((tmp_path / "logs/higiene.log").read_text(encoding="utf-8"))["estado"] == "ok"


def test_registro_invalido_e_config_malformado(rodar, monkeypatch):
    pasta, chamar, _ = rodar
    assert chamar("--registrar", "--id", "../escape", "--dono", "studio", "--raiz-pid", "100")[0] == 2
    assert not (pasta / "escape.json").exists()
    (pasta / "higiene.json").write_text("{", encoding="utf-8")
    monkeypatch.setattr(win, "coletar", lambda *_: pytest.fail("Coleta com configuração inválida"))
    assert chamar()[0] == 2
