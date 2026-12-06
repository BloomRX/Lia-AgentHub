# Capacidades nativas de engines e ferramentas

Revisão de 6 de dezembro de 2026. O [inventário inicial v1](evidence/native-engine-capabilities.inventory.json) contém 23 referências P0–P2 e usa `complete: false`. Repositórios, documentação de fornecedor e observações de hosts têm coberturas diferentes. Use o inventário para encontrar candidatos e consulte as evidências da combinação exata de engine, projeto, host e versão antes de habilitar seu uso.

## Contratos e classificação

O [contrato de inventário](../architecture/CAPABILITY-INVENTORY-CONTRACT.md) define o envelope e a identidade. O [contrato de host e distribuição](../architecture/CAPABILITY-HOST-AND-DISTRIBUTION-CONTRACT.md) deixa permissões, segredos e execução no consumidor. A [governança central](../architecture/CENTRAL-CAPABILITY-GOVERNANCE.md) rege curadoria, revisões e distribuição. O recebimento passa pelo [intake](INVENTORY-INTAKE.md), com teto `inventoried`.

| O que foi identificado | Representação |
| --- | --- |
| Função nativa ou API do produto | `resource`, com `details.delivery` indicando integração ou API nativa. |
| Plugin ou extensão do fornecedor | `plugin`, origem oficial e identificador do plugin quando publicado. |
| Integração de terceiro com relação oficial comprovada | Tipo efetivo do contrato e origem de terceiro. Evidência do vínculo e mantenedor separados. |
| Integração comunitária | Tipo efetivo e origem comunitária, incluindo repositório, versão e mantenedor quando conhecidos. |
| Skill oficial, comunitária ou Lia | `agent-skill` somente com artefato identificável. Preserve autoria, formato, versão, hash e termos do artefato. |
| Servidor, ferramenta MCP e toolset | `mcp-server`, `mcp-tool` para uma ferramenta com nome qualificado e identidade própria, `resource` para um toolset de referência. |
| CLI | `cli`, com origem, versão, interfaces e dependências. |
| Documentação de referência | Evidência vinculada ao registro. O esquema v1 também pode reter um tipo de referência pendente para triagem. |

`details.maturity` preserva a fase observada ou documentada. Proposta, experimental, estável e descontinuada são qualificações distintas. `documented` e `stable-docs` descrevem a fonte consultada, e `candidate` marca triagem inicial. Instalação e configuração permanecem `unknown` no lote inicial. Datas ou rótulos como «oficial» não concedem confiança. Licença declarada e direito de distribuir código, plugins, assets e documentação são avaliados separadamente. Campos desconhecidos conservam o que a fonte declarou.

## P0 · Unreal Engine

| Capacidade | Interface e efeito | Destino inicial |
| --- | --- | --- |
| Unreal MCP | Plugin oficial experimental `ModelContextProtocol`, com Toolset Registry. Streamable HTTP, endpoint padrão documentado `http://127.0.0.1:8000/mcp`, alterável no editor. Sem autenticação própria. A lista de origens HTTP tem função distinta das permissões do usuário. | Studio para inspeção e QA. Forge avalia toolsets de assets. Desktop só sob demanda e com escopo específico. |
| Unreal Assistant | Painel experimental e ponte ACP para agentes compatíveis. O editor documenta Claude Code, Codex, Cursor e OpenCode no painel. Configurar um cliente MCP externo é um fluxo separado. | Studio avalia em perfil separado, com rede e conta mantidas no host. |
| Fab Toolset | Toolset oficial documentado na prévia 5.9 para busca no Fab. Serviços, contas, licenças por asset e eventual pagamento exigem revisão separada da integração MCP. | Forge e Studio, referência inicial. Aquisição e acesso à rede continuam fora do piloto. |
| Unreal Agent Skills Registry | Registro nativo para Skills de engine, projeto e plugins, com descoberta de Markdown e registro programático em C++ ou Python. Há exemplo oficial de skill para posicionar atores e referência à extensão Claude `create-toolset`; ambos exigem revisão própria antes de receber payload, instalar ou executar. | Studio e Forge; referência do mecanismo. Nenhuma Skill de fornecedor é redistribuída neste lote. |
| Python Editor Script Plugin e Editor Utilities | API `unreal`, scripts e widgets no editor. Servem para inspeção, importação, criação e edição de assets, atores e propriedades conforme a API e o estado do editor. Scripts e utilities podem gravar no projeto. | Studio e Forge, sob controle do host. |
| Unreal Build Tool e Unreal Automation Tool | UBT compila targets e depende da toolchain/plataforma. UAT automatiza operações como build, cook e staging. Logs e resultados dependem do target e da configuração. | Studio, no adapter existente. |
| Automation Framework | Editor, command line e testes de automação conforme o tipo de teste. Separar testes com editor, commandlets e testes que dependem de renderização. | Studio para QA. Forge para validação de assets quando houver projeto de teste. |

O catálogo por instância pode incluir Blueprints, materiais, animação, PCG, Sequencer, áudio e QA. Verifique os toolsets realmente expostos na sessão. O protocolo fornece `list_toolsets`, `describe_toolsets` e `describe_tools` para reduzir o escopo. `call_tool` despacha o destino qualificado e pode alcançar operações de escrita. Uma lista permissiva para o dispatcher não serve como autorização. Recursos e prompts têm cobertura própria no protocolo: a documentação descreve APIs de recursos, mas sem provedores nativos de conteúdo, e não oferece prompts. Toolsets de builds empacotadas ficam fora desta rodada. [Unreal MCP](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor) · [Notas de prévia 5.9](https://dev.epicgames.com/documentation/unreal-engine/unreal-engine-5-9-preview-release-notes) · [Fab no editor](https://dev.epicgames.com/documentation/unreal-engine/fab-window-in-unreal-engine)

Evidências por camada:

- **Política do fornecedor.** A documentação e as notas oficiais situam o MCP experimental na UE 5.8. O método funciona com o editor aberto, o plugin presente e o listener habilitado. `5.7` e anteriores permanecem desconhecidas para este MCP. As referências históricas de UBT, UAT e testes têm requisitos por release e não dependem desse plugin. [Notas de versão](https://dev.epicgames.com/documentation/unreal-engine/unreal-engine-5-9-release-notes) · [Automação do editor](https://dev.epicgames.com/documentation/unreal-engine/scripting-and-automating-the-unreal-editor) · [Automation Framework](https://dev.epicgames.com/documentation/unreal-engine/automation-system-user-guide-in-unreal-engine)
- **Evidência restrita de consumidor.** Em uma janela dedicada com UE 5.9.0 CL 60738873 houve negociação e descoberta seletiva. O cliente de teste realizou uma leitura e uma alteração em objeto descartável, depois restaurou o estado e verificou o encerramento. Codex CLI 0.164.0 comprovou recuperação do schema de leitura nessa sessão. Claude Code não foi homologado nela. Esta evidência delimita uma instância, sem declarar compatibilidade verificada para o Studio.
- **Evidência do Studio.** O checkpoint Windows `e15caf28aaee88119f31e47727a41c06807a2b2c` registra identificação da Unreal 5.9, adapter de build e automação e 40 testes. Parte da evidência de UBT usa fixture. O registro do projeto ainda não comprova conexão MCP nessa instalação. [Checkpoint do Studio](https://github.com/BloomRX/Lia-Studio/commit/e15caf28aaee88119f31e47727a41c06807a2b2c)
- **Descoberta passiva nesta estação.** O cadastro `HKCU:\Software\Epic Games\Unreal Engine\Builds` levou ao `Engine/Build/Build.version` da UE 5.9.0 CL 60738873. Uma busca restrita a `Engine/Plugins` encontrou um `ModelContextProtocol.uplugin` com `VersionName=1.0`, `IsExperimentalVersion=true` e `EnabledByDefault=true`. O padrão do descritor não comprova habilitação no projeto, listener ou conexão. As entradas 5.7 e 5.8 do cadastro da máquina não forneceram outro `Build.version` legível pelo procedimento. A presença utilizável dessas versões continua desconhecida.
- **Validação do Hub.** A recepção do manifesto, a classificação, a proveniência e o descritor são verificáveis pelo contrato. O teste do descritor deixa `connectivityVerified: false`. O SHA-256 do exemplo do Hub tem escopo UTF-8 com quebras LF. Ele não identifica binários nem plugins da Epic.

O exemplo de [descritor](../examples/unreal-mcp/mcp.json) usa apenas nomes de ferramentas de descoberta e dados do endpoint padrão. O [bloco de configuração](../examples/unreal-mcp/client-config.example.json) é o formato genérico `mcpServers` do Hub. Para Codex, revise o TOML gerado pelo editor para a versão do cliente em uso. Para Claude Code, revise o JSON gerado e o escopo de projeto do cliente. Aponte a configuração somente à instância confirmada e mantenha-a desabilitada até o aceite do operador. A disponibilidade do plugin não garante permissão de rede, ausência de custo do modelo, licença de assets ou suporte em todos os sistemas. A observação local disponível cobre Windows. [Integrações de agentes no Unreal](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor)

## P1 · Godot, Unity e Blender

| Produto | Superfície oficial e limites | Studio | Forge |
| --- | --- | --- | --- |
| Godot | CLI do editor e export, `--headless` quando aplicável, `EditorPlugin`, API do editor e GDExtension. O catálogo inicial tem CLI e API. MCP e Skills de fornecedor permanecem sem evidência. O MIT declarado é da engine. Plugins, templates, assets e addons precisam de origem e termos próprios. [CLI](https://docs.godotengine.org/en/stable/tutorials/editor/command_line_tutorial.html) · [Plugins do editor](https://docs.godotengine.org/en/stable/tutorials/plugins/editor/making_plugins.html) | Importação, export, smoke tests e automação autorizada. Registrar templates e versão exata. | Inspeção e validação de assets em projetos de referência. |
| Unity | Editor batch mode e APIs de editor, Unity CLI e Unity Pipeline. A Unity descontinuou o **servidor MCP** do pacote AI Assistant no editor e documenta o MCP da Unity CLI como sucessor. Exige Editor 6.0 LTS ou posterior e projeto em execução para as operações do editor. Preservar os dois IDs e verificar requisitos da CLI e da versão do pacote. Test Framework e Profiler têm escopos próprios. [Migração oficial](https://docs.unity.com/en-us/unity-cli/replace-mcp-server-unity-cli) · [Argumentos do Editor](https://docs.unity3d.com/Manual/EditorCommandLineArguments.html) | Revisar migração, build, testes e perfis em fixture. | Importação, validação de assets e pipeline mediante pacote e projeto confirmados. |
| Blender | CLI em segundo plano, API Python `bpy` e MCP experimental mantido pelo Blender Lab como integração externa para Blender 5.1+. Servidor e add-on têm registros próprios. Nenhuma Skill de fornecedor identificada nesta rodada. [CLI](https://docs.blender.org/manual/en/latest/advanced/command_line/arguments.html) · [API Python](https://docs.blender.org/api/current/) · [Blender Lab MCP](https://www.blender.org/lab/mcp-server/) | Inspeção de assets e verificação de conversões. | Geometria, UVs, materiais, rigging, animação, compositing e exportação. |

- A Unity mantém a Skill oficial `unity-cli`, fixada no inventário em `1.3.0` e no commit de origem. O plugin oficial para Claude Code e Codex oferece a mesma família de Skills. A referência à mesma Skill é reaproveitada. O plugin, a Skill, a CLI e o servidor MCP mantêm identidades próprias. A Unity Companion License é declarada para os artefatos governados, com redistribuição pendente de revisão das condições. A Skill declara acesso a Bash; o host decide a concessão efetiva. [Unity CLI e plugin](https://docs.unity.com/en-us/unity-cli/use-unity-cli) · [Skill fixada](https://github.com/Unity-Technologies/skills/blob/32c972ac38dca9d1324eb6dd7f906aa9c4c7f827/skills/unity-cli/SKILL.md)
- O servidor do Blender Lab usa stdio com o cliente, e o add-on recebe as chamadas em um socket TCP separado. O fornecedor alerta para a execução de Python gerado pelo modelo sem proteções próprias para os dados acessíveis. A referência fica disponível para inspeção. Configuração e homologação ficam pendentes de uma decisão de segurança do host. A GPL-3.0-or-later declarada nos manifestos acompanha os componentes, com redistribuição pendente de revisão. [Documentação do Blender Lab](https://www.blender.org/lab/mcp-server/) · [Manifesto do servidor](https://projects.blender.org/lab/blender_mcp/src/commit/5181fa06d5c601e910eb680a0012d20d1203b8d5/mcp/manifest.json)

Fixe versão e SO por observação no host. CLI, APIs, plugins, documentação e integrações comunitárias mantêm identidades distintas. A confirmação futura de um MCP ou uma Skill oficial não muda automaticamente a classe de um registro anterior. A recusa de uma versão ou configuração no Studio também não decide a compatibilidade no Forge.

## P2 · Ferramentas complementares

Consultei o Resource Catalog do Lia Research por produto e função, com resultados colapsados e limitados. A busca por `Unreal MCP` no tipo plugin não forneceu um registro oficial inequívoco. As buscas por Blender, Unity, animação, áudio e reconstrução trouxeram candidatos; coincidências textuais não demonstram cobertura. Nenhuma evidência LR com identidade confirmada foi encontrada para vincular a este lote. Os mantenedores devem anexar os IDs LR quando houver correspondência de artefato e revisão. [Metodologia do Resource Catalog](https://github.com/BloomRX/Lia-Research/blob/arena/7cf9c65e-lia-research/catalog/RESOURCE-INVENTORY.md)

| Área | Candidatos e próximo recorte |
| --- | --- |
| 2D, texturas e materiais | Krita Python API no inventário para avaliação no Forge. Blender e ferramentas da engine cobrem parte de materiais e geometria. Verificar exportação de canais, perfis de cor e licenças dos assets. [Krita](https://docs.krita.org/en/user_manual/python_scripting/introduction_to_python_scripting.html) |
| Modelagem 3D, rigging, animação e VFX | Reusar Blender e toolsets de engine já listados. Expandir por formato, operações de leitura e validação e, só depois, escrita reversível. Registrar custo de render e exigências de GPU por fixture. |
| Áudio, SFX e audiovisual | FFmpeg CLI no inventário para inspeção e transcodificação local. Revisar codecs, configuração da build e licença de redistribuição. Mapear autoria de áudio e SFX com o Research em rodada própria. [FFmpeg](https://ffmpeg.org/ffmpeg.html) |
| Reconstrução 3D | Meshroom como referência de pipeline em fila do Forge. Fixar pipeline, hardware, dependências opcionais e licenças das entradas. [Meshroom](https://meshroom-manual.readthedocs.io/en/latest/) |
| Testes e profiling | Reutilizar Unreal Automation Framework, Unreal Insights, Unity Test Framework/Profiler e medições por CLI. Cadastrar integrações de perfil separadamente quando revisão, tipo de captura e consumidor estiverem definidos. [Unreal Insights](https://dev.epicgames.com/documentation/unreal-engine/unreal-insights-in-unreal-engine) · [Unity Profiler](https://docs.unity3d.com/Manual/Profiler.html) |

## Descoberta passiva e entrada no catálogo

1. **Limitar o escopo.** O host fornece SO, raízes ou projeto autorizados e os produtos de interesse. Consulte primeiro Research, registros no Hub e evidências recentes do próprio host. Use filiação a fornecedor e versão para evitar duplicação.
2. **Ler somente metadados locais selecionados.** Em Windows, checar cadastro local ou metadados de arquivo de instalação e `Build.version` da Unreal. Inspecionar por lista permitida `.uproject`, `.uplugin`, manifests/locks do Unity, `project.godot` e manifests de plugins, manifests do Blender e localização conhecida de CLIs. Preferir versão embutida a iniciar programa com `--version`. Para Skills oficiais, registrar o manifesto ou referência e termos, sem carregar instruções ou código. Evitar links, reparse points e caminhos fora das raízes selecionadas. O processo não precisa ler ambientes completos, perfis privados, arquivos `.env` ou credenciais.
3. **Relatar estado local por host.** Registre separadamente `unknown`, `not-installed`, `incompatible`, `installed-disabled`, `editor-closed`, `configured` ou `running-unverified` quando houver constatação. A ausência em uma raiz parcial deixa o estado desconhecido. Um processo visível, se o host consultar a tabela local, continua sem prova de prontidão ou de identidade MCP. Evite sondagem de portas, handshake e consultas ao serviço durante a descoberta. Preserve hora, versão, origem da leitura e efeito esperado, com caminhos livres de identificadores privados.
4. **Formar um candidato.** Use o envelope v1 com `complete: false`, identidade estável, revisão nova e evidências do método passivo. Relacione versão, sistema operacional, dependências, requisitos de conta, custos, efeitos de leitura/escrita, rede, compatibilidade e termos conhecidos. Use `unknown` ou deixe o campo opcional ausente se faltar evidência. Para exportar, preserve apenas referências, hashes no escopo correto e configuração revisável.
5. **Revisar e receber.** Confira colisões, depreciações e licença. Resolva divergências com a fonte de origem. Via UI, use **Inventário → Simular → Receber**, ou via CLI, aponte `--home` ao catálogo designado:

   ```bash
   python -m lia_agenthub.cli inventory preview docs/operations/evidence/native-engine-capabilities.inventory.json --json
   python -m lia_agenthub.cli inventory receive docs/operations/evidence/native-engine-capabilities.inventory.json --commit --json
   python -m lia_agenthub.cli inventory state --json
   ```

6. **Entregar ao host.** Distribua o manifesto, o ID e a revisão, os requisitos de compatibilidade e o exemplo em revisão. A liberação de operações, os segredos e qualquer sessão pertencem ao consumidor. A entrada de referência funciona mesmo com o produto ausente e não cria uma dependência de runtime do Hub.

Na primeira rodada a coleta de evidências locais é um procedimento e a entrada é automatizada pelo intake já existente. Não há scanner novo no Hub. Se um consumidor automatizar a coleta, valide separadamente caminhos/rótulos de origem, fixture de app ausente, versões incompatíveis, manifestos incompletos, plugin desabilitado e editor fechado, sem iniciar o software.

Com uma raiz de instalação local já selecionada e conferida pelo operador, as leituras Windows abaixo reproduzem o método usado nesta estação.

```powershell
Get-Content -LiteralPath (Join-Path $engineRoot 'Engine/Build/Build.version') -Raw |
    ConvertFrom-Json | Select-Object MajorVersion, MinorVersion, PatchVersion, Changelist
rg --files --hidden -g 'ModelContextProtocol.uplugin' -- (Join-Path $engineRoot 'Engine/Plugins')
Get-Content -LiteralPath $descriptorPath -Raw | ConvertFrom-Json |
    Select-Object FriendlyName, VersionName, IsExperimentalVersion, EnabledByDefault
Get-FileHash -LiteralPath $descriptorPath -Algorithm SHA256 | Select-Object Hash
```

`$descriptorPath` é o caminho do manifesto escolhido na listagem. O hash do descritor encontrado foi `42b9ca813b400136f91606a62575a7125129f470ef572e3ef811e9d8e8e12c94`. O teste de descoberta não iniciou o editor e não consultou a porta MCP.

O recebimento inicial em Windows retornou o recibo `rec-5b5235ea14b0387e` para a revisão `native-engine-ref-2026-12-06.1`. O SHA-256 do manifesto recebido foi `09eaec31e8e9bb01d8e2ad027a82978a0fb6e79af359fabb8475883a761d1ddc`. O intake admitiu 23 identidades com estado `inventoried` e preservou as 109 entradas anteriores. Uma nova prévia reconheceu 23 duplicatas exatas, sem nova gravação. O recibo é consultável no catálogo que o gerou com `inventory receipt rec-5b5235ea14b0387e --json`.

Na suíte do Hub em Windows, `python -B -m pytest -o addopts=--strict-markers -q -p no:cacheprovider` teve 884 aprovados e 1 pulado. Os testes do lote cobrem recepção, reclassificação, separação de identidades, integridade do descritor e geração do bloco de configuração. O teste de fronteira faz a recepção real com chamadas de rede e subprocesso interceptadas para falhar se acionadas.

## Handoff para consumidores

| Ordem | Host | Entrega e gate do consumidor |
| --- | --- | --- |
| 1 | Lia Studio | Manifesto, descritor, configuração e checkpoints de Unreal. Usar o adapter de build e testes atual. Aferir MCP em sessão dedicada antes de rotular `host-verified`. |
| 2 | Lia Forge | Referências de Blender, Unreal asset toolsets, Krita, FFmpeg e Meshroom. Validar em cópias pequenas ou fixtures descartáveis que representem os formatos de produção. Conferir direitos de cada asset e manter Fab sob aprovação específica. |
| 3 | Lia Desktop / Lia-Project | Expor referências de inspeção sob demanda conforme o contexto de produção. Isolar dados pessoais e perfis do editor. Escopos de catalogação ou leitura não concedem escrita. |
| 4 | Lia Model Lab | Projeto inativo. Nenhum rollout aberto. Manter trilha histórica para futuras integrações de modelos, inferência e avaliação, com evidência e licença por fonte. |

### Gate do Studio para Unreal MCP

1. Registre o commit do Studio, a versão/build do editor e o estado declarado de plugins no projeto. Use uma instalação já disponível e projeto descartável autorizado. Antes de qualquer conexão, o operador decide habilitação, identifica o processo pertencente ao projeto e confere endereço e porta de loopback. A documentação informa que a opção de auto-start vem ativa quando o plugin é habilitado. Verifique a configuração antes de abrir a sessão.
2. Em uma sessão de homologação explícita, valide handshake, identidade/versão do serviço e associação com aquele processo. Limite o piloto à descoberta seletiva e a um alvo de leitura. Registre contagem de toolsets, nomes qualificados, schemas em bytes, latência e resultado. Confira que a configuração em outra instância/porta recusa o alvo ou não prossegue. Registre separadamente Codex e Claude Code, incluindo versões. Cliente não ensaiado fica pendente.
3. Se o host decidir ensaiar escrita, trate-a como outra aprovação. Delimite o destino qualificado do dispatcher, a fixture e a restauração a verificar. Registre o estado antes e depois. Exercite indisponibilidade do editor, incompatibilidade e resposta de erro. Exit code ou configuração existente, isoladamente, não comprovam a operação.
4. Encerre apenas a instância dedicada e confirme que o listener fechou. Envie um novo inventário para a mesma identidade com evidências daquela combinação de versões e host. Para piloto com bloqueio, registre o motivo e deixe intactas as verificações independentes de build e QA.

## Seleção e custo de contexto

- No intake e na preparação da Alethe v19, selecione por projeto, versão, tipo, efeito e tarefa. Carregue primeiro nomes e descrições curtas. Peça schemas somente das ferramentas relevantes, dentro dos toolsets selecionados. Os hosts podem armazenar esse conjunto no escopo da sessão, invalidando-o quando engine, plugin, projeto ou permissões mudarem.
- Use Tool Search e carregamento adiado quando o cliente em uso oferecer esses recursos. No Unreal, use a descoberta seletiva do próprio editor. Use o [carregamento seletivo do Hub](SKILL-CONTEXT-SELECTIVE.md) para Skills já aprovadas e empacotadas, selecionando instruções e referências sob limite de bytes. Trate compactação como mecanismo do cliente e preserve no handoff concessões, decisões e hashes. [Claude Code e contexto](https://code.claude.com/docs/en/how-claude-code-works)
- Ao planejar ondas Alethe v19, agrupe leituras relacionadas onde o protocolo suportar lote e elimine buscas repetidas pela mesma revisão. O Unreal encaminha ferramentas para a game thread e as atende sequencialmente. No handoff de `lia-agent-orchestration`, registre o orçamento de chamadas, permissões, versão do conjunto de ferramentas, volume de contexto, custo e retenção. Paralelismo entre hosts não amplia as permissões.
- Compare descoberta ampla e seletiva na mesma tarefa, revisão e versão do cliente/modelo. Registre quantidade de schemas, bytes, chamadas, latência, tokens de entrada/saída/cache e qualidade. A evidência restrita mediu 3.133 bytes de descoberta, 5.044 bytes para cinco schemas e uma requisição com 32.726 tokens de entrada, incluindo 14.592 em cache, e 139 de saída. Falta a rodada de controle para estimar economia.

## Reavaliação permanente

No intake de nova versão, lançamento de API/MCP/Skill, mudança de licença ou compatibilidade, descontinuação, revogação ou integração de novo consumidor, consulte primeiro a pesquisa e os mantenedores relevantes. Abra nova revisão da identidade existente quando a capacidade persistir. Migrações que troquem produto ou mantenedor podem exigir registro sucessor separado. Registre os hosts afetados e quais evidências precisam ser repetidas. Em revogação, preserve a revisão histórica, sinalize o bloqueio e avise o host no handoff para reavaliar suas permissões e configurações.

Priorize interfaces oficiais já disponíveis que atendam ao escopo, à qualidade, à segurança e à licença. Mantenha CI/CD local-first, orçamento adicional zero e distribuição de referências e configurações revisáveis até que cada item obtenha a liberação aplicável. Aplique a retenção mínima definida no `AGENTS.md`. D-05, D-16 e D-18 continuam regendo decisões e superfícies relacionadas.

| Lacuna | Evidência necessária |
| --- | --- |
| P0 · Estado do Studio | Sessão Windows do Studio com PID/versão, handshake, descoberta, leitura, erro e encerramento. |
| P0 · Edições e toolsets | Versões 5.8 e outras em uso, diferenças de plugin, comparação Codex/Claude e condições de acesso ao Fab. |
| P1 · Godot, Unity e Blender | Combinações instaladas por host/SO, manifestos de pacote, execução controlada de teste pelo consumidor e versão dos artefatos. Avaliar isolamento antes de considerar o MCP do Blender Lab. |
| P2 · Recursos complementares | IDs LR de cada correspondência, dependências, licenças específicas e evidência de validação representativa. |
| Descoberta e custo | Testes de futuros coletores nos hosts e benchmark comparável de seleção de schemas. |
