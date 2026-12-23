"""Claude, pelo Claude Code (Agent SDK). Usa o login do Claude Code que já existe na máquina.

Os modelos vêm do próprio Claude Code, que só lista o que o plano da conta permite. Skills,
MCPs, compactação e subagentes ficam por conta dele.
"""

from __future__ import annotations

import asyncio
import base64
import os
import re
import sys
from dataclasses import dataclass

from ..config import PROJECT_ROOT, Settings
from .base import (
    AUTO_ALLOW, LOGIN_NEEDED, NO_MEMORY, PREFIX, SERVER_NAME, STEP_LIMIT, Backend, Catalog, describe, free,
    gesture_server, Host, ModelInfo, ProviderStatus, SkillInfo, system_prompt,
)

# Ferramentas do Claude Code oferecidas ao chat. "Agent" são os subagentes. "Skill" entra à parte,
# quando as skills estão ligadas: sem ela a IA nem recebe a lista de skills, e só o "/nome" digitado
# pelo usuário funcionava.
SKILL_TOOL = "Skill"
# "Monitor" e "TaskStop" acompanham e param comandos em segundo plano. "ToolSearch" carrega sob demanda
# as ferramentas dos conectores, em vez de pôr todas no contexto. "AskUserQuestion" faz perguntas com
# opções: quem responde é o usuário, pelo mascote (ver ``_can_use_tool``).
ASK_TOOL = "AskUserQuestion"
BUILTIN_TOOLS = ["Bash", "PowerShell", "Read", "Glob", "Grep", "Write", "Edit", "WebSearch", "WebFetch", "Agent",
                 "Monitor", "TaskStop", "ToolSearch", ASK_TOOL]
# Rodam sem perguntar: só leem, ou param o que a própria IA iniciou. O subagente também: o que ele
# fizer passa pela mesma aprovação.
BUILTIN_AUTO = ["Read", "Glob", "Grep", "WebSearch", "WebFetch", "Agent", "Task", "TaskStop", "ToolSearch"]
# O navegador da extensão Claude in Chrome (flag --chrome do Claude Code). Só o que lê roda sem perguntar.
BROWSER_SERVER = "claude-in-chrome"
BROWSER_READ = ["tabs_context_mcp", "read_page", "get_page_text", "find", "read_console_messages",
                "read_network_requests", "list_connected_browsers"]
# Comandos do Claude Code, com a descrição em português. Valem com as skills desligadas também.
COMMANDS = {
    "compact": "Resume a conversa até aqui para liberar contexto",
    "context": "Mostra quanto do contexto está em uso",
    "usage": "Mostra o uso do plano nesta sessão",
    "recap": "Resume a conversa em uma linha",
    "goal": "Define uma meta: a IA trabalha até a condição ser cumprida",
    "rename": "Dá um nome à conversa no Claude Code",
    "mcp": "Mostra os servidores MCP ligados",
    "reload-skills": "Recarrega as skills criadas ou alteradas com o mascote aberto",
    "skill-doctor": "Mostra quais skills carregadas não são usadas e gastam contexto",
    "autocompact": "Define com quanto contexto a conversa é resumida sozinha",
    "advisor": "Deixa a IA consultar um modelo mais forte nos momentos difíceis",
    "output-style": "Lista os estilos de resposta ou troca para um",
    "usage-credits": "Créditos de uso extras quando o limite do plano acaba",
    "list-agents": "Lista os subagentes e as outras sessões do Claude",
    "insights": "Gera um relatório sobre as suas sessões do Claude Code",
    "debug": "Liga o registro de depuração e ajuda a achar o problema",
}
# Skills que vêm com o Claude Code, com a descrição em português. As que não estão aqui aparecem com a
# descrição que o Claude Code dá.
BUILTIN_SKILLS = {
    "deep-research": "Pesquisa a fundo na web, confere as fontes e escreve um relatório com citações",
    "code-review": "Revisa as mudanças do código atrás de defeitos",
    "security-review": "Revisa a segurança das mudanças do código",
    "simplify": "Revisa o código alterado e simplifica o que der",
    "verify": "Confere se uma mudança faz mesmo o que deveria, rodando o programa",
    "run": "Abre e opera o programa do projeto para ver uma mudança funcionando",
    "loop": "Repete um pedido ou comando de tempos em tempos",
    "schedule": "Cria, lista e roda tarefas agendadas na nuvem",
    "dataviz": "Monta gráficos e painéis de dados",
    "design-sync": "Sincroniza um sistema de design em React com o Claude Design",
    "design": "Libera ou revoga o acesso da IA aos seus projetos de Design",
    "batch": "Planeja uma mudança grande e a executa em paralelo com vários agentes",
    "claude-api": "Referência da API do Claude: modelos, preços, ferramentas e parâmetros",
    "update-config": "Configura o Claude Code pelo settings.json: permissões, hooks e variáveis",
    "fewer-permission-prompts": "Monta uma lista de comandos só de leitura que não precisam pedir permissão",
    "claude-approvals": "Cria ou explica uma política do Claude Approvals",
    "eval-builder": "Testa e ajusta a revisão de código no histórico do repositório",
    "workflow-authoring": "Referência para escrever um roteiro de Workflow",
    "run-skill-generator": "Cria a skill que ensina os agentes a rodar este projeto",
    "plugin-authoring": "Cria uma modificação na interface ou no comportamento do Claude",
    "team-onboarding": "Monta um guia para a equipe começar a usar o Claude Code",
    "design-consent": "Libera o acesso da IA aos seus projetos de Design",
    "design-revoke": "Revoga o acesso da IA aos seus projetos de Design",
}
# Comandos do Claude Code que não entram no menu do mascote: pedem um terminal (color, focus, doctor,
# reload-plugins), duplicam um controle do mascote e o deixariam fora de sincronia (clear, model, effort,
# fast, config), gravam arquivos na pasta do usuário (init, import, heapdump) ou são internos, removidos
# ou renomeados.
HIDDEN_COMMANDS = {
    "color", "focus", "doctor", "reload-plugins", "clear", "model", "effort", "fast", "config", "init", "import",
    "heapdump", "auto-mode-setup", "workflow-launch-exec", "agents", "extra-usage", "ultrareview",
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


@dataclass
class _Turn:
    """O andamento de uma resposta: a de uma mensagem do usuário ou uma que a IA começou sozinha."""

    error: bool = False
    detail: str = ""
    limited: bool = False  # parou no limite de passos
    logged_out: bool = False  # o login do Claude Code venceu
    failed: str = ""  # erro da API que chegou como mensagem ("API Error: 529 ...")


def _task_note(message) -> str:
    """O aviso de que um comando em segundo plano terminou, para a lista de ações da conversa."""
    status = {"completed": "terminou", "failed": "falhou", "stopped": "foi parado"}.get(
        str(getattr(message, "status", "") or ""), "terminou")
    summary = " ".join(str(getattr(message, "summary", "") or "").split())
    # O Claude Code resume em inglês: «Background command "X" completed (exit code 0)». Fica só o X.
    named = re.search(r'"(.+)"', summary)
    code = re.search(r"exit code (-?\d+)", summary)
    if named:
        summary = named.group(1) + (f" (código {code.group(1)})" if code and code.group(1) != "0" else "")
    return f"Em segundo plano, {status}" + (f": {summary[:140]}" if summary else "")


class ClaudeBackend(Backend):
    id = "claude"
    label = "Claude"
    who = "o Claude"

    def __init__(self, settings: Settings, host: Host) -> None:
        super().__init__(settings, host)
        self._client = None
        self._connected: tuple[str, str] | None = None  # (modelo, inteligência) da conexão aberta
        # Modo conversa: (modelo, inteligência) rápidos em vigor na conexão, ou None se ela está no
        # modelo escolhido pelo usuário; e a inteligência que estava em vigor antes da troca.
        self._quick_live: tuple[str, str] | None = None
        self._base_effort = ""
        self._base_model = ""
        self._effort_moved = False  # a inteligência da conexão foi trocada e precisa voltar
        self._model_moved = False  # idem para o modelo
        self._quick_off = False  # esta versão do Claude Code não aceitou a troca: não tenta de novo
        # O Claude Code está mesmo no modo automático? Só ele sabe se a conta e o modelo têm o modo:
        # None até ele dizer. Com False, quem cuida do modo automático é o mascote.
        self._native: bool | None = None
        self._warned = False
        # Entre uma mensagem e outra, uma tarefa fica à escuta: quando um comando em segundo plano
        # termina, o Claude Code começa uma resposta sozinho, e ela precisa chegar à conversa.
        self._idle: asyncio.Task | None = None
        self._idle_stop = False
        self._free = asyncio.Event()  # livre = nenhuma resposta espontânea em curso
        self._free.set()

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
            tools=list(BUILTIN_TOOLS) + ([SKILL_TOOL] if s.chat_skills else []),
            allowed_tools=BUILTIN_AUTO + [PREFIX + name for name in sorted(AUTO_ALLOW)]
            + ([f"mcp__{BROWSER_SERVER}__{name}" for name in BROWSER_READ] if s.chat_browser else []),
            extra_args={"chrome": None} if s.chat_browser else {},
            mcp_servers={SERVER_NAME: {"type": "stdio", **gesture_server(self.task)}},
            # Sem os MCPs do usuário, só o servidor deste projeto entra: o contexto fica dez vezes menor.
            strict_mcp_config=not s.chat_user_mcps,
            setting_sources=["user"] if user_config else [],
            skills="all" if s.chat_skills else None,
            # As skills do próprio Piu, mesmo para quem não registrou o plugin no Claude Code.
            plugins=[{"type": "local", "path": str(PROJECT_ROOT / "plugin")}] if s.chat_skills else [],
            system_prompt=system_prompt(self.who, browser=s.chat_browser, task=self.task),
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
        await self._stop_listening()
        self._free.set()
        client, self._client = self._client, None
        self._connected = None
        self._quick_live = None
        self._base_effort = self._base_model = ""
        self._effort_moved = self._model_moved = False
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
            # A conexão está no modelo novo: o rápido já não vale, e o de antes dele já não é o do usuário.
            # A inteligência do modo conversa, se foi trocada, continua em vigor e ainda precisa voltar.
            self._quick_live = None
            self._base_model = ""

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

    async def _control(self, request: dict) -> dict:
        """Um pedido de controle ao Claude Code para o qual o SDK ainda não tem método."""
        reply = await self._client._query._send_control_request(request)
        return reply if isinstance(reply, dict) else {}

    async def _set_effort(self, effort: str) -> None:
        """Troca a inteligência da conexão aberta, só nesta sessão: nada é gravado nas configurações
        do usuário."""
        await self._control({"subtype": "apply_flag_settings", "settings": {"effortLevel": effort}})

    async def _profile(self) -> None:
        """Deixa a conexão no modelo e na inteligência desta mensagem.

        Fala curta do modo conversa vai para ``quick``, mais rápido; o resto, para o modelo escolhido
        pelo usuário. A troca é feita na conexão aberta e leva centésimos de segundo; reabrir a conexão
        custaria mais de um segundo, que é o que o modo conversa quer evitar.
        """
        want = None if self._quick_off else self.quick
        if want == self._quick_live and (want is not None or not (self._model_moved or self._effort_moved)):
            return
        if want is not None:
            try:
                if self._quick_live is None:
                    # O modelo e a inteligência em vigor, para devolver depois. Com o modelo "padrão", só
                    # o Claude Code sabe qual é: pode vir das configurações do usuário, não da conta.
                    applied = (await self._control({"subtype": "get_settings"})).get("applied") or {}
                    if not self._effort_moved:  # já trocada, ela não é a do usuário: vale a guardada antes
                        self._base_effort = str(applied.get("effort") or "")
                    self._base_model = str(applied.get("model") or "")
                # Sem saber para onde voltar, a inteligência fica como está.
                if want[1] and self._base_effort and self._base_effort != want[1]:
                    await self._set_effort(want[1])
                    self._effort_moved = True
                self._model_moved = True
                await self._client.set_model(want[0])
                self._quick_live = want
                return
            except Exception as exc:
                # O Claude Code não aceitou: a mensagem segue no modelo escolhido, e não se tenta de novo. Se
                # foi só o limite de uso da conta naquele instante, a próxima fala curta tenta outra vez.
                print(f"[claude] modelo rápido do modo conversa: {exc}", file=sys.stderr)
                self._quick_off = "429" not in str(exc) and "rate limit" not in str(exc).lower()
        try:
            if self._model_moved:
                chosen = self.model if self.model and self.model != "default" else ""
                await self._client.set_model(chosen or self._base_model or None)
                self._model_moved = False
            if self._effort_moved:
                await self._set_effort(self._base_effort)
                self._effort_moved = False
            self._quick_live = None
        except Exception as exc:
            # Não deu para voltar: reabre a conexão, que nasce com o modelo e a inteligência do usuário.
            print(f"[claude] volta ao modelo escolhido: {exc}", file=sys.stderr)
            self.resume = self.session_id
            await self.close()
            await self.connect()

    async def turn(self, text: str, images: list[bytes]) -> tuple[bool, str]:
        await self._quiet()
        try:
            await self.connect()
        except Exception:
            if not self.resume:
                raise
            # A sessão antiga não pôde ser retomada: segue numa conversa nova, sem a memória dela.
            await self.reset()
            self.host.tool(NO_MEMORY)
            await self.connect()
        await self._profile()
        state = _Turn()
        try:
            await self._client.query(self._message(text, images) if images else text)
            async for message in self._client.receive_response():
                self._handle(message, state)
        except Exception:
            self.resume = self.session_id  # reconecta na próxima mensagem, mantendo a memória
            await self.close()
            raise
        if state.limited or state.logged_out:
            # A próxima mensagem abre o Claude Code de novo e retoma a mesma conversa: com a contagem de
            # passos zerada, ou já com o login refeito.
            self.resume = self.session_id
            await self.close()
        else:
            self._listen()
        return state.error, state.detail

    def _remember(self, session_id) -> None:
        # Guarda a conversa assim que o Claude Code diz qual é. Se a resposta cair no meio, mesmo
        # na primeira mensagem, a próxima retoma a mesma conversa em vez de começar outra do zero.
        if session_id and session_id != self.session_id:
            self.session_id = self.resume = str(session_id)
            self.host.session(self.session_id)

    def _handle(self, message, state: _Turn) -> None:
        """Leva uma mensagem do Claude Code para a conversa e anota em ``state`` como a resposta vai."""
        from claude_agent_sdk import (
            AssistantMessage, ResultMessage, StreamEvent, SystemMessage, TextBlock, ToolUseBlock,
        )

        if isinstance(message, SystemMessage):
            if message.subtype in ("init", "status"):
                self._mode(message.data)
            if message.subtype == "init":
                self._remember((message.data or {}).get("session_id"))
        elif not getattr(message, "parent_tool_use_id", None):  # as de subagente não contam
            self._remember(getattr(message, "session_id", None))
        if isinstance(message, StreamEvent):
            event = message.event or {}
            delta = event.get("delta") or {}
            if (event.get("type") == "content_block_delta" and delta.get("type") == "text_delta"
                    and not message.parent_tool_use_id):
                self.host.delta(delta.get("text", ""))
        elif isinstance(message, AssistantMessage):
            inner = bool(getattr(message, "parent_tool_use_id", None))  # mensagem de um subagente
            if getattr(message, "error", None) == "authentication_failed":
                state.logged_out = True  # o texto desta mensagem é o erro em inglês: o mascote explica melhor
                return
            failure = _failure(message)
            if failure:  # "API Error: 529 {...}" não é resposta: vira o motivo da falha, que o mascote traduz
                if not inner:
                    state.failed = failure
                return
            for block in message.content:
                if isinstance(block, TextBlock) and block.text.strip():
                    if not inner:  # do subagente, só o resultado interessa
                        self.host.text(block.text.strip())
                elif isinstance(block, ToolUseBlock):
                    self.host.tool(describe(block.name, block.input))
        elif isinstance(message, ResultMessage):
            if message.subtype == "error_max_turns":
                state.error, state.detail, state.limited = True, STEP_LIMIT, True
            elif message.is_error:
                state.error = True
                state.detail = str(state.failed or message.result or "; ".join(map(str, message.errors or []))
                                   or message.subtype)
            elif state.failed:
                state.error, state.detail = True, state.failed
            if state.error and not state.limited and (state.logged_out or login_problem(state.detail)):
                state.logged_out, state.detail = True, LOGIN_NEEDED
            if self._native:  # no modo automático, quem barrou foi a verificação de segurança
                for denial in message.permission_denials or []:
                    if isinstance(denial, dict) and denial.get("tool_name"):
                        self.host.tool("✕ Barrado pela verificação de segurança: "
                                       + describe(str(denial["tool_name"]), denial.get("tool_input") or {}))

    # ------------------------------------------------- entre uma mensagem e outra
    def _listen(self) -> None:
        """Fica à escuta do Claude Code até a próxima mensagem do usuário."""
        client = self._client
        if client is None or self._idle is not None or not hasattr(client, "receive_messages"):
            return
        self._idle_stop = False
        self._idle = asyncio.get_running_loop().create_task(self._idle_loop(client))

    async def _stop_listening(self) -> None:
        idle, self._idle = self._idle, None
        if idle is None or idle is asyncio.current_task():
            return
        self._idle_stop = True
        idle.cancel()
        # Espera com prazo: se o cancelamento chegar junto com uma mensagem, a escuta só sai na seguinte.
        await asyncio.wait({idle}, timeout=2)

    async def _quiet(self) -> None:
        """Antes de uma mensagem do usuário: espera a resposta espontânea em curso e para a escuta."""
        if self._idle is not None and not self._free.is_set():
            await self._free.wait()
        await self._stop_listening()

    async def _idle_loop(self, client) -> None:
        from claude_agent_sdk import ResultMessage, SystemMessage

        state: _Turn | None = None
        note = ""
        dropped = False
        try:
            async for message in client.receive_messages():
                if self._idle_stop:
                    return
                if state is None:
                    if isinstance(message, SystemMessage) and message.subtype == "task_notification":
                        note = _task_note(message)
                    if not (isinstance(message, SystemMessage) and message.subtype == "init"):
                        continue
                    # O Claude Code abriu uma resposta sem mensagem do usuário: um comando em segundo
                    # plano terminou e a IA vem contar o resultado.
                    state = _Turn()
                    self._free.clear()
                    self.host.background(True)
                    if note:
                        self.host.tool(note)
                        note = ""
                self._handle(message, state)
                if isinstance(message, ResultMessage):
                    finished, state = state, None
                    dropped = finished.limited or finished.logged_out
                    if dropped:
                        self.resume = self.session_id
                        self._idle = None
                        await self.close()
                    self._free.set()
                    self.host.background(False, finished.error, finished.detail)
                    if dropped:
                        return
            dropped = True  # o Claude Code fechou a conexão
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[claude] a conexão caiu em espera: {exc}", file=sys.stderr)
            dropped = True
        finally:
            self._free.set()
            if dropped and self._client is client:
                # A próxima mensagem reabre o Claude Code e retoma a mesma conversa.
                self.resume = self.session_id
                self._idle = None
                await self.close()
            if state is not None and dropped:
                self.host.background(False, True, "O Claude Code fechou no meio da resposta.")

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
        if tool == ASK_TOOL:  # a resposta não é um sim ou não: é a escolha do usuário entre as opções
            answers = await self.host.ask([q for q in args.get("questions") or [] if isinstance(q, dict)])
            if not answers:
                return PermissionResultDeny(message="O usuário não respondeu à pergunta. Não insista: siga com a "
                                                    "opção mais segura ou pergunte de outro jeito, em texto.")
            return PermissionResultAllow(updated_input={**args, "answers": answers})
        if free(tool, args) or await self.host.approve(tool, describe(tool, args), args, must_ask=bool(self._native)):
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
        if not name or name.startswith("_") or name in HIDDEN_COMMANDS:
            continue
        hint = str(item.get("argumentHint") or "")
        if name in COMMANDS:
            skills.append(SkillInfo(name, COMMANDS[name], hint, "command"))
        elif with_skills:  # skills do usuário, de plugins e as que vêm com o Claude Code
            described = BUILTIN_SKILLS.get(name) if item.get("builtin") else None
            skills.append(SkillInfo(name, described or str(item.get("description") or ""), hint))
    account = info.get("account") or {}
    return Catalog(models, skills, str(account.get("subscriptionType") or ""))


_LOGIN = re.compile(r"failed to authenticate|claude auth login|invalid api key|not logged in|"
                    r"authentication_error|oauth token|please run /login", re.I)


def login_problem(text: str) -> bool:
    """True quando a mensagem de erro do Claude Code diz que é preciso entrar de novo na conta."""
    return bool(_LOGIN.search(text or ""))


def _failure(message) -> str:
    """O texto de uma mensagem do Claude Code que é, na verdade, um erro da API."""
    from claude_agent_sdk import TextBlock

    text = " ".join(block.text.strip() for block in message.content if isinstance(block, TextBlock)).strip()
    if getattr(message, "error", None):
        return text or str(message.error)
    return text if text.startswith("API Error") else ""


def friendly(exc: BaseException) -> str:
    name = type(exc).__name__
    if name == "CLINotFoundError":
        return "O Claude Code não foi encontrado para o chat."
    text = str(exc).strip() or name
    # "401" só como número solto: dentro de um request_id ("req_0114011...") não é login vencido.
    if login_problem(text) or re.search(r"\blogin\b|\bauth(?:entication)?\b|(?<![\w])401(?![\w])", text, re.I):
        return LOGIN_NEEDED
    return text[:2000]  # inteiro: o mascote tira o motivo de dentro do JSON, e um corte o quebraria
