# Claude Copilot

[![CI](https://github.com/Luis01Felipe/claude-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/Luis01Felipe/claude-copilot/actions/workflows/ci.yml)
[![Licença](https://img.shields.io/badge/licen%C3%A7a-Apache%202.0-blue.svg)](LICENSE)
![Windows 10 e 11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6.svg)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB.svg)

Um copiloto de mesa para o Claude no Windows. Um mascote fica no canto da tela: você conversa com ele por texto ou voz, aponta coisas na tela, e ele vê, clica, digita e roda comandos com a sua aprovação. Você também controla o mouse com a mão, pela webcam.

<p align="center">
  <img src="docs/img/chat.png" alt="Conversa com o mascote" width="300">
  <img src="docs/img/aprovacao.png" alt="Pedido de aprovação" width="300">
  <img src="docs/img/gestos.png" alt="Gestos pela webcam" width="300">
</p>

<p align="center"><em>Imagens geradas com conversa e mão simuladas.</em></p>

São duas peças que funcionam juntas ou separadas:

- **Mascote.** Janela com chat próprio, microfone, voz, marcações na tela, histórico de conversas e o painel dos gestos.
- **Servidor MCP `claude-gesture`.** Dá ao app do Claude e ao Claude Code 33 ferramentas: tela, mouse, teclado, janelas, processos, webcam, voz e gestos.

Projeto independente, sem vínculo com a Anthropic.

## O que ele faz

| | |
| :--- | :--- |
| **Chat no canto da tela** | Texto, respostas ao vivo, histórico de conversas que o Claude retoma com a memória. |
| **Voz** | Fale e a mensagem é enviada quando você para (1 s de silêncio; em falas longas, até 2 s). A transcrição roda no seu computador (Whisper). O mascote responde em voz alta. |
| **Apontar na tela** | Marque regiões da tela e comente cada uma. Ou selecione um texto em qualquer programa e mande para o chat. |
| **Agir no computador** | O Claude vê a tela, clica, digita, abre programas, roda comandos e edita arquivos. O que altera algo pede a sua aprovação. |
| **Gestos** | Sua mão move o cursor, clica, arrasta e rola. Responda ao Claude com joinha ou polegar para baixo. |
| **Pausa imediata** | `Ctrl+Alt+F12` bloqueia mouse e teclado do Claude na hora. |

## Requisitos

- Windows 10 ou 11.
- [uv](https://docs.astral.sh/uv/getting-started/installation/). Ele instala o Python 3.12 do projeto.
- [Claude Code](https://claude.com/claude-code) com login feito. O chat do mascote usa esse login, e o uso conta no seu plano.
- Webcam para os gestos e microfone para a voz. Os dois são opcionais.
- Cerca de 2 GB de disco, contando dependências e o modelo de voz.

## Instalação

```powershell
git clone https://github.com/Luis01Felipe/claude-copilot.git
```

```powershell
cd claude-copilot
```

```powershell
.\instalar.cmd
```

O instalador cria o ambiente em `.venv`, instala as dependências nas versões do `uv.lock`, baixa o modelo de voz e roda uma verificação rápida. Fora da pasta do projeto, ele cria só dois atalhos: um no menu Iniciar e um na área de trabalho. No final, mostra a entrada pronta para registrar o servidor no app do Claude.

Depois, abra o mascote pelo atalho **Claude Copilot**, no menu Iniciar ou na área de trabalho.

Para ele abrir junto com o Windows, ligue **Ajustes > Abrir com o Windows** no mascote. Ele abre minimizado, só o bichinho.

Para remover os atalhos:

```powershell
.venv\Scripts\python.exe -m claude_gesture_mcp.shortcuts remove
```

O passo a passo completo, com o registro no app do Claude e no Claude Code, está em [Instalação](https://github.com/Luis01Felipe/claude-copilot/wiki/Instalação).

## Atalhos

| Atalho | Efeito |
| :--- | :--- |
| `Ctrl+Alt+F10` | Liga o microfone. A mensagem é enviada quando você para de falar. |
| `Ctrl+Alt+F9` | Abre o chat com o cursor no campo de texto. |
| `Ctrl+Alt+F8` | Mostra ou minimiza o mascote. |
| `Ctrl+Alt+F7` | Marca e comenta regiões da tela. |
| `Ctrl+Alt+F6` | Leva o texto selecionado para o chat. |
| `Ctrl+Alt+F11` | Liga ou desliga os gestos e a câmera. |
| `Ctrl+Alt+F12` | Pausa ou libera o controle do Claude. |

Todos podem ser trocados no `config.json`.

## Segurança e privacidade

Este projeto dá ao Claude o mesmo alcance que você tem no teclado e no mouse. Leia [Segurança e privacidade](https://github.com/Luis01Felipe/claude-copilot/wiki/Segurança-e-privacidade) antes de usar. O essencial:

- **O que sai da máquina.** Capturas de tela, fotos da webcam pedidas pelo Claude, arquivos lidos, saídas de comandos, marcações e texto selecionado entram na conversa e são enviados à Anthropic. Não deixe na tela dados que você não pode compartilhar. Siga a política de segurança da informação da sua empresa.
- **O que fica na máquina.** O vídeo da câmera e o áudio do microfone são processados localmente (MediaPipe e Whisper) e não são gravados. As conversas do mascote ficam em `logs/chats`, sem criptografia.
- **Aprovação.** Comandos que alteram algo, edições de arquivo, cliques e digitação pedem a sua aprovação. Leia o pedido antes de permitir.
- **Senhas.** O Claude é instruído a não digitar senhas nem dados de pagamento. Digite você.

## Documentação

A [wiki](https://github.com/Luis01Felipe/claude-copilot/wiki) tem o guia completo:

- [Instalação](https://github.com/Luis01Felipe/claude-copilot/wiki/Instalação)
- [Mascote](https://github.com/Luis01Felipe/claude-copilot/wiki/Mascote)
- [Gestos](https://github.com/Luis01Felipe/claude-copilot/wiki/Gestos)
- [Ferramentas MCP](https://github.com/Luis01Felipe/claude-copilot/wiki/Ferramentas-MCP)
- [Configuração](https://github.com/Luis01Felipe/claude-copilot/wiki/Configuração)
- [Segurança e privacidade](https://github.com/Luis01Felipe/claude-copilot/wiki/Segurança-e-privacidade)
- [Solução de problemas](https://github.com/Luis01Felipe/claude-copilot/wiki/Solução-de-problemas)
- [Desenvolvimento](https://github.com/Luis01Felipe/claude-copilot/wiki/Desenvolvimento)

## Testes

```powershell
.venv\Scripts\python.exe tests\run_all.py
```

Roda as suítes que não mexem no mouse, não ligam a câmera e não chamam o Claude. São as mesmas do CI, que roda a cada envio ao GitHub.

```powershell
.venv\Scripts\python.exe tests\run_all.py --input
```

Inclui as suítes que movem o mouse e digitam numa janela de teste. Não toque no mouse durante a execução. Com `--camera`, liga também a webcam.

## Estrutura

```
src/claude_gesture_mcp/
  server.py         ferramentas MCP e instruções para o Claude
  companion.py      janela do mascote (dona da câmera e dos gestos enquanto aberta)
  chat.py           chat do mascote pelo Claude Code (Agent SDK) e aprovações
  chats.py          conversas guardadas em logs/chats
  stt.py            microfone: fim de fala e transcrição com Whisper local
  annotate.py       marcar e comentar regiões da tela
  mascot.py, ui.py  desenho do mascote, tema e ícones
  shortcuts.py      atalhos do Windows: menu Iniciar, área de trabalho e abrir com o Windows
  gesture_logic.py  gestos -> ações (lógica pura)
  gestures.py       câmera -> MediaPipe -> lógica -> mouse e eventos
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
tests/                        suítes de teste e run_all.py
```

## Licença

[Apache 2.0](LICENSE). O arquivo `models/hand_landmarker.task` é o modelo Hand Landmarker do MediaPipe, do Google. O modelo de voz é o Whisper, da OpenAI, convertido pelo projeto faster-whisper e baixado na instalação. Confira as licenças de cada um antes de redistribuir.
