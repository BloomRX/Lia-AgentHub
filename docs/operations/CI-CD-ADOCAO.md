# Adoção da política de CI/CD local-first

Registro por projeto da [política](LOCAL-FIRST-CI-CD.md), revisão `58c5afe` na `main` (merge da PR #11). Estados da seção 6. Por este repositório ser público, projetos privados aparecem só com estado e ponteiro; o recibo completo fica no próprio projeto. Atualizado em 2026-12-11.

| Projeto | Visibilidade | Estado | Implementação | Evidência e pendência | Próxima ação |
| --- | --- | --- | --- | --- | --- |
| Lia-Forge | privado | CANDIDATE | `cc12b70` (branch `claude/forge-drape-morph`) | Recibo em `memory-bank/padroes.md` do projeto | Ver recibo |
| Lia-Project | público | VALIDATED | `9550fb6` (PR #72, integrada em `3b14d5b`) | 4/4 checks aprovados; sem medição de consumo antes e depois | Passar a ADOPTED após a referência à política apontar para a `main` |
| Lia-Studio | público | ADOPTED | PR #6, integrada em `abaa4d4` | Gate local Windows: `python -m unittest discover -s tests -p "test_forge_animation.py"` (9 OK, código 0) e `node --test tests/test_forge_animation_webview.mjs` (3/3, código 0). Workflow só em PR e push na `main`, com cancelamento de run obsoleto | Medir execuções remotas numa janela comparável |
| Lia-AgentHub | público | ADOPTED | PR #12 (`scripts/gate.ps1`) | `powershell -NoProfile -File scripts/gate.ps1 -PythonExe <python com pytest> -Receipt <recibo.json>`: documentação, compilação, pytest e varredura de segredos PASS, código 0, Windows/Python 3.12.10. `tests.yml` cancela run anterior da mesma PR e preserva os gatilhos | Medir execuções remotas numa janela comparável |
| Stitch-Design-Hub | privado | ADOPTED | PR #1, integrada em `46277a2` | Sem workflow; gate local Windows `node --test tests/readonly-proxy.test.mjs` (11/11, código 0) | — |
| Lia-Research | público | PENDING | — | Somente leitura; não dispara workflow de produto | Referência na próxima missão do projeto |

## Runners próprios

BLOCKED para todos. Não há runner registrado e não há isolamento demonstrado no computador de desenvolvimento, de uso pessoal. Projetos públicos permanecem nos runners padrão do GitHub. Um piloto exige máquina ou VM dedicada, conta sem privilégio e autorização específica.

## Duplicação ainda não tratada

- DevFlow (Lia-Project) e `tests.yml` (Hub): branch `arena/**` com PR aberta roda por `push` e por `pull_request`. Mantido porque o push cobre branch sem PR (e, no Hub, o pacote Windows depende dele).
- Não há medição de antes e depois: os workflows alterados ainda precisam de uma janela de uso comparável.
