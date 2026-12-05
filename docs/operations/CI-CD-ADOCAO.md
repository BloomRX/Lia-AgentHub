# Adoção da política de CI/CD local-first

Registro por projeto da [política](LOCAL-FIRST-CI-CD.md), revisão `5cc4064` (PR #11, em revisão). Estados da seção 6. Por este repositório ser público, projetos privados aparecem só com estado e ponteiro; o recibo completo fica no próprio projeto. Atualizado em 2026-12-05 por Claude (coordenação); integração continua com o Codex.

| Projeto | Visibilidade | Estado | Implementação | Evidência e pendência | Próxima ação |
| --- | --- | --- | --- | --- | --- |
| Lia-Forge | privado | CANDIDATE | `cc12b70` (branch `claude/forge-drape-morph`) | Recibo em `memory-bank/padroes.md` do projeto | Ver recibo |
| Lia-Project | público | VALIDATED | `9550fb6` (PR #72, integrada em `3b14d5b`) | 4/4 checks aprovados; sem medição de consumo antes e depois | Passar a ADOPTED após a política (PR #11) ser integrada e a referência apontar para a `main` |
| Lia-Studio | público | CANDIDATE | `2e7376a` (PR #6) | YAML e diff locais; contrato 2/2 aprovado na PR | Autorização de merge do responsável |
| Lia-AgentHub | público | CANDIDATE | esta branch | `tests.yml` cancela run anterior da mesma PR; gatilhos preservados | Revisão do Codex |
| Stitch-Design-Hub | privado | CANDIDATE | `79a2b48` (PR #1) | Só documentação; nenhum workflow ativo | Revisão do responsável |
| Lia-Research | público | PENDING | — | Somente leitura; não dispara workflow de produto | Referência na próxima missão do projeto |

## Runners próprios

BLOCKED para todos. Não há runner registrado e não há isolamento demonstrado no computador de desenvolvimento, de uso pessoal. Projetos públicos permanecem nos runners padrão do GitHub. Um piloto exige máquina ou VM dedicada, conta sem privilégio e autorização específica.

## Duplicação ainda não tratada

- DevFlow (Lia-Project) e `tests.yml` (Hub): branch `arena/**` com PR aberta roda por `push` e por `pull_request`. Mantido porque o push cobre branch sem PR (e, no Hub, o pacote Windows depende dele).
- Não há medição de antes e depois: os workflows alterados ainda precisam de uma janela de uso comparável.
