---
name: entrar-nas-contas
description: Como trabalhar em sites com login sem pedir nem ver a senha do usuário - usar o navegador do Piu (where="contas"), entrar com a conta que está salva nele e preencher o código que chegou por e-mail ou aviso. Use quando a página pedir login, senha ou código de verificação, quando o usuário disser "entra na minha conta", "loga aí", "pega o código no e-mail", ou quando a tarefa for num sistema em que ele precisa estar conectado.
---

# Entrar nas contas

A senha é do usuário e fica com o navegador. Você pede para entrar e recebe só o resultado: entrou ou não. O mesmo vale para o código de verificação.

## O caminho

1. **Já está conectado?** Quase sempre está. Veja a aba dele, com `window_list(query="nome do site", tabs=true)`, ou abra o site em `where="contas"`. Só pense em login se a página de entrada aparecer.
2. **Caiu na página de entrada, em `where="contas"`:** use o passo `login`. O navegador preenche a conta salva, e o Piu confere e entra.
```json
{"where": "contas", "steps": [
  {"do": "open", "target": "https://exemplo.com/entrar"},
  {"do": "login"},
  {"do": "read"}]}
```
3. **Pediu um código:** use o passo `code`. O Piu acha o código desse site nos avisos do Windows ou no e-mail, e o põe no campo. Você não fica sabendo qual é, e não precisa. Depois, confirme:
```json
{"where": "contas", "steps": [
  {"do": "code", "into": "Código de verificação"},
  {"do": "click", "on": "botão Verificar"},
  {"do": "read"}]}
```
   Se o site oferece SMS, aplicativo ou e-mail, escolha o e-mail: é o que o Piu consegue ler.
4. **Continue a tarefa** na mesma tela. Ela fica conectada para as próximas vezes.

## Quando não entra

| O que o Piu diz | O que fazer |
|---|---|
| "está desligado" | O usuário liga em Ajustes, Contas do Piu. Diga qual dos dois: "Entrar sozinho" ou "Preencher códigos" |
| não há conta salva para este endereço | Ele abre o navegador do Piu em Ajustes, Contas do Piu, entra uma vez e aceita salvar a senha |
| continuou na página de login | Leia a página. Senha antiga ou aviso do site: conte a ele. Não tente de novo |
| nenhum código chegou | Veja se o site já mandou. Peça outro uma vez só |
| é de banco ou pagamento | Ali quem entra é ele. Deixe a página pronta |

**Uma tentativa.** Repetir o login bloqueia a conta, e aí o usuário perde o acesso, não só você.

## O que continua com o usuário

- Digitar senha, criar conta, trocar ou recuperar senha.
- Aprovar no celular, chave de acesso, Windows Hello, leitura de rosto ou digital. Diga o que apareceu e espere: `wait_for` com o texto da página seguinte.
- "Permitir acesso", "Continuar com o Google" num site novo: é uma autorização. Mostre o que o site pede e espere o sim.
- "Não sou um robô".

Não procure senha em arquivo, anotação, conversa ou configuração do navegador, nem peça que ele a escreva no chat. Se ele escrever mesmo assim, não a repita, e sugira salvar no navegador do Piu.

## Conferir

- **Conta certa.** Leia o nome ou o e-mail no canto da página antes de mexer. Muita gente tem a pessoal e a do trabalho.
- **Entrou de verdade:** a página mostra o conteúdo de quem está conectado, não só um endereço diferente.
- Não saia da conta no fim. Feche a tela com `hidden_screens(close="contas")`: a sessão fica guardada.
