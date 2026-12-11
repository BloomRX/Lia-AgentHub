# Higiene operacional no Windows

O Lia Agent Hub coleta o estado local do host em um passe sem IA e sem dependências externas. O modo padrão observa e lista candidatos. A opção `--limpar` habilita o encerramento e `--limpar --dry-run` simula a ação.

```powershell
python -m lia_agenthub higiene --once --json
python -m lia_agenthub higiene --limpar --dry-run --dir-higiene C:\Lia\higiene
python -m lia_agenthub higiene --limpar --config C:\Lia\limites.json
```

O destino segue a ordem `--dir-higiene`, `LIA_HIGIENE_DIR`, `<cache>/higiene`. O diretório contém `higiene.lock`, `estado.json`, `registro/`, `logs/` e os arquivos de alerta quando aplicável. Todos os participantes de uma mesma sessão devem usar um diretório local com permissões de escrita restritas aos supervisores e à conta que roda a higiene. A trava de arquivo do SO cobre o passe, o registro e a conclusão via CLI. O recibo inclui PID, horário e validade de dez minutos. Uma trava ativa continua exclusiva até ser liberada pelo SO, inclusive após vencer o prazo do recibo. Um recibo deixado por um processo encerrado pode ser substituído.

`--json` emite uma linha conforme [higiene-resumo-v1](../schemas/higiene-resumo-v1.schema.json). Com `pythonw.exe` o relatório fica no log quando stdout está indisponível. O código 0 indica passe completo sem alerta, inclusive avisos ainda em observação. O código 1 indica alerta. O código 2 indica erro ou coleta incompleta e prevalece se também houver alerta. `candidatos_limpeza` conta os candidatos antes de qualquer ação. Os recursos de RAM recuperados estimam o working set registrado no snapshot. Memória compartilhada pode continuar em uso.

## Registrar e concluir

```powershell
python -m lia_agenthub higiene --registrar --id worker-42 --dono alethe --raiz-pid 1234 --lancador-pid 1230 --saida C:\Lia\worker-42.log --autorizar-limpeza
python -m lia_agenthub higiene --once
python -m lia_agenthub higiene --concluir worker-42 --limpar --json
```

A CLI consulta a criação de cada PID no SO. O ID é único por diretório, aceita letras ASCII, números, hífen e sublinhado e tem limite de 100 caracteres. A conclusão é idempotente. Ela registra a hora original de conclusão e a graça se aplica ao próximo passe de limpeza elegível.

Para workers Python em um venv no Windows, registre em `raiz_pid` o PID do interpretador real. O PID do launcher do venv identifica um processo distinto.

Alethe e Studio também podem gravar atomicamente `registro/<id>.json` ao iniciar o worker, com os mesmos campos:

```json
{
  "v": 1,
  "id": "worker-42",
  "dono": "alethe",
  "raiz_pid": 1234,
  "raiz_criacao": 134099820000000000,
  "lancador_pid": 1230,
  "lancador_criacao": 134099819900000000,
  "criado_em": "2026-12-11T15:00:00+00:00",
  "estado": "em_execucao",
  "concluida_em": null,
  "limpeza_autorizada": true,
  "saida_path": "C:/Lia/worker-42.log",
  "job_name": "worker-42"
}
```

`raiz_criacao` e `lancador_criacao` aceitam FILETIME inteiro ou ISO 8601 com fuso e precisão exata de até sete casas decimais. Os dois campos do lançador podem ficar nulos. `saida_path` e `job_name` são opcionais. Um `saida_path` relativo gravado diretamente parte do diretório de higiene. `job_name` é informativo. O estado aceita `em_execucao` ou `concluida`, com `concluida_em` preenchido no segundo caso. Os produtores diretos devem preservar a identidade e usar IDs distintos, publicar por troca atômica e coordenar alterações do registro com o passe.

`estado.json` guarda a árvore observada por PID e criação, amostras cumulativas de CPU por processo, metadados do arquivo de saída e os contadores entre passes. Para detectar netos cujo pai morreu, faça um passe enquanto a árvore está viva e após iniciar os processos que precisam ser supervisionados. Uma relação observada de cliente com host de console pode associar esse host à árvore. Se a cobertura não permitir provar a associação, o host fica para revisão. A prioridade é manter processos fora do escopo de encerramento quando só restam PPIDs sem identidade.

## Limites padrão

`higiene.json` no diretório de higiene ou `--config ARQ` aceita um objeto com os campos a substituir. Os valores de `duplicatas` podem ser substituídos por família. Os tempos usam segundos, salvo os campos com unidade indicada.

| Configuração | Padrão |
| --- | --- |
| `consoles_sem_dono`, `confirmacao_s` | `"relatar"`, 120 |
| `graca_concluida_s`, `graca_orfao_s`, `sem_progresso_s` | 120, 300, 1800 |
| `servidor_ocioso_s` | 900 |
| `duplicatas` | claude 25, electron 12, node 20, python 15, codex 8, unreal 2 |
| `ram_livre_min_gb`, `ram_livre_critico_gb`, `ram_uso_max_pct` | 2, 1, 90 |
| `vram_max_gb`, `cpu_total_max_pct`, `cpu_passes` | 7, 90, 3 |
| `proc_ram_max_gb`, `proc_cpu_max_pct` | 4, 85, com a mesma janela de CPU |
| `disco_livre_min_gb`, `disco_livre_critico_gb` | 15, 5 por unidade fixa |
| `varredura_min`, `worktree_idade_dias`, `cache_grande_gb` | 60 minutos, 14 dias, 1 |
| `temporarios_dirs`, `caches_dirs`, `repositorios` | listas vazias. `%TEMP%` entra na coleta de temporários |
| `persistencia_alerta`, `max_encerramentos` | 3 passes, 50 processos |
| `donos_permitidos` | alethe, studio, teste-higiene |

Campos com sufixo `_gb` usam GiB. A CPU usa deltas entre amostras, com percentuais de processo normalizados pela quantidade de CPUs lógicas. A primeira amostra de CPU total pode ser nula. A VRAM é o maior uso dedicado entre adaptadores amostrados pelo contador. Quando o contador não responde ou não existe no idioma instalado, o resumo traz nulo e o motivo. As portas refletem conexões TCP observadas pelo netstat, portanto uma requisição entre passes pode passar despercebida. Linhas de comando do CIM servem para agrupar duplicatas por família e chave normalizada. Linhas nulas geram `cmdline_indisponivel` e ficam fora desse agrupamento.

O inventário compartilha um orçamento de cinco segundos e 20 mil entradas por varredura, sem seguir junctions nem symlinks. Temporários com ao menos 24 horas entram na contagem de antigos. A idade do caminho considera a modificação mais recente observada. Caches, temporários e worktrees são somente relatados. Use repositórios Git locais confiáveis na configuração. Worktrees com cobertura incompleta ficam fora da classificação por idade. A contagem de alterações vem de `git status --porcelain -z`; o Git usa travas opcionais desabilitadas.

## Seleção e revalidação de limpeza

- `worker_concluido_vivo` permite agir em uma árvore registrada com autorização explícita, dono permitido e graça de conclusão vencida.
- `descendente_orfao` exige raiz ou lançador ausente e CPU e saída estáveis durante a graça. Mudança de CPU da árvore, saída alterada, uma amostra ausente ou nova descendência sem prova suspendem o encerramento.
- `console_openconsole_sem_cliente` e `console_conhost_pai_morto` podem habilitar um host associado a árvore autorizada. A opção explícita `"consoles_sem_dono": "limpar"` estende a seleção exclusivamente a esses dois tipos após duas observações da mesma identidade, separadas por `confirmacao_s` e com cobertura completa em ambos os passes.
- `sessao_sem_progresso`, `duplicata_*`, `servidor_sem_consumidor` e limites de recurso geram observações. Um servidor pode ser encerrado se também satisfizer os critérios de árvore concluída ou órfã.

O próprio passe, ancestrais, PIDs reservados, processos críticos, componentes do shell e janelas visíveis ficam protegidos. A exceção para janela visível se restringe a console confirmado sem cliente e com cobertura completa. Um console com clientes observados fora da árvore fica protegido. O executor abre e reconfirma o processo, reavalia a condição e usa `TerminateProcess` pelo handle. Acesso negado gera registro informativo e falha de limpeza. Acima de `max_encerramentos` o passe registra anomalia crítica e cancela todos os encerramentos.

Em sessões nas quais `EnumWindows` falha, o passe reporta coleta incompleta e mantém processos protegidos. A limpeza atua apenas na sessão interativa do coletor. CPU e atividade de saída são amostras, e a reconfirmação reduz a janela de concorrência entre amostragem e encerramento.

## Alertas e log

`ALERTA.json` recebe o resumo mais `desde` quando aparece uma anomalia crítica, um aviso em pelo menos três passes consecutivos por padrão ou uma falha de limpeza. A troca é atômica. Um passe completo em estado `ok` resolve o alerta, movendo-o para `ALERTA.resolvido.json` com `resolvido_em`. Um passe ainda em `atencao` mantém o alerta anterior. Encerramentos confirmados entram no log como informação.

`logs/higiene.log` usa JSON-lines com rotação a 512 KiB e até cinco cópias rotacionadas. As ações registram executável, PID, motivo, resultado e memória estimada. Argumentos de processos ficam fora do log e do resumo. Caminhos exibidos mascaram o perfil do usuário e valores reconhecidos após opções de credenciais.

## Agenda no Windows

Use um checkout em um caminho estável. O script PowerShell usa `python.exe` 3.11 ou posterior no `PATH`. A tarefa usa por padrão o `pythonw.exe` ao lado do interpretador Python base e o lançador `scripts/higiene_run.pyw` do checkout. As opções `--pythonw` e `--script` exigem arquivos existentes com caminhos absolutos. Informe um caminho absoluto para `--dir-higiene`. O intervalo padrão é de cinco minutos e aceita valores de 1 a 60.

```powershell
# Mostra o comando e o XML da tarefa.
.\scripts\higiene-agenda.ps1 -DirHigiene 'C:\Lia\higiene' -Json

# Consulta a existência, o estado, a próxima execução e o último resultado.
.\scripts\higiene-agenda.ps1 -Operacao Estado -Json

# Mostra o plano de remoção.
.\scripts\higiene-agenda.ps1 -Operacao Remover -Json
```

Registrar ou atualizar a tarefa exige confirmação direta do Lucas. Após confirmar, acrescente `-Aplicar` ao comando de instalação. Para efetivar a remoção, use `-Operacao Remover -Aplicar`. As opções equivalentes em `python -m lia_agenthub higiene` são `--instalar-agenda`, `--estado-agenda` e `--remover-agenda`, com `--aplicar` para efetivar instalação ou remoção e `--json` para saída estruturada.

A instalação aplicada consulta primeiro o XML da tarefa de mesmo nome. Se ela estiver ausente, a resposta informa `anterior: "inexistente"`. Se existir sem o marcador `lia-agenthub-higiene:v1` na descrição, retorna `nome_ocupado` com código 1. Para uma tarefa marcada, grava atomicamente `agenda-anterior-AAAAMMDD-HHMMSS.xml` em `--dir-higiene`, criando o diretório se necessário. A resposta informa `anterior: "salvo"` e o nome relativo em `arquivo_anterior`. Uma falha de backup interrompe a operação com código 2. Após a pré-checagem e o backup quando aplicável, o Hub registra a tarefa e consulta seu estado. A simulação apenas descreve essas etapas.

A tarefa `Lia-AgentHub-Higiene` usa a conta interativa atual, com privilégios mínimos. Cada disparo roda `higiene --once --json --limpar` por `pythonw.exe`, sem janela de console. A tarefa exige uma sessão aberta dessa conta, ignora disparos enquanto um passe está em curso e limita cada execução a dois minutos. Mantenha os caminhos do interpretador, do lançador e dos dados acessíveis à conta. A remoção aplicada exige que a descrição da tarefa contenha o marcador `lia-agenthub-higiene:v1`. Os dados permanecem no diretório de higiene, incluindo `ALERTA.json` e `logs/higiene.log`.

Nas operações de agenda, o código 0 indica sucesso ou simulação, 1 indica recusa e 2 indica falha de operação. A consulta usa o idioma e o formato de data do Agendador do Windows.

## Integração com Studio e Alethe

**Studio.** O painel de supervisão lê a linha JSON de `higiene --once --json` ou lê `ALERTA.json` no diretório de higiene. Use `estado`, `contagens` e `anomalias`. O código 2 do passe indica coleta incompleta ou falha. A alteração no painel cabe ao coordenador do Studio. [Contrato higiene-resumo-v1](../schemas/higiene-resumo-v1.schema.json)

**Alethe.** Ao iniciar cada worker, chame `python -m lia_agenthub higiene --registrar --id ID --dono alethe --raiz-pid PID`. O supervisor decide `limpeza_autorizada` com `--autorizar-limpeza`. Observe a árvore enquanto vive. Após cada worker, chame `python -m lia_agenthub higiene --concluir ID --limpar --json` no mesmo diretório de higiene. A conclusão e o passe compartilham a trava. A graça pode exigir um passe posterior. O despacho de `python -m lia_agenthub higiene` depende do registro do subcomando em `lia_agenthub.__main__`.
