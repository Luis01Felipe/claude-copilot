"""Cliente MCP do agente local: abre servidores MCP (por stdio, HTTP ou SSE) e chama as ferramentas deles.

O servidor deste projeto (tela, mouse, teclado, janelas, voz) entra sempre. Os outros são os ligados na aba
MCPs: os do arquivo do mascote (``mcp.json``) e os encontrados no Claude Code, no app do Claude e no LM Studio
(veja ``mcpservers``). Um servidor que não abre não derruba o chat: fica com o motivo na aba.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import os
import sys
from dataclasses import dataclass

from .. import mcpservers
from ..config import Settings
from .base import SERVER_NAME, gesture_server

START_TIMEOUT = 40.0
CALL_TIMEOUT = 180.0


@dataclass
class McpTool:
    server: str
    name: str
    description: str
    schema: dict
    read_only: bool = False

    @property
    def key(self) -> str:
        return f"mcp__{self.server}__{self.name}"


def configured_servers(settings: Settings, task: bool = False) -> dict[str, dict]:
    """O servidor deste projeto mais os ligados na aba MCPs."""
    servers: dict[str, dict] = {SERVER_NAME: gesture_server(task)}
    for name, entry in mcpservers.enabled_servers(settings).items():
        servers.setdefault(name, entry)
    return servers


def reason(exc: BaseException, entry: dict | None = None) -> str:
    """O motivo de uma falha em poucas palavras, sem os segredos do servidor."""
    while getattr(exc, "exceptions", None):  # erro de dentro do grupo de tarefas (ExceptionGroup)
        exc = exc.exceptions[0]
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        text = f"não respondeu em {int(START_TIMEOUT)} s"
    elif isinstance(exc, FileNotFoundError):
        text = "programa não encontrado. Confira o “command” e se ele está instalado"
    else:
        text = " ".join(str(exc).split()) or type(exc).__name__
    return mcpservers.scrub(text, entry)[:200]


class McpPool:
    """Mantém os servidores MCP abertos enquanto o provedor local está em uso."""

    def __init__(self, servers: dict[str, dict]) -> None:
        self.servers = servers
        self.tools: list[McpTool] = []
        self.errors: dict[str, str] = {}
        self._sessions: dict[str, object] = {}
        self._tasks: list[asyncio.Task] = []
        self._stop: asyncio.Event | None = None
        self._errlog = None

    async def start(self) -> None:
        self._stop = asyncio.Event()
        try:
            sys.stderr.fileno()
            self._errlog = sys.stderr
        except (AttributeError, OSError, ValueError):
            self._errlog = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
        loop = asyncio.get_running_loop()
        waiting = {}
        for name, entry in self.servers.items():
            mcpservers.set_status(name, "opening")
            ready = loop.create_future()
            waiting[name] = ready
            self._tasks.append(asyncio.create_task(self._serve(name, entry, ready)))
        for name, ready in waiting.items():
            try:
                tools = await asyncio.wait_for(ready, START_TIMEOUT)
            except Exception as exc:  # o servidor não abriu: o chat segue sem as ferramentas dele
                self.errors[name] = reason(exc, self.servers.get(name))
                mcpservers.set_status(name, "error", self.errors[name])
                continue
            mcpservers.set_status(name, "ok", tools=len(tools))
            for tool in tools:
                hints = getattr(tool, "annotations", None)
                self.tools.append(McpTool(
                    name, tool.name, (tool.description or "").strip(),
                    dict(getattr(tool, "inputSchema", None) or getattr(tool, "input_schema", None) or {}),
                    bool(getattr(hints, "read_only_hint", None) or getattr(hints, "readOnlyHint", None)),
                ))

    def _transport(self, entry: dict):
        """A conexão certa para a entrada: programa local (stdio), HTTP ou SSE."""
        kind = entry.get("type") or ("http" if entry.get("url") else "stdio")
        if kind == "sse":
            from mcp.client.sse import sse_client

            return sse_client(entry["url"], headers=dict(entry.get("headers") or {}) or None)
        if kind == "http":
            return _http(entry["url"], dict(entry.get("headers") or {}))
        from mcp import StdioServerParameters
        from mcp.client.stdio import stdio_client

        env = dict(os.environ, **entry.get("env") or {})
        params = StdioServerParameters(command=entry["command"], args=list(entry.get("args") or []), env=env,
                                       cwd=entry.get("cwd") or None)
        return stdio_client(params, errlog=self._errlog)

    async def _serve(self, name: str, entry: dict, ready: asyncio.Future) -> None:
        from mcp import ClientSession

        try:
            async with self._transport(entry) as streams:
                read, write = streams[0], streams[1]
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    self._sessions[name] = session
                    if not ready.done():
                        ready.set_result(list(listed.tools))
                    await self._stop.wait()
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 (o grupo de tarefas do anyio chega como BaseExceptionGroup)
            if not ready.done():
                ready.set_exception(exc if isinstance(exc, Exception) else RuntimeError(reason(exc, entry)))
            elif not self._stop.is_set():  # caiu depois de aberto
                mcpservers.set_status(name, "error", f"caiu: {reason(exc, entry)}")
        finally:
            self._sessions.pop(name, None)

    async def call(self, server: str, tool: str, arguments: dict) -> tuple[str, list[bytes]]:
        """Chama a ferramenta. Devolve o texto do resultado e as imagens que vieram junto."""
        session = self._sessions.get(server)
        if session is None:
            return f"O servidor MCP “{server}” não está conectado.", []
        try:
            result = await asyncio.wait_for(session.call_tool(tool, arguments or {}), CALL_TIMEOUT)
        except asyncio.TimeoutError:
            return f"A ferramenta {tool} não respondeu em {int(CALL_TIMEOUT)} s.", []
        except Exception as exc:
            return f"Erro em {tool}: {str(exc).strip() or type(exc).__name__}", []
        texts, images = [], []
        for block in getattr(result, "content", None) or []:
            kind = getattr(block, "type", "")
            if kind == "text":
                texts.append(block.text)
            elif kind == "image":
                try:
                    images.append(base64.b64decode(block.data))
                except (ValueError, TypeError):
                    pass
        text = "\n".join(texts).strip()
        if getattr(result, "isError", False) or getattr(result, "is_error", False):
            text = f"Erro: {text or 'a ferramenta falhou'}"
        return text or ("(imagem)" if images else "(sem saída)"), images

    async def close(self) -> None:
        if self._stop is not None:
            self._stop.set()
        tasks, self._tasks = self._tasks, []
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=5)
            for task in pending:
                task.cancel()
        self.tools = []
        self._sessions.clear()
        mcpservers.clear_status(self.servers)


@contextlib.asynccontextmanager
async def _http(url: str, headers: dict[str, str]):
    """Streamable HTTP, com os cabeçalhos do servidor (chave de API, por exemplo)."""
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    async with create_mcp_http_client(headers=headers or None) as client:
        async with streamable_http_client(url, http_client=client) as streams:
            yield streams
