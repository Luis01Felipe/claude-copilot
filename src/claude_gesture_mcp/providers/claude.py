"""Claude, pelo Claude Code (Agent SDK). Usa o login do Claude Code que já existe na máquina.

Os modelos vêm do próprio Claude Code, que só lista o que o plano da conta permite. Skills,
MCPs, compactação e subagentes ficam por conta dele.
"""

from __future__ import annotations

import base64
import os
import re
import sys

from ..config import Settings
from .base import (
    AUTO_ALLOW, LOGIN_NEEDED, NO_MEMORY, PREFIX, SERVER_NAME, STEP_LIMIT, Backend, Catalog, describe,
    gesture_server, Host, ModelInfo, ProviderStatus, SkillInfo, system_prompt,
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
# Tamanho máximo de uma mensagem vinda do Claude Code. Capturas de tela vêm embutidas na mensagem.
MAX_MESSAGE_BYTES = 64 * 1024 * 1024


class ClaudeBackend(Backend):
    id = "claude"
    label = "Claude"
    who = "o Claude"

    def __init__(self, settings: Settings, host: Host) -> None:
        super().__init__(settings, host)
        self._client = None
        self._connected: tuple[str, str] | None = None  # (modelo, inteligência) da conexão aberta
        # O Claude Code está mesmo no modo automático? Só ele sabe se a conta e o modelo têm o modo:
        # None até ele dizer. Com False, quem cuida do modo automático é o mascote.
        self._native: bool | None = None
        self._warned = False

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
            # No modo automático, a verificação de segurança do Claude Code aprova ou barra cada ação.
            # O que ela não consegue verificar vem perguntar ao usuário, em vez de ser recusado.
            permission_mode="auto" if self.auto else "default",
            ask_when_auto_mode_cannot_check=True,
            model=self.model if self.model and self.model != "default" else None,
            effort=self.effort or None,
            resume=self.resume,
            cwd=os.path.expanduser("~"),
            # Uma tarefa longa na tela passa fácil de cem passos. O limite existe para a IA não rodar
            # sem fim com o usuário longe; ao chegar nele, ela para e espera um "continue".
            max_turns=s.chat_max_steps if s.chat_max_steps > 0 else None,
            # Uma captura de tela chega inteira numa mensagem só. O limite padrão do SDK (1 MB) é
            # menor que uma tela cheia de texto em base64, e estourá-lo derrubava a conversa.
            max_buffer_size=MAX_MESSAGE_BYTES,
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
        self._native = None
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

    async def set_auto(self, auto: bool) -> None:
        await super().set_auto(auto)
        self._warned = False
        if self._client is None:
            return
        try:
            await self._client.set_permission_mode("auto" if auto else "default")
        except Exception as exc:
            # A conexão não aceitou a troca: a próxima mensagem reabre no modo certo, com a mesma conversa.
            print(f"[claude] troca do modo de permissões: {exc}", file=sys.stderr)
            self.resume = self.session_id
            await self.close()

    def _mode(self, data: dict | None) -> None:
        """O Claude Code disse em que modo de permissões está."""
        mode = (data or {}).get("permissionMode")
        if not mode:
            return
        self._native = mode == "auto"
        if self.auto and not self._native and not self._warned:
            self._warned = True
            self.host.note("O modo automático do Claude não está disponível nesta conta ou neste modelo. "
                           "O mascote aprova sozinho e só confirma o que é difícil de desfazer.")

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
        from claude_agent_sdk import (
            AssistantMessage, ResultMessage, StreamEvent, SystemMessage, TextBlock, ToolUseBlock,
        )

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
        limited = False  # parou no limite de passos
        logged_out = False  # o login do Claude Code venceu

        def remember(session_id) -> None:
            # Guarda a conversa assim que o Claude Code diz qual é. Se a resposta cair no meio, mesmo
            # na primeira mensagem, a próxima retoma a mesma conversa em vez de começar outra do zero.
            if session_id and session_id != self.session_id:
                self.session_id = self.resume = str(session_id)
                self.host.session(self.session_id)

        try:
            await self._client.query(self._message(text, images) if images else text)
            async for message in self._client.receive_response():
                if isinstance(message, SystemMessage):
                    if message.subtype in ("init", "status"):
                        self._mode(message.data)
                    if message.subtype == "init":
                        remember((message.data or {}).get("session_id"))
                elif not getattr(message, "parent_tool_use_id", None):  # as de subagente não contam
                    remember(getattr(message, "session_id", None))
                if isinstance(message, StreamEvent):
                    event = message.event or {}
                    delta = event.get("delta") or {}
                    if (event.get("type") == "content_block_delta" and delta.get("type") == "text_delta"
                            and not message.parent_tool_use_id):
                        self.host.delta(delta.get("text", ""))
                elif isinstance(message, AssistantMessage):
                    if getattr(message, "error", None) == "authentication_failed":
                        logged_out = True  # o texto desta mensagem é o erro em inglês: o mascote explica melhor
                        continue
                    inner = bool(getattr(message, "parent_tool_use_id", None))  # mensagem de um subagente
                    for block in message.content:
                        if isinstance(block, TextBlock) and block.text.strip():
                            if not inner:  # do subagente, só o resultado interessa
                                self.host.text(block.text.strip())
                        elif isinstance(block, ToolUseBlock):
                            self.host.tool(describe(block.name, block.input))
                elif isinstance(message, ResultMessage):
                    if message.subtype == "error_max_turns":
                        error, detail, limited = True, STEP_LIMIT, True
                    elif message.is_error:
                        error = True
                        detail = str(message.result or "; ".join(map(str, message.errors or [])) or message.subtype)
                        if logged_out or login_problem(detail):
                            logged_out, detail = True, LOGIN_NEEDED
                    if self._native:  # no modo automático, quem barrou foi a verificação de segurança
                        for denial in message.permission_denials or []:
                            if isinstance(denial, dict) and denial.get("tool_name"):
                                self.host.tool("✕ Barrado pela verificação de segurança: "
                                               + describe(str(denial["tool_name"]), denial.get("tool_input") or {}))
        except Exception:
            self.resume = self.session_id  # reconecta na próxima mensagem, mantendo a memória
            await self.close()
            raise
        if limited or logged_out:
            # A próxima mensagem abre o Claude Code de novo e retoma a mesma conversa: com a contagem de
            # passos zerada, ou já com o login refeito.
            self.resume = self.session_id
            await self.close()
        return error, detail

    async def interrupt(self) -> None:
        if self._client is not None:
            try:
                await self._client.interrupt()
            except Exception:
                pass

    async def _can_use_tool(self, tool: str, args: dict, _context):
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

        # No modo automático do Claude Code, só chega aqui o que a verificação dele não pôde decidir:
        # esses pedidos são sempre do usuário. Sem o modo dele, o mascote decide pelo que é arriscado.
        if await self.host.approve(tool, describe(tool, args), args, must_ask=bool(self._native)):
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


_LOGIN = re.compile(r"failed to authenticate|claude auth login|invalid api key|not logged in|"
                    r"authentication_error|oauth token|please run /login", re.I)


def login_problem(text: str) -> bool:
    """True quando a mensagem de erro do Claude Code diz que é preciso entrar de novo na conta."""
    return bool(_LOGIN.search(text or ""))


def friendly(exc: BaseException) -> str:
    name = type(exc).__name__
    if name == "CLINotFoundError":
        return "O Claude Code não foi encontrado para o chat."
    text = str(exc).strip() or name
    if login_problem(text) or "login" in text.lower() or "auth" in text.lower() or "401" in text:
        return LOGIN_NEEDED
    return text[:300]
