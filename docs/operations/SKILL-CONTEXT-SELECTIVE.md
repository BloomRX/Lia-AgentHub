# Leitura local seletiva de Skills

Use um pacote local de Skill e o objeto `lock` do comando `skill pack ID REVISAO --profile PERFIL`. Escolha um membro por chamada. O padrão é `SKILL.md`; referências de texto `.md` e `.txt` em `references/` exigem caminho explícito e respeitam maiúsculas e minúsculas.

```powershell
python -m lia_agenthub skill read-context skill-lock.json pacote.lia-capability
python -m lia_agenthub skill read-context skill-lock.json pacote.lia-capability --member references/guia.md --max-bytes 2048
```

A CLI devolve o ID, a revisão, o hash da árvore, o caminho e o SHA-256 do membro, o tamanho em bytes e o texto UTF-8. O limite do membro é 64 KiB. A operação valida o SHA-256 do ZIP inteiro, manifesto, procedência e árvore declarada. Apenas o membro selecionado tem seus bytes descompactados e conferidos contra seu SHA-256. Para verificar e extrair todos os membros, use `skill materialize`.

O host pode reduzir o teto por chamada com `--max-bytes`, um inteiro de 0 a 65.536. Depois de conferir o pacote e as revogações fornecidas, o Hub compara a franquia com o tamanho declarado e conferido do membro no ZIP. Se o membro excede a franquia, o comando retorna código 1 e um diagnóstico em stderr sem descompactar o texto ou produzir saída JSON. O resultado bem-sucedido conserva os bytes completos. O valor zero só admite membros vazios. O teto geral permanece em 64 KiB. A franquia mede bytes UTF-8. O orçamento de tokens do modelo pertence ao host.

Forneça cada dependência exigida com `--dependency LOCK DIRETORIO`. A árvore de cada dependência materializada continua sendo verificada. Se o projeto administra revogações, passe a lista local atual com `--revocations ARQUIVO`. O comando não consulta um serviço de revogação. Ele não grava no destino, inicia processos de uma Skill ou envia dados. Trate o texto retornado como dado da fonte escolhida. O host continua responsável por decidir o que ler, o que incluir no contexto e quais ações autorizar.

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
