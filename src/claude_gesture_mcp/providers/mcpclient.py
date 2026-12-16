"""Cliente MCP do agente local: abre servidores MCP por stdio e chama as ferramentas deles.

O servidor deste projeto (tela, mouse, teclado, janelas, voz) entra sempre. Outros vêm do
arquivo ``mcp.json`` na raiz do projeto, no formato usado pelo app do Claude e pelo LM Studio:

    {"mcpServers": {"nome": {"command": "...", "args": ["..."], "env": {"CHAVE": "valor"}}}}
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
from dataclasses import dataclass

from ..config import PROJECT_ROOT, Settings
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


def configured_servers(settings: Settings) -> dict[str, dict]:
    """O servidor deste projeto mais os do ``mcp.json`` (ou do arquivo indicado em ``mcp_config``)."""
    servers: dict[str, dict] = {SERVER_NAME: gesture_server()}
    path = settings.mcp_config or str(PROJECT_ROOT / "mcp.json")
    try:
        with open(os.path.expandvars(os.path.expanduser(path)), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return servers
    for name, entry in (data.get("mcpServers") or {}).items():
        if isinstance(entry, dict) and entry.get("command") and name != SERVER_NAME:
            servers[str(name)] = {
                "command": str(entry["command"]),
                "args": [str(a) for a in entry.get("args") or []],
                "env": {str(k): str(v) for k, v in (entry.get("env") or {}).items()},
            }
    return servers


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
            ready = loop.create_future()
            waiting[name] = ready
            self._tasks.append(asyncio.create_task(self._serve(name, entry, ready)))
        for name, ready in waiting.items():
            try:
                tools = await asyncio.wait_for(ready, START_TIMEOUT)
            except Exception as exc:  # o servidor não abriu: o chat segue sem as ferramentas dele
                self.errors[name] = (str(exc).strip() or type(exc).__name__)[:200]
                continue
            for tool in tools:
                hints = getattr(tool, "annotations", None)
                self.tools.append(McpTool(
                    name, tool.name, (tool.description or "").strip(),
                    dict(getattr(tool, "inputSchema", None) or getattr(tool, "input_schema", None) or {}),
                    bool(getattr(hints, "read_only_hint", None) or getattr(hints, "readOnlyHint", None)),
                ))

    async def _serve(self, name: str, entry: dict, ready: asyncio.Future) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        env = dict(os.environ, **entry.get("env") or {})
        params = StdioServerParameters(command=entry["command"], args=list(entry.get("args") or []), env=env)
        try:
            async with stdio_client(params, errlog=self._errlog) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    self._sessions[name] = session
                    if not ready.done():
                        ready.set_result(list(listed.tools))
                    await self._stop.wait()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not ready.done():
                ready.set_exception(exc)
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
