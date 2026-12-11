# Medição das otimizações M3

**IMPLEMENTED** no Lia-AgentHub, branch `m3/otimizacoes`, base integrada `d9c68ff99013ffe045cef72336bb42f5cb5cfeff`. **EXECUTED** nas medições de 11/12/2026. Os comandos abaixo reproduzem os cenários a partir da raiz do Hub, com `src` no `PYTHONPATH`. Os três scripts de evidência gravam seus respectivos JSONs.

## 1. Margem do lote supervisionado

O limite de texto decodificado permitia montar lotes que excediam o transporte JSON. O commit `114c633` publica a margem em `discoverBatch` e aplica o limite serializado por item antes de criar tarefas ou consumir concessões.

Comando de medição `python docs/operations/evidence/measure-supervised-headroom.py`.

| Entrada | Envelope | Antes | Depois |
| --- | ---: | --- | --- |
| 8 itens ASCII de 65.536 B | 525.821 B | `invalid-request`, 0 tarefas e 0 concessões consumidas | `payload_too_large`, 0 tarefas e 0 concessões consumidas |
| 8 itens de 65.312 B serializados | 524.029 B | Aceito, 8 tarefas e 8 concessões consumidas | Aceito, 8 tarefas e 8 concessões consumidas |
| 1 item com caracteres de controle, 10.923 B UTF-8 e 65.538 B serializados | 65.825 B | Aceito, 1 tarefa e 1 concessão consumida | `payload_too_large`, 0 tarefas e 0 concessões consumidas |
| Envio individual de 65.536 B UTF-8 | 65.803 B | Aceito, 1 tarefa e 1 concessão consumida | Aceito, 1 tarefa e 1 concessão consumida |

Limites de 8 itens, 524.288 B de transporte, 1.789 B reservados para a estrutura do lote e 65.312 B de texto serializado por item. O envio individual mantém o teto de 65.536 B de texto UTF-8. A comparação usa cargas controladas e a CLI real em Windows com Python 3.11.0 e SQLite 3.38.4. [Evidência](evidence/supervised-headroom-measure.json)

## 2. Envelope de saída

Logs extensos consomem contexto e dificultam localizar avisos. O commit `bee31d8` compacta saídas e inclui SHA-256, código de saída quando fornecido e números das linhas críticas preservadas.

Comando de medição `python docs/operations/evidence/measure-output-envelope.py`.

| Amostra | Bruto | Com envelope | Linhas críticas antes → depois |
| --- | ---: | ---: | ---: |
| 4 logs reais de workers Alethe | 475.370 B | 60.888 B | 49 → 49 |
| `git log -p -n 30` | 191.545 B | 14.416 B | 336 → 336 |
| pytest unitário | 1.131 B | 1.293 B | 0 → 0 |
| Verificador de consistência | 2.008 B | 2.142 B | 0 → 0 |

Limite de 16.384 B por envelope na medição, com teto configurável de 65.536 B. A detecção usa padrões textuais e a saída curta pode crescer pelos metadados. O envelope recusa um orçamento que não comporta todos os sinais críticos. A contagem de tokens no JSON é estimada por `ceil(chars/4)`. [Evidência](evidence/output-envelope-measure.json)

O Hub adotou o envelope próprio para saídas com avisos críticos e descartou o RTK nesse uso. O Lia-Research registrou perda de um aviso novo em cada um de quatro casos e licença BUSL-1.1 no `rtk-engine`. **RESEARCH**, a partir do registro local do Lia-Research consultado em 11/12/2026. [Registro do RTK](https://github.com/BloomRX/Lia-Research/blob/7c3eeeee7747f297587fca44b7cd4e9aab92f036/RESEARCH-BACKLOG.md)

## 3. Leitura de contexto de Skills em lote

Ler membros separadamente repete a validação do mesmo pacote fixado. O commit `2a2faaf` agrupa os membros em uma chamada, verifica disponibilidade e pacote uma vez e aplica o orçamento por membro antes de ler seu conteúdo.

Comando de medição `python docs/operations/evidence/measure-skill-context-batch.py`.

| Membros | Chamadas e verificações, cada | Mediana antes → depois | JSON antes → depois | Contexto antes → depois |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 1 → 1 | 67,744 → 67,200 ms | 364 → 446 B | 58 → 58 B |
| 3 | 3 → 1 | 248,683 → 88,135 ms | 1.071 → 872 B | 115 → 115 B |
| 8 | 8 → 1 | 540,225 → 70,265 ms | 2.851 → 1.947 B | 275 → 275 B |

Limites de 16 membros, 65.536 B por membro e 262.144 B no total, com orçamento total padrão de 65.536 B. São nove medições por modo em um processo no Windows com Python 3.11.0 e pacote de teste de 3.150.932 B. Os tempos excluem preparação, inicialização e serialização JSON. [Evidência](evidence/skill-context-batch-measure.json)

## 4. Sondas locais de diagnóstico

Falhas de porta, configuração e agente exigiam investigação manual. O commit `59e82a8` reúne sondas TCP em loopback, presença de variáveis sem seus valores, classificação de falhas e smoke opt-in. A revisão encerra a árvore do smoke no Windows e o grupo no POSIX ao expirar o prazo.

Para medir cada sonda isoladamente, cronometre as funções do adaptador no mesmo processo. A CLI equivalente é `python -m lia_agenthub diagnostico --ports 1,65000 --env PATH --env M3_SONDA_INEXISTENTE --json`.

```python
from time import perf_counter
from lia_agenthub.adapters.platform_check import probe_env_presence, probe_local_ports

for probe, item in [(probe_local_ports, 1), (probe_local_ports, 65000),
                    (probe_env_presence, "PATH"), (probe_env_presence, "M3_SONDA_INEXISTENTE")]:
    started = perf_counter()
    probe([item])
    print(item, (perf_counter() - started) * 1000)
```

| Sonda | Antes | Depois no Windows |
| --- | --- | ---: |
| Porta 1 | Sem medição comparável | 201,3 ms |
| Porta 65000 | Sem medição comparável | 200,5 ms |
| Variável `PATH` | Sem medição comparável | 0,04 ms |
| Variável inexistente | Sem medição comparável | 0,02 ms |

Os tempos foram fornecidos na revisão da M3. O timeout TCP é de 200 ms por porta e o resultado depende do estado do host. O smoke é uma operação separada e pode consumir cota. Os números acima abrangem somente TCP e presença de variáveis.

## Consumo e próximos passos

O Resource Catalog é fonte de consulta somente leitura para o Hub, com a ferramenta `tools/resource_catalog.py` no Lia-Research. O script da seção 2 mede a consulta `query "anime personagens"` sobre o catálogo local. **EXECUTED** para esse termo e essa base. O modo colapsado agrupa resultados e reduz o limite, o que pode ocultar itens disponíveis na consulta maior.

| Saída da consulta | Antes | Depois recomendado |
| --- | ---: | ---: |
| Bytes brutos | `--limit 50`, 16.019 B | `--collapsed --limit 10`, 3.613 B |

Conforme a DR-0024, Forge, Studio e Desktop podem reutilizar a CLI local do Hub com `python -m lia_agenthub envelope`, `python -m lia_agenthub diagnostico` e `python -m lia_agenthub skill read-context`, sem criar repositório ou serviço adicional. Adoção pelos hosts segue com os responsáveis de cada produto. [DR-0024](https://github.com/BloomRX/Lia-Research/blob/50134d91c2b043465b19dd28c75e6e5004dfbe71/decisions/ACCEPTED/DR-0024-CONSOLIDACAO-FUNCIONAL-NAO-FRAGMENTACAO.md)

Alethe e `lia-agent-orchestration` têm fonte canônica no Lia-Project. O Hub oferece o envelope e a leitura em lote como capacidades reutilizáveis. **PROPOSED** para a M7, fazer o líder ler o resumo de cada worker com `lia-agenthub envelope --file stdout.log` em lugar da leitura integral do log bruto.
