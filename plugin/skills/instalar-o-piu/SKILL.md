---
name: instalar-o-piu
description: Como instalar, atualizar, conferir e consertar o Piu (o mascote e as ferramentas de controle do Windows) no Claude Code e no app do Claude. Use quando o usuário pedir para instalar ou atualizar o Piu, quando as ferramentas do Piu não aparecerem, o mascote não abrir, os atalhos não responderem ou as skills não carregarem.
---

# Instalar e consertar o Piu

O pacote traz tudo junto: as ferramentas (servidor MCP), estas skills e o mascote. Funciona no Windows 10 e 11.

## Instalar

1. Confira o `uv`: `uv --version`. Sem ele, peça o sim do usuário e rode `winget install --id=astral-sh.uv -e`.
2. Baixe o projeto para uma pasta fixa do usuário, com `git clone` ou o zip da última versão. O Piu roda dessa pasta: ela não pode ser temporária.
3. Rode o instalador na pasta do projeto. Leva alguns minutos na primeira vez:
```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```
4. Ele instala as dependências, cria os atalhos e registra o plugin `piu` no Claude Code, com ferramentas e skills. A aba Code do app do Claude usa o mesmo plugin.
5. Peça ao usuário para reabrir o Claude. Ferramentas e skills só carregam numa sessão nova.

Para a aba Chat do app do Claude, o instalador mostra a entrada de `mcpServers` a colar em Configurações > Desenvolvedor.

## Conferir

Rode os comandos desta página na pasta do projeto, com o Python dela:
```powershell
.venv\Scripts\python.exe -m piu.plugin status
```

Mostra a versão, se o plugin está ligado e se o caminho dele ainda existe. Numa sessão nova, `control_status` responde com a versão e o estado do controle, e `guide` lista os guias.

## Atualizar

O mascote se atualiza sozinho ao abrir. Sem ele, rode `atualizar.cmd` na pasta do projeto. Depois de atualizar, reabra o Claude: a sessão aberta continua com a versão antiga.

## Consertar

| Sintoma | Causa provável | O que fazer |
|---|---|---|
| As ferramentas não aparecem | a sessão é de antes da instalação, ou a pasta foi movida | reabra o Claude; se não bastar, rode `.venv\Scripts\python.exe -m piu.plugin install` na pasta atual |
| As ferramentas aparecem duas vezes | registro antigo do servidor além do plugin | rode `.venv\Scripts\python.exe -m piu.plugin install`: ele acerta o registro antigo para o Claude Code ver um servidor só |
| "Controle pausado" | o usuário apertou o atalho de pausa | ele libera pelo mesmo atalho; `control_status` diz qual é |
| "O Windows bloqueou a entrada" | janela de administrador ou aviso de segurança | o usuário age ali |
| O mascote não abre | já está aberto em outro monitor, ou deu erro ao abrir | veja `logs\companion.log` |
| `uv sync` falha | internet, proxy ou antivírus | leia a mensagem; em rede com proxy, configure `HTTPS_PROXY` |

O registro de ações fica em `logs\actions.jsonl`. Ele não guarda o texto digitado.

## Remover

`.venv\Scripts\python.exe -m piu.plugin uninstall` tira o plugin do Claude Code. Os atalhos saem com `.venv\Scripts\python.exe -m piu.shortcuts remove`. Depois disso a pasta pode ser apagada pelo usuário.
