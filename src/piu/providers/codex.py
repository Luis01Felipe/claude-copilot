"""Codex, pelo ``codex app-server`` (JSON-RPC por stdio). Usa o login do Codex CLI da máquina.

Os modelos e os níveis de raciocínio vêm do próprio Codex (``model/list``), que responde com o
que a conta pode usar. Skills, MCPs, compactação e subagentes ficam por conta dele; este módulo
entrega o servidor MCP deste projeto e repassa os pedidos de aprovação ao usuário.

Protocolo: https://github.com/openai/codex/blob/main/codex-rs/app-server/README.md
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import time

from ..config import Settings
from .base import (
    NO_MEMORY, SERVER_NAME, Backend, Catalog, Host, ModelInfo, ProviderStatus, SkillInfo, describe,
    free, gesture_server, risky, system_prompt,
)

REQUEST_TIMEOUT = 60.0
LOGIN_HINT = "O Codex não está logado. Rode `codex login` num terminal."


class CodexError(RuntimeError):
    pass


def find_codex(settings: Settings) -> str | None:
    if settings.codex_path:
        path = os.path.expandvars(os.path.expanduser(settings.codex_path))
        return path if os.path.isfile(path) else None
    return shutil.which("codex")


class CodexBackend(Backend):
    id = "codex"
    label = "Codex"
    who = "o Codex"

    def __init__(self, settings: Settings, host: Host) -> None:
        super().__init__(settings, host)
        self._proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task | None = None
        self._errors: asyncio.Task | None = None
        self._next_id = 0
        self._waiting: dict[int, asyncio.Future] = {}
        self._thread: str | None = None
        self._turn: str | None = None
        self._done: asyncio.Future | None = None
        self._failure = ""
        self._items: dict[str, dict] = {}
        self._skills: dict[str, dict] = {}
        self._cwd = os.path.expanduser("~")

    @classmethod
    def status(cls, settings: Settings) -> ProviderStatus:
        if find_codex(settings):
            return ProviderStatus(cls.id, cls.label, True)
        return ProviderStatus(cls.id, cls.label, False,
                              "Instale o Codex CLI (npm i -g @openai/codex) e rode `codex login`.")

    # ------------------------------------------------------------ processo
    async def _start(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            return
        path = find_codex(self.settings)
        if path is None:
            raise CodexError("O Codex CLI não foi encontrado. Instale com `npm i -g @openai/codex`.")
        command = [path, "app-server"]
        if path.lower().endswith((".cmd", ".bat")):  # instalado pelo npm: o Windows só roda pelo cmd
            command = [os.environ.get("COMSPEC", "cmd.exe"), "/c", *command]
        self._proc = await asyncio.create_subprocess_exec(
            *command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self._cwd,
            limit=32 * 1024 * 1024, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._reader = asyncio.create_task(self._read())
        self._errors = asyncio.create_task(self._read_errors())
        from .. import __version__

        await self._request("initialize", {
            "clientInfo": {"name": "piu", "title": "Piu", "version": __version__},
        })
        self._notify("initialized", {})

    def _send(self, message: dict) -> None:
        if self._proc is None or self._proc.stdin is None or self._proc.returncode is not None:
            raise CodexError("O Codex não está rodando.")
        self._proc.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))

    def _notify(self, method: str, params: dict) -> None:
        self._send({"method": method, "params": params})

    async def _request(self, method: str, params: dict, timeout: float = REQUEST_TIMEOUT):
        self._next_id += 1
        request_id = self._next_id
        future = asyncio.get_running_loop().create_future()
        self._waiting[request_id] = future
        self._send({"id": request_id, "method": method, "params": params})
        try:
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            raise CodexError(f"O Codex não respondeu a {method}.") from None
        finally:
            self._waiting.pop(request_id, None)

    async def _read(self) -> None:
        proc = self._proc
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                try:
                    message = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if "method" in message and "id" in message:
                    asyncio.create_task(self._answer(message))
                elif "method" in message:
                    try:
                        self._on_notification(str(message["method"]), message.get("params") or {})
                    except Exception as exc:  # uma notificação inesperada não derruba a conversa
                        print(f"[codex] notificação {message['method']}: {exc}", file=sys.stderr)
                elif "id" in message:
                    future = self._waiting.get(message["id"])
                    if future is not None and not future.done():
                        if message.get("error"):
                            future.set_exception(CodexError(_message(message["error"])))
                        else:
                            future.set_result(message.get("result") or {})
        finally:
            gone = CodexError("O Codex fechou a conexão.")
            for future in list(self._waiting.values()):
                if not future.done():
                    future.set_exception(gone)
            if self._done is not None and not self._done.done():
                self._done.set_exception(gone)

    async def _read_errors(self) -> None:
        proc = self._proc
        while proc.stderr is not None:
            line = await proc.stderr.readline()
            if not line:
                break
            print(f"[codex] {line.decode('utf-8', 'replace').rstrip()}", file=sys.stderr)

    async def close(self) -> None:
        proc, self._proc = self._proc, None
        self._thread = self._turn = None
        for task in (self._reader, self._errors):
            if task is not None:
                task.cancel()
        self._reader = self._errors = None
        if proc is not None and proc.returncode is None:
            try:
                proc.stdin.close()
                await asyncio.wait_for(proc.wait(), 3)
            except (asyncio.TimeoutError, OSError):
                try:
                    proc.kill()
                except OSError:
                    pass

    async def reset(self, resume: str | None = None) -> None:
        # O processo do Codex continua aberto: só a conversa (thread) muda.
        await self.interrupt()
        self._thread = None
        self._items.clear()
        self.resume = self.session_id = resume

    # ------------------------------------------------------------- conversa
    def _thread_params(self) -> dict:
        s = self.settings
        params: dict = {
            "cwd": self._cwd,
            "approvalPolicy": s.codex_approval_policy or "untrusted",
            "developerInstructions": system_prompt(self.who, "PowerShell", task=self.task),
            "config": {"mcp_servers": {SERVER_NAME: gesture_server(self.task)}},
        }
        if s.codex_sandbox:
            params["sandbox"] = s.codex_sandbox
        if self.model:
            params["model"] = self.model
        return params

    async def connect(self) -> None:
        await self._start()
        if self._thread is not None:
            return
        if self.resume:
            wanted, self.resume = self.resume, None
            try:
                result = await self._request("thread/resume", {"threadId": wanted, **self._thread_params()})
                self._thread = str((result.get("thread") or {}).get("id") or wanted)
            except CodexError:
                self.host.tool(NO_MEMORY)
        if self._thread is None:
            result = await self._request("thread/start", self._thread_params())
            self._thread = str((result.get("thread") or {}).get("id") or "")
            if not self._thread:
                raise CodexError("O Codex não abriu a conversa.")
        if self._thread != self.session_id:
            self.session_id = self._thread
            self.host.session(self._thread)

    async def catalog(self) -> Catalog:
        await self._start()
        models = []
        cursor = None
        for _page in range(5):
            result = await self._request("model/list", {"limit": 100, **({"cursor": cursor} if cursor else {})})
            for item in result.get("data") or []:
                model = parse_model(item)
                if model is not None:
                    models.append(model)
            cursor = result.get("nextCursor")
            if not cursor:
                break
        skills = [SkillInfo("compact", "Resume a conversa até aqui para liberar contexto", "", "command")]
        self._skills = {}
        if self.settings.chat_skills:
            try:
                result = await self._request("skills/list", {"cwds": [self._cwd]})
            except CodexError:
                result = {}
            for group in result.get("data") or []:
                for item in group.get("skills") or []:
                    name = str(item.get("name") or "")
                    if name and item.get("enabled", True) and name not in self._skills:
                        self._skills[name] = item
                        description = item.get("shortDescription") or item.get("description") or ""
                        skills.append(SkillInfo(name, " ".join(str(description).split())[:300]))
        account = ""
        try:
            info = (await self._request("account/read", {"refreshToken": False})).get("account") or {}
            account = str(info.get("planType") or info.get("type") or "")
        except CodexError:
            pass
        return Catalog(models, skills, account)

    # ---------------------------------------------------------------- turno
    def _input(self, text: str, images: list[bytes]) -> list[dict]:
        items: list[dict] = []
        if images:
            folder = os.path.join(self.settings.log_dir, "chat")
            os.makedirs(folder, exist_ok=True)
            for index, data in enumerate(images):
                extension = "png" if data[:4] == b"\x89PNG" else "jpg"
                path = os.path.join(folder, f"codex-{int(time.time() * 1000)}-{index}.{extension}")
                with open(path, "wb") as fh:
                    fh.write(data)
                items.append({"type": "localImage", "path": path})
        stripped = text.strip()
        if stripped.startswith("/"):
            name, _, rest = stripped[1:].partition(" ")
            skill = self._skills.get(name)
            if skill is not None:  # no Codex, a skill é citada com $nome
                if skill.get("path"):
                    items.append({"type": "skill", "name": name, "path": str(skill["path"])})
                text = f"${name} {rest}".strip()
        items.append({"type": "text", "text": text})
        return items

    async def turn(self, text: str, images: list[bytes]) -> tuple[bool, str]:
        await self.connect()
        self._failure = ""
        self._done = asyncio.get_running_loop().create_future()
        compacting = text.strip().lower() == "/compact"
        if compacting:
            await self._request("thread/compact/start", {"threadId": self._thread})
        else:
            params: dict = {"threadId": self._thread, "input": self._input(text, images)}
            if self.model:
                params["model"] = self.model
            if self.effort:
                params["effort"] = self.effort
            result = await self._request("turn/start", params)
            self._turn = str((result.get("turn") or {}).get("id") or "") or self._turn
        try:
            # Uma resposta pode levar muito tempo; a compactação não: se o aviso não vier, segue.
            status, detail = await (asyncio.wait_for(self._done, 180) if compacting else self._done)
        except asyncio.TimeoutError:
            status, detail = "completed", ""
        finally:
            self._done = None
            self._turn = None
        if status == "failed":
            return True, detail or self._failure or "O Codex não concluiu a resposta."
        return False, ""

    async def interrupt(self) -> None:
        if self._thread and self._turn and self._proc is not None and self._proc.returncode is None:
            try:
                await self._request("turn/interrupt", {"threadId": self._thread, "turnId": self._turn}, timeout=10)
            except CodexError:
                pass

    # -------------------------------------------------------- notificações
    def _finish(self, status: str, detail: str = "") -> None:
        if self._done is not None and not self._done.done():
            self._done.set_result((status, detail))

    def _on_notification(self, method: str, params: dict) -> None:
        if method == "item/agentMessage/delta":
            self.host.delta(str(params.get("delta") or ""))
        elif method == "item/started":
            item = params.get("item") or {}
            if item.get("id"):
                self._items[str(item["id"])] = item
            summary = summarize(item)
            if summary:
                self.host.tool(summary)
        elif method == "item/completed":
            item = params.get("item") or {}
            if item.get("type") == "agentMessage" and str(item.get("text") or "").strip():
                self.host.text(str(item["text"]).strip())
            elif item.get("type") == "contextCompaction":
                self.host.tool("Contexto compactado: o começo da conversa virou um resumo")
                if self._turn is None:  # compactação pedida pelo usuário, fora de um turno
                    self._finish("completed")
        elif method == "thread/compacted":
            self.host.tool("Contexto compactado: o começo da conversa virou um resumo")
            if self._turn is None:
                self._finish("completed")
        elif method == "turn/started":
            self._turn = str((params.get("turn") or {}).get("id") or "") or self._turn
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            status = str(turn.get("status") or "completed")
            self._finish("failed" if status == "failed" else status, _message(turn.get("error")))
        elif method == "error":
            if not params.get("willRetry"):
                self._failure = _message(params.get("error"))

    # --------------------------------------------------- pedidos do Codex
    async def _answer(self, message: dict) -> None:
        method, params = str(message["method"]), message.get("params") or {}
        try:
            result = await self._decide(method, params)
        except Exception as exc:
            result = None
            print(f"[codex] pedido {method}: {exc}", file=sys.stderr)
        try:
            if result is None:
                self._send({"id": message["id"], "error": {"code": -32601, "message": f"Sem suporte a {method}"}})
            else:
                self._send({"id": message["id"], "result": result})
        except CodexError:
            pass

    async def _decide(self, method: str, params: dict) -> dict | None:
        item = self._items.get(str(params.get("itemId") or ""), {})
        if method == "item/commandExecution/requestApproval":
            command = params.get("command") or item.get("command") or ""
            if isinstance(command, list):
                command = " ".join(map(str, command))
            ok = await self.host.approve("PowerShell", describe("PowerShell", {"command": command}),
                                         {"command": command})
            return {"decision": "accept" if ok else "decline"}
        if method == "item/fileChange/requestApproval":
            ok = await self.host.approve("Edit", summarize(item) or "Editar arquivos")
            return {"decision": "accept" if ok else "decline"}
        if method == "mcpServer/elicitation/request":
            server = str(params.get("serverName") or "MCP")
            text = " ".join(str(params.get("message") or f"Usar uma ferramenta de {server}").split())
            # O pedido não diz qual ferramenta é: ela vem da chamada em andamento. Sem saber qual é,
            # ou se ela for difícil de desfazer, quem confirma é o usuário, mesmo no modo automático.
            call = item if item.get("type") == "mcpToolCall" else next(
                (entry for entry in reversed(list(self._items.values()))
                 if entry.get("type") == "mcpToolCall" and entry.get("server") == server), None)
            arguments = call.get("arguments") if call else None
            if call and free(f"mcp__{server}__{call.get('tool')}", arguments if isinstance(arguments, dict) else None):
                return {"action": "accept", "content": {}}
            unsure = call is None or risky(f"mcp__{server}__{call.get('tool')}",
                                           arguments if isinstance(arguments, dict) else None)
            ok = await self.host.approve(f"mcp__{server}", text[:200], must_ask=unsure)
            return {"action": "accept", "content": {}} if ok else {"action": "decline"}
        if method in ("execCommandApproval", "applyPatchApproval"):  # protocolo antigo
            command = params.get("command") or []
            summary = (describe("PowerShell", {"command": " ".join(map(str, command))})
                       if method == "execCommandApproval" else "Editar arquivos")
            ok = await self.host.approve("PowerShell" if method == "execCommandApproval" else "Edit", summary,
                                         {"command": " ".join(map(str, command))}
                                         if method == "execCommandApproval" else None)
            return {"decision": "approved" if ok else "denied"}
        return None


def _message(error) -> str:
    if isinstance(error, dict):
        text = str(error.get("message") or "")
        if "401" in text or "unauthorized" in text.lower() or "not logged in" in text.lower():
            return LOGIN_HINT
        return text[:300]
    return str(error or "")[:300]


def parse_model(item: dict) -> ModelInfo | None:
    """Um modelo de ``model/list``: id, nome e os níveis de raciocínio que ele aceita."""
    model_id = str(item.get("model") or item.get("id") or "")
    if not model_id or item.get("hidden"):
        return None
    efforts = []
    for option in item.get("supportedReasoningEfforts") or []:
        value = option.get("reasoningEffort") if isinstance(option, dict) else option
        if value and str(value) not in efforts:
            efforts.append(str(value))
    return ModelInfo(
        id=model_id, label=str(item.get("displayName") or model_id), description=str(item.get("description") or ""),
        efforts=efforts, default_effort=str(item.get("defaultReasoningEffort") or ""),
        is_default=bool(item.get("isDefault")),
    )


def summarize(item: dict) -> str:
    """Resumo, em português, de um item do Codex que o usuário deve ver na lista de ações."""
    kind = item.get("type")
    if kind == "commandExecution":
        command = item.get("command") or ""
        if isinstance(command, list):
            command = " ".join(map(str, command))
        return describe("PowerShell", {"command": command})
    if kind == "fileChange":
        paths = [str(change.get("path") or "") for change in item.get("changes") or [] if isinstance(change, dict)]
        names = ", ".join(os.path.basename(p) for p in paths[:4]) + ("…" if len(paths) > 4 else "")
        return f"Editar arquivos: {names}" if names else "Editar arquivos"
    if kind == "mcpToolCall":
        arguments = item.get("arguments")
        return describe(f"mcp__{item.get('server')}__{item.get('tool')}", arguments if isinstance(arguments, dict) else {})
    if kind == "webSearch":
        return describe("WebSearch", {"query": item.get("query") or ""})
    if kind == "collabAgentToolCall":
        return "Delegar a um subagente"
    if kind == "imageView":
        return f"Ver a imagem {os.path.basename(str(item.get('path') or ''))}"
    return ""
