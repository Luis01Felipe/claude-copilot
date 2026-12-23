---
name: achar-arquivos
description: Como encontrar arquivos e pastas num Windows - pelo nome, tipo, data ou conteúdo, com o file_search do Piu e com o PowerShell. Use quando o usuário falar de um arquivo sem dizer onde está ("aquela planilha de ontem", "o PDF que baixei", "acha o contrato", "onde salvei"), quando um caminho não existir, ou quando precisar saber o que ocupa espaço em disco.
---

# Achar arquivos

O usuário lembra do assunto, do tipo e de quando mexeu no arquivo, quase nunca do nome exato. Transforme isso em filtros e procure antes de perguntar.

## Primeiro: `file_search`

| O usuário diz | Chame |
|---|---|
| "o PDF que baixei agora" | `file_search(folder="downloads", kind="pdf", limit=5)` |
| "aquela planilha de orçamento" | `file_search(query="orçamento", kind="planilha")` |
| "a foto que mandei ontem" | `file_search(kind="imagem", limit=30)` e olhe a data |
| "o documento que fala de garantia" | `file_search(content="garantia", kind="documento")` |
| "a pasta do projeto X" | `file_search(query="X")`, linhas marcadas com `[pasta]` |

- O resultado vem do mais recente para o mais antigo. O primeiro costuma ser o certo.
- Use **menos palavras**, e as mais raras. "orçamento reforma" acha mais que "planilha do orçamento da reforma".
- Nada encontrado? Troque nesta ordem: uma palavra só, um sinônimo ou abreviação, sem o `kind`, outra pasta (`folder="D:\\"`).
- O índice do Windows cobre a pasta do usuário. Fora dela a busca é mais lenta: diga a `folder` mais específica que puder.

## Onde as coisas costumam estar

- **Baixado do navegador:** Downloads. O nome pode ter `(1)`, `(2)` no fim: pegue o mais novo.
- **Captura de tela:** `Imagens\Capturas de Tela`, às vezes dentro do OneDrive.
- **Área de Trabalho e Documentos:** podem estar em `OneDrive\`. O `file_search` já segue o caminho real.
- **Anexo de aplicativo de conversa:** Downloads, ou só dentro do aplicativo até alguém salvar.
- **Aberto agora num programa:** o título da janela traz o nome (`window_list`). Em muitos programas, `F12` abre "Salvar como" já na pasta do arquivo.
- **Recentes:** `shell:recent` em `app_launch`.

## Quando o PowerShell é melhor

Use para filtro por tamanho ou data exata, para uma ação em vários arquivos ou fora da pasta do usuário.

```powershell
# Alterados nas últimas 24 horas, numa pasta
Get-ChildItem "$HOME\Downloads" -File -Recurse -ErrorAction SilentlyContinue |
  Where-Object LastWriteTime -gt (Get-Date).AddDays(-1) |
  Sort-Object LastWriteTime -Descending | Select-Object -First 20 LastWriteTime, Length, FullName

# Os maiores
Get-ChildItem "$HOME" -File -Recurse -ErrorAction SilentlyContinue |
  Sort-Object Length -Descending | Select-Object -First 20 @{n='MB';e={[int]($_.Length/1MB)}}, FullName

# Texto dentro de arquivos de texto ou código
Get-ChildItem . -Recurse -Include *.md,*.txt,*.json | Select-String "termo" | Select-Object -First 20 Path, LineNumber, Line
```

- **Não varra `C:\` inteiro.** Demora minutos e enche a resposta com arquivos do sistema. Comece pela pasta mais provável e ponha `-First`.
- Ponha **aspas** nos caminhos: pastas do Windows têm espaços e acentos.
- `-LiteralPath` se o nome tiver colchetes.
- `-ErrorAction SilentlyContinue` pula as pastas sem permissão.

## Conferir

- É a versão certa? Nomes com "final", "v2" e `(1)` se repetem. A data decide, e o usuário confirma se a tarefa depende disso.
- Copiou, moveu ou converteu? Veja se o arquivo está no destino, com tamanho maior que zero, antes de mexer no original.

## Entregar o resultado

- **Um candidato claro:** diga o nome, a pasta e a data, e já faça o que foi pedido com ele.
- **Dois ou três parecidos:** mostre nome, pasta e data de cada um e pergunte qual.
- **Mostrar no Explorer:** `app_launch(target="explorer.exe", arguments="/select,\"C:\\caminho\\arquivo.pdf\"")`.
- **Abrir:** `app_launch` com o caminho completo.
- Apagar, mover ou substituir pede confirmação, com a lista dos arquivos. Prefira a Lixeira.
- Não abra arquivos que o usuário não pediu só para ver se são eles. O nome, a pasta e a data costumam bastar.
