"""Janela nativa de acompanhamento, sem servidor nem ponte de execução."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
import sys
from threading import Event

from .. import APP_NAME
from ..adapters.execution_observation import TaskObservation
from ..adapters.platform_check import aplicar_controle_de_rede, detect_webview2
from ..adapters.supervised_execution import ExecutionError

STATES = {
    "queued": "Na fila", "running": "Em validação", "completed": "Concluída",
    "failed": "Falhou", "cancelled": "Cancelada",
}
CODES = {
    "cancelled": "Cancelada pelo consumidor", "grant-expired": "Autorização expirada",
    "execution-timeout": "Prazo de execução excedido", "execution-failed": "Falha na validação",
}
COUNTS = {"error": "Erros", "warning": "Avisos", "review": "Para revisar", "info": "Informações"}
UTC_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def render_document(css: str, data: dict | None, *, unavailable: bool = False) -> str:
    body = '<p class="muted">Carregando a tarefa autorizada…</p>'
    if unavailable:
        body = '<p class="notice bad" role="status">Tarefa indisponível para acompanhamento.</p>'
    if data is not None:
        code = CODES.get(data["code"])
        summary = f'<p class="chip info">{escape(STATES[data["state"]])}</p>'
        if code:
            summary += f'<p class="notice warn">{escape(code)}</p>'
        details = ""
        if data["counts"] is not None:
            counts = "".join(f'<dt>{label}</dt><dd>{data["counts"][key]}</dd>' for key, label in COUNTS.items())
            details = f'<section class="card"><h2>Resultado da validação estrutural</h2><dl class="kv">{counts}</dl></section>'

        events = []
        for event in data["events"]:
            at = UTC_EPOCH + timedelta(seconds=event["at"])
            stamp = at.strftime("%d/%m/%Y %H:%M:%S UTC")
            state = STATES[event["state"]]
            reason = CODES.get(event["code"])
            label = f"{state} · {reason}" if reason else state
            events.append(f'<li><strong>{escape(label)}</strong> <time datetime="{at.isoformat()}">{stamp}</time></li>')
        history = f'<ol>{"".join(events)}</ol>' if events else '<p class="muted">Ainda sem eventos registrados.</p>'
        body = f'''<section class="card">
          <h2>Validação de Skill</h2>{summary}
          <dl class="kv"><dt>Operação</dt><dd><code>{escape(data["capability"])}</code></dd>
          <dt>Tarefa</dt><dd><code>{escape(data["taskId"])}</code></dd></dl>
          </section>{details}
          <section class="card"><h2>Eventos registrados</h2>{history}</section>'''

    return f'''<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{APP_NAME} · Operação supervisionada</title>
<style>{css}
main {{ max-width: 860px; }} main .card {{ margin: .8rem 0; }}
main .chip {{ width: fit-content; margin: 0; }} li time {{ color: var(--muted); }}
</style></head><body><main>
<h1>Operação supervisionada</h1>
<p class="muted">Somente leitura da tarefa autorizada. Atualiza a partir do estado registrado pelo Hub.</p>
{body}</main></body></html>'''


def open_observation(observer: TaskObservation, resources: Path) -> None:
    # Autorize no ledger antes de iniciar a janela, inclusive em máquinas
    # sem runtime. O caminho indisponível é igual para ID ausente ou alheio.
    observer.read()
    if sys.platform != "win32" or not detect_webview2().available:
        raise ExecutionError("unavailable", "O acompanhamento requer WebView2 no Windows.")

    try:
        import webview

        css = (resources / "static" / "app.css").read_text(encoding="utf-8")
        aplicar_controle_de_rede()
        window = webview.create_window(f"{APP_NAME} · Operação supervisionada",
                                       html=render_document(css, None), width=820, height=760,
                                       min_size=(480, 500), text_select=True)
        rendered = Event()

        def poll() -> None:
            if not window.events.loaded.wait(10) or webview.renderer != "edgechromium":
                window.destroy()
                return
            previous = object()
            while not window.events.closed.is_set():
                try:
                    current = observer.read()
                except ExecutionError:
                    current = None
                if current != previous and not window.events.closed.is_set():
                    try:
                        window.load_html(render_document(css, current, unavailable=current is None))
                    except webview.WebViewException:
                        if not window.events.closed.is_set():
                            window.destroy()
                        return
                    rendered.set()
                    previous = current
                window.events.closed.wait(2)

        webview.start(poll, gui="edgechromium")
        if not rendered.is_set():
            raise ExecutionError("unavailable", "Não foi possível abrir a janela WebView2.")
    except Exception as exc:
        raise ExecutionError("unavailable", "Não foi possível abrir a janela WebView2.") from exc
