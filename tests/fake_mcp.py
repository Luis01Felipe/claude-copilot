"""Servidor MCP mínimo para os testes do agente local: uma ferramenta de leitura e uma que altera."""

from mcp.server import MCPServer
from mcp.types import ImageContent, TextContent, ToolAnnotations

PNG = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")

mcp = MCPServer("claude-gesture")


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True), structured_output=False)
def screenshot() -> list:
    """Captura a tela."""
    return [TextContent(type="text", text="Tela 1920x1080"), ImageContent(type="image", data=PNG, mime_type="image/png")]


@mcp.tool(structured_output=False)
def type_text(text: str) -> str:
    """Digita um texto."""
    return f"digitado: {text}"


if __name__ == "__main__":
    mcp.run()
