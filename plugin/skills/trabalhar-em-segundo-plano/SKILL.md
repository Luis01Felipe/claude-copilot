---
name: trabalhar-em-segundo-plano
description: Como fazer tarefas no Windows sem atrapalhar o usuário, enquanto ele usa o computador - agir nas janelas dele sem tomar o mouse, abrir telas invisíveis e dividir o trabalho entre ajudantes em paralelo, gastando poucos tokens. Use quando o usuário disser "enquanto eu faço outra coisa", "em segundo plano", "sem me atrapalhar", "em paralelo", "pesquisa isso pra mim", "compara esses sites", ou quando a tarefa tiver partes independentes, for longa ou repetitiva, mesmo que ele não peça segundo plano.
---

# Trabalhar em segundo plano

O usuário está no mesmo computador, trabalhando. O bom resultado é ele não perceber você, e receber a tarefa pronta.

## Onde fazer

Escolha o primeiro que serve.

| A tarefa | Onde |
|---|---|
| Sai por comando, arquivo ou leitura de página pública | Terminal ou `WebFetch`, sem tela nenhuma |
| Usa uma janela, uma aba, um arquivo aberto ou uma conta do usuário | `run_steps` sem `where` |
| Longa, num site com login, ou a aba dele está em uso | `where="contas"`: o navegador do Piu, já conectado. Veja a skill `entrar-nas-contas` |
| O mesmo, e o usuário está digitando ou em reunião | `where="fundo"`: se não der sem o mouse dele, falha em vez de interromper |
| Não depende das contas dele: pesquisar, comparar, formulário público, programa à parte | `where="precos"`: uma tela invisível com o nome que você der |
| Ele quer ver acontecer, ou precisa da janela na frente no fim | `where="frente"` |

## Telas invisíveis

```json
{"where": "precos", "close": true, "steps": [
  {"do": "open", "target": "https://exemplo.com/produto"},
  {"do": "wait_for", "text": "R$"},
  {"do": "find", "text": "R$"}]}
```

- O primeiro uso do nome cria a tela. As próximas chamadas com o mesmo nome continuam nela.
- O navegador de lá é limpo: sem as contas, os favoritos e as extensões do usuário. Se aparecer um login, mude para `where="contas"` ou para as janelas dele.
- Não abrem lá: programas da Microsoft Store, pastas, `ms-settings:`, terminais e programas que já estão abertos na tela do usuário. O relatório diz o que fazer em cada caso.
- Copiar e colar não funciona lá, porque a área de transferência é a do usuário. Leia com `read` e escreva com `type`.
- Cabem até quatro telas ao mesmo tempo.
- O usuário pode assistir a elas ao vivo no mascote, e assumir uma com o botão Mexer. Enquanto está com ele, o Piu não age lá: espere. Quando ele devolver, leia a tela antes de continuar, porque ela mudou.
- Se ele pedir para ver, chame `hidden_screens(show=true)` em vez de mandar imagens: não gasta tokens.

**Feche o que abriu.** Mande `close=true` na sequência que traz o último dado; antes disso, a tela fechada perde a página. Se a tarefa falhar ou você desistir, chame `hidden_screens(close="nome")`. Antes da resposta final, nenhuma tela sua pode estar aberta. O Piu fecha sozinho as esquecidas, mas até lá elas ocupam a memória do computador.

Repetir isso todo dia, ou quando algo acontecer, é uma tarefa agendada: veja a skill `tarefas-agendadas`.

## Planejar

1. **Escreva o que precisa ser verdade no fim**, com as palavras do pedido. É por essa lista que você vai conferir.
2. **Faça o menor plano que chega lá.** Uma etapa é um resultado ("preço da loja A"), não um clique. Não crie etapa só para relatar.
3. **Separe o que é independente.** Partes que não usam o resultado uma da outra correm ao mesmo tempo. Partes que mexem no mesmo site, arquivo ou formulário vão em ordem.

## Dividir

- **Uma ou duas partes curtas:** faça você. Mande as sequências de telas diferentes na mesma mensagem, e elas correm juntas.
- **Três ou mais partes, ou partes de várias idas e voltas:** use o agente `ajudante`, um por parte, todos na mesma mensagem. Ele usa um modelo mais barato e devolve só o resultado, então as páginas não enchem a sua conversa. Enquanto eles trabalham, faça a sua parte.
- **Sem ajudantes na sua lista de agentes:** use uma tela por parte, você mesmo.

O ajudante não vê esta conversa. O pedido precisa ter: o nome da tela, o resultado esperado, os dados exatos (endereço, texto, valores) e o que não fazer. Se o que ele devolver não trouxer o valor nem a página de onde saiu, a parte não está pronta.

O que é difícil de desfazer (enviar, comprar, apagar) fica com você, depois do sim do usuário.

## Gastar pouco

- Um ajudante carrega as próprias instruções. Para uma leitura só, ele custa mais do que fazer você mesmo.
- Numa página que você não conhece, peça o texto e os controles na mesma sequência (`read` e `read` com `what: "controls"`): a próxima já preenche e clica.
- Prefira `find` a `read`, e `read` com `max_chars` a uma imagem. O texto é exato e custa menos.
- Não peça captura para confirmar o que o relatório já disse.
- Anote o fato que você precisa, com o valor exato, e não releia a página.

## Conferir

Confira cada item da lista do começo com o que você viu **depois** da última mudança. Plano cumprido não é prova. Prova é o "Salvo" na tela, o arquivo na pasta, o valor lido de novo.

- Item sem prova: confira agora, ou diga ao usuário que não conferiu.
- Ação que você não sabe se funcionou (a tela travou, o relatório parou no meio): veja o estado antes de repetir. Repetir às cegas envia duas vezes.
- Conferir não pode mudar o que foi feito: leia, não clique.
