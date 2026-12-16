"""Claude, pelo Claude Code (Agent SDK). Usa o login do Claude Code que já existe na máquina.

Os modelos vêm do próprio Claude Code, que só lista o que o plano da conta permite. Skills,
MCPs, compactação e subagentes ficam por conta dele.
"""

from __future__ import annotations

import base64
import os
import sys

from ..config import Settings
from .base import (
    AUTO_ALLOW, NO_MEMORY, PREFIX, SERVER_NAME, Backend, Catalog, Host, ModelInfo, ProviderStatus, SkillInfo, describe,
    gesture_server, system_prompt,
)

# Ferramentas do Claude Code oferecidas ao chat. "Agent" são os subagentes; "Skill", as skills.
BUILTIN_TOOLS = ["Bash", "PowerShell", "Read", "Glob", "Grep", "Write", "Edit", "WebSearch", "WebFetch", "Agent"]
# Rodam sem perguntar: só leem. O subagente também: o que ele fizer passa pela mesma aprovação.
BUILTIN_AUTO = ["Read", "Glob", "Grep", "WebSearch", "Agent", "Task"]
# Comandos do Claude Code que fazem sentido no chat do mascote.
COMMANDS = {
    "compact": "Resume a conversa até aqui para liberar contexto",
    "context": "Mostra quanto do contexto está em uso",
    "usage": "Mostra o uso do plano nesta sessão",
}
# O Claude Code descreve os modelos em inglês.
DESCRIPTIONS = {
    "For your toughest challenges": "Para os desafios mais difíceis",
    "For complex work and everyday tasks": "Para trabalho complexo e tarefas do dia a dia",
    "Most efficient for simpler tasks": "O mais eficiente para tarefas simples",
    "Fastest for quick answers": "O mais rápido para respostas curtas",
}


class ClaudeBackend(Backend):
    id = "claude"
    label = "Claude"
    who = "o Claude"

    def __init__(self, settings: Settings, host: Host) -> None:
        super().__init__(settings, host)
        self._client = None
        self._connected: tuple[str, str] | None = None  # (modelo, inteligência) da conexão aberta

    @classmethod
    def status(cls, settings: Settings) -> ProviderStatus:
        try:
            import claude_agent_sdk  # noqa: F401
        except ImportError:
            return ProviderStatus(cls.id, cls.label, False, "O pacote claude-agent-sdk não está instalado.")
        logged = (os.path.isfile(os.path.join(os.path.expanduser("~"), ".claude", ".credentials.json"))
                  or bool(os.environ.get("ANTHROPIC_API_KEY")))
        return ProviderStatus(cls.id, cls.label, True, "" if logged else "Rode `claude` num terminal e faça login.")

    # ------------------------------------------------------------- conexão
    def _options(self):
        import warnings

        from claude_agent_sdk import CanUseToolShadowedWarning, ClaudeAgentOptions

        # As ferramentas liberadas rodam sem perguntar de propósito; o aviso do SDK é esperado.
        warnings.filterwarnings("ignore", category=CanUseToolShadowedWarning)
        s = self.settings
        user_config = s.chat_skills or s.chat_user_mcps
        return ClaudeAgentOptions(
            tools=list(BUILTIN_TOOLS),
            allowed_tools=BUILTIN_AUTO + [PREFIX + name for name in sorted(AUTO_ALLOW)],
            mcp_servers={SERVER_NAME: {"type": "stdio", **gesture_server()}},
            # Sem os MCPs do usuário, só o servidor deste projeto entra: o contexto fica dez vezes menor.
            strict_mcp_config=not s.chat_user_mcps,
            setting_sources=["user"] if user_config else [],
            skills="all" if s.chat_skills else None,
            system_prompt=system_prompt(self.who),
            can_use_tool=self._can_use_tool,
            permission_mode="default",
            model=self.model if self.model and self.model != "default" else None,
            effort=self.effort or None,
            resume=self.resume,
            cwd=os.path.expanduser("~"),
            max_turns=60,
            include_partial_messages=True,
            stderr=lambda line: print(f"[claude] {line}", file=sys.stderr),
        )

    async def connect(self) -> None:
        if self._client is None:
            from claude_agent_sdk import ClaudeSDKClient

            client = ClaudeSDKClient(options=self._options())
            await client.connect()
            self._client = client
            self._connected = (self.model, self.effort)

    async def close(self) -> None:
        client, self._client = self._client, None
        self._connected = None
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass

    async def apply(self, model: str, effort: str) -> None:
        previous = self._connected
        await super().apply(model, effort)
        if self._client is None or previous is None:
            return
        if effort != previous[1]:
            # A inteligência vale para a conexão inteira: reabre, retomando a mesma conversa.
            self.resume = self.session_id
            await self.close()
        elif model != previous[0]:
            await self._client.set_model(model if model and model != "default" else None)
            self._connected = (model, effort)

    # ------------------------------------------------------------- catálogo
    async def catalog(self) -> Catalog:
        await self.connect()
        info = await self._client.get_server_info() or {}
        return parse_catalog(info, with_skills=self.settings.chat_skills)

    # ---------------------------------------------------------------- turno
    @staticmethod
    def _message(text: str, images: list[bytes]):
        content: list[dict] = []
        for data in images:
            kind = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
            content.append({"type": "image", "source": {
                "type": "base64", "media_type": kind, "data": base64.b64encode(data).decode("ascii")}})
        content.append({"type": "text", "text": text})

        async def stream():
            yield {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}

        return stream()

    async def turn(self, text: str, images: list[bytes]) -> tuple[bool, str]:
        from claude_agent_sdk import AssistantMessage, ResultMessage, StreamEvent, TextBlock, ToolUseBlock

        try:
            await self.connect()
        except Exception:
            if not self.resume:
                raise
            # A sessão antiga não pôde ser retomada: segue numa conversa nova, sem a memória dela.
            await self.reset()
            self.host.tool(NO_MEMORY)
            await self.connect()
        error, detail = False, ""
        try:
            await self._client.query(self._message(text, images) if images else text)
            async for message in self._client.receive_response():
                if isinstance(message, StreamEvent):
                    event = message.event or {}
                    delta = event.get("delta") or {}
                    if (event.get("type") == "content_block_delta" and delta.get("type") == "text_delta"
                            and not message.parent_tool_use_id):
                        self.host.delta(delta.get("text", ""))
                elif isinstance(message, AssistantMessage):
                    inner = bool(getattr(message, "parent_tool_use_id", None))  # mensagem de um subagente
                    for block in message.content:
                        if isinstance(block, TextBlock) and block.text.strip():
                            if not inner:  # do subagente, só o resultado interessa
                                self.host.text(block.text.strip())
                        elif isinstance(block, ToolUseBlock):
                            self.host.tool(describe(block.name, block.input))
                elif isinstance(message, ResultMessage):
                    if message.session_id and message.session_id != self.session_id:
                        self.session_id = self.resume = message.session_id
                        self.host.session(message.session_id)
                    if message.is_error:
                        error = True
                        detail = str(message.result or "; ".join(map(str, message.errors or [])) or message.subtype)
        except Exception:
            self.resume = self.session_id  # reconecta na próxima mensagem, mantendo a memória
            await self.close()
            raise
        return error, detail

    async def interrupt(self) -> None:
        if self._client is not None:
            try:
                await self._client.interrupt()
            except Exception:
                pass

    async def _can_use_tool(self, tool: str, args: dict, _context):
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

        if await self.host.approve(tool, describe(tool, args)):
            return PermissionResultAllow(updated_input=args)
        return PermissionResultDeny(message="O usuário não aprovou esta ação. Não insista; pergunte o que ele prefere.")


def parse_catalog(info: dict, with_skills: bool = True) -> Catalog:
    """Traduz a resposta de inicialização do Claude Code: modelos do plano, skills e comandos."""
    models = []
    for item in info.get("models") or []:
        value = str(item.get("value") or "")
        if not value:
            continue
        efforts = [str(level) for level in item.get("supportedEffortLevels") or []] if item.get("supportsEffort") else []
        label = str(item.get("displayName") or value)
        description = str(item.get("description") or "")
        short = ""
        if value == "default":  # "Default (recommended)" + "Opus 5.5 · For complex work…"
            short = description.split(" · ")[0] if description else "Padrão"
            label = f"Padrão ({short})" if description else "Padrão"
            description = "O modelo recomendado para o seu plano"
        models.append(ModelInfo(
            id=value, label=label, description=DESCRIPTIONS.get(description, description), efforts=efforts,
            is_default=value == "default", extra=bool(item.get("overflow")), short=short,
        ))
    skills = []
    for item in info.get("commands") or []:
        name = str(item.get("name") or "")
        if not name or name.startswith("_"):
            continue
        if item.get("builtin"):
            if name in COMMANDS:
                skills.append(SkillInfo(name, COMMANDS[name], str(item.get("argumentHint") or ""), "command"))
        elif with_skills:
            skills.append(SkillInfo(name, str(item.get("description") or ""), str(item.get("argumentHint") or "")))
    account = info.get("account") or {}
    return Catalog(models, skills, str(account.get("subscriptionType") or ""))


def friendly(exc: BaseException) -> str:
    name = type(exc).__name__
    if name == "CLINotFoundError":
        return "O Claude Code não foi encontrado para o chat."
    text = str(exc).strip() or name
    if "login" in text.lower() or "auth" in text.lower() or "401" in text:
        return "O Claude Code não está logado. Rode `claude` num terminal e faça login."
    return text[:300]
