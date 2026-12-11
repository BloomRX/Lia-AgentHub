import json
import sys

import pytest

from lia_agenthub import __main__ as entrada
from lia_agenthub.adapters import higiene, higiene_windows


@pytest.mark.parametrize("sem_console", [False, True])
def test_despacha_higiene_sem_iniciar_hub(tmp_path, monkeypatch, capsys, sem_console):
    def impedir_inicializacao(*args, **kwargs):
        pytest.fail("O subcomando higiene não deve iniciar o Hub.")

    monkeypatch.setattr(entrada, "AgentHub", impedir_inicializacao)
    monkeypatch.setattr(higiene_windows, "coletar", lambda *_: higiene.Snapshot(1000))
    with monkeypatch.context() as patch:
        if sem_console:
            patch.setattr(sys, "stdout", None)
            patch.setattr(sys, "stderr", None)
        assert entrada.main(["higiene", "--once", "--json", "--dir-higiene", str(tmp_path)]) == 0

    resumo = json.loads((tmp_path / "logs/higiene.log").read_text(encoding="utf-8"))
    assert resumo["estado"] == "ok"
    if not sem_console:
        assert json.loads(capsys.readouterr().out) == resumo
