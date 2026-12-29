# Registro oficial do Lia Conductor

O catálogo em `catalog/lia-conductor` usa `index.json`, pacote `.lia-capability` e lock de
consumo do Hub. A capacidade contém orientação e metadados. O runtime é publicado no
repositório independente do Conductor. A inclusão no catálogo registra a capacidade oficial
e mantém o estado de revisão do exportador. Ela não comprova execução nem concede permissão.

O consumidor verifica índice, lock e pacote. Para ler apenas a referência, use
`skill read-context` com `--member references/runtime.md` e uma franquia de 4096 bytes.
O recibo seletivo pode ser reutilizado no Conductor por hash e revisão. Inclua o lock e a
lista de revogações nos requisitos de integridade da fonte para invalidar um contexto antigo.
O Hub não executa o pacote, não inicia processos de provedores e não possui a fila.

O arquivo `runtime.json` fixa a versão, o repositório de release e o SHA-256 do runtime.
Um host autorizado descobre a instalação existente pelo launcher do Conductor. Quando
necessário, pode baixar a versão exata com `fetch VERSION --sha256 SHA`, configurar por
JSON, revisar mudanças incrementais e ativar a versão. O acesso ao runtime privado continua
a cargo das credenciais GitHub já autorizadas pelo host. O Studio é o primeiro cliente de
referência. Desktop, Forge, Avatar e Research podem usar o mesmo contrato sem o Studio.

```powershell
$env:PYTHONPATH = 'src'
python -B scripts/build_conductor_catalog.py --release $assetsVerificados --dest $catalogo --revision 1
python -B -m lia_agenthub skill read-context "$catalogo/skill-lock.json" $pacote --member references/runtime.md --max-bytes 4096
```

Gere cada revisão em um destino novo. Confira as somas SHA-256 da release antes de gerar o
catálogo. Faça a publicação conforme o fluxo do Agent Hub. O pacote de metadados continua
consultável sem instalar o runtime. O Conductor standalone funciona sem o Hub.
