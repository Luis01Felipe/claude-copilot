"""Modelos locais: Ollama e LM Studio, com o agente deste projeto por cima.

O Ollama e o LM Studio só geram texto e pedidos de ferramenta. Este módulo acrescenta o que
falta para trabalhar como um agente: as ferramentas (terminal, arquivos, web e os servidores
MCP), a aprovação do usuário, as skills, a compactação do contexto, os subagentes e as conversas
guardadas. Nada sai da máquina: o modelo roda no servidor local.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
import uuid

from ..config import Settings
from . import localtools, skills
from .base import (
    NO_MEMORY, PREFIX, STEP_LIMIT, Backend, Catalog, describe, free, Host, ModelInfo, ProviderStatus,
    SkillInfo, system_prompt,
)
from .mcpclient import McpPool, configured_servers

MAX_STEPS = 40  # chamadas ao modelo de um subagente; as da conversa seguem ``chat_max_steps``
KEEP_IMAGES = 3  # mensagens com imagem mantidas no contexto (capturas antigas já não valem)
COMPACT_AT = 0.75  # fração do contexto que dispara a compactação
COMPACT_KEEP = 0.4  # fração do contexto que fica inteira depois de compactar
DENIED = "O usuário não aprovou esta ação. Não insista; pergunte o que ele prefere."
COMPACT_PROMPT = (
    "Resuma a conversa abaixo para que o trabalho continue sem ela. Inclua: o que o usuário pediu, o que já foi "
    "feito e com que resultado, arquivos, caminhos, comandos e valores importantes, e o que ainda falta. "
    "Seja fiel e direto. Escreva só o resumo."
)
SUBAGENT_PROMPT = (
    "Você é um subagente. Recebeu uma subtarefa de outro agente e trabalha num contexto só seu. Faça a tarefa "
    "com as ferramentas disponíveis e termine com um relatório curto e completo do que encontrou ou fez: é só "
    "esse relatório que o agente principal vai ler. Ações que alteram o computador pedem aprovação do usuário."
)


class LocalError(RuntimeError):
    pass


# ------------------------------------------------------------------ HTTP ----
def _json_request(url: str, payload: dict | None = None, timeout: float = 5.0) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as exc:
        raise LocalError(_http_error(exc)) from exc
    except (OSError, ValueError) as exc:
        raise LocalError(str(getattr(exc, "reason", exc))) from exc


def _http_error(exc: urllib.error.HTTPError) -> str:
    try:
        body = json.loads(exc.read().decode("utf-8", "replace"))
        detail = body.get("error")
        if isinstance(detail, dict):
            detail = detail.get("message")
        if detail:
            return str(detail)
    except (OSError, ValueError, AttributeError):
        pass
    return f"O servidor local respondeu {exc.code}."


def reachable(url: str, timeout: float = 0.7) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True  # respondeu, mesmo que com erro: o servidor está de pé
    except (OSError, ValueError):
        return False


class _Stream:
    """Lê uma resposta HTTP linha a linha numa thread e entrega no laço assíncrono."""

    def __init__(self, url: str, payload: dict) -> None:
        self.url, self.payload = url, payload
        self._response = None
        self._cancelled = False
        self._queue: asyncio.Queue | None = None

    def cancel(self) -> None:
        """Para a leitura. Chamado no laço do chat: quem espera uma linha é acordado na hora."""
        self._cancelled = True
        if self._queue is not None:
            self._queue.put_nowait(None)
        response = self._response
        if response is not None:
            try:
                response.close()
            except Exception:
                pass

    async def lines(self):
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        self._queue = queue

        def work() -> None:
            try:
                request = urllib.request.Request(
                    self.url, data=json.dumps(self.payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=900) as response:
                    self._response = response
                    for raw in response:
                        if self._cancelled:
                            break
                        loop.call_soon_threadsafe(queue.put_nowait, raw.decode("utf-8", "replace"))
            except urllib.error.HTTPError as exc:
                loop.call_soon_threadsafe(queue.put_nowait, LocalError(_http_error(exc)))
            except Exception as exc:
                if not self._cancelled:
                    reason = str(getattr(exc, "reason", exc)).strip() or type(exc).__name__
                    loop.call_soon_threadsafe(queue.put_nowait, LocalError(reason))
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        threading.Thread(target=work, name="local-stream", daemon=True).start()
        while True:
            item = await queue.get()
            if item is None or self._cancelled:
                return
            if isinstance(item, Exception):
                raise item
            yield item


# ------------------------------------------------------------ utilidades ----
def visible(text: str) -> str:
    """O texto sem os blocos <think> que alguns modelos escrevem no meio da resposta."""
    text = re.sub(r"(?is)<think(?:ing)?>.*?</think(?:ing)?>", "", text)
    return re.sub(r"(?is)<think(?:ing)?>.*\Z", "", text)  # bloco ainda aberto: espera fechar


def estimate_tokens(messages: list[dict]) -> int:
    chars = 0
    for message in messages:
        chars += len(message.get("content") or "") + 1200 * len(message.get("images") or [])
        for call in message.get("tool_calls") or []:
            chars += len(json.dumps(call.get("arguments") or {}, ensure_ascii=False)) + len(call.get("name") or "")
    return int(chars / 3.2)


def transcript(messages: list[dict], limit: int = 1500) -> str:
    """A conversa em texto corrido, para o resumo da compactação."""
    lines = []
    for message in messages:
        role = message["role"]
        content = (message.get("content") or "").strip()
        if role == "tool":
            lines.append(f"[resultado de {message.get('name')}] {localtools.clip(content, limit)}")
        elif role == "assistant":
            for call in message.get("tool_calls") or []:
                lines.append(f"[assistente chamou {describe(call['name'], call.get('arguments') or {})}]")
            if content:
                lines.append(f"Assistente: {content}")
        elif role == "user":
            lines.append(f"Usuário: {localtools.clip(content, limit * 2)}" + (" [com imagem]" if message.get("images") else ""))
    return "\n".join(lines)


def drop_old_images(messages: list[dict], keep: int = KEEP_IMAGES) -> None:
    holders = [m for m in messages if m.get("images")]
    for message in holders[:-keep] if keep else holders:
        message.pop("images", None)
        message["content"] = (message.get("content") or "") + "\n[imagem antiga removida do contexto]"


# ---------------------------------------------------------------- agente ----
class LocalBackend(Backend):
    """Agente sobre um servidor de modelos local. As subclasses falam o dialeto de cada servidor."""

    who = "um assistente de IA local"
    product = ""  # nome do programa, para as mensagens

    def __init__(self, settings: Settings, host: Host) -> None:
        super().__init__(settings, host)
        self.messages: list[dict] = []
        self._models: list[ModelInfo] = []
        self._skills: dict[str, skills.Skill] = {}
        self._pool: McpPool | None = None
        self._stream: _Stream | None = None
        self._stopped = False
        self._context = max(2048, int(settings.local_context_tokens))
        self._warned: set[str] = set()

    # --------------------------------------------------------- por dialeto
    def base_url(self) -> str:
        raise NotImplementedError

    def _list_models(self) -> list[ModelInfo]:  # bloqueante; roda fora do laço
        raise NotImplementedError

    def _payload(self, model: ModelInfo | None, messages: list[dict], tools: list[dict]) -> tuple[str, dict]:
        raise NotImplementedError

    def _read_chunk(self, line: str, state: dict) -> None:
        """Soma uma linha da resposta em ``state``: content, calls, prompt_tokens."""
        raise NotImplementedError

    # ------------------------------------------------------------- conexão
    async def _start_pool(self) -> None:
        servers = configured_servers(self.settings, self.task)
        if self._pool is not None and self._pool.servers != servers:
            # ligaram, desligaram, colaram ou removeram um servidor na aba MCPs: reabre com a lista nova
            old, self._pool = self._pool, None
            await old.close()
        if self._pool is None:
            pool = McpPool(servers)
            await pool.start()
            self._pool = pool
            for name, error in pool.errors.items():
                self.host.note(f"O servidor MCP “{name}” não abriu: {error}")

    async def connect(self) -> None:
        await self._start_pool()
        if not self._models:
            self._models = await asyncio.to_thread(self._list_models)
        self._skills = {skill.name: skill for skill in skills.discover(self.settings)} if self.settings.chat_skills else {}
        if self.resume:
            wanted, self.resume = self.resume, None
            if not self._load(wanted):
                self.session_id = None
                self.host.tool(NO_MEMORY)
        if self.session_id is None:
            self.session_id = f"{self.id}-{uuid.uuid4().hex[:12]}"
            self.messages = []

    async def reset(self, resume: str | None = None) -> None:
        # Os servidores MCP continuam abertos: abrir de novo a cada conversa custaria segundos.
        await self.interrupt()
        self.messages = []
        self.session_id = None
        self.resume = resume

    async def close(self) -> None:
        await self.interrupt()
        pool, self._pool = self._pool, None
        if pool is not None:
            await pool.close()

    async def catalog(self) -> Catalog:
        self._models = await asyncio.to_thread(self._list_models)
        found = skills.discover(self.settings) if self.settings.chat_skills else []
        listed = [SkillInfo(skill.name, skill.description) for skill in found]
        listed.append(SkillInfo("compact", "Resume a conversa até aqui para liberar contexto", "", "command"))
        await self._start_pool()  # deixa as ferramentas prontas antes da primeira mensagem
        return Catalog(list(self._models), listed, "nesta máquina")

    def _model(self) -> ModelInfo | None:
        chosen = next((m for m in self._models if m.id == self.model), None)
        return chosen or next((m for m in self._models if m.is_default), self._models[0] if self._models else None)

    # ----------------------------------------------------------- conversas
    def _session_path(self, session_id: str) -> str:
        folder = os.path.join(self.settings.log_dir, "local_sessions")
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, f"{os.path.basename(session_id)}.json")

    def _save(self) -> None:
        if not self.session_id:
            return
        kept = []
        for message in self.messages:  # as imagens não vão para o disco: a conversa retomada segue só com o texto
            if message.get("images"):
                message = {k: v for k, v in message.items() if k != "images"}
                message["content"] = (message.get("content") or "") + "\n[imagem não guardada]"
            kept.append(message)
        try:
            path = self._session_path(self.session_id)
            with open(path + ".tmp", "w", encoding="utf-8") as fh:
                json.dump({"provider": self.id, "saved": time.time(), "messages": kept}, fh, ensure_ascii=False)
            os.replace(path + ".tmp", path)
        except OSError as exc:
            self.host.note(f"Não gravei a memória desta conversa: {exc}")

    def _load(self, session_id: str) -> bool:
        try:
            with open(self._session_path(session_id), encoding="utf-8") as fh:
                data = json.load(fh)
            messages = data["messages"]
            if not isinstance(messages, list):
                return False
        except (OSError, ValueError, KeyError, TypeError):
            return False
        self.messages, self.session_id = messages, session_id
        return True

    # ---------------------------------------------------------- ferramentas
    def _tools(self, model: ModelInfo | None, depth: int) -> list[dict]:
        if model is not None and not model.tools:
            return []
        specs = list(localtools.SPECS)
        if self._skills:
            specs.append(localtools.SKILL_SPEC)
        if depth == 0:
            specs.append(localtools.AGENT_SPEC)
            specs.append(localtools.ASK_SPEC)  # só a conversa principal fala com o usuário
        for tool in self._pool.tools if self._pool else []:
            schema = tool.schema if tool.schema.get("type") == "object" else {"type": "object", "properties": {}}
            specs.append({"name": tool.key[:64], "description": tool.description[:700], "parameters": schema})
        return specs

    def _system(self, model: ModelInfo | None, depth: int) -> str:
        who = f"{self.who} ({model.label})" if model else self.who
        text = system_prompt(who, "PowerShell", task=self.task) if depth == 0 else SUBAGENT_PROMPT
        if model is not None and not model.tools:
            return text + "\n\nEste modelo não usa ferramentas: você só conversa. Diga isso se pedirem uma ação."
        if self._skills:
            listed = "\n".join(f"- {s.name}: {s.description}" for s in list(self._skills.values())[:60])
            text += ("\n\nSkills: instruções prontas para tarefas específicas. Quando o pedido combinar com uma, "
                     f"chame a ferramenta Skill com o nome dela antes de começar.\n{listed}")
        return text

    def _needs_approval(self, name: str, args: dict | None = None) -> bool:
        if name in localtools.AUTO or name in ("Skill", "Agent", "AskUserQuestion"):
            return False
        if name.startswith(PREFIX):
            return not free(name, args)
        tool = next((t for t in (self._pool.tools if self._pool else []) if t.key[:64] == name), None)
        return not (tool is not None and tool.read_only)

    async def _execute(self, name: str, args: dict, depth: int) -> tuple[str, list[bytes]]:
        summary = describe(name, args)
        self.host.tool(("↳ " if depth else "") + summary)
        known = {spec["name"] for spec in self._tools(None, depth)}
        if name not in known:
            return f"Ferramenta desconhecida: {name}. Use só as ferramentas oferecidas.", []
        if self._needs_approval(name, args) and not await self.host.approve(name, summary, args):
            return DENIED, []
        if name == "Skill":
            skill = self._skills.get(str(args.get("skill") or args.get("name") or "").strip().lower())
            return (skill.body() if skill else "Skill não encontrada. Veja a lista no começo da conversa."), []
        if name == "AskUserQuestion":
            asked = localtools.questions(args)
            if not asked:
                return "Falta a pergunta (question) e as opções (options).", []
            answers = await self.host.ask(asked)
            if not answers:
                return "O usuário não respondeu. Siga com a opção mais segura ou pergunte de outro jeito.", []
            return "Respostas do usuário:\n" + "\n".join(f"- {q}: {a}" for q, a in answers.items()), []
        if name == "Agent":
            task = str(args.get("prompt") or args.get("description") or "").strip()
            if not task:
                return "Falta a tarefa (prompt) do subagente.", []
            sub = [{"role": "system", "content": ""}, {"role": "user", "content": task}]
            report = await self._loop(sub, depth + 1)
            return localtools.clip(report or "(o subagente não devolveu texto)", 8000), []
        tool = next((t for t in (self._pool.tools if self._pool else []) if t.key[:64] == name), None)
        if tool is not None:
            return await self._pool.call(tool.server, tool.name, args)
        return await localtools.run(name, args), []

    # ----------------------------------------------------------------- modelo
    async def _complete(self, messages: list[dict], tools: list[dict], show: bool) -> dict:
        model = self._model()
        if model is None:
            raise LocalError(f"Nenhum modelo encontrado no {self.product}. Baixe um modelo e tente de novo.")
        url, payload = self._payload(model, messages, tools)
        state = {"content": "", "calls": [], "prompt_tokens": 0, "shown": 0}
        self._stream = stream = _Stream(url, payload)
        try:
            async for line in stream.lines():
                self._read_chunk(line, state)
                if show:
                    text = visible(state["content"])
                    if len(text) > state["shown"]:
                        self.host.delta(text[state["shown"]:])
                        state["shown"] = len(text)
        finally:
            self._stream = None
        state["content"] = visible(state["content"]).strip()
        return state

    async def _loop(self, messages: list[dict], depth: int) -> str:
        """Roda o modelo e as ferramentas até a resposta final. Devolve o último texto."""
        model = self._model()
        tools = self._tools(model, depth)
        last = ""
        steps = MAX_STEPS if depth else (self.settings.chat_max_steps if self.settings.chat_max_steps > 0 else 10**9)
        for _step in range(steps):
            if self._stopped:
                return last
            messages[0] = {"role": "system", "content": self._system(model, depth)}
            drop_old_images(messages)
            state = await self._complete(messages, tools, show=depth == 0)
            if self._stopped:  # interrompido no meio: guarda o que já foi dito e não roda mais nada
                if state["content"]:
                    messages.append({"role": "assistant", "content": state["content"]})
                    if depth == 0:
                        self.host.text(state["content"])
                return state["content"] or last
            calls = state["calls"]
            entry: dict = {"role": "assistant", "content": state["content"]}
            if calls:
                entry["tool_calls"] = calls
            messages.append(entry)
            if state["content"]:
                last = state["content"]
                if depth == 0:
                    self.host.text(last)
            if not calls:
                return last
            images: list[bytes] = []
            for call in calls:
                if self._stopped:
                    result, extra = "Interrompido pelo usuário.", []
                elif call.get("error"):
                    result, extra = call["error"], []
                else:
                    result, extra = await self._execute(call["name"], call.get("arguments") or {}, depth)
                messages.append({"role": "tool", "id": call["id"], "name": call["name"], "content": result})
                images.extend(extra)
            if images:
                if model is not None and model.vision:
                    messages.append({"role": "user", "content": "Imagens devolvidas pelas ferramentas acima.",
                                     "images": [base64.b64encode(data).decode("ascii") for data in images[-2:]]})
                else:
                    messages[-1]["content"] += "\n[Veio uma imagem, mas este modelo não vê imagens.]"
            await self._maybe_compact(messages, state["prompt_tokens"])
        if depth == 0:
            self._limited = True  # a conversa parou no limite de passos: ``turn`` avisa e ela pode continuar
        return last or "Parei depois de muitas etapas sem chegar a uma resposta."

    # ------------------------------------------------------------ compactação
    async def _maybe_compact(self, messages: list[dict], prompt_tokens: int) -> None:
        used = max(prompt_tokens, estimate_tokens(messages))
        if used > COMPACT_AT * self._context:
            await self.compact(messages)

    @staticmethod
    def _shrink(messages: list[dict], budget: int) -> None:
        """Encurta os resultados de ferramenta para o trecho caber em ``budget`` tokens."""
        results = [message for message in messages if message["role"] == "tool"]
        if not results or estimate_tokens(messages) <= budget:
            return
        size = max(800, int(budget * 3.2 / len(results)))
        for message in results:
            message["content"] = localtools.clip(message["content"], size)

    async def compact(self, messages: list[dict], force: bool = False) -> bool:
        """Troca o começo da conversa por um resumo. Mantém as mensagens mais recentes inteiras."""
        # O que fica começa numa mensagem do usuário ou numa resposta do assistente: assim nenhum
        # resultado de ferramenta fica sem a chamada que o pediu.
        if force:  # pedido do usuário (/compact): resume a conversa inteira
            cut = len(messages)
        else:
            # Fica o fim da conversa que cabe em COMPACT_KEEP do contexto. Se nem a última etapa
            # cabe (um resultado enorme), fica só ela, com os resultados encurtados.
            budget = int(COMPACT_KEEP * self._context)
            starts = [i for i in range(3, len(messages)) if messages[i]["role"] in ("user", "assistant")]
            if not starts:
                self._shrink(messages[1:], budget)
                return False
            cut = next((i for i in starts if estimate_tokens(messages[i:]) <= budget), starts[-1])
            self._shrink(messages[cut:], budget)
        head = messages[1:cut]
        if len(head) < 2:
            return False
        request = [{"role": "system", "content": COMPACT_PROMPT},
                   {"role": "user", "content": localtools.clip(transcript(head), int(self._context * 1.6))}]
        try:
            summary = (await self._complete(request, [], show=False))["content"]
        except LocalError:
            summary = ""
        if not summary:  # sem resumo, ao menos encolhe os resultados antigos
            for message in head:
                if message["role"] == "tool":
                    message["content"] = localtools.clip(message["content"], 400)
            return False
        replacement = [{"role": "user", "content": f"[Resumo da conversa até aqui]\n{summary}"}]
        if cut >= len(messages) or messages[cut]["role"] == "user":  # mantém a alternância usuário/assistente
            replacement.append({"role": "assistant", "content": "Entendido. Continuo a partir daqui."})
        messages[1:cut] = replacement
        self.host.tool("Contexto compactado: o começo da conversa virou um resumo")
        return True

    # ------------------------------------------------------------------ turno
    async def turn(self, text: str, images: list[bytes]) -> tuple[bool, str]:
        await self.connect()
        self._stopped = False
        model = self._model()
        if model is None:
            return True, f"Nenhum modelo encontrado no {self.product}. Baixe um modelo e tente de novo."
        command = re.match(r"^/([\w.:-]+)\s*(.*)$", text.strip(), flags=re.S)
        if command and command.group(1).lower() == "compact":
            done = await self.compact(self.messages, force=True) if self.messages else False
            self.host.text("Resumi a conversa para liberar contexto." if done else "Ainda não há o que resumir.")
            self._save()
            return False, ""
        if command and command.group(1).lower() in self._skills:
            skill = self._skills[command.group(1).lower()]
            self.host.tool(f"Usar a skill {skill.name}")
            text = f"Use a skill “{skill.name}” para este pedido.\n{skill.body()}\n\n{command.group(2).strip()}".strip()
        if not model.tools and "tools" not in self._warned:
            self._warned.add("tools")
            self.host.note(f"O modelo {model.label} não usa ferramentas: ele só conversa. Escolha outro para agir no computador.")
        entry: dict = {"role": "user", "content": text}
        if images:
            if model.vision:
                entry["images"] = [base64.b64encode(data).decode("ascii") for data in images]
            else:
                entry["content"] += "\n[O usuário anexou uma imagem, mas este modelo não vê imagens. Avise-o.]"
                self.host.note(f"O modelo {model.label} não vê imagens: a captura não foi enviada.")
        if not self.messages:
            self.messages.append({"role": "system", "content": ""})
        self.messages.append(entry)
        if self.session_id:
            self.host.session(self.session_id)
        self._limited = False
        try:
            await self._loop(self.messages, 0)
        except LocalError as exc:
            if self._stopped:
                return False, ""
            return True, self._explain(str(exc))
        finally:
            self._save()
        return (True, STEP_LIMIT) if self._limited else (False, "")

    def _explain(self, detail: str) -> str:
        low = detail.lower()
        if "refused" in low or "10061" in low or "timed out" in low:
            return f"O {self.product} não respondeu em {self.base_url()}. Confira se ele está aberto."
        if "does not support tools" in low:
            return "Este modelo não aceita ferramentas. Escolha outro modelo."
        return detail[:300]

    async def interrupt(self) -> None:
        self._stopped = True
        stream = self._stream
        if stream is not None:
            stream.cancel()


# ---------------------------------------------------------------- Ollama ----
class OllamaBackend(LocalBackend):
    id = "ollama"
    label = "Ollama"
    product = "Ollama"

    def base_url(self) -> str:
        host = (self.settings.ollama_host or os.environ.get("OLLAMA_HOST") or "127.0.0.1:11434").strip().rstrip("/")
        return host if "://" in host else f"http://{host}"

    @classmethod
    def status(cls, settings: Settings) -> ProviderStatus:
        url = cls(settings, Host()).base_url()
        if reachable(f"{url}/api/version"):
            return ProviderStatus(cls.id, cls.label, True)
        if shutil.which("ollama"):
            return ProviderStatus(cls.id, cls.label, False, "O Ollama está instalado, mas parado. Abra o Ollama.")
        return ProviderStatus(cls.id, cls.label, False, "Instale o Ollama (ollama.com) e baixe um modelo.")

    def _list_models(self) -> list[ModelInfo]:
        url = self.base_url()
        models = []
        for item in (_json_request(f"{url}/api/tags").get("models") or [])[:60]:
            name = str(item.get("name") or item.get("model") or "")
            if not name:
                continue
            details = item.get("details") or {}
            try:
                shown = _json_request(f"{url}/api/show", {"model": name}, timeout=8)
            except LocalError:
                shown = {}
            capabilities = shown.get("capabilities")
            if capabilities is not None and "completion" not in capabilities:
                continue  # modelo de embeddings: não conversa
            thinking = shown.get("thinking") or {}
            values = thinking.get("values")
            if values is None:
                values = [False, True] if capabilities and "thinking" in capabilities else []
            efforts = [("on" if v else "off") if isinstance(v, bool) else str(v) for v in values]
            efforts = efforts if len(efforts) > 1 else []
            default = thinking.get("default")
            tools = capabilities is None or "tools" in capabilities
            parts = [str(details.get(key)) for key in ("parameter_size", "quantization_level") if details.get(key)]
            if not tools:
                parts.append("sem ferramentas")
            if capabilities and "vision" in capabilities:
                parts.append("vê imagens")
            models.append(ModelInfo(
                id=name, label=name, description=" · ".join(parts), efforts=efforts,
                default_effort=("on" if default else "off") if isinstance(default, bool) else str(default or ""),
                vision=bool(capabilities and "vision" in capabilities), tools=tools,
            ))
        if models and not any(m.is_default for m in models):
            preferred = next((m for m in models if m.tools), models[0])
            preferred.is_default = True
        return models

    def _payload(self, model, messages, tools):
        out = []
        for message in messages:
            role = message["role"]
            if role == "tool":
                out.append({"role": "tool", "tool_name": message.get("name"), "content": message.get("content") or ""})
                continue
            entry = {"role": role, "content": message.get("content") or ""}
            if message.get("images"):
                entry["images"] = message["images"]
            if message.get("tool_calls"):
                entry["tool_calls"] = [{"function": {"name": c["name"], "arguments": c.get("arguments") or {}}}
                                       for c in message["tool_calls"]]
            out.append(entry)
        payload: dict = {"model": model.id, "messages": out, "stream": True, "options": {"num_ctx": self._context}}
        if tools:
            payload["tools"] = [{"type": "function", "function": spec} for spec in tools]
        if self.effort and self.effort in model.efforts:
            payload["think"] = {"on": True, "off": False}.get(self.effort, self.effort)
        return f"{self.base_url()}/api/chat", payload

    def _read_chunk(self, line: str, state: dict) -> None:
        line = line.strip()
        if not line:
            return
        try:
            chunk = json.loads(line)
        except ValueError:
            return
        if chunk.get("error"):
            raise LocalError(str(chunk["error"]))
        message = chunk.get("message") or {}
        state["content"] += message.get("content") or ""
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            arguments = function.get("arguments")
            entry = {"id": str(call.get("id") or f"call_{len(state['calls'])}"), "name": str(function.get("name") or "")}
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments or "{}")
                except ValueError:
                    entry["error"] = "Os argumentos da chamada não são um JSON válido. Tente de novo."
                    arguments = {}
            entry["arguments"] = arguments if isinstance(arguments, dict) else {}
            state["calls"].append(entry)
        if chunk.get("done"):
            state["prompt_tokens"] = int(chunk.get("prompt_eval_count") or 0) + int(chunk.get("eval_count") or 0)


# ------------------------------------------------------------- LM Studio ----
class LMStudioBackend(LocalBackend):
    """LM Studio, pela API compatível com a da OpenAI (serve para outros servidores do mesmo tipo)."""

    id = "lmstudio"
    label = "LM Studio"
    product = "LM Studio"

    def base_url(self) -> str:
        host = (self.settings.lmstudio_host or "127.0.0.1:1234").strip().rstrip("/")
        return host if "://" in host else f"http://{host}"

    @classmethod
    def status(cls, settings: Settings) -> ProviderStatus:
        url = cls(settings, Host()).base_url()
        if reachable(f"{url}/v1/models"):
            return ProviderStatus(cls.id, cls.label, True)
        installed = shutil.which("lms") or os.path.isdir(os.path.join(os.path.expanduser("~"), ".lmstudio"))
        if installed:
            return ProviderStatus(cls.id, cls.label, False,
                                  "O servidor local está desligado. No LM Studio, ligue em Developer > Start server.")
        return ProviderStatus(cls.id, cls.label, False, "Instale o LM Studio (lmstudio.ai) e ligue o servidor local.")

    def _list_models(self) -> list[ModelInfo]:
        url = self.base_url()
        try:  # a API própria do LM Studio diz o tipo, o contexto e se o modelo usa ferramentas
            items = _json_request(f"{url}/api/v0/models").get("data") or []
        except LocalError:
            items = _json_request(f"{url}/v1/models").get("data") or []
        models = []
        for item in items:
            name = str(item.get("id") or "")
            kind = str(item.get("type") or "llm")
            if not name or kind.startswith("embedding"):
                continue
            capabilities = item.get("capabilities")
            tools = capabilities is None or "tool_use" in capabilities
            parts = [str(item.get(key)) for key in ("quantization",) if item.get(key)]
            if item.get("state") == "loaded":
                parts.append("carregado")
            if not tools:
                parts.append("sem ferramentas")
            if kind == "vlm":
                parts.append("vê imagens")
            model = ModelInfo(id=name, label=name, description=" · ".join(parts), vision=kind == "vlm", tools=tools,
                              is_default=item.get("state") == "loaded")
            models.append(model)
            limit = item.get("loaded_context_length") or item.get("max_context_length")
            if model.is_default and limit:
                self._context = max(2048, min(int(limit), int(self.settings.local_context_tokens)))
        seen = False
        for model in models:  # só um padrão: o primeiro carregado
            model.is_default, seen = model.is_default and not seen, seen or model.is_default
        if models and not seen:
            next((m for m in models if m.tools), models[0]).is_default = True
        return models

    def _payload(self, model, messages, tools):
        out = []
        for message in messages:
            role = message["role"]
            if role == "tool":
                out.append({"role": "tool", "tool_call_id": message.get("id"), "content": message.get("content") or ""})
                continue
            content = message.get("content") or ""
            entry: dict = {"role": role, "content": content}
            if message.get("images"):
                parts = [{"type": "text", "text": content}]
                for data in message["images"]:
                    kind = "image/png" if data.startswith("iVBOR") else "image/jpeg"
                    parts.append({"type": "image_url", "image_url": {"url": f"data:{kind};base64,{data}"}})
                entry["content"] = parts
            if message.get("tool_calls"):
                entry["tool_calls"] = [
                    {"id": c["id"], "type": "function",
                     "function": {"name": c["name"], "arguments": json.dumps(c.get("arguments") or {}, ensure_ascii=False)}}
                    for c in message["tool_calls"]]
            out.append(entry)
        payload: dict = {"model": model.id, "messages": out, "stream": True, "stream_options": {"include_usage": True}}
        if tools:
            payload["tools"] = [{"type": "function", "function": spec} for spec in tools]
        if self.effort and self.effort in model.efforts:
            payload["reasoning_effort"] = self.effort
        return f"{self.base_url()}/v1/chat/completions", payload

    def _read_chunk(self, line: str, state: dict) -> None:
        line = line.strip()
        if not line.startswith("data:"):
            if line.startswith("{") and '"error"' in line:
                try:
                    error = json.loads(line).get("error")
                except ValueError:
                    error = None
                if error:
                    raise LocalError(str(error.get("message") if isinstance(error, dict) else error))
            return
        data = line[5:].strip()
        if not data or data == "[DONE]":
            self._finish_calls(state)
            return
        try:
            chunk = json.loads(data)
        except ValueError:
            return
        if chunk.get("error"):
            error = chunk["error"]
            raise LocalError(str(error.get("message") if isinstance(error, dict) else error))
        usage = chunk.get("usage") or {}
        if usage:
            state["prompt_tokens"] = int(usage.get("total_tokens") or usage.get("prompt_tokens") or 0)
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            state["content"] += delta.get("content") or ""
            for call in delta.get("tool_calls") or []:
                parts = state.setdefault("parts", {})
                slot = parts.setdefault(int(call.get("index") or 0), {"id": "", "name": "", "arguments": ""})
                function = call.get("function") or {}
                slot["id"] = call.get("id") or slot["id"]
                slot["name"] += function.get("name") or ""
                slot["arguments"] += function.get("arguments") or ""
            if choice.get("finish_reason"):
                self._finish_calls(state)

    @staticmethod
    def _finish_calls(state: dict) -> None:
        """Fecha as chamadas de ferramenta, que chegam aos pedaços."""
        parts = state.pop("parts", None) or {}
        for index in sorted(parts):
            slot = parts[index]
            entry: dict = {"id": slot["id"] or f"call_{len(state['calls'])}", "name": slot["name"]}
            try:
                arguments = json.loads(slot["arguments"] or "{}")
            except ValueError:
                arguments = {}
                entry["error"] = "Os argumentos da chamada não são um JSON válido. Tente de novo."
            entry["arguments"] = arguments if isinstance(arguments, dict) else {}
            state["calls"].append(entry)
