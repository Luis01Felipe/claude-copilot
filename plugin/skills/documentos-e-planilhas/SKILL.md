---
name: documentos-e-planilhas
description: Como criar, preencher e corrigir documentos, planilhas e apresentações no Windows (Word, Excel, PowerPoint, Google Docs, LibreOffice, PDF) sem perder o trabalho do usuário nem deixar texto trocado pela correção automática. Use quando o usuário pedir para escrever, editar, formatar, preencher, somar, organizar ou exportar um documento ou uma planilha, "arruma esse texto", "passa isso para o Excel", "exporta em PDF", esteja o arquivo aberto ou não.
---

# Documentos e planilhas

O trabalho do usuário está no arquivo. Duas coisas estragam tudo: gravar por cima do que ele tinha, e o programa trocar sozinho o que você digitou.

## Pelo arquivo ou pela janela

| Situação | Caminho |
|---|---|
| Arquivo fechado, muitos dados, conta ou formatação repetida | Pelo arquivo, com um script. É exato e não toma a tela |
| Arquivo aberto no programa dele | Pela janela dele, com `run_steps`. Um script esbarra no arquivo preso ou perde o que ele não salvou |
| Documento num site (Google Docs, Office na web) | Pela aba dele. Se houver um conector do serviço, use o conector |
| Só ler | `screen_read(window="nome do arquivo")`, ou o arquivo direto |

Está aberto? `window_list(query="nome do arquivo")` responde. Um `*` no título quer dizer que há mudança não salva.

## Antes de mudar

- **Leia o que existe.** Títulos, colunas, fórmulas, estilo. O que você acrescentar deve parecer feito pela mesma pessoa.
- **Mudança grande:** trabalhe numa cópia ao lado, com nome que diga o que é (`relatório - revisado.docx`), e conte onde está.
- **Planilha:** descubra onde os dados começam e acabam, se há linhas ocultas, filtro ligado ou total no fim. Escrever depois do total quebra a conta.

## Escrever na janela

- Diga o campo com `into` quando ele tiver nome. No corpo de um documento, clique no ponto e digite na mesma sequência.
- **Bloco grande de texto:** digite por partes, e leia o fim depois de cada uma.
- **A correção automática muda o texto:** aspas viram curvas, `(c)` vira ©, a primeira letra fica maiúscula, `1/2` vira data ou fração. Leia de volta e conserte com `ctrl+z` logo depois da troca, que desfaz só ela.
- **Excel:** `ctrl+g` leva à célula pelo endereço. Digite o valor e confirme com Enter. Número longo, código com zero na frente e texto que parece data precisam da célula em formato de texto antes.
- **Decimal:** siga o que a planilha já usa. Em português é vírgula: `1234.56` pode virar texto, e a soma ignora.
- Errou? `ctrl+z` na hora. Não conserte por cima.

## Contas

- Prefira fórmula a valor calculado por você: ela continua certa quando os dados mudarem.
- Confira o total por outro caminho, com um script ou a soma da barra de status.
- Diga o que ficou de fora: linha vazia, texto no lugar de número, duplicada.

## Salvar e exportar

- `ctrl+s` grava por cima. Use se ele pediu para mudar aquele arquivo. Se não, "Salvar como", com outro nome.
- Pergunta sobre substituir ou trocar de formato: leia antes de responder. Trocar `.docx` por outro formato pode perder formatação.
- PDF: exporte, e olhe o arquivo que saiu. Tabela cortada e página em branco só aparecem ali.

## Conferir

Confira o arquivo, não a lembrança do que você digitou.

- Leia o trecho mudado **depois** da última alteração, inteiro, e compare com o pedido palavra por palavra, número por número.
- O resto continua igual? Veja o que vem antes e depois.
- Salvou? O `*` sumiu do título, ou a data do arquivo em `file_search` é de agora.
- Aparência importa? Aí sim, uma imagem da página pronta.
