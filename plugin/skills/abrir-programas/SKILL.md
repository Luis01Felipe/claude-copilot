---
name: abrir-programas
description: Como abrir, reaproveitar e fechar programas, sites, pastas e configurações do Windows, pelo Piu ou pelo terminal. Use quando o usuário pedir para abrir, iniciar, rodar, fechar ou instalar algo ("abre o Postman", "entra nas configurações de som", "roda esse script", "o programa travou"), ou quando uma tarefa depender de um programa que pode não estar aberto ou instalado.
---

# Abrir programas

## Abrir pelo nome

`app_launch(target="...")` aceita o nome como as pessoas falam, em português ou inglês. Ele procura no menu Iniciar, no registro e no PATH, espera a janela e responde qual abriu.

- **Já está aberto?** Ele traz a janela existente para a frente. Use `new=true` só se o usuário quiser outra.
- **Mais de um parecido?** Ele lista as opções. Escolha pelo contexto e repita com o nome exato.
- **Não achou?** O programa pode não estar instalado. Diga isso e ofereça o caminho que resolve a tarefa: a versão web, um comando equivalente ou a instalação (`winget search nome`). Instalar pede o sim do usuário.

Abra e use na mesma sequência:
```json
[{"do":"open","target":"bloco de notas"},{"do":"keys","keys":"ctrl+n"},{"do":"type","text":"Lista de compras"}]
```

## Abrir direto no lugar

| Quero | `target` |
|---|---|
| Um site | a URL completa, com `https://` |
| Um arquivo, no programa padrão | o caminho completo |
| Um arquivo, em outro programa | o programa, com `arguments` = `"caminho"` entre aspas |
| Uma pasta | o caminho dela |
| Som, tela, Wi-Fi, Bluetooth | `ms-settings:sound`, `ms-settings:display`, `ms-settings:network-wifi`, `ms-settings:bluetooth` |
| Aplicativos instalados, atualizações | `ms-settings:appsfeatures`, `ms-settings:windowsupdate` |
| Inicialização automática | `shell:startup` |
| Um e-mail novo | `mailto:alguem@exemplo.com?subject=Assunto` |

Abrir pelo endereço é mais rápido e certeiro que navegar por menus.

## Pelo terminal

Se o objetivo é um **resultado** e não uma janela, rode o comando: a saída volta como texto e não depende da tela.

```powershell
Start-Process "notepad.exe" -ArgumentList '"C:\pasta com espaço\nota.txt"'   # abre e não espera
Start-Process "programa.exe" -WorkingDirectory "C:\projeto"
(Get-Command git -ErrorAction SilentlyContinue).Source                        # está instalado? onde?
winget list --name "nome"                                                     # programas instalados
Get-StartApps | Where-Object Name -like "*nome*"                              # nome e id no menu Iniciar
Start-Process "shell:AppsFolder\<AppID>"                                      # abre pelo id
```

- **Programa de janela pelo terminal:** use `Start-Process`. Chamado direto, alguns prendem o terminal até fechar.
- **Comando demorado** (servidor, instalação): rode em segundo plano e siga com o resto.
- **Caminho com espaço:** aspas, e `&` na frente para executar: `& "C:\Program Files\App\app.exe"`.
- **Precisa de administrador:** o Windows mostra um aviso que só o usuário pode aceitar. Avise antes.
- Antes de rodar um script que você não escreveu, leia o que ele faz.

## Programa gráfico tem comando

| Programa | Comando |
|---|---|
| Cliente de API (Postman, Insomnia) | `curl.exe` ou `Invoke-RestMethod` |
| Cliente SSH e SFTP (WinSCP, Termius) | `ssh`, `scp`, `sftp` |
| Docker Desktop | `docker`, `docker compose` |
| Compactador | `Expand-Archive`, `Compress-Archive`, `tar` |
| GitHub no navegador | `gh` |

Se o usuário pediu para **ver** no programa, use o programa. Se pediu o resultado, use o comando.

## Conferir

- **Abriu:** a resposta traz o título da janela. Programa pesado mostra antes uma tela de abertura: `wait_for` com `window` espera a definitiva.
- **Comando:** leia a saída e o código de saída. Sem erro na tela não quer dizer que funcionou: veja o resultado (o arquivo criado, a versão instalada).

## Fechar e destravar

- **Fechar:** `window_action(action="close")`, igual ao X. O programa pergunta se deve salvar; deixe a escolha com o usuário.
- **Travado:** `process_list(filter="nome")` mostra o processo. `process_kill` perde o que não foi salvo: confirme antes.
- Feche só o que você abriu ou o que o usuário pediu.
