# Leitura local seletiva de Skills

Use um pacote local de Skill e o objeto `lock` do comando `skill pack ID REVISAO --profile PERFIL`. O membro padrão é `SKILL.md`. Referências de texto `.md` e `.txt` em `references/` exigem caminho explícito e respeitam maiúsculas e minúsculas.

```powershell
python -m lia_agenthub skill read-context skill-lock.json pacote.lia-capability
python -m lia_agenthub skill read-context skill-lock.json pacote.lia-capability --member references/guia.md --max-bytes 2048
```

A CLI devolve o ID, a revisão, o hash da árvore, o caminho e o SHA-256 do membro, o tamanho em bytes e o texto UTF-8. O limite do membro é 64 KiB. A operação valida o SHA-256 do ZIP inteiro, manifesto, procedência e árvore declarada. Apenas o membro selecionado tem seus bytes descompactados e conferidos contra seu SHA-256. Para verificar e extrair todos os membros, use `skill materialize`.

O host pode reduzir o teto por chamada com `--max-bytes`, um inteiro de 0 a 65.536. Depois de conferir o pacote e as revogações fornecidas, o Hub compara a franquia com o tamanho declarado e conferido do membro no ZIP. Se o membro excede a franquia, o comando retorna código 1 e um diagnóstico em stderr sem descompactar o texto ou produzir saída JSON. O resultado bem-sucedido conserva os bytes completos. O valor zero só admite membros vazios. O teto geral permanece em 64 KiB. A franquia mede bytes UTF-8. O orçamento de tokens do modelo pertence ao host.

Forneça cada dependência exigida com `--dependency LOCK DIRETORIO`. A árvore de cada dependência materializada continua sendo verificada. Se o projeto administra revogações, passe a lista local atual com `--revocations ARQUIVO`. O comando não consulta um serviço de revogação. Ele não grava no destino, inicia processos de uma Skill ou envia dados. Trate o texto retornado como dado da fonte escolhida. O host continua responsável por decidir o que ler, o que incluir no contexto e quais ações autorizar.

## Leitura em lote

```powershell
python -m lia_agenthub skill read-context skill-lock.json pacote.lia-capability --member SKILL.md --member references/guia.md --max-bytes 4096 --max-total-bytes 6144
```

Repita `--member` para selecionar até 16 caminhos distintos. A CLI verifica o lock, as dependências, as revogações fornecidas e o pacote uma vez. Todos os caminhos precisam ser válidos e existir no pacote antes de qualquer leitura de texto. Com um único membro, a CLI mantém o JSON e o tratamento de erros da leitura individual. A API `read_contexts` sempre retorna o formato de lote.

`--max-bytes` limita cada item. `--max-total-bytes` aceita de 0 a 262.144 bytes e tem padrão de 65.536. Os dois limites usam o tamanho declarado antes de descompactar. Membros acima do limite individual entram em `skipped` com `item_budget`. Ao encontrar o primeiro membro elegível que não cabe na franquia total, a leitura encerra a inclusão de itens. Os demais membros que atendem ao limite individual entram em `skipped` com `total_budget`.

O resultado inclui o pin, `items` com `path`, `sha256`, `bytes` e `text`, `skipped` com `path`, `reason` e `bytes`, e `totalBytes` com a soma dos bytes dos itens retornados. As duas listas preservam a ordem solicitada. Consulte a medição local de 1, 3 e 8 membros e o script de reprodução. [Evidência JSON](evidence/skill-context-batch-measure.json) · [Script](evidence/measure-skill-context-batch.py)

## Compactação do lote

Use `python -m lia_agenthub envelope --batch --file lote.json --json` ou omita `--file` para ler stdin. `--batch` valida o documento inteiro antes de compactar. Aceita um objeto, uma lista de objetos ou um objeto com `items` nessa forma. O BOM UTF-8 fica fora do texto e conta nos bytes originais, no SHA-256 e em `--keep`. Sem `--batch` ou `--required-ref`, a entrada continua sendo um log livre. `--json` só define o formato de saída.

| Saída | Resultado |
| --- | --- |
| 0 | `critical` conta as linhas críticas originais. Zero é válido, inclusive em log vazio ou lote `[]`. |
| 3 | `--refs-unknown` indica metadados indisponíveis. O envelope inclui `coverage="unknown"` e omite `requiredRefs`. |
| 4 | `missing_required_refs` lista as referências em `missingRefs`. `--required-ref` requer recibo estruturado (capacidade suspensa). Nenhum texto, substring ou campo do lote satisfaz a exigência. |
| 5 | `insufficient_budget`. Aumente `--max-bytes` até 65536 ou divida a entrada. |
| 6 | `invalid_batch`. Reenvie o JSON completo em UTF-8. Truncamento, chaves duplicadas, constantes como `NaN` e formato inválido impedem a compactação. |

`--required-ref` ativa a leitura estrita e exclui `--refs-unknown`. Um lote inválido retorna 6 antes da verificação das referências. Nos erros 4 a 6, a CLI escreve o diagnóstico em stderr (JSON com `--json`), sem saída em stdout nem alteração de `--keep`.

## Medição reproduzível

```powershell
$env:PYTHONPATH = 'src'
python docs/examples/selective_skill_context_benchmark.py --repetitions 5
```

O ensaio cria uma Skill sintética com oito arquivos adicionais. No Windows, com Python 3.11.0 e cinco pares alternados no mesmo processo, os dois modos devolveram os mesmos 384 bytes de contexto. A medição exclui a preparação da fixture e a inicialização do Python.

| Medida por operação | Materialização | Leitura seletiva |
| --- | ---: | ---: |
| Bytes do ZIP lidos para integridade | 3.149.929 | 3.149.929 |
| Membros de conteúdo descompactados | 9 | 1 |
| Bytes de conteúdo descompactados | 3.147.165 | 384 |
| Arquivos gravados no destino | 9 | 0 |
| Mediana de tempo | 79,05 ms | 53,52 ms |

A contagem de conteúdo exclui manifesto e procedência, que são lidos pelos dois modos. O ensaio mede a recuperação local de contexto. Tokens de modelo, faturamento, qualidade da resposta e ganho em hosts reais continuam sem medição.
