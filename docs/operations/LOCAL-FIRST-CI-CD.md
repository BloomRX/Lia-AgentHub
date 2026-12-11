# CI/CD local-first — política compartilhada de desenvolvimento

**Diretriz operacional solicitada pelo responsável em 2026-12-05.** Escopo: Hub, hosts Lia e projetos consumidores, no desenvolvimento, QA e release. A adoção é incremental, com evidências por projeto. Este documento não instala runners, não altera billing, não aprova release e não modifica a autoridade de execução dos hosts. Complementa [AGENTS.md](../../AGENTS.md), o [fluxo de branches e releases](../BRANCH-AND-RELEASE-FLOW.md) e a política de retenção existente.

## 1. Regras obrigatórias

- Local-first: use os scripts e gates existentes para lint, tipos, testes, builds intermediários e homologação no ambiente de destino. Se uma tarefa precisa de outra plataforma, ambiente limpo ou validação independente, justifique e selecione o executor apropriado.
- Orçamento adicional de CI/CD: zero. É proibido disparar GitHub Actions que gere cobrança, inclusive por computação, cache ou artefatos. Antes de qualquer execução remota, confirme que ela cabe nos limites gratuitos; se não for possível confirmar, use um executor local adequado ou registre o gate como BLOCKED. Não altere orçamento, método de pagamento, visibilidade, plano ou proteção de branch sem autorização humana específica.
- Publicar um checkpoint autorizado não equivale a integrar ou lançar. Preserve commits em referências revisáveis, com SHA e estado dos gates. Se a política impedir o push, preserve backup recuperável e registre a exceção. Evite pilhas locais crescentes sem checkpoint; publique incrementos coerentes sem disparos redundantes, quando permitido.
- Não falsifique status, checks, logs, aprovação ou execução. Gate obrigatório indisponível é BLOCKED, não PASS. Não use marcadores de skip, alteração de nomes de jobs, execução manual de status ou remoção de proteções para contornar verificações.
- Não transforme repositórios privados em públicos para obter CI gratuito; não exporte código, credenciais ou evidências privadas a serviços ou destinos não autorizados.

## 2. Seleção de execução

| Trabalho | Preferência | Condição |
| --- | --- | --- |
| Lint, tipos, testes unitários, análise incremental | Local | Scripts existentes, dependências fixadas, escopo justificado |
| Integração, build e QA de destino | Local controlado | Ambiente e entradas reais, evidência por SHA |
| CI de repositório público | Local | Runner padrão hospedado somente para gate obrigatório ou validação independente justificada, com custo zero confirmado e sem material privado |
| CI de repositório privado | Local; runner isolado após piloto | Validação independente conforme gates; uso remoto incluído quando justificado |
| Testes multiplataforma, segurança e release | Ambiente adequado, limpo e controlado | Gate completo, revisão e autorização conforme política |

A computação elegível dos runners padrão em repositórios públicos e dos self-hosted é gratuita segundo a documentação do GitHub consultada em 2026-12-05. Isso não torna armazenamento, runners maiores, energia ou infraestrutura ilimitados. Revalide as condições vigentes; confira o consumo e os descontos separadamente. Não atribua causa a bloqueio de cobrança sem evidência.

## 3. Auditoria e otimização de workflows

Antes de alterar YAML, inventarie os workflows ativos, gatilhos push/pull_request/schedule/workflow_dispatch, filtros, matriz, jobs obrigatórios, runners, dependências, duração, cache, artefatos, retenção e execuções duplicadas. Verifique regras de proteção e dependências de publicação. Se a API não mostrar uma configuração, registre UNKNOWN.

- Defina a validação mínima por tipo de mudança (documentação, código, contrato, segurança, dependências, integração e release). Escale o escopo quando não for possível provar a independência. Não substitua a suíte completa de integração/release por testes parciais.
- Evite que push e PR repitam trabalhos equivalentes para a mesma revisão. Agrupe por workflow/ref ou PR e use cancelamento de execuções obsoletas apenas onde for seguro. Não cancele release, migração ou operação não idempotente por uma nova alteração.
- Prefira seleção de jobs dentro de um gate estável quando filtros de workflow puderem deixar checks obrigatórios pendentes. Teste mudanças de documentação, código, dependências, falha, cancelamento e merge; não aceite skip como evidência de teste executado.
- Use cache com chaves de plataforma, arquitetura, runtime e lockfile; não reutilize caches de origem não confiável em execução privilegiada. Evite downloads, builds e testes repetidos sem diferença material. Limite timeout, concorrência e matrizes conforme evidência.
- Retenha logs, relatórios e artefatos mínimos conforme a política de retenção. Não apague dados exclusivos nem reduza evidência exigida por segurança, auditoria ou release.
- Compare antes/depois em janela e workload equivalentes: execuções iniciadas/canceladas, jobs, duração, custo reportado, consumo de armazenamento, CPU/RAM/GPU/VRAM/disco/rede local, taxa de falhas e cobertura dos gates. Não declare economia de tokens ou dinheiro sem medição correspondente.

## 4. Self-hosted runners — piloto condicionado

Nenhum runner é instalado por esta diretriz. O host mantém autoridade sobre provisionamento e execução. Primeiro audite a alternativa de testes locais sem serviço persistente; depois proponha um piloto de runner isolado, somente para repositórios privados e fluxos explicitamente autorizados.

Requisitos mínimos antes de habilitar: conta sem privilégio administrativo, ambiente dedicado e preferencialmente efêmero, acesso restrito a checkout e temporários próprios, sem perfil pessoal, chaves, cofre, sessões, tokens amplos ou diretórios de outros projetos; escopo de rede e permissões mínimos, credenciais de vida curta, checkout de revisão confiável, ações de terceiros revisadas e fixadas, logs sanitizados, limpeza entre jobs e possibilidade de revogação. Nunca execute PRs/forks externos não confiáveis em runner próprio. Não use pull_request_target para executar código não confiável com privilégios.

Comece com uma tarefa pesada por máquina, reserve margem para uso interativo e ajuste por medições. Se não houver isolamento demonstrável, mantenha testes locais controlados e registre BLOCKED para o runner. Runner offline não autoriza desativar checks. Documente o procedimento de rollback e desregistro antes do piloto.

## 5. Coordenação, evidência e interrupções

O agente coordenador mantém uma fila por projeto e recurso, utilizando a preparação e o handoff existentes de Alethe V19 e lia-agent-orchestration. O Hub governa e distribui a política; não se torna executor arbitrário de CI nem dependência obrigatória dos aplicativos distribuídos.

Estados de trabalho: READY, RUNNING, WAITING_EXTERNAL, BLOCKED, WAITING_HUMAN, VALIDATED e INTEGRATED. Em espera por CI, aprovação, pagamento ou runner, registre dependência, responsável e próxima ação; avance tarefas independentes, sem polling excessivo ou loops de encerramento. Se nenhuma tarefa autorizada estiver viável, produza checkpoint e solicite pausa; nunca declare objetivo global concluído por causa de um bloqueio.

Recibo mínimo de validação: projeto/ref/SHA, árvore limpa ou alterações exatas, finalidade e gate, comandos, ambiente/runtime/lockfiles, entradas e hashes relevantes, executor, data, resultado e código de saída, logs/artefatos essenciais, duração, métricas disponíveis e pendências. Reutilização exige revisão/entradas/ambiente/gate compatíveis e justificativa verificável; não substitui um check remoto obrigatório nem comprova aprovação humana.

## 6. Repasse aos projetos e aceite

O Hub é a fonte de referência desta regra de trabalho, não um novo módulo de produto. Na próxima missão de cada projeto/host, o coordenador deve:

1. Recuperar seletivamente esta política e fixar o SHA da revisão consultada; acrescentar referência curta ao AGENTS.md ou instrução compartilhada equivalente. Não copiar a política integral em todo repositório.
2. Inventariar os workflows, proteções e scripts locais; classificar PUBLIC/PRIVATE, baseline de consumo, gates obrigatórios e bloqueios. Usar somente dados publicáveis em repositórios públicos.
3. Propor e aplicar em branch própria os ajustes autorizados, preservando nomes/semântica de gates e trabalho paralelo. Não alterar billing, proteção ou runner sem autorização específica.
4. Validar localmente e, quando aplicável, em ambiente independente. Registrar testes não executados e razões. Comparar redução de execuções/recursos sem reduzir cobertura.
5. Entregar ao Hub recibo de adoção com projeto, SHA da política, SHA da implementação, referência à evidência, status (PENDING, AUDITED, CANDIDATE, VALIDATED, ADOPTED ou BLOCKED), responsável e próxima ação. Manter recibos privados no destino autorizado.

Ordem inicial: desbloquear a preservação dos checkpoints e QA do projeto afetado; auditar o Hub como referência; depois aplicar aos demais produtos e consumidores conforme custo, risco e capacidade. Projetos públicos continuam elegíveis para runners padrão; não migrá-los a runner pessoal. Pesquisa somente leitura não dispara workflows de produto. Adoção não é presumida: cada projeto precisa de confirmação própria.

Critério de aceite: nenhum gasto adicional de CI/CD e nenhuma cobrança de GitHub Actions; nenhuma proteção enfraquecida; resultados rastreáveis; execução redundante reduzida com medição; gates completos preservados nos pontos exigidos; política referenciada pelos consumidores; bloqueios e validações humanas pendentes explicitados.

## Referências oficiais

Consultadas em 2026-12-05; revalidar em caso de mudança de serviço.

- [Billing and usage](https://docs.github.com/en/actions/concepts/billing-and-usage)
- [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
- [Workflow syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)
- [Secure use reference](https://docs.github.com/en/actions/reference/security/secure-use)
- [Managing access to self-hosted runners](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/manage-access)
