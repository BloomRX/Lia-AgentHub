# Lia Agent Hub · homologação do contexto seletivo

Ensaio de 02/12/2026. A retomada do Lia Research em `ECOSSISTEMA.md` e `provas/contexto/README.md` comparou o Hub em `00613b8` com protótipos de franquia por turno e cache em Linux. O pacote técnico permanece interno. A prova de concorrência deste relatório usou Windows 11 build 26200, Python 3.14.3 e Hub `a57f6f6`. A inspeção do consumidor usou Lia-Project `e6f6ed21`.

| Mecanismo | Estado e evidência | Limite de adoção |
| --- | --- | --- |
| Leitura seletiva | IMPLEMENTED e VALIDATED. `skill read-context` limita cada membro a no máximo 64 KiB, verifica o ZIP, a revisão, dependências e revogações e lê apenas o texto escolhido. O digest do guia foi `5435eec1e6cbbd9d2f6980083a431d0a6ee98905158a22494876081aedf2a924` em ambos os ambientes. | A verificação continua lendo o ZIP completo. A medição Windows devolveu 384 bytes em ambos os caminhos e inflou 384 contra 3.147.165 bytes. Medianas de 119,26 ms para leitura e 211,38 ms para materialização em cinco pares. |
| Franquia acumulada | EXECUTED em um host sintético. Três leituras simultâneas com teto individual de 1.024 bytes devolveram 1.152 bytes. Serializar a chamada e o débito no host retornou 384, 384 e 0, com 256 bytes de saldo. | O Hub limita por chamada. O Stage confirma e serializa cada leitura manual, passa seu `maxBytes` e valida bytes, hash e membro. O caminho inspecionado não mantém saldo de turno do modelo. Reutilizar `max_bytes` quando houver uma montagem de contexto de turno. |
| Processamento em lote | IMPLEMENTED para `skill.validate` supervisionado, até oito itens, com grants individuais, identidade de solicitação e consulta por lote. Pesquisa mediu 16 → 2 chamadas para registro + consulta. A primeira resposta foi 4.952 bytes avulsa, 5.124 em lote e 3.022 em lote compacto, com contagens de validação equivalentes. | O lote medido pertence ao broker de validação. O carregamento de texto continua por membro. Início e provisionamento ficaram fora da medição. |
| Revogação e integridade | VALIDATED na API real. Após duas leituras válidas, uma revogação nova e a alteração de um byte em outra cópia do pacote causaram recusas separadas, com diagnósticos distintos, antes de entregar texto. O Stage mantém o status de recusa e suprime o erro bruto do subprocesso. | Um hit de cache futuro precisaria respeitar revisão, hash do pacote, membro, dependências, escopo do host e a política e lista de revogações vigentes. No caminho inspecionado a leitura revalida esses dados a cada chamada. |
| Cache e sinais críticos | RESEARCH. A projeção do Research preservou 6 de 6 sinais com 2.343 bytes. O controle por truncamento perdeu os seis. Uma mudança relevante ou de política invalidou a entrada do cache sintético. | O protótipo usa um oráculo de registros necessários e não prova seleção automática ou cache de produção. Manter erro, aviso, ação recusada e código de saída disponíveis na respectiva fronteira. Priorizar este teste antes de adotar cache. |
| Tokens | NOT_TESTED. Os gates foram locais e sem chamada de modelo. | Medir por uso reportado pelo provedor em A/B com modelo fixado, entradas autorizadas e avaliação separada de qualidade. Bytes, chamadas e latência aparecem separadamente. |

O contrato de leitura permanece na CLI existente. A trava e a contabilidade pertencem ao ensaio do consumidor e não acrescentam um caminho de runtime ao Hub. Quatro testes do leitor do Stage passaram no Node 24.22.2, cobrindo argumentos, resposta fora do limite, recusa sanitizada e cancelamento.

```powershell
$env:PYTHONPATH = 'src'
python -X utf8 -B docs/examples/skill_context_concurrency_probe.py
```

O probe usa a fixture sintética existente, grava apenas em pasta temporária e chama `read_context` diretamente. O CI do Hub na integração da PR #8 passou em Windows e Linux. O job de empacotamento Windows é condicionado à branch Arena histórica e ficou pulado. A PR #8 atualizou a referência de instruções do Stitch e conservou a autoridade da V1.2.0-FROZEN. [PR #8](https://github.com/BloomRX/Lia-AgentHub/pull/8) · [CI pós-merge](https://github.com/BloomRX/Lia-AgentHub/actions/runs/47021042802)

Contratos e evidências de origem. [Leitura seletiva](SKILL-CONTEXT-SELECTIVE.md) · [Execução supervisionada](../architecture/SUPERVISED-EXECUTION-V1.md) · [Leitor do Stage](https://github.com/BloomRX/Lia-Project/blob/e6f6ed21fca809aade1407fb6757e15dd9c8a429/lia/stage/src/main/stage-hub-context.ts)
