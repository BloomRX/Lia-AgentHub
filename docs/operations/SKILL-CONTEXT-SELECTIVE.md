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

## Recibos incrementais por execução

O host gera um UUID aleatório por execução e agente. Com `--run-id`, cada texto retornado recebe um objeto `receipt`. A seleção por si só não confirma a entrega. Guarde somente os recibos cujo texto chegou integralmente ao agente. Mantenha essa lista JSON sob controle do host, fora do pacote e do conteúdo produzido pelo modelo. O SHA-256 detecta divergências, mas não autentica o emissor.

```powershell
$execucao = [guid]::NewGuid().ToString()
$pedido = @('skill', 'read-context', 'skill-lock.json', 'pacote.lia-capability',
            '--run-id', $execucao, '--member', 'references/guia.md', '--lines', '2', '4')
python -m lia_agenthub @pedido
# Após o host confirmar a entrega e salvar a lista de recibos em UTF-8
python -m lia_agenthub @pedido --delivered recibos.json
```

Se o UUID da execução puder sobreviver a uma mudança de contexto, passe também `--context-ids TAREFA PERMISSOES WORKSPACE` em `skill read-context` e `envelope`. Use três UUIDs opacos do host, na ordem indicada. Troque o identificador correspondente a cada mudança, inclusive de permissões efetivas, e descarte a lista anterior. A restauração de recibos antigos falha. Repita a leitura sem `--delivered`. Na API, use o resultado de `scoped_run_id(run_id, task, permissions, workspace)` de `lia_agenthub.domain.context_receipts` como UUID nas duas operações. Sem esses identificadores, o host precisa renovar `--run-id` a cada mudança. O Hub não observa o estado do host.

O intervalo é inclusivo, começa em 1 e vale para um único membro. O Hub verifica o membro completo de até 64 KiB, preserva as quebras de linha e aplica a franquia ao trecho UTF-8. Um intervalo fora do arquivo falha. Omitir `--lines` pede o arquivo inteiro. Os dois pedidos têm identidades diferentes, mesmo se o texto coincidir.

O Hub separa as linhas do membro verificado com `splitlines(keepends=True)`. Um recibo de trecho inclui `fileSha256` e `fileLineCount` do membro completo, `lines` e `lineCount` da seleção, `prefixSha256` e `prefixBytes` de tudo que precede a primeira linha selecionada, além de `sha256` e `bytes` do trecho. A primeira linha tem prefixo vazio. Um BOM no texto do membro faz parte dos bytes originais. Descarte recibos antigos de trechos sem esses campos e repita a leitura.

O recibo registra a revisão, as linhas ou `null`, o tamanho, o SHA-256 do texto entregue e os hashes da execução, do pin, do caminho relativo e do arquivo. O campo `ref` identifica o conjunto. O host pode usar a API para conferir o texto e gerar a lista para `--delivered` (até 256 KiB).

```python
from uuid import uuid4
from lia_agenthub.adapters.skill_consumer import read_context
from lia_agenthub.domain.context_receipts import ContextReceipts

run_id = uuid4()
receipts = ContextReceipts(run_id)
item = read_context(lock, package, "references/guia.md", lines=(2, 4), receipts=receipts)
# Após a entrega, use o texto que o agente realmente recebeu.
receipts.confirm(item["receipt"], texto_entregue)
confirmados = receipts.snapshot()
```

Use `confirm` na mesma instância que leu o membro. Emissão e confirmação derivam o recibo da mesma prova local, que guarda hashes, contagens e posição, sem texto nem caminho. Para confirmar em uma instância nova, primeiro reproduza a leitura pelo pacote. Se o host descartou ou truncou o texto, omita a confirmação. Uma confirmação com bytes divergentes falha. Um item em `skipped` não gera recibo. A CLI recebe apenas a lista já confirmada pelo host e não grava estado automaticamente.

Ao retomar pela API, passe a lista em `read_context(..., receipts=ContextReceipts(run_id), delivered=confirmados)`. O Hub reproduz todos os pedidos a partir do ZIP verificado antes de restaurar qualquer confirmação, inclusive para arquivos integrais e com franquia de saída zero. Restrinja a lista aos membros e pedidos selecionados. Para incluir outros intervalos do mesmo membro, repita `--delivered-lines INÍCIO FIM` e use `--delivered-whole` para incluir também a leitura integral. Na API, passe esses pedidos adicionais em `extra_requests`, com `None` para a integral. A validação de dependências, revogações, ZIP e metadados continua em cada chamada.

Na repetição exata, o resultado individual contém apenas `receiptRef`. No lote, essa referência ocupa a posição do item, `avoidedRereads` conta os itens cujo texto não foi reenviado e `totalBytes` soma só o texto novo.

### Evidência na compactação

Quando o host sabe que a entrada é um log de processo, sem contrato de recibos, use `envelope --log` (API: `log=True`). Isso aceita JSONL, linhas com prefixo `[100%]` e outros textos que poderiam parecer lotes estruturados. O resultado indica `inputKind="log"`, mantém o hash dos bytes originais, os sinais críticos e o orçamento, mas não declara referências verificadas. O host escolhe o modo, nunca o conteúdo recebido. O modo explícito de log é incompatível com `--batch`, `--required-ref`, `--refs-unknown`, origem, execução ou identificadores de contexto de recibos e pedidos de intervalo. Sem `--log`, a detecção e a validação estrita existentes continuam inalteradas; um lote inválido nunca é reinterpretado como log por fallback.

```powershell
python -m lia_agenthub envelope --log --file stdout.log --json
```

Use `envelope --batch` para exigir um lote JSON. Passe cada identificador indispensável em `--required-ref SHA256` ou na tupla `required_refs` da API. Essa opção também exige JSON. O envelope aceita um item individual, uma lista de itens ou um lote com `items`. Tanto o envelope de recibos quanto `--delivered` exigem UTF-8 sem BOM, sem chaves duplicadas nem constantes fora do JSON.

Para cada referência obrigatória, forneça um item com `receipt` completo. Texto livre, hashes em `text`, itens em `skipped` e `receiptRef` isolado não comprovam presença. Para uma releitura evitada, o host pode enviar `{"receipt": ...}` com o recibo completo que guardou.

Para verificar recibos, informe `--origin LOCK PACOTE MEMBRO`, `--run-id` e os mesmos `--context-ids` da emissão, se usados. O host escolhe o membro e os intervalos fora do JSON. Repita `--lines INÍCIO FIM` para vários pedidos e use `--whole` para incluir a integral. Sem intervalos, o pedido é integral. Na API, use `origin=read_context_origin(lock, package, membro, requests=((2, 4),))` do adaptador `skill_consumer` e passe `run_id` ao envelope.

```powershell
python -m lia_agenthub envelope --file lote.json --json --run-id $execucao --required-ref $ref --origin skill-lock.json pacote.lia-capability references/guia.md --lines 2 4
```

O Hub reproduz a emissão com os bytes do membro fixado e compara todos os campos, inclusive tipos, referência e texto disponível. Uma integral usa `lines=null` e omite os quatro campos de contagem e prefixo. O texto integral no próprio lote não substitui a origem independente. Duplicatas idênticas são aceitas. Qualquer divergência invalida o lote antes de restaurar, selecionar cobertura ou compactar.

| Situação | Envelope ou diagnóstico | Saída da CLI |
| --- | --- | --- |
| Análise concluída | `critical` conta as linhas críticas originais. Zero é legítimo, inclusive na entrada vazia. As referências exigidas e encontradas ficam em `requiredRefs` mesmo com `truncated`. | 0 |
| Host sem metadados para determinar as referências | Use `required_refs=None` ou `--refs-unknown`. O envelope traz `coverage="unknown"` e omite `requiredRefs`. A contagem de sinais no texto continua independente. Recupere os metadados antes de afirmar cobertura. | 3 |
| Evidência obrigatória ausente, inclusive em lote vazio | `MissingRequiredRefs.missing_refs` na API, código `missing_required_refs` e lista `missingRefs` em JSON. Reenvie o lote com os recibos indicados. | 4 |
| Evidência presente, mas sem espaço para o envelope mínimo | `EnvelopeBudgetExceeded`, código `insufficient_budget`. Amplie `--max-bytes` até 65536 ou divida o lote mantendo as exigências de cada parte. | 5 |
| Lote inválido | `InvalidBatch`, código `invalid_batch`. Reenvie o JSON completo da execução. Inclui entrada truncada, UTF-8 inválido, chaves duplicadas, constantes fora do JSON e formato de lote incorreto. | 6 |
| Origem ausente, execução ou recibo divergente | `ReceiptConflict`, código `receipt_conflict` em `envelope` e `skill read-context`. Descarte os recibos divergentes, releia sem `--delivered` e confirme a entrega novamente. | 7 |

O padrão `required_refs=()` declara que nenhuma referência é exigida. A opção `--refs-unknown` é incompatível com `--required-ref`. A compactação de logs aceita texto livre. Lotes com recibos exigem verificação nas três modalidades de cobertura. O orçamento inclui metadados, corpo UTF-8 e LF final. As falhas 4, 5, 6 e 7 escrevem o diagnóstico em stderr (JSON com `--json`), sem envelope em stdout nem gravação de `--keep`. Argumentos inválidos do envelope retornam 2. O código de saída do processo original fica em `exitCode`.

Em `skill read-context`, um UUID malformado em `--run-id` retorna 1 com `invalid_run_id`. Preserve os recibos confirmados no host enquanto forem necessários. Um envelope por si só nunca confirma uma entrega.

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
