"""Servidores MCP dos modelos locais (Ollama e LM Studio): onde estão, quais estão ligados e como colar novos.

O Ollama e o LM Studio não abrem servidores MCP sozinhos para o mascote: quem abre é ele. Os servidores vêm de:

- o arquivo do mascote (``mcp_config`` ou ``<projeto>/mcp.json``), onde ficam os que você cola na aba MCPs;
- o Claude Code (``~/.claude.json``: os do usuário e os de cada projeto);
- o app do Claude (``claude_desktop_config.json``);
- o LM Studio (``~/.lmstudio/mcp.json``).

Os do arquivo do mascote vêm ligados; os dos outros programas vêm desligados até você ligar. O estado de cada um
fica em ``mcp_enabled`` no ``config.json``. Valores de ``env`` e de cabeçalhos nunca aparecem na tela nem nos
registros: saem sempre mascarados.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shlex
import threading
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, quote, urlsplit, urlunsplit

from .config import PROJECT_ROOT, Settings, save_settings

SERVER_NAME = "piu"  # o servidor do próprio mascote, sempre ligado (igual a providers.base)
MASK = "•••"

OWN = "mascote"
CLAUDE_CODE = "claude-code"
CLAUDE_APP = "claude-app"
LMSTUDIO = "lmstudio"
ORIGIN_LABELS = {OWN: "Mascote", CLAUDE_CODE: "Claude Code", CLAUDE_APP: "App do Claude", LMSTUDIO: "LM Studio"}

WARNING = ("Um servidor MCP é um programa que roda no seu computador, com o seu usuário, e pode ler arquivos, "
           "abrir sites e mexer no que você mexe. Só ative o que você conhece.")


@dataclass
class Server:
    """Um servidor encontrado. ``entry`` já vem normalizado (veja ``normalize``)."""

    name: str
    entry: dict
    origin: str
    sources: list[str] = field(default_factory=list)  # de onde veio, para mostrar: "Claude Code · projeto X"

    @property
    def own(self) -> bool:
        return self.origin == OWN

    @property
    def remote(self) -> bool:
        return self.entry.get("type") in ("http", "sse")

    @property
    def source(self) -> str:
        return ", ".join(self.sources) or ORIGIN_LABELS.get(self.origin, self.origin)

    def command(self) -> str:
        return command_line(self.entry)

    def secrets(self) -> str:
        return secrets_line(self.entry)


# ---------------------------------------------------------------- formato ----
def clean_name(name: str) -> str:
    """Nome que serve de prefixo das ferramentas (``mcp__nome__ferramenta``): letras, números, - e _."""
    text = re.sub(r"[^A-Za-z0-9_-]+", "-", str(name).strip()).strip("-_")
    return text[:40] or "servidor"


def normalize(raw) -> dict:
    """Uma entrada de servidor em qualquer dos formatos aceitos, no formato que o cliente MCP usa:
    ``{"type": "stdio", "command", "args", "env"}`` ou ``{"type": "http"|"sse", "url", "headers"}``."""
    if not isinstance(raw, dict):
        raise ValueError("a configuração do servidor precisa ser um objeto JSON, entre chaves { }.")
    kind = str(raw.get("type") or raw.get("transport") or "").strip().lower().replace("_", "-")
    command = raw.get("command")
    url = raw.get("url") or raw.get("serverUrl") or raw.get("httpUrl")
    if command is not None and kind not in ("http", "sse", "streamable-http"):
        if not isinstance(command, str) or not command.strip():
            raise ValueError('"command" precisa ser o nome ou o caminho do programa, como "npx" ou "uvx".')
        args = raw.get("args") or []
        if not isinstance(args, list):
            raise ValueError('"args" precisa ser uma lista, entre colchetes: ["-y", "pacote"].')
        env = raw.get("env") or {}
        if not isinstance(env, dict):
            raise ValueError('"env" precisa ser um objeto com as variáveis: {"CHAVE": "valor"}.')
        entry = {"type": "stdio", "command": command.strip(), "args": [str(a) for a in args],
                 "env": {str(k): str(v) for k, v in env.items()}}
        if isinstance(raw.get("cwd"), str) and raw["cwd"].strip():
            entry["cwd"] = raw["cwd"].strip()
        return entry
    if url is not None:
        if not isinstance(url, str) or not re.match(r"^https?://\S+$", url.strip()):
            raise ValueError('"url" precisa ser um endereço que começa com http:// ou https://.')
        headers = raw.get("headers") or {}
        if not isinstance(headers, dict):
            raise ValueError('"headers" precisa ser um objeto: {"Authorization": "Bearer ..."}.')
        url = url.strip()
        sse = kind == "sse" or (not kind and urlsplit(url).path.rstrip("/").endswith("/sse"))
        return {"type": "sse" if sse else "http", "url": url,
                "headers": {str(k): str(v) for k, v in headers.items()}}
    if kind in ("http", "sse", "streamable-http"):
        raise ValueError('falta o "url" do servidor.')
    raise ValueError('falta "command" (o programa que o servidor roda) ou "url" (o endereço do servidor).')


def _looks_like_entry(data: dict) -> bool:
    return any(key in data for key in ("command", "url", "serverUrl", "httpUrl")) or isinstance(data.get("type"), str)


def guess_name(entry: dict) -> str:
    """Um nome para um servidor colado sem nome: o pacote, o programa ou o site."""
    if entry.get("type") in ("http", "sse"):
        host = urlsplit(entry["url"]).hostname or "servidor"
        parts = [p for p in host.split(".") if p not in ("www", "mcp", "api", "com", "ai", "io", "dev", "app", "net")]
        return clean_name(parts[0] if parts else host)
    words = [a for a in entry.get("args") or [] if not a.startswith("-")]
    base = words[-1] if words else entry.get("command", "")
    base = re.split(r"[\\/]", base.rstrip("\\/"))[-1]
    base = re.sub(r"(?<=.)@[^@]*$", "", base)  # pacote@versão
    base = re.sub(r"\.(exe|cmd|bat|py|js|mjs)$", "", base, flags=re.I)
    base = re.sub(r"^(mcp-server-|server-|mcp-)|(-mcp-server|-mcp|-server)$", "", base, flags=re.I)
    return clean_name(base or "servidor")


_JSON_ERRORS = [
    ("Expecting property name enclosed in double quotes", "os nomes precisam de aspas duplas (ou sobrou uma vírgula)"),
    ("Expecting ',' delimiter", "falta uma vírgula entre dois itens"),
    ("Expecting ':' delimiter", "falta os dois-pontos entre o nome e o valor"),
    ("Expecting value", "falta um valor (ou sobrou uma vírgula)"),
    ("Extra data", "sobrou texto depois do fim do JSON"),
    ("Unterminated string", "um texto ficou sem fechar as aspas"),
    ("Invalid control character", "há uma quebra de linha dentro de um texto entre aspas"),
    ("Invalid \\escape", "há uma barra invertida sozinha: no Windows, escreva os caminhos com \\\\ ou /"),
]


def _load_json(text: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        if text.startswith('"'):  # colou só "nome": {...}, sem as chaves de fora
            try:
                return json.loads("{" + text.rstrip().rstrip(",") + "}")
            except json.JSONDecodeError:
                pass
        reason = next((pt for en, pt in _JSON_ERRORS if exc.msg.startswith(en)), "o formato não é JSON")
        raise ValueError(f"O texto não é um JSON válido: {reason} (linha {exc.lineno}, coluna {exc.colno}).") from None


def _from_add_json(text: str) -> tuple[str, str] | None:
    """``claude mcp add-json [opções] nome '<json>'`` -> (nome, json)."""
    match = re.match(r"^\s*claude(?:\.exe)?\s+mcp\s+add-json\s+(.+)$", text, flags=re.S | re.I)
    if not match:
        return None
    rest = match.group(1).strip()
    start = min((i for i in (rest.find("'{"), rest.find('"{'), rest.find("{")) if i >= 0), default=-1)
    if start < 0:
        raise ValueError("Depois de “claude mcp add-json nome” precisa vir o JSON do servidor, entre aspas.")
    head, body = rest[:start], rest[start:].strip()
    if body[:1] in "'\"" and body[-1:] == body[:1]:
        body = body[1:-1]
    try:
        words = shlex.split(head)
    except ValueError:
        words = head.split()
    names, skip = [], False
    for word in words:
        if skip:
            skip = False
        elif word in ("-s", "--scope", "-t", "--transport"):
            skip = True
        elif not word.startswith("-"):
            names.append(word)
    if not names:
        raise ValueError("Falta o nome do servidor em “claude mcp add-json nome '{...}'”.")
    return names[0], body


def parse_pasted(text: str, name: str = "") -> dict[str, dict]:
    """Lê o que foi colado na aba MCPs. Aceita ``{"mcpServers": {...}}``, ``{"nome": {...}}``, um servidor
    solto ``{"command": ...}`` (com ``name`` ou um nome adivinhado) e o comando ``claude mcp add-json``.
    Devolve {nome: entrada normalizada}. Erros saem como ``ValueError`` com a mensagem para o usuário."""
    text = (text or "").strip()
    if not text:
        raise ValueError("Cole a configuração do servidor no campo.")
    command = _from_add_json(text)
    if command is not None:
        name, text = command
    data = _load_json(text)
    if not isinstance(data, dict):
        raise ValueError("O JSON precisa ser um objeto, entre chaves { }, com os servidores dentro.")
    if isinstance(data.get("mcpServers"), dict):
        servers = data["mcpServers"]
    elif isinstance(data.get("servers"), dict):  # formato do VS Code
        servers = data["servers"]
    elif "mcpServers" in data:
        raise ValueError('"mcpServers" precisa ser um objeto com os servidores: {"nome": {...}}.')
    elif _looks_like_entry(data):
        entry = normalize(data)
        servers = {clean_name(name) if name.strip() else guess_name(entry): data}
    else:
        servers = data
    result: dict[str, dict] = {}
    for raw_name, raw in servers.items():
        key = clean_name(raw_name)
        if key == SERVER_NAME:
            raise ValueError(f"O nome “{SERVER_NAME}” é do servidor do próprio mascote. Use outro nome.")
        try:
            result[key] = normalize(raw)
        except ValueError as exc:
            raise ValueError(f"Servidor “{raw_name}”: {exc}") from None
    if not result:
        raise ValueError("Não achei nenhum servidor no JSON.")
    return result


# ---------------------------------------------------------------- máscara ----
_SECRET_WORD = re.compile(r"(key|token|secret|senha|password|passwd|pwd|auth|bearer|credential)", re.I)
_TOKEN_LIKE = re.compile(r"^[A-Za-z0-9_\-+=]{24,}$")


def mask_url(url: str) -> str:
    """Esconde a senha e os valores da query (onde costumam ir as chaves de API)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return MASK
    netloc = parts.netloc
    if "@" in netloc:
        netloc = f"{MASK}@{netloc.rsplit('@', 1)[1]}"
    query = "&".join(f"{quote(k)}={MASK}" for k, _ in parse_qsl(parts.query, keep_blank_values=True))
    return urlunsplit((parts.scheme, netloc, parts.path, query, ""))


def mask_args(args: list[str]) -> list[str]:
    """Argumentos com cara de segredo (depois de --api-key, --token=... ou um token comprido) saem mascarados."""
    out, hide_next = [], False
    for arg in args:
        if hide_next:
            out.append(MASK)
            hide_next = False
            continue
        flag, eq, _value = arg.partition("=")
        if arg.startswith("-") and _SECRET_WORD.search(flag):
            if eq:
                out.append(f"{flag}={MASK}")
            else:
                out.append(arg)
                hide_next = True
        elif _TOKEN_LIKE.match(arg) and re.search(r"\d", arg) and re.search(r"[A-Za-z]", arg):
            out.append(MASK)
        elif re.match(r"^https?://", arg):
            out.append(mask_url(arg))
        else:
            out.append(arg)
    return out


def command_line(entry: dict) -> str:
    """O que o servidor vai rodar (ou o endereço que vai abrir), com os segredos mascarados."""
    if entry.get("type") in ("http", "sse"):
        return f"{'SSE' if entry['type'] == 'sse' else 'HTTP'} {mask_url(entry.get('url', ''))}"
    words = [entry.get("command", "")] + mask_args(list(entry.get("args") or []))
    return " ".join(f'"{w}"' if (" " in w or not w) else w for w in words)


def secrets_line(entry: dict) -> str:
    """Os nomes das variáveis e dos cabeçalhos, sem os valores."""
    parts = []
    if entry.get("env"):
        parts.append("Variáveis: " + ", ".join(f"{k}={MASK}" for k in entry["env"]))
    if entry.get("headers"):
        parts.append("Cabeçalhos: " + ", ".join(f"{k}: {MASK}" for k in entry["headers"]))
    if entry.get("cwd"):
        parts.append(f"Pasta: {entry['cwd']}")
    return "  ·  ".join(parts)


def scrub(text: str, entry: dict | None) -> str:
    """Tira de uma mensagem (de erro, por exemplo) qualquer valor de env, cabeçalho ou query do servidor."""
    text = re.sub(r"https?://[^\s\"'<>]+", lambda m: mask_url(m.group()), str(text))  # senha e query de endereços
    if not entry:
        return text
    values = list((entry.get("env") or {}).values()) + list((entry.get("headers") or {}).values())
    url = entry.get("url") or ""
    values += [v for _k, v in parse_qsl(urlsplit(url).query)] if url else []
    for value in sorted((v for v in values if len(v) >= 4), key=len, reverse=True):
        text = text.replace(value, MASK)
        for word in value.split():  # "Bearer abc...": a parte secreta sozinha também some
            if len(word) >= 8:
                text = text.replace(word, MASK)
    return text


# ----------------------------------------------------------------- lugares ----
def own_path(settings: Settings) -> str:
    """O arquivo do mascote: onde ficam os servidores colados na aba MCPs."""
    return os.path.expandvars(os.path.expanduser(settings.mcp_config or str(PROJECT_ROOT / "mcp.json")))


def _read(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _claude_app_files() -> list[str]:
    """Onde o app do Claude guarda o ``claude_desktop_config.json`` (instalador comum ou Microsoft Store)."""
    found = []
    appdata, local = os.environ.get("APPDATA", ""), os.environ.get("LOCALAPPDATA", "")
    if appdata:
        found.append(os.path.join(appdata, "Claude", "claude_desktop_config.json"))
    if local:
        found += sorted(glob.glob(os.path.join(local, "Packages", "Claude_*", "LocalCache", "Roaming", "Claude",
                                               "claude_desktop_config.json")))
        found += sorted(glob.glob(os.path.join(local, "Claude-Data", "*", "claude_desktop_config.json")))
    return [path for path in found if os.path.isfile(path)]


def external_files() -> list[tuple[str, str, str]]:
    """(origem, rótulo, caminho) dos arquivos de outros programas que têm servidores MCP."""
    home = os.path.expanduser("~")
    claude = os.environ.get("CLAUDE_CONFIG_DIR") or home  # quem muda a pasta do Claude Code leva este arquivo junto
    files = [(CLAUDE_CODE, ORIGIN_LABELS[CLAUDE_CODE], os.path.join(claude, ".claude.json"))]
    files += [(CLAUDE_APP, ORIGIN_LABELS[CLAUDE_APP], path) for path in _claude_app_files()]
    files.append((LMSTUDIO, ORIGIN_LABELS[LMSTUDIO], os.path.join(home, ".lmstudio", "mcp.json")))
    return files


def _blocks(origin: str, label: str, data: dict) -> list[tuple[str, dict]]:
    """Os grupos de servidores de um arquivo: (rótulo, {nome: entrada})."""
    blocks = []
    if isinstance(data.get("mcpServers"), dict):
        blocks.append((label, data["mcpServers"]))
    if origin == CLAUDE_CODE:  # os de cada projeto do Claude Code
        for path, project in sorted((data.get("projects") or {}).items()):
            if isinstance(project, dict) and isinstance(project.get("mcpServers"), dict) and project["mcpServers"]:
                folder = os.path.basename(str(path).rstrip("\\/")) or str(path)
                blocks.append((f"{label} · projeto {folder}", project["mcpServers"]))
    return blocks


def _same(a: dict, b: dict) -> bool:
    keys = ("type", "command", "args", "url")
    return all(a.get(k) == b.get(k) for k in keys)


def discover(settings: Settings) -> list[Server]:
    """Todos os servidores encontrados: primeiro os do mascote, depois os dos outros programas.
    O mesmo servidor em vários lugares aparece uma vez só, com todos os lugares; nomes repetidos com
    configurações diferentes ganham o nome da origem (``playwright-lmstudio``)."""
    found: dict[str, Server] = {}

    def add(name: str, raw, origin: str, label: str) -> None:
        try:
            entry = normalize(raw)
        except ValueError:
            return
        key = clean_name(name)
        if key == SERVER_NAME:
            return
        current = found.get(key)
        if current is not None and _same(current.entry, entry):
            if label not in current.sources:
                current.sources.append(label)
            return
        if current is not None:
            key = clean_name(f"{key}-{origin}")
            if key in found:
                return
        found[key] = Server(key, entry, origin, [label])

    own = _read(own_path(settings)) or {}
    for name, raw in (own.get("mcpServers") or {}).items():
        add(name, raw, OWN, ORIGIN_LABELS[OWN])
    for origin, label, path in external_files():
        data = _read(path)
        if data is None:
            continue
        for block_label, servers in _blocks(origin, label, data):
            for name, raw in servers.items():
                add(name, raw, origin, block_label)
    return list(found.values())


# ------------------------------------------------------- ligado/desligado ----
def is_enabled(settings: Settings, server: Server) -> bool:
    value = (settings.mcp_enabled or {}).get(server.name)
    if value is None:
        return server.own  # os do mascote vêm ligados; os dos outros programas, desligados
    return str(value).strip().lower() in ("on", "true", "1", "ligado")


def set_enabled(settings: Settings, name: str, on: bool) -> None:
    states = dict(settings.mcp_enabled or {})
    states[name] = "on" if on else "off"
    settings.mcp_enabled = states
    save_settings({"mcp_enabled": states})


def enabled_servers(settings: Settings) -> dict[str, dict]:
    return {server.name: server.entry for server in discover(settings) if is_enabled(settings, server)}


# ------------------------------------------------------ arquivo do mascote ----
def _write_own(settings: Settings, servers: dict[str, dict]) -> str:
    path = own_path(settings)
    data = _read(path) or {}
    data["mcpServers"] = servers
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(path + ".tmp", path)
    return path


def _stored(entry: dict) -> dict:
    """A entrada como fica no arquivo: o formato do app do Claude, sem campos vazios."""
    if entry.get("type") in ("http", "sse"):
        out = {"type": entry["type"], "url": entry["url"]}
        if entry.get("headers"):
            out["headers"] = entry["headers"]
        return out
    out = {"command": entry["command"], "args": list(entry.get("args") or [])}
    if entry.get("env"):
        out["env"] = entry["env"]
    if entry.get("cwd"):
        out["cwd"] = entry["cwd"]
    return out


def add_servers(settings: Settings, servers: dict[str, dict]) -> str:
    """Grava os servidores colados no arquivo do mascote e os deixa ligados. Mesmo nome substitui."""
    own = (_read(own_path(settings)) or {}).get("mcpServers") or {}
    own = dict(own) if isinstance(own, dict) else {}
    for name, entry in servers.items():
        own[name] = _stored(entry)
    path = _write_own(settings, own)
    states = dict(settings.mcp_enabled or {})
    states.update({name: "on" for name in servers})
    settings.mcp_enabled = states
    save_settings({"mcp_enabled": states})
    return path


def remove_server(settings: Settings, name: str) -> bool:
    """Tira um servidor do arquivo do mascote. Os dos outros programas só se desligam aqui."""
    own = (_read(own_path(settings)) or {}).get("mcpServers") or {}
    key = next((k for k in own if clean_name(k) == name), None)
    if key is None:
        return False
    own = {k: v for k, v in own.items() if k != key}
    _write_own(settings, own)
    states = dict(settings.mcp_enabled or {})
    if states.pop(name, None) is not None:
        settings.mcp_enabled = states
        save_settings({"mcp_enabled": states})
    return True


# ------------------------------------------------------------------ estado ----
# O cliente MCP (na linha da conversa) escreve aqui; a aba MCPs (na linha da interface) lê.
_status: dict[str, tuple[str, str, int]] = {}
_lock = threading.Lock()


def set_status(name: str, state: str, detail: str = "", tools: int = 0) -> None:
    """``state``: "opening" (abrindo), "ok" (conectado, com ``tools`` ferramentas) ou "error" (com o motivo)."""
    with _lock:
        _status[name] = (state, detail, tools)


def clear_status(names) -> None:
    with _lock:
        for name in names:
            _status.pop(name, None)


def status(name: str) -> tuple[str, str, int] | None:
    with _lock:
        return _status.get(name)


def status_text(settings: Settings, server: Server, local: bool) -> str:
    """O estado em poucas palavras, para a lista e para o menu de gestos."""
    if not is_enabled(settings, server):
        return "Desligado"
    current = status(server.name)
    if current is None:
        return "Ligado" if local else "Ligado · abre no Ollama e no LM Studio"
    state, detail, tools = current
    if state == "ok":
        return f"Conectado · {tools} {'ferramenta' if tools == 1 else 'ferramentas'}"
    if state == "opening":
        return "Abrindo…"
    return f"Erro: {detail}" if detail else "Erro"


def short_status(settings: Settings, server: Server, local: bool) -> str:
    """O estado numa palavra ou duas, para a linha do menu de gestos."""
    if not is_enabled(settings, server):
        return "Desligado"
    current = status(server.name)
    if current is None or current[0] == "opening":
        return "Ligado"
    return f"Conectado · {current[2]}" if current[0] == "ok" else "Erro"
