# Piu

[![CI](https://github.com/Luis01Felipe/piu/actions/workflows/ci.yml/badge.svg)](https://github.com/Luis01Felipe/piu/actions/workflows/ci.yml)
[![Licença](https://img.shields.io/badge/licen%C3%A7a-Apache%202.0-blue.svg)](LICENSE)
![Windows 10 e 11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6.svg)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB.svg)

O Piu é um copiloto de mesa. Ele é um mascote que fica no canto da tela: você conversa com ele por texto ou voz, aponta coisas na tela, e ele vê, clica, digita e roda comandos com a sua aprovação. Você também comanda o mascote com gestos de mão, pela webcam.

O chat funciona com a IA que você tem: **Claude**, **Codex**, **Ollama** ou **LM Studio**. Você escolhe a IA, o modelo e o nível de inteligência no próprio chat.

https://github.com/user-attachments/assets/fb9287b0-f320-4a0f-aa58-fcc9493cafab

<p align="center"><em>O Piu em 30 segundos. Se o player não aparecer, <a href="docs/video/piu.mp4">baixe o vídeo</a>.</em></p>

<p align="center">
  <img src="docs/img/piu.png" alt="O Piu, nos oito modelos que você pode escolher" width="720">
</p>

<p align="center">
  <img src="docs/img/chat.png" alt="Conversa com o mascote" width="230">
  <img src="docs/img/aprovacao.png" alt="Pedido de aprovação" width="230">
  <img src="docs/img/tarefas.png" alt="Tarefas agendadas" width="230">
  <img src="docs/img/gestos.png" alt="Gestos pela webcam" width="230">
</p>

<p align="center"><em>Imagens geradas com conversa, tarefas e mão simuladas, por <code>scripts/docs_images.py</code>.</em></p>

São duas peças que funcionam juntas ou separadas:

- **Mascote.** Janela com chat próprio, seletor de IA e de modelo, skills, microfone, voz, marcações na tela, histórico de conversas e o painel dos gestos.
- **Servidor MCP `piu`.** Dá ao app do Claude e ao Claude Code 48 ferramentas: tela, mouse, teclado, janelas, telas invisíveis, tarefas agendadas, arquivos, processos, webcam, voz, gestos e leitura das outras conversas. Ele vem com onze skills, que ensinam a IA a usar o Windows, e com um ajudante para dividir o trabalho.

Projeto independente, sem vínculo com a Anthropic.

## O que ele faz

| | |
| :--- | :--- |
| **Chat no canto da tela** | Texto, respostas ao vivo, histórico de conversas que a IA retoma com a memória. As respostas aparecem formatadas: títulos, listas, tabelas, tarefas, citações e blocos de código com a linguagem e o botão **Copiar**. Cada resposta terminada ganha um **Copiar** próprio. |
| **Nome do mascote** | Dê um nome ao seu mascote em **Ajustes > Nome**, na tela vazia ou dizendo "vou te chamar de Eric Jr". O nome aparece no painel, no campo de texto e nos pedidos, e a IA passa a atender por ele. Pelo menu de gestos, **Ajustes > Nome** abre o ditado. |
| **Aparência do mascote** | Em **Ajustes > Aparência**, escolha primeiro o modelo: Piu (o padrão), Orelhudo, Orelhinha, Cacho, Pinguim, Asas, Pelúcia ou Original (o desenho até a versão 1.9). Cada miniatura já mostra o modelo com as suas cores. Depois escolha a cor do corpo (azul, o padrão, coral, verde, lilás, mostarda ou grafite), os olhos (redondos, grandes, ovais ou pontinhos) e um acessório (óculos, boné, fone ou gravata). Os temas prontos combinam cor, olhos e acessório sem trocar o modelo: Clássico, Estudioso, Esportivo, DJ e Formal. A prévia mostra cada escolha na hora. Pelo menu de gestos, **Ajustes > Aparência** escolhe com os dedos. Dá para pedir também: "modelo pinguim", "vira o original", "fica azul", "põe óculos", "tira o boné", "olhos grandes", "tema DJ". A aparência vale no rosto dos avisos, no ícone da janela e no ícone dos atalhos: menu Iniciar, área de trabalho e o atalho fixado na barra de tarefas mudam um instante depois da escolha. A luz do peito não muda: ela mostra o estado dos gestos. A aparência fica no `config.json` (`mascot_design`, `mascot_color`, `mascot_eyes`, `mascot_accessory`), e `mascot_color` aceita também uma cor `#RRGGBB`. |
| **Avisos legíveis** | Quando algo falha, o painel mostra um aviso em português no lugar do erro técnico: o que houve, o que fazer e um botão que resolve, como **Tentar de novo**, **Entrar de novo** ou **Compactar**. O erro original fica em **Ver detalhes**. Pelo menu de gestos, a primeira opção depois de uma falha é **Tentar de novo**. |
| **IA, modelo e inteligência** | O botão do modelo, no campo de texto, lista os modelos que a sua conta ou a sua máquina têm. As linhas **Inteligência**, **Permissões** e **IA**, no fim da lista, trocam o nível de inteligência, o modo de permissões e a IA. |
| **Skills** | A IA usa uma skill sozinha quando a mensagem bate com a descrição dela, inclusive frases combinadas. Digite `/` no campo de texto para ver as skills e os comandos da IA em uso. No Claude, a lista traz os comandos do Claude Code que funcionam sem terminal, como `/compact`, `/context`, `/goal` e `/recap`. As setas escolhem e o Enter confirma. A mesma lista abre em **+ > Skills**. Escolha uma e complete o pedido. |
| **Voz** | Fale e a mensagem é enviada quando você para (1 s de silêncio; em falas longas, até 2 s). A transcrição roda no seu computador (Whisper). O mascote lê a resposta em voz alta, frase a frase, enquanto ela ainda está chegando. |
| **"Oi Piu"** | Chame o mascote pela voz, como "Ok Google": ele vem para a sua tela e ouve o pedido. Diga tudo de uma vez ("Oi Piu, abre o bloco de notas") e o pedido vai direto. O áudio não sai do computador. Ligue em **Ajustes > Ouvir "Oi Piu"** ou no menu de gestos. |
| **Modo conversa** | Fale e ouça em sequência, sem tocar em nada. Depois de responder, o mascote ouve de novo. Fale por cima da voz para interromper. No Claude, a conversa curta vai para o Haiku 5.5 na inteligência média, e o pedido que usa o computador fica com o modelo escolhido. Ligue em **Ajustes > Modo conversa** ou no menu de gestos. |
| **Apontar na tela** | Marque regiões da tela e comente cada uma. Selecione um texto em qualquer programa e mande para o chat. Ou cole um print no campo de texto com `Ctrl+V`. |
| **Anexar arquivos** | Em **+ > Anexar arquivo**, arrastando para o campo ou colando com `Ctrl+V`. Vale para PDF, planilha, documento, imagem e pasta. A IA recebe o caminho e lê o arquivo. `Ctrl+Alt+F6` anexa os arquivos selecionados no Explorador de Arquivos. |
| **Perguntas com opções** | Quando precisa que você escolha, a IA mostra as opções no painel. Responda com um clique, com os dedos ou ditando outra resposta. |
| **Comandos em segundo plano** | No Claude, a IA deixa um comando demorado rodando e segue a conversa. Quando o comando termina, ela volta sozinha para contar o resultado. |
| **Navegador do Chrome** | No Claude, a IA usa a extensão [Claude in Chrome](https://code.claude.com/docs/en/chrome) para ler e usar páginas no seu Chrome, com as contas já abertas: lê a página como texto em vez de tirar prints e rolar. Ler a página não pede aprovação; clicar, digitar e navegar pedem. Precisa da extensão instalada e de login num plano pago do Claude. Desligue em **Chat > Navegador do Chrome**. |
| **Memória** | A IA guarda fatos curtos que valem para as próximas conversas: o navegador que você usa, o que fica em cada monitor, que um servidor exige VPN, cada correção sua. A memória fica em `logs/memoria.md`, um texto que você pode ler e editar. Peça "esqueça que…" para apagar. Senhas e tokens são recusados. |
| **Agir no computador** | A IA vê a tela, clica, digita, abre programas, roda comandos e edita arquivos. O que altera algo pede a sua aprovação. |
| **Ações em sequência** | A IA planeja e manda vários passos de uma vez: ir para a janela, preencher os campos, clicar em **Salvar** e esperar o aviso. Cada passo espera o botão ou o campo aparecer, e a sequência para no primeiro problema. O pedido de aprovação mostra todos os passos, um por linha. |
| **Trabalha sem o seu mouse** | A IA clica, digita e lê nas suas janelas sem mover o seu mouse, sem usar o seu teclado e sem trazer a janela para a frente. Você continua digitando em outra. Se um passo só funcionar com o mouse de verdade, ela usa e avisa. Desligue em **Ajustes > Trabalhar sem o meu mouse**. |
| **Telas invisíveis** | Para pesquisar, comparar sites ou usar um programa à parte, a IA abre uma tela que não aparece em nenhum monitor, com um navegador limpo, sem as suas contas. Até quatro telas trabalham ao mesmo tempo. As telas fecham no fim da tarefa, e também se a IA falhar, esquecer ou for encerrada. |
| **Assistir e mexer nas telas** | Clique na linha que aparece no painel, ou em **Ajustes > Telas invisíveis**, para ver as telas ao vivo, até quatro lado a lado. Um anel mostra onde a IA acabou de agir. **Mexer** passa a tela para você, com o seu mouse e o seu teclado, enquanto a IA espera. **Devolver** a entrega de volta. Assistir não gasta tokens. Fechar uma tela, ou o mascote com a IA trabalhando, sempre pede confirmação. |
| **Tarefas agendadas** | O Piu trabalha sozinho num horário (uma vez, de hora em hora, todo dia, dias úteis, toda semana), quando chega mensagem num programa ou quando o texto de uma janela muda. Crie em **Tarefas**, na lista de conversas, ou peça: "todo dia às 8, resuma as notícias". Vigiar um programa não gasta tokens: a IA só é chamada quando algo acontece. Antes de enviar, publicar ou gravar, a tarefa pede o seu sim. Ela só roda com o Piu aberto e o computador acordado. |
| **Contas do Piu** | Um navegador só dele, em que você entra nas suas contas uma vez. Depois, a IA trabalha com elas numa tela invisível, sem tocar no seu navegador. Se você ligar, ela também entra sozinha com a senha salva nesse navegador e preenche o código que chegou por e-mail ou num aviso do Windows. A IA não vê a senha nem o código. Bancos e pagamentos ficam sempre com você. Fica em **Ajustes > Contas do Piu**. |
| **Ajudantes** | No Claude, a IA divide uma tarefa entre ajudantes, cada um na sua tela invisível, enquanto faz outra parte. Eles usam um modelo mais barato e devolvem só o resultado. |
| **Volta ao campo certo** | Você pode clicar em outra janela enquanto a IA pensa. Antes de digitar, ela confere onde está o cursor de texto, volta ao campo certo e depois devolve a sua janela. Se não conseguir voltar, ela não digita. |
| **Botões pelo nome** | A IA acha botões, campos e textos pelo nome, direto da interface do Windows, e lê a janela como texto. Precisa de menos capturas de tela e erra menos o clique. |
| **Modo automático** | Em **Permissões**, no botão do modelo. A IA age sem perguntar a cada passo. No Claude, a verificação de segurança do Claude Code aprova ou barra cada ação. Nas outras IAs, o mascote ainda confirma o que é difícil de desfazer. |
| **Tarefas longas** | A IA dá até 250 passos por mensagem. Ao chegar no limite, ela para para você conferir o andamento. **Continuar de onde parei** segue a mesma conversa. Ajuste em `chat_max_steps`. |
| **Outras conversas** | A IA lista, lê e pesquisa as conversas antigas do mascote e as sessões do Claude Code deste computador, inclusive as da aba Code do app do Claude. Peça "faça o que o Claude pediu no outro chat". Desligue com `chat_history`. |
| **Login vencido** | Se o login do Claude Code vencer, o mascote avisa em português. **Entrar de novo** abre o login num terminal, e a sua mensagem volta para o campo. |
| **Atualização automática** | Ao abrir, o mascote confere as releases do GitHub. Se saiu uma versão nova, ele instala, atualiza as dependências e reabre. O servidor MCP usa a mesma pasta e é atualizado junto. Desligue em **Ajustes > Atualizar sozinho**. |
| **Contexto do sistema** | A IA sabe que roda integrada ao Windows, em que monitor o mascote está e qual janela você estava usando. "Esta tela" é a tela do mascote. Ela escolhe o caminho mais direto: linha de comando, API ou leitura de página antes de clicar na tela. Não digita no próprio mascote por engano. |
| **Abre como estava** | Ao fechar, o mascote guarda onde estava na tela, se o painel estava aberto, se os gestos estavam ligados e se a câmera aparecia. Ao abrir, volta igual. A IA, o modelo, a inteligência, as permissões, a voz e o modo conversa também ficam guardados. |
| **Gestos** | Comandam só o mascote, nunca o mouse. Moldura com as duas mãos abre a marcação da tela: a moldura escolhe a região e você dita o comentário, sem mouse nem teclado. Passar a mão aberta leva o mascote para a outra tela. Indicador + mínimo liga o microfone. A mão aberta parada abre o menu de gestos: os dedos escolhem entre parar a IA, nova conversa, modelo, permissões, conversas e ajustes. O menu aparece sempre no alto da tela, no canto do lado do mascote, e fecha sozinho em 3 s sem resposta. Escolha a webcam em **Ajustes > Câmera**. Responda à IA com joinha ou polegar para baixo: num pedido de permissão, permite ou nega; se a resposta terminou numa pergunta de sim ou não ("Posso enviar o rascunho?"), manda "Sim" ou "Não" no chat. Numa escolha entre duas opções ("Envio agora ou depois?"), joinha ou 1 dedo manda a primeira e polegar para baixo ou 2 dedos, a segunda. Com o microfone aberto, o gesto do microfone encerra a fala e envia. |
| **Pausa imediata** | `Ctrl+Alt+F12` bloqueia mouse e teclado da IA na hora. |

## IAs do chat

O mascote procura as IAs instaladas e mostra só as que encontra. A lista de modelos vem da própria IA: cada conta e cada máquina vê o que tem.

| IA | O que precisa | Quem cuida de skills, MCPs, contexto e subagentes |
| :--- | :--- | :--- |
| **Claude** | [Claude Code](https://claude.com/claude-code) com login feito. | O Claude Code. Os modelos são os do seu plano. |
| **Codex** | [Codex CLI](https://github.com/openai/codex) com login feito (`codex login`). | O Codex. Os modelos são os da sua conta. |
| **Ollama** | [Ollama](https://ollama.com) aberto, com um modelo baixado. | O mascote. |
| **LM Studio** | [LM Studio](https://lmstudio.ai) com o servidor local ligado. | O mascote. |

Com o Ollama e o LM Studio, o mascote acrescenta o que falta ao modelo local:

- **Ferramentas.** PowerShell, leitura e edição de arquivos, busca e as ferramentas de tela, mouse e teclado deste projeto.
- **MCPs.** Os servidores MCP que você já usa no Claude Code, no app do Claude e no LM Studio aparecem na aba **MCPs** (em **Ajustes > MCPs dos modelos locais**), desligados até você ligar. Para um servidor novo, cole o JSON dele na aba: vale `{"mcpServers": {...}}`, `{"nome": {...}}` ou o comando `claude mcp add-json`. Servidores por programa local (`command`) e por endereço (`url`, HTTP ou SSE) funcionam. Pelo menu de gestos, **Ajustes > MCPs dos modelos locais** liga e desliga cada um com os dedos.
- **Skills.** Pastas com `SKILL.md` em `plugin/skills/` (as que vêm com o Piu), `skills/`, `~/.claude/skills`, `~/.codex/skills` e `~/.agents/skills`.
- **Contexto.** O começo da conversa vira um resumo quando o contexto enche. O comando `/compact` faz isso na hora.
- **Subagentes.** O modelo delega uma tarefa a um subagente, que devolve só o relatório.

Use um modelo local que aceite ferramentas. Sem isso, ele só conversa, e o seletor avisa.

No Claude, as skills da sua conta vêm ligadas. Os MCPs da sua conta vêm desligados, porque gastam mais do plano: ligue em **Ajustes > MCPs da conta do Claude**.

### Skills que vêm com o Piu

| Skill | O que ensina |
| :--- | :--- |
| `controlar-o-windows` | Planejar, mandar a sequência inteira e digitar no campo certo. |
| `entender-a-tela` | Descobrir de que tela, janela ou aba você está falando. |
| `abrir-programas` | Abrir, reaproveitar e fechar programas, pela interface ou pelo terminal. |
| `achar-arquivos` | Achar arquivos pelo nome, tipo, data ou conteúdo. |
| `mensagens-e-chats` | Ler e enviar mensagens sem errar a pessoa, sem usar o seu mouse. |
| `navegar-em-sites` | Chegar direto na página, filtrar, preencher formulários e tirar dados exatos. |
| `entrar-nas-contas` | Trabalhar em sites com login sem pedir nem ver a sua senha. |
| `documentos-e-planilhas` | Criar e corrigir documentos e planilhas sem perder o que você fez. |
| `tarefas-agendadas` | Criar, testar e consertar tarefas que rodam sozinhas. |
| `trabalhar-em-segundo-plano` | Escolher onde trabalhar, usar telas invisíveis, dividir a tarefa e gastar poucos tokens. |
| `instalar-o-piu` | Instalar, atualizar e consertar o próprio Piu. |

Cada skill termina com a seção **Conferir**, que diz como provar que o trabalho deu certo.

O instalador registra o Piu como um [plugin do Claude Code](https://code.claude.com/docs/en/plugins). As ferramentas e as skills chegam juntas ao Claude Code, à aba Code do app do Claude e ao mascote. As outras IAs leem as mesmas skills pela ferramenta `guide`.

O plugin traz também o agente `ajudante`, que o Claude chama para fazer uma parte da tarefa numa tela invisível.

O suporte ao Codex, ao Ollama e ao LM Studio é novo. Os testes automáticos usam servidores simulados. Relate problemas nas [issues](https://github.com/Luis01Felipe/piu/issues).

## Requisitos

- Windows 10 ou 11.
- [uv](https://docs.astral.sh/uv/getting-started/installation/). Ele instala o Python 3.12 do projeto.
- Uma IA para o chat: [Claude Code](https://claude.com/claude-code) ou Codex CLI com login feito, ou Ollama ou LM Studio com um modelo baixado. Com o Claude e o Codex, o uso conta no seu plano.
- Webcam para os gestos e microfone para a voz. Os dois são opcionais.
- Cerca de 2 GB de disco, contando dependências e o modelo de voz.

## Instalação

```powershell
git clone https://github.com/Luis01Felipe/piu.git
```

```powershell
cd piu
```

```powershell
.\instalar.cmd
```

O instalador cria o ambiente em `.venv`, instala as dependências nas versões do `uv.lock`, baixa o modelo de voz e roda uma verificação rápida. Fora da pasta do projeto, ele faz duas coisas: cria dois atalhos, um no menu Iniciar e um na área de trabalho, e registra o plugin do Piu no Claude Code. Para não registrar, use `.\instalar.cmd -SemPlugin`. No final, mostra a entrada pronta para a aba Chat do app do Claude.

Já usa o Claude Code? Peça a ele: "instale o Piu de https://github.com/Luis01Felipe/piu". Ele segue estes mesmos passos.

Depois, abra o mascote pelo atalho **Piu**, no menu Iniciar ou na área de trabalho. Ele abre sem janela de terminal.

Para ele abrir junto com o Windows, ligue **Ajustes > Abrir com o Windows** no mascote. Ele abre minimizado, só o bichinho.

Para remover os atalhos:

```powershell
.venv\Scripts\python.exe -m piu.shortcuts remove
```

O passo a passo completo, com o registro no app do Claude e no Claude Code, está em [Instalação](https://github.com/Luis01Felipe/piu/wiki/Instalação).

## Atalhos

| Atalho | Efeito |
| :--- | :--- |
| `Ctrl+Alt+F10` | Liga o microfone. A mensagem é enviada quando você para de falar. |
| `Ctrl+Alt+F9` | Abre o chat com o cursor no campo de texto. |
| `Ctrl+Alt+F8` | Mostra ou minimiza o mascote. |
| `Ctrl+Alt+F7` | Marca e comenta regiões da tela. |
| `Ctrl+Alt+F6` | Leva o texto selecionado para o chat. No Explorador de Arquivos, leva os arquivos selecionados. |
| `Ctrl+Alt+F11` | Liga ou desliga os gestos e a câmera. |
| `Ctrl+Alt+F12` | Pausa ou libera o controle da IA. |

Todos podem ser trocados no `config.json`.

## Segurança e privacidade

Este projeto dá ao Claude o mesmo alcance que você tem no teclado e no mouse. Leia [Segurança e privacidade](https://github.com/Luis01Felipe/piu/wiki/Segurança-e-privacidade) antes de usar. O essencial:

- **O que sai da máquina.** Capturas de tela, fotos da webcam pedidas pelo Claude, arquivos lidos, saídas de comandos, marcações e texto selecionado entram na conversa e são enviados ao serviço da IA em uso (Anthropic no Claude, OpenAI no Codex). Com o Ollama e o LM Studio, a conversa fica na sua máquina. Não deixe na tela dados que você não pode compartilhar. Siga a política de segurança da informação da sua empresa.
- **O que fica na máquina.** O vídeo da câmera e o áudio do microfone são processados localmente (MediaPipe e Whisper) e não são gravados. As conversas do mascote ficam em `logs/chats`, a memória das conversas com modelos locais em `logs/local_sessions` e os fatos que a IA guardou em `logs/memoria.md`, sem criptografia.
- **Navegador.** Com o navegador do Chrome ligado, a IA vê as páginas abertas no seu Chrome, inclusive as com login. O que ela lê entra na conversa.
- **Servidores MCP.** Um servidor MCP é um programa que roda no seu computador, com o seu usuário. Ligue só os que você conhece. Antes de ativar um servidor colado, a aba **MCPs** mostra o comando que ele vai rodar. Valores de `env`, cabeçalhos e chaves no endereço aparecem mascarados (`•••`) na tela e nos avisos, mas ficam gravados como texto no `mcp.json` do mascote. Um servidor com endereço na internet recebe o que a IA mandar para ele.
- **Aprovação.** Comandos que alteram algo, edições de arquivo, cliques e digitação pedem a sua aprovação. Leia o pedido antes de permitir.
- **Modo automático.** Vem desligado. Ligado, a IA age sem pedir aprovação a cada passo. Use quando confiar na tarefa, e pause com `Ctrl+Alt+F12` se algo sair do esperado.
- **Contexto.** Cada mensagem leva o monitor em que o mascote está e o título da janela que você estava usando.
- **Telas invisíveis.** O navegador delas é novo e vazio: não tem as suas contas, os seus favoritos nem as suas extensões. A pasta dele é apagada quando a tela fecha. Os programas abertos lá rodam com o seu usuário e alcançam os seus arquivos.
- **Contas do Piu.** Esse navegador é a exceção: ele guarda as contas em que você entrou, numa pasta deste computador (`.piu\contas`, na sua pasta de usuário). Quem usa o seu Windows alcança essas contas. **Entrar sozinho** e **Preencher códigos** vêm desligados.
- **Tarefas agendadas.** Uma tarefa roda sem você por perto. O que envia, publica ou grava espera o seu sim por 10 minutos. Só você libera uma tarefa para concluir sozinha, na tela **Tarefas**.
- **Senhas.** A IA é instruída a não digitar senhas nem dados de pagamento. O Piu não lê as senhas do seu navegador: quem guarda e preenche a senha é o navegador do Piu, e só se você ligar.

## Documentação

A [wiki](https://github.com/Luis01Felipe/piu/wiki) tem o guia completo:

- [Instalação](https://github.com/Luis01Felipe/piu/wiki/Instalação)
- [Mascote](https://github.com/Luis01Felipe/piu/wiki/Mascote)
- [Segundo plano](https://github.com/Luis01Felipe/piu/wiki/Segundo-plano)
- [Tarefas](https://github.com/Luis01Felipe/piu/wiki/Tarefas)
- [Contas do Piu](https://github.com/Luis01Felipe/piu/wiki/Contas-do-Piu)
- [Gestos](https://github.com/Luis01Felipe/piu/wiki/Gestos)
- [Ferramentas MCP](https://github.com/Luis01Felipe/piu/wiki/Ferramentas-MCP)
- [Configuração](https://github.com/Luis01Felipe/piu/wiki/Configuração)
- [Segurança e privacidade](https://github.com/Luis01Felipe/piu/wiki/Segurança-e-privacidade)
- [Solução de problemas](https://github.com/Luis01Felipe/piu/wiki/Solução-de-problemas)
- [Desenvolvimento](https://github.com/Luis01Felipe/piu/wiki/Desenvolvimento)
- [Estudo do NOCA e do Skydive](https://github.com/Luis01Felipe/piu/wiki/Estudo-do-NOCA-e-do-Skydive)

## Testes

```powershell
.venv\Scripts\python.exe tests\run_all.py
```

Roda as suítes que não mexem no mouse, não ligam a câmera e não chamam nenhuma IA. O Codex, o Ollama e o LM Studio são simulados. São as mesmas do CI, que roda a cada envio ao GitHub.

As janelas dos testes abrem numa área de trabalho oculta do Windows: nada pisca na sua tela e você pode continuar usando o computador. Para ver as janelas, rode com `--visible`.

```powershell
.venv\Scripts\python.exe tests\run_all.py --input
```

Inclui as suítes que movem o mouse e digitam numa janela de teste. Essas rodam na sua tela, porque o Windows só aceita mouse e teclado simulados na área de trabalho em uso. Não toque no mouse durante a execução. Com `--camera`, liga também a webcam.

## Estrutura

```
.claude-plugin/     catálogo que apresenta o plugin ao Claude Code
plugin/             o plugin do Claude Code: registro do servidor MCP, as skills (plugin/skills)
                    e o agente ajudante (plugin/agents)
src/piu/
  server.py         ferramentas MCP e instruções para o Claude
  control.py        ações no Windows: janela, clique, digitação e sequências de passos
  steps.py          os passos de uma sequência: formato, resumo para a aprovação e o que é só consulta
  focus.py          onde a IA estava digitando, se o usuário mudou de janela e como voltar
  hands.py          mouse e teclado próprios da IA: mensagens direto para a janela, sem tocar nos do usuário
  quiet.py          as ações de control.py em segundo plano, com hands.py e uia.py
  desktops.py       área de trabalho invisível do Windows, com tudo o que nasce nela preso a um grupo
  desks.py          telas invisíveis: abrir, usar em paralelo, mostrar no mascote e fechar
  desk_worker.py    o processo que trabalha dentro de uma tela invisível
  viewer.py         a janela em que o usuário assiste às telas invisíveis e mexe nelas
  takeover.py       o canal que leva os cliques e as teclas do usuário para uma tela invisível
  accounts.py       as contas do Piu: o navegador que guarda os logins em que o usuário entrou
  signin.py         entrar com a senha salva nesse navegador e preencher o código temporário
  notices.py        os avisos do Windows, lidos como texto
  tasks.py          tarefas agendadas: horários, gatilhos, pedido e histórico (lógica pura)
  taskrunner.py     roda as tarefas, vigia os programas e leva os pedidos de aprovação ao mascote
  taskpage.py       a página Tarefas do painel
  finder.py         procura de janelas, programas, elementos e arquivos pelo nome
  uia.py            leitura da interface do Windows (UI Automation): botões, campos e textos
  forgive.py        aceita pequenas trocas de nome nos argumentos das ferramentas
  guides.py         as skills como guias, para as IAs que não carregam skills
  plugin.py         registra, confere e remove o plugin no Claude Code
  registration.py   entradas do servidor nos arquivos de configuração do Claude e do LM Studio
  companion.py      janela do mascote (dona da câmera e dos gestos enquanto aberta)
  mcppage.py        aba MCPs do painel: servidores dos modelos locais, colar JSON, ligar e desligar
  mcpservers.py     onde estão os servidores MCP, quais estão ligados, formato colado e máscara dos segredos
  chat.py           chat do mascote: escolhe a IA, o modelo e a inteligência, e cuida das aprovações
  providers/        uma IA por arquivo: claude.py, codex.py e local.py (Ollama e LM Studio)
                    localtools.py, skills.py e mcpclient.py dão ferramentas, skills e MCPs aos modelos locais
  launch.py         abre o mascote sem janela de terminal
  chats.py          conversas guardadas em logs/chats
  history.py        leitura das outras conversas (mascote e sessões do Claude Code) para a IA
  attachments.py    arquivos e pastas anexados ao chat: o que a IA recebe de cada um
  stt.py            microfone: fim de fala, vigia da interrupção pela voz e transcrição com Whisper local
  talk.py           modo conversa: frases para a voz, interrupção, modelo rápido e tempos (lógica pura)
  wake.py           "Oi Piu": reconhece a chamada pela voz
  annotate.py       marcar e comentar regiões da tela
  richtext.py       respostas formatadas: markdown, blocos de código com copiar e realce
  errors.py         avisos de problema: traduz o erro da IA em título, frase e ações (lógica pura)
  memory.py         memória do mascote: fatos guardados pela IA em logs/memoria.md
  mascot.py, ui.py  desenho do mascote, tema e ícones
  look.py           aparência do mascote: modelos, cores, olhos, acessórios, temas e pedidos por voz (lógica pura)
  appearance.py     Ajustes > Aparência: a prévia ao vivo, os modelos e as escolhas
  shortcuts.py      atalhos do Windows: menu Iniciar, área de trabalho e abrir com o Windows
  gesture_logic.py  gestos do copiloto: moldura, passar a mão e poses (lógica pura)
  gestures.py       câmera -> MediaPipe -> lógica -> eventos para o mascote
  win32_input.py    mouse e teclado via SendInput
  screen.py         capturas e conversão de coordenadas
  system.py         janelas, processos, programas, área de transferência
  camera.py         webcam compartilhada
  speech.py         voz (SAPI)
  safety.py         pausa, prioridade do Claude, registro, atalhos globais
  ipc.py            canal local entre os servidores MCP e o mascote
  standalone.py     gestos sem o Claude
models/hand_landmarker.task   modelo de mãos do MediaPipe
scripts/install.ps1           instalador
tests/                        suítes de teste, run_all.py e hidden_desktop.py (área de trabalho oculta)
```

## Licença

[Apache 2.0](LICENSE). O arquivo `models/hand_landmarker.task` é o modelo Hand Landmarker do MediaPipe, do Google. O modelo de voz é o Whisper, da OpenAI, convertido pelo projeto faster-whisper e baixado na instalação. Confira as licenças de cada um antes de redistribuir.
