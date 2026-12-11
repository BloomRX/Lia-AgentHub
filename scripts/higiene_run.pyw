"""Aciona a CLI de higiene a partir de um checkout do Lia Agent Hub."""
import os
import sys
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path


if __name__ == "__main__":
    src = str(Path(__file__).resolve().parents[1] / "src")
    if src not in sys.path:
        sys.path.insert(0, src)

    with ExitStack() as pilha:
        if sys.stdout is None or sys.stderr is None:
            descarte = pilha.enter_context(open(os.devnull, "w", encoding="utf-8"))
            if sys.stdout is None:
                pilha.enter_context(redirect_stdout(descarte))
            if sys.stderr is None:
                pilha.enter_context(redirect_stderr(descarte))

        from lia_agenthub.__main__ import main

        raise SystemExit(main(["higiene", *sys.argv[1:]]))
