"""Ferramentas do agente local: terminal, arquivos, busca e web.

Os nomes seguem os do Claude Code (PowerShell, Read, Write, Edit, Glob, Grep, WebFetch), para o
resumo mostrado ao usuário e a regra de aprovação serem os mesmos em qualquer provedor.
"""

from __future__ import annotations

import asyncio
import fnmatch
import html
import os
import re
import subprocess
import urllib.request
from pathlib import Path

MAX_OUTPUT = 12000  # caracteres devolvidos ao modelo por chamada
HOME = os.path.expanduser("~")

# Rodam sem perguntar: só leem.
AUTO = {"Read", "Glob", "Grep"}


def _schema(properties: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": properties, "required": required}


SPECS = [
    {"name": "PowerShell",
     "description": "Roda um comando no PowerShell do Windows e devolve a saída. Pede aprovação do usuário.",
     "parameters": _schema({
         "command": {"type": "string", "description": "O comando do PowerShell"},
         "timeout_seconds": {"type": "integer", "description": "Tempo máximo, em segundos (padrão 60)"},
     }, ["command"])},
    {"name": "Read",
     "description": "Lê um arquivo de texto. Devolve as linhas numeradas.",
     "parameters": _schema({
         "file_path": {"type": "string", "description": "Caminho do arquivo"},
         "offset": {"type": "integer", "description": "Primeira linha a ler (padrão 1)"},
         "limit": {"type": "integer", "description": "Quantas linhas ler (padrão 300)"},
     }, ["file_path"])},
    {"name": "Write",
     "description": "Grava um arquivo de texto inteiro, criando ou substituindo. Pede aprovação do usuário.",
     "parameters": _schema({
         "file_path": {"type": "string", "description": "Caminho do arquivo"},
         "content": {"type": "string", "description": "O conteúdo completo"},
     }, ["file_path", "content"])},
    {"name": "Edit",
     "description": "Troca um trecho exato de um arquivo por outro. O trecho precisa aparecer uma única vez. "
                    "Pede aprovação do usuário.",
     "parameters": _schema({
         "file_path": {"type": "string", "description": "Caminho do arquivo"},
         "old_string": {"type": "string", "description": "O trecho atual, exatamente como está"},
         "new_string": {"type": "string", "description": "O trecho novo"},
     }, ["file_path", "old_string", "new_string"])},
    {"name": "Glob",
     "description": "Lista arquivos por padrão de nome, por exemplo **/*.py.",
     "parameters": _schema({
         "pattern": {"type": "string", "description": "Padrão de nome"},
         "path": {"type": "string", "description": "Pasta onde procurar (padrão: a pasta do usuário)"},
     }, ["pattern"])},
    {"name": "Grep",
     "description": "Procura um texto ou expressão regular dentro dos arquivos de uma pasta.",
     "parameters": _schema({
         "pattern": {"type": "string", "description": "Texto ou expressão regular"},
         "path": {"type": "string", "description": "Pasta ou arquivo onde procurar"},
         "glob": {"type": "string", "description": "Filtro de nome de arquivo, por exemplo *.py"},
     }, ["pattern", "path"])},
    {"name": "WebFetch",
     "description": "Baixa uma página da web e devolve o texto dela. Pede aprovação do usuário.",
     "parameters": _schema({"url": {"type": "string", "description": "Endereço http ou https"}}, ["url"])},
]

SKILL_SPEC = {
    "name": "Skill",
    "description": "Carrega as instruções de uma skill pelo nome. Use antes de fazer a tarefa que a skill cobre.",
    "parameters": _schema({"skill": {"type": "string", "description": "Nome da skill"}}, ["skill"]),
}
ASK_SPEC = {
    "name": "AskUserQuestion",
    "description": "Pergunta algo ao usuário com opções prontas. Ele responde com um clique, com os dedos ou "
                   "ditando outra resposta. Use quando ele precisa escolher; não para o que você pode decidir.",
    "parameters": _schema({
        "question": {"type": "string", "description": "A pergunta, em uma frase"},
        "options": {"type": "array", "items": {"type": "string"}, "description": "De duas a quatro opções curtas"},
        "multiple": {"type": "boolean", "description": "true se ele pode marcar mais de uma opção"},
    }, ["question", "options"]),
}
AGENT_SPEC = {
    "name": "Agent",
    "description": "Entrega uma subtarefa a um subagente com contexto próprio e devolve só o resultado. "
                   "Use para pesquisas longas ou tarefas que encheriam esta conversa.",
    "parameters": _schema({
        "description": {"type": "string", "description": "Resumo da subtarefa em poucas palavras"},
        "prompt": {"type": "string", "description": "A tarefa completa, com tudo o que o subagente precisa saber"},
    }, ["description", "prompt"]),
}


def questions(args: dict) -> list[dict]:
    """As perguntas de uma chamada a AskUserQuestion, no formato que a interface mostra.

    Aceita a forma simples deste projeto (``question``, ``options``, ``multiple``) e a do Claude Code
    (``questions``, cada uma com ``options`` de ``label`` e ``description``)."""
    raw = args.get("questions")
    items = raw if isinstance(raw, list) and raw else [args]
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        text = " ".join(str(item.get("question") or "").split())
        options = []
        for option in item.get("options") or []:
            label = str(option.get("label") if isinstance(option, dict) else option or "").strip()
            if label:
                described = str(option.get("description") or "") if isinstance(option, dict) else ""
                options.append({"label": label, "description": described})
        if text:
            out.append({"question": text, "header": str(item.get("header") or ""), "options": options,
                        "multiSelect": bool(item.get("multiSelect") or item.get("multiple"))})
    return out[:4]


def clip(text: str, size: int = MAX_OUTPUT) -> str:
    if len(text) <= size:
        return text
    half = size // 2
    return f"{text[:half]}\n[… {len(text) - size} caracteres cortados …]\n{text[-half:]}"


def _path(value: str) -> Path:
    path = Path(os.path.expandvars(os.path.expanduser(str(value))))
    return path if path.is_absolute() else Path(HOME) / path


async def powershell(command: str, timeout_seconds: int = 60) -> str:
    timeout = max(5, min(600, int(timeout_seconds or 60)))
    try:
        proc = await asyncio.create_subprocess_exec(
            "powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=HOME,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        return f"Não consegui abrir o PowerShell: {exc}"
    try:
        raw, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return f"O comando passou de {timeout} s e foi encerrado."
    except asyncio.CancelledError:
        proc.kill()
        raise
    text = raw.decode("utf-8", "replace")
    if "�" in text:  # consoles antigos respondem na página de código do Windows
        text = raw.decode("cp850", "replace")
    text = text.strip() or "(sem saída)"
    return clip(text if proc.returncode == 0 else f"{text}\n[código de saída {proc.returncode}]")


def read(file_path: str, offset: int = 1, limit: int = 300) -> str:
    path = _path(file_path)
    try:
        if path.stat().st_size > 20_000_000:
            return "Arquivo grande demais para ler de uma vez. Use Grep ou o PowerShell."
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return f"Não consegui ler {path}: {exc.strerror or exc}"
    start = max(1, int(offset or 1))
    chunk = lines[start - 1:start - 1 + max(1, int(limit or 300))]
    if not chunk:
        return f"O arquivo tem {len(lines)} linhas; nada a partir da linha {start}."
    body = "\n".join(f"{start + i}\t{line}" for i, line in enumerate(chunk))
    more = len(lines) - (start - 1 + len(chunk))
    return clip(body + (f"\n[… mais {more} linhas]" if more > 0 else ""))


def write(file_path: str, content: str) -> str:
    path = _path(file_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(content), encoding="utf-8")
    except OSError as exc:
        return f"Não consegui gravar {path}: {exc.strerror or exc}"
    return f"Gravado: {path} ({len(str(content))} caracteres)."


def edit(file_path: str, old_string: str, new_string: str) -> str:
    path = _path(file_path)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return f"Não consegui ler {path}: {exc}"
    count = text.count(old_string) if old_string else 0
    if count == 0:
        return "Não achei o trecho no arquivo. Leia o arquivo e copie o trecho exatamente como está."
    if count > 1:
        return f"O trecho aparece {count} vezes. Inclua mais contexto para ele ser único."
    try:
        path.write_text(text.replace(old_string, new_string, 1), encoding="utf-8")
    except OSError as exc:
        return f"Não consegui gravar {path}: {exc.strerror or exc}"
    return f"Editado: {path}."


def glob(pattern: str, path: str = "") -> str:
    root = _path(path or HOME)
    try:
        found = []
        for item in root.glob(pattern):
            found.append(str(item))
            if len(found) >= 200:
                break
    except (OSError, ValueError, NotImplementedError) as exc:
        return f"Não consegui procurar: {exc}"
    if not found:
        return "Nenhum arquivo encontrado."
    return "\n".join(found) + ("\n[… lista cortada em 200]" if len(found) >= 200 else "")


def grep(pattern: str, path: str, name_filter: str = "") -> str:
    try:
        regex = re.compile(pattern, re.IGNORECASE)
    except re.error:
        regex = re.compile(re.escape(pattern), re.IGNORECASE)
    root = _path(path)
    files = [root] if root.is_file() else None
    hits, scanned = [], 0
    walker = ((folder, names) for folder, _dirs, names in os.walk(root)) if files is None else [(root.parent, [root.name])]
    for folder, names in walker:
        if any(part in (".git", "node_modules", ".venv", "__pycache__") for part in Path(folder).parts):
            continue
        for name in names:
            if name_filter and not fnmatch.fnmatch(name, name_filter):
                continue
            target = Path(folder) / name
            scanned += 1
            if scanned > 4000:
                return "\n".join(hits + ["[… busca cortada em 4000 arquivos; restrinja a pasta]"])
            try:
                if target.stat().st_size > 2_000_000:
                    continue
                with open(target, encoding="utf-8", errors="strict") as fh:
                    for number, line in enumerate(fh, 1):
                        if regex.search(line):
                            hits.append(f"{target}:{number}: {line.strip()[:200]}")
                            if len(hits) >= 120:
                                return "\n".join(hits + ["[… resultados cortados em 120]"])
            except (OSError, UnicodeDecodeError):
                continue
    return "\n".join(hits) if hits else "Nada encontrado."


def web_fetch(url: str) -> str:
    if not re.match(r"^https?://", str(url), re.IGNORECASE):
        return "Só abro endereços http ou https."
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (assistente local)"})
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read(3_000_000)
            charset = response.headers.get_content_charset() or "utf-8"
    except Exception as exc:
        return f"Não consegui abrir a página: {exc}"
    text = raw.decode(charset, "replace")
    text = re.sub(r"(?is)<(script|style|noscript|svg)\b.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return clip(re.sub(r"[ \t\r\f\v]*\n\s*", "\n", re.sub(r"[ \t]+", " ", html.unescape(text))).strip())


async def run(name: str, args: dict) -> str:
    """Executa uma ferramenta embutida. Erros de argumento voltam como texto para o modelo corrigir."""
    try:
        if name == "PowerShell":
            return await powershell(args["command"], args.get("timeout_seconds") or 60)
        if name == "Read":
            return await asyncio.to_thread(read, args["file_path"], args.get("offset") or 1, args.get("limit") or 300)
        if name == "Write":
            return await asyncio.to_thread(write, args["file_path"], args.get("content", ""))
        if name == "Edit":
            return await asyncio.to_thread(edit, args["file_path"], args.get("old_string", ""), args.get("new_string", ""))
        if name == "Glob":
            return await asyncio.to_thread(glob, args["pattern"], args.get("path") or "")
        if name == "Grep":
            return await asyncio.to_thread(grep, args["pattern"], args.get("path") or HOME, args.get("glob") or "")
        if name == "WebFetch":
            return await asyncio.to_thread(web_fetch, args["url"])
    except KeyError as exc:
        return f"Falta o argumento {exc} na chamada de {name}."
    except (TypeError, ValueError) as exc:
        return f"Argumentos inválidos para {name}: {exc}"
    return f"Ferramenta desconhecida: {name}."
