"""Servidor MCP extra para os testes da aba MCPs: uma soma e uma ferramenta que confere a variável de ambiente.

    python fake_mcp_extra.py             por stdio
    python fake_mcp_extra.py http PORTA  por HTTP (streamable), exigindo o cabeçalho X-Chave: segredo-123
"""

import os
import sys

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

mcp = MCPServer("extra")


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True), structured_output=False)
def soma(a: int, b: int) -> str:
    """Soma dois números."""
    return f"soma: {a + b}"


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True), structured_output=False)
def ambiente() -> str:
    """Diz se a variável de ambiente do servidor chegou."""
    return "chave recebida" if os.environ.get("CHAVE_TESTE") == "valor-secreto-42" else "chave ausente"


def _http(port: int) -> None:
    import uvicorn

    app = mcp.streamable_http_app()

    async def guarded(scope, receive, send):  # sem o cabeçalho certo, recusa: prova que os cabeçalhos vão junto
        if scope["type"] == "http" and dict(scope.get("headers") or []).get(b"x-chave") != b"segredo-123":
            await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"text/plain")]})
            await send({"type": "http.response.body", "body": b"sem chave"})
            return
        await app(scope, receive, send)

    uvicorn.run(guarded, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "http":
        _http(int(sys.argv[2]))
    else:
        mcp.run()
