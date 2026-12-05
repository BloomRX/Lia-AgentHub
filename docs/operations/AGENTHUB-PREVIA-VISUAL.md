# Prévia visual do Agent Hub no Windows

Abra `scripts/preview-windows.cmd` no checkout candidato. O script utiliza
o Python da `.venv` do checkout e verifica pywebview e WebView2. A biblioteca,
os logs e o perfil WebView2 ficam sob `.devhome/preview-agenthub/`.

Se o checkout ainda não tem o ambiente local, execute na raiz:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[webview,dev]'
```

Para verificar uma capacidade, abra **Importar**, indique um arquivo ou pasta
de teste e use **Simular** ou **Importar**. Revise a capacidade na quarentena.
Use **Revisar promoção** para ver a decisão e **Confirmar promoção** para
incluí-la na biblioteca. Para acompanhar uma validação já aberta pelo
consumidor autorizado, use o [contrato local](../architecture/SUPERVISED-EXECUTION-V1.md#acompanhamento-nativo-no-windows).

As referências do Stitch são candidatas. O catálogo e a quarentena R12 usam
`node_6754999820932553445` e o acompanhamento usa `node_6960890197634865382`.
No mesmo projeto Stitch `16024010420848713258`, as referências R13 para
avaliação são catálogo e quarentena `node_14015898447874906025`, execução
e auditoria `node_5936809430297974905` e contexto `node_17813509741767091474`.
O acompanhamento mostra eventos e resultados reais da validação. Métricas
de contexto e telemetria geral ficam pendentes de contrato e aceite visual.
