# Asset Bank do Forge no Agent Hub

O comando local `python -m lia_agenthub assets` aplica as permissões do Hub e chama a CLI JSON do Asset Bank v1.2.0. O Forge executa a busca, gerencia provedores e revisões, mantém o cache, faz a validação técnica e importa para o projeto. A decisão sobre direitos de uso continua com o operador.

| Permissão | Operações | Resultado |
| --- | --- | --- |
| `assets.query` | `providers`, `search`, `preview`, `get`, `receipt` | Disponibilidade, busca, metadados, revisão e recibo do cache |
| `assets.download` | `acquire`, `validate` | Aquisição de uma referência e relatório de validação de um hash |
| `assets.import` | `promote`, `recordConsumption` | Importação para o projeto configurado e registro do resultado no Unreal |

## Operador

Use `execution init` uma vez para obter o token do operador e `execution provision CONSUMIDOR` para registrar cada consumidor. A provisão exige autenticação do operador. Entregue ao consumidor seu próprio token. O Broker armazena os tokens por hash. O Hub grava as permissões de assets em uma tabela do mesmo SQLite em `<home>/SupervisedExecution`.

Passe pelo stdin dos comandos abaixo um JSON com o campo único `operatorToken`.

```text
python -m lia_agenthub assets grant CONSUMIDOR --scope query,download --ttl 300
python -m lia_agenthub assets grant CONSUMIDOR --scope download --ttl 120 --remote free-game-assets
python -m lia_agenthub assets status
python -m lia_agenthub assets revoke GRANT_ID
```

A concessão dura de 1 a 3.600 segundos. Cada permissão é checada individualmente a cada chamada. Uma concessão com vários escopos gera um ID compartilhado para revogação. `status` lista as permissões ativas por consumidor e escopo, com a expiração em segundos Unix. A revogação impede novas admissões. Um processo já admitido segue até terminar ou atingir o timeout.

## Configuração do host

O operador define `<home>/config/asset-bank.json`. Configure caminhos absolutos para o checkout, o projeto, a base SQLite do Resource Catalog e o cache do Forge.

```json
{
  "forge_dir": "J:/Lia/Lia-Forge",
  "node": "node",
  "catalog": "J:/lia-local/resources.sqlite",
  "project_root": "J:/projetos/jogo",
  "forge_home": "J:/lia-local/asset-bank",
  "remotos_permitidos": [],
  "timeout_s": 30,
  "max_resposta_bytes": 16384
}
```

`LIA_FORGE_DIR`, `LIA_NODE` e `LIA_RESOURCE_CATALOG` suprem os campos correspondentes quando ausentes. `node` usa o PATH do host por padrão. O processo do Forge recebe apenas as variáveis básicas de sistema, idioma e diretório temporário. O limite de resposta aceita de 256 a 1.048.576 bytes. O timeout padrão é 30 s e aceita valores positivos de até 3.600 s. Use uma autoridade Hub por cache e coordene escritores que acessam o Forge diretamente. Chamadas de mutação concorrentes da mesma autoridade recebem `forge_busy` enquanto houver um escritor.

O padrão é local. Para adquirir de `free-game-assets`, inclua o provedor em `remotos_permitidos`, conceda `download` com `--remote free-game-assets` e solicite `acquire` com o `ref` explícito do item. O Forge recebe um único pedido de aquisição. O gateway habilita esse provedor apenas para essa operação. Busca, prévia e demais consultas via Hub são locais.

## Consumidor

Execute `python -m lia_agenthub assets call --compact` e envie o envelope abaixo pelo stdin. O formato compacto é o padrão.

```json
{"schemaVersion":1,"token":"TOKEN_DO_CONSUMIDOR","op":"search","req":{"text":"rocha","limit":10}}
```

- `providers` usa `{}`. `search` aceita `text`, `filters`, `limit` e `cursor`. O padrão é 10 resultados e o máximo encaminhado é 25. Use `next` como `cursor` com os mesmos parâmetros.
- `preview` aceita `ref`. `get` aceita exatamente um entre `ref` e `sha256`.
- `acquire` exige `ref` e aceita `expectedSha256`. `validate` exige `sha256` e aceita `verbosity` igual a `min` ou `full`. A saída detalhada requer `full` explícito. `promote` exige `sha256`.
- O envelope aceita até 8.192 bytes. Campos extras, inclusive controles de permissões, caminhos e provedores remotos fora dos campos contratuais, são recusados.

O Hub emite uma linha JSON. Sucesso retorna código de saída 0 e `{"ok":true,"op":"search","result":{"items":[]}}`. Uma recusa do Hub sai com código 1 antes de iniciar o Node.

```json
{"ok":false,"error":{"code":"permission_denied","required":"assets.download","op":"acquire"}}
```

Mesmo com uma concessão ativa, o Forge recebe somente o escopo exigido pela operação. Erros contratuais saem pelo Hub com código 1, com `error.code` em minúsculas e o código original em `error.forgeCode`. Saída inválida gera `forge_response_invalid`. O timeout interrompe a árvore de processos e gera `forge_timeout`.

A resposta preserva campos públicos previstos em contrato, como `ref`, `sha256`, `state`, `licenseStatus` e `bytes`, e remove valores com caminhos absolutos locais. Se a resposta projetada exceder o teto, `truncated:true` sinaliza o recorte e `omitted` conta os itens de lista, campos ou grupos omitidos. Uma página recortada perde `next`. Repita a consulta com limite menor para recuperar a página. Se o próprio stdout ultrapassar o teto, o Hub interrompe a leitura no primeiro byte excedente e devolve `forge_response_too_large` com `truncated:true` e `bytesRead`. Quando isso ocorrer em uma mutação, consulte o estado antes de repetir a operação.

O arquivo rotativo `<logs>/asset-bank.log` registra uma linha por chamada recebida pelo gateway, com consumidor identificado, operação, permissão exigida, decisão de admissão, código e duração. O registro exclui tokens e o pedido original.

O schema descreve os envelopes do Hub e o contrato do Forge descreve os campos públicos de cada operação. A referência do Forge consultada em 2026-12-11 foi `origin/main` em `1e092e74a8f2b026f90cd4ba9c7eefdb41518362`, código e documentação sob MIT. Licenças de assets vêm da proveniência de cada item. [Schema do Hub](../schemas/assets-hub-v1.schema.json) · [Contrato e licença do Forge](https://github.com/BloomRX/Lia-Forge/tree/1e092e74a8f2b026f90cd4ba9c7eefdb41518362/docs)

## Confirmação do Studio após importar no Unreal

Com `assets.import` concedida pelo operador, use `assets call --compact` com `op: "recordConsumption"` no mesmo cache da aquisição. Envie em `req` o `sha256` original, `consumer: "unreal"`, `engineVersion`, `importConfig: {summary, config}` com a configuração efetivamente usada, `result` (`imported`, `reimported-stable` ou `failed`), `counts` e, opcionalmente, `evidenceSha256`.

Repita a mesma confirmação após uma resposta incerta para obter o registro original. Uma confirmação divergente para a mesma configuração retorna `consumption_conflict`. Para ler o recibo `lia.asset-bank.receipt/1` com `assets.query`, chame `receipt` com `sha256` e, opcionalmente, o `importConfigHash` retornado em `result.consumption.importConfig.sha256`. [Contrato Forge 1.2.0 no commit validado](https://github.com/BloomRX/Lia-Forge/blob/fe6dc94068abbbb148cecaa843ae762d826b5265/docs/ASSET-BANK-RECEIPT.md)

## Limites

`assets call` rejeita `--config` e `--forge-dir` com `config_override_not_allowed` e código de saída 1, antes de ler a configuração ou iniciar o Node.

A fronteira de segurança depende do host mediador (Studio, Alethe ou o próprio Hub) executar `assets call` com o home e a configuração do operador. O host controla o comando, o ambiente e o acesso ao arquivo de configuração e ao banco de concessões. O consumidor fornece apenas o JSON por stdin. `--home` e as variáveis de ambiente ficam sob controle de quem inicia a CLI, que roda com as permissões de sistema desse processo. Se um agente iniciar a CLI diretamente com outro home, a consulta fica restrita às concessões daquele home. O token do consumidor e as concessões correspondentes pertencem à autoridade do home do operador e estão ausentes no home alternativo.
