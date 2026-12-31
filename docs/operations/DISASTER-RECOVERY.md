# Recuperação de ambiente, portabilidade e reinstalação — ecossistema Lia

**Data:** 2026-12-31. **Estado:** requisito de recuperação registrado a pedido do responsável; implementação e homologação por produto pendentes. Documento transversal de trabalho, não autorização de instalação, execução de migração ou release. Complementa [armazenamento e portabilidade](../architecture/DATA-STORAGE-AND-PORTABILITY.md), [retenção de trabalho](../../AGENTS.md) e [CI/CD local-first](LOCAL-FIRST-CI-CD.md).

## 1. Cenário obrigatório de recuperação

Reinstalar o sistema operacional sem perder o volume de dados deve permitir instalar o aplicativo novamente, localizar ou selecionar os dados preservados, verificar a compatibilidade, recuperar as preferências e retomar as operações. O operador reautentica contas quando necessário. A mudança de usuário, SID, letra de unidade ou idioma do Windows não pode exigir reconstrução manual de toda a infraestrutura.

Objetivo: perda do SO não deve significar perda de trabalho ou do cadastro operacional. Perda física do volume de dados é outro cenário, que exige backup independente. Uma cópia em outra partição do mesmo disco não é backup contra falha física.

## 2. Requisitos comuns

| ID | Requisito |
|---|---|
| DR-01 | Separar instalação, estado persistente, dados do usuário, caches descartáveis e credenciais. Permitir raiz de dados configurável, inclusive fora do volume do SO; não depender de letra, nome de usuário ou caminho absoluto fixo. |
| DR-02 | Exportar e importar configurações não secretas com versão de schema, IDs estáveis, manifesto de conteúdo, integridade, dependências e caminhos relativos ou remapeáveis. Detectar layouts anteriores e fazer preview antes de importar. |
| DR-03 | Preservar projetos, preferências, catálogos, bancos autoritativos, histórico necessário, filas, missões, checkpoints, reservas e referências de build segundo o produto. Caches e índices derivados devem ser reconstruíveis. |
| DR-04 | Inventariar dependências por versão, origem, integridade e local de instalação. Bootstrap idempotente com diagnóstico de ausências, idioma/locale, PATH e permissões. Instalações que realmente exigirem privilégio solicitam aprovação uma vez, com log e erro legível; sem loop de elevação. |
| DR-05 | Credenciais isoladas por conta, armazenadas pelo host/provedor em mecanismo adequado. Exportação normal nunca inclui tokens, senhas, cookies, chaves ou arquivos de autenticação. Reautenticação guiada quando cofre/credencial estiver vinculada ao usuário ou SO anterior; sem supor portabilidade de login. |
| DR-06 | Backup consistente, verificável e limitado ao necessário. Oferecer destino escolhido pelo operador, inclusive outro dispositivo; dados privados protegidos e restauração testada. Não enviar a nuvem sem escolha expressa, nem publicar em Git dados pessoais, credenciais ou assets comerciais. |
| DR-07 | Migração transacional: validar espaço, versão, integridade, permissões, conflitos e destinos antes de escrever; preservar origem e backup anterior, oferecer rollback e impedir sobrescritas silenciosas. Não tomar posse recursiva de volumes ou remover ACLs para forçar a leitura. |
| DR-08 | Diagnóstico e relatório sanitizado: o que foi encontrado, recuperado, recriado, bloqueado, exige login ou precisa de instalação. Diferenciar autenticação, isolamento, dependência e execução de missão. |
| DR-09 | Recuperação de operações deve reconciliar tarefas interrompidas, locks, cotas, concessões e efeitos externos. Não repetir commits, gastos, publicação ou execução não idempotente sem verificar estado anterior. Concessões expiradas ou de outra identidade não são reativadas automaticamente. |
| DR-10 | Bloquear execução autônoma até o preflight do isolamento e das dependências passar. Manter limites de projeto, leitura, escrita, rede e credenciais. Provar no host real; falha nunca autoriza desabilitar sandbox nem aceitar fallback mais fraco automaticamente. |

## 3. Hosts de agentes e Windows

- Lia Studio e Lia Conductor preservam cadastros de perfis, papéis/modelos, rotas, cotas, referências a credenciais, fila e estados de missão em armazenamento recuperável. Cada perfil mantém identidade e autenticação independentes.
- Para Codex no Windows, avaliar MXC como backend preferencial quando suportado, segundo a [documentação oficial](https://learn.chatgpt.com/docs/windows/windows-sandbox). Não presumir que o backend escolhido no arquivo de configuração é o efetivamente utilizado; inspecionar diagnóstico e executar sondas por perfil. Backends legados são alternativas somente se satisfizerem todas as permissões requeridas; preservar o funcionamento do desktop existente.
- Verificar leitura/escrita permitidas na raiz autorizada, bloqueio de leitura e escrita em arquivos-isca externos, proteção do login próprio e alheio, rede por nome e IP conforme política, e processos filhos. Usar fixtures sintéticas, nunca segredos reais. Verificar executáveis/dependências necessários dentro do isolamento.
- Os apps não devem administrar usuários internos de sandbox de ferramentas externas por scripts improvisados. Usar interfaces suportadas e diagnosticar falhas de propriedade antes de tentar instalação/elevação.
- Execução de engines e builds respeita o orçamento e as reservas do coordenador; worktrees são permitidas quando justificadas, mas não multiplicam projetos pesados, editores ou builds simultâneos sem autorização. Ajustar o contrato de execução em vez de reduzir o isolamento.

## 4. Distribuição de responsabilidades

| Consumidor | Escopo principal |
|---|---|
| Lia Project / Desktop | Configurações, avatares, voz, memória, cofre, bootstrap e UX de recuperação; preservar a autoridade do usuário sobre dados privados. |
| Lia Studio | Projetos, perfis, preferências, histórico operacional, catálogo e conexão opcional com o Conductor. |
| Lia Conductor | Instalação CLI, persistência de contas e fila, cotas, regras, leases, agendamento, logs, compatibilidade e retomada segura. |
| Lia Agent Hub | Biblioteca, proveniência, coleções, decisões de confiança, export/import e índices regeneráveis; credenciais permanecem no host. |
| Lia Forge | Projetos, receitas, workflows, assets autorais, presets, manifesto de ferramentas e modelos, recuperação de jobs. |
| Lia Research | Documentação, decisões, evidências, catálogo e instruções de reprodução; verificar objetos e referências Git. |
| Jogos, Labs e demais consumidores | Dados específicos do projeto e instruções de reconstrução. Gestão de contas/orquestração permanece na infraestrutura apropriada. |

Reutilizar soluções existentes e contratos pequenos. Não criar um aplicativo central obrigatório de backup nem impor dependência de runtime do Hub aos demais produtos.

## 5. Gate de homologação sem formatar o computador real

Em VM descartável, snapshot ou perfil de teste controlado, com dados sintéticos:

1. Criar estado representativo, arquivos únicos, banco, preferências, checkpoint e tarefa em andamento conforme escopo do app. Gerar backup com manifesto, versões e hashes.
2. Simular perda do volume do SO mantendo o volume de dados. Reinstalar em ambiente limpo e variar caminho/letra, usuário/SID e locale. Não executar formatação real ou mudança de ACL na máquina pessoal.
3. Escolher raiz preservada ou backup, verificar dependências e integralidade, revisar o plano de migração, reautenticar pelo fluxo oficial e validar as permissões efetivas.
4. Confirmar preferências, dados e IDs estáveis; reconstrução de caches; retomar apenas operações autorizadas e reconciliadas. Repetir a mesma recuperação para verificar idempotência.
5. Simular dependência ausente, backup inválido, versão incompatível, volume insuficiente, login expirado, isolamento indisponível e interrupção durante migração. A operação deve falhar de forma segura, com logs sanitizados e possibilidade de rollback.
6. Registrar tempo até o ambiente operacional (RTO medido), perda de dados observada desde o último backup válido (RPO medido), intervenções manuais, hashes, versões, comandos, testes PASS/FAIL/BLOCKED e pendências. Não declarar RTO/RPO garantidos sem medida e aprovação de metas por produto.

Aceite mínimo: dados preservados recuperáveis, configurações relevantes restauradas sem reconstrução manual, login apenas quando necessário, integridade verificada, nenhuma ação externa duplicada, nenhum segredo exposto e nenhuma proteção reduzida. Falha mantém a frente afetada bloqueada; demais trabalhos seguros podem continuar.

## 6. Adoção incremental

Cada coordenador deve inventariar o que já existe e o que falta na próxima manutenção do respectivo app, registrar a revisão desta política, responsável, prioridade, gate e evidência por SHA. Não interromper desenvolvimento de jogos para uma migração geral; primeiro corrigir bloqueios operacionais e depois aplicar o padrão nas próximas versões.

Recibo: produto, revisão da política, versão/SHA da implementação, classes de dados, método de backup/restore, resultado de homologação, limitações e responsável. Status iniciais **PENDING**. Nenhum produto recebe aprovação de recuperação apenas por existir este documento.
