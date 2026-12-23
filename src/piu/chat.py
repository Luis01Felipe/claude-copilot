"""Chat do mascote: uma conversa própria com a IA escolhida pelo usuário.

O ``ChatSession`` é a ponte entre a interface (Qt) e o provedor de IA em uso: Claude, pelo
Claude Code; Codex, pelo Codex CLI; ou um modelo local, pelo Ollama ou pelo LM Studio. Todos
recebem as ferramentas deste projeto (tela, mouse, teclado, janelas, voz, gestos), o terminal
e os arquivos. Ler é livre; o que altera o computador pede aprovação do usuário antes de rodar.

Os modelos e os níveis de inteligência mostrados vêm do próprio provedor, que responde com o
que a conta ou a máquina tem: nada é fixo no código.
"""

from __future__ import annotations

import asyncio
import datetime
import re
import sys
import threading

from PySide6.QtCore import QObject, Signal

from . import providers
from .config import Settings, save_settings
from .providers import Catalog, ModelInfo, ProviderStatus, SkillInfo
from .providers.base import (  # noqa: F401 - reexportados: o resto do projeto e os testes importam daqui
    AUTO_ALLOW, EFFORT_LABELS, LOGIN_NEEDED, PREFIX, STEP_LIMIT, SYSTEM_PROMPT, describe, risky, with_context,
)
from .providers.claude import BUILTIN_AUTO, BUILTIN_TOOLS  # noqa: F401


UNAVAILABLE_DAYS = 7  # um modelo recusado volta a aparecer depois disso: o plano pode ter mudado
_UNAVAILABLE = re.compile(r"model_not_found|issue with the selected model|may not have access to it|"
                          r"model not found|not available (?:on|for|in) your (?:plan|account|organization)", re.I)


def model_unavailable(detail: str) -> bool:
    """O erro do turno diz que a conta não pode usar o modelo escolhido?"""
    return bool(_UNAVAILABLE.search(detail or ""))


class ChatSession(QObject):
    assistant_delta = Signal(str)  # pedaço da resposta, enquanto ela é escrita
    assistant_text = Signal(str)  # bloco de texto completo
    tool_used = Signal(str)
    permission_requested = Signal(int, str, str)  # id, ferramenta, resumo
    permission_closed = Signal(int)
    question_requested = Signal(int, object)  # id, perguntas com opções que a IA fez ao usuário
    question_closed = Signal(int)
    turn_finished = Signal(bool, str)  # houve erro?, detalhe
    busy_changed = Signal(bool)
    session_changed = Signal(str)  # id da conversa no provedor, para reabrir depois com a memória
    catalog_changed = Signal()  # mudaram os provedores, os modelos, as skills ou a escolha atual
    notice = Signal(str)  # aviso para mostrar na conversa

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.settings = settings
        self.provider = settings.chat_provider if settings.chat_provider in providers.ORDER else "claude"
        self._models: dict[str, str] = dict(settings.chat_models)
        self._efforts: dict[str, str] = dict(settings.chat_efforts)
        if settings.mascot_model and "claude" not in self._models:
            self._models["claude"] = settings.mascot_model  # configuração antiga
        self._catalogs: dict[str, Catalog] = {}
        # "provedor:plano|modelo" -> dia em que a conta recusou o modelo (AAAA-MM-DD)
        self._unavailable: dict[str, str] = {str(key): str(day) for key, day
                                             in dict(settings.chat_unavailable_models or {}).items()}
        self._statuses: list[ProviderStatus] = [
            ProviderStatus(name, providers.LABELS[name], name == self.provider) for name in providers.ORDER]
        self._always: set[str] = set()
        self._pending: dict[int, tuple[asyncio.Future, str, dict | None, bool]] = {}
        self._asking: dict[int, asyncio.Future] = {}  # perguntas com opções à espera do usuário
        self._spontaneous = False  # a resposta em curso foi a IA que começou (comando em segundo plano)
        self._seq = 0
        self._busy = False
        self._stopped = False  # o usuário mandou parar a resposta em curso
        self.auto = bool(settings.chat_auto)  # modo automático: age sem pedir aprovação a cada passo
        self._backend = providers.create(self.provider, settings, self)
        self._backend.model, self._backend.effort, self._backend.auto = self.model, self.effort, self.auto
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="mascot-chat", daemon=True)
        self._thread.start()

    # -------------------------------------------------- chamadas da interface
    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def label(self) -> str:
        """Nome do provedor em uso: Claude, Codex, Ollama ou LM Studio."""
        return providers.LABELS[self.provider]

    @property
    def model(self) -> str:
        """Modelo escolhido para o provedor em uso. Vazio = o padrão dele."""
        return self._models.get(self.provider, "")

    @property
    def effort(self) -> str:
        """Nível de inteligência escolhido. Vazio = o padrão do modelo."""
        return self._efforts.get(self.provider, "")

    def provider_list(self) -> list[ProviderStatus]:
        """Os provedores, com o que esta máquina tem disponível agora."""
        return list(self._statuses)

    def catalog(self) -> Catalog:
        """Modelos e skills do provedor em uso. Vazio até a primeira consulta terminar."""
        return self._catalogs.get(self.provider) or Catalog()

    def current_model(self) -> ModelInfo | None:
        catalog = self.catalog()
        return catalog.model(self.model) or catalog.default()

    def efforts(self) -> list[str]:
        """Níveis de inteligência que o modelo atual aceita, do menor ao maior."""
        model = self.current_model()
        return list(model.efforts) if model else []

    def skills(self) -> list[SkillInfo]:
        return list(self.catalog().skills)

    def quick_profile(self) -> tuple[str, str] | None:
        """Modelo e inteligência das falas curtas do modo conversa, ou None se aqui não há o que trocar.

        Só o Claude troca de modelo no meio da conversa sem reabrir a conexão. O modelo vem de
        ``talk_model`` e precisa estar no catálogo da conta; se o usuário já escolheu esse modelo, a
        escolha dele (com a inteligência dele) é a que vale.
        """
        wanted = (self.settings.talk_model or "").strip()
        if self.provider != "claude" or not wanted:
            return None
        model = self.catalog().model(wanted)
        current = self.current_model()
        if model is None or (current is not None and current.id == model.id):
            return None
        effort = (self.settings.talk_effort or "").strip()
        return model.id, effort if effort in model.efforts else ""

    def send(self, text: str, images: list[bytes] | None = None, context: str = "", quick: bool = False) -> None:
        """Envia a mensagem. ``images`` são PNGs ou JPEGs que acompanham o texto.

        ``context`` é o bloco que o mascote acrescenta para a IA se situar (monitor, janela em uso,
        modo de permissões). Não aparece na conversa. ``quick``: é uma fala curta do modo conversa, que
        pode ir para o modelo rápido (``quick_profile``) em vez do escolhido.
        """
        profile = self.quick_profile() if quick else None
        asyncio.run_coroutine_threadsafe(self._turn(with_context(text, context), images or [], profile), self._loop)

    def interrupt(self) -> None:
        asyncio.run_coroutine_threadsafe(self._interrupt(), self._loop)

    def resolve(self, request_id: int, allow: bool, always: bool = False) -> None:
        self._loop.call_soon_threadsafe(self._resolve, request_id, allow, always)

    def answer(self, request_id: int, answers: dict | None) -> None:
        """Entrega a resposta do usuário a uma pergunta da IA. ``None`` = ele não quis responder."""
        self._loop.call_soon_threadsafe(self._answer, request_id, answers)

    def reset(self, resume: str | None = None, provider: str | None = None) -> None:
        """Começa uma conversa nova ou, com ``resume``, retoma uma guardada com a memória dela.

        ``provider`` é quem guardou a conversa: a memória só existe nele, então o chat volta para ele.
        """
        if provider and provider != self.provider and provider in providers.ORDER:
            self._switch(provider)
        asyncio.run_coroutine_threadsafe(self._reset(resume), self._loop)

    def set_provider(self, provider: str) -> bool:
        """Troca a IA do chat. A conversa em andamento não passa de uma para outra."""
        if self._busy or provider == self.provider or provider not in providers.ORDER:
            return False
        self._switch(provider)
        asyncio.run_coroutine_threadsafe(self._reset(None), self._loop)
        self.refresh()
        return True

    def set_model(self, model: str) -> None:
        self._models[self.provider] = model
        valid = self.efforts()
        if self.effort and valid and self.effort not in valid:
            self._efforts[self.provider] = ""
        self._apply()

    def set_effort(self, effort: str) -> None:
        self._efforts[self.provider] = effort
        self._apply()

    def set_auto(self, auto: bool) -> None:
        """Liga ou desliga o modo automático. Vale na hora, inclusive no meio de uma resposta."""
        auto = bool(auto)
        if auto == self.auto:
            return
        self.auto = self.settings.chat_auto = auto
        try:
            save_settings({"chat_auto": auto})
        except (OSError, ValueError) as exc:
            print(f"[mascote] não gravei o modo de permissões: {exc}", file=sys.stderr)
        self.catalog_changed.emit()
        asyncio.run_coroutine_threadsafe(self._set_auto(self._backend, auto), self._loop)

    def refresh(self) -> None:
        """Consulta de novo os provedores disponíveis e os modelos e skills do atual."""
        asyncio.run_coroutine_threadsafe(self._refresh(), self._loop)

    def reload(self) -> None:
        """Reabre a conexão com o provedor (mudou uma opção, como as skills), mantendo a conversa."""
        asyncio.run_coroutine_threadsafe(self._reload(), self._loop)

    def warm_up(self) -> None:
        """Deixa o provedor conectado e o catálogo carregado antes da primeira mensagem."""
        self.refresh()

    def close(self) -> None:
        try:
            asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop).result(timeout=8)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)

    # ------------------------------------------------------------- escolhas
    def _switch(self, provider: str) -> None:
        old = self._backend
        self.provider = provider
        self._backend = providers.create(provider, self.settings, self)
        self._backend.model, self._backend.effort, self._backend.auto = self.model, self.effort, self.auto
        asyncio.run_coroutine_threadsafe(self._dispose(old), self._loop)
        self._persist()
        self.catalog_changed.emit()

    def _apply(self) -> None:
        self._persist()
        self.catalog_changed.emit()
        asyncio.run_coroutine_threadsafe(self._apply_async(self._backend, self.model, self.effort), self._loop)

    def _persist(self) -> None:
        self.settings.chat_provider = self.provider
        self.settings.chat_models, self.settings.chat_efforts = dict(self._models), dict(self._efforts)
        try:
            save_settings({"chat_provider": self.provider, "chat_models": dict(self._models),
                           "chat_efforts": dict(self._efforts)})
        except (OSError, ValueError) as exc:
            print(f"[mascote] não gravei a escolha do modelo: {exc}", file=sys.stderr)

    # -------------------------------------------- chamado pelos provedores
    def delta(self, text: str) -> None:
        self.assistant_delta.emit(text)

    def text(self, text: str) -> None:
        self.assistant_text.emit(text)

    def tool(self, summary: str) -> None:
        summary = " ".join(summary.split())  # uma sequência vem com um passo por linha
        self.tool_used.emit(summary if len(summary) <= 240 else summary[:239] + "…")

    def note(self, text: str) -> None:
        self.notice.emit(text)

    def session(self, session_id: str) -> None:
        self.session_changed.emit(session_id)

    async def approve(self, tool: str, summary: str, args: dict | None = None, must_ask: bool = False) -> bool:
        if tool in self._always:
            return True
        if self.auto and not must_ask and not risky(tool, args):
            return True  # modo automático: só o que é difícil de desfazer chega ao usuário
        return await self._permission(tool, summary, args, must_ask)

    PATIENCE = 180  # segundos que um pedido espera o usuário

    async def _permission(self, tool: str, summary: str, args: dict | None, must_ask: bool) -> bool:
        self._seq += 1
        request_id = self._seq
        future = self._loop.create_future()
        self._pending[request_id] = (future, tool, args, must_ask)
        self.permission_requested.emit(request_id, tool.removeprefix(PREFIX), summary)
        try:
            return bool(await asyncio.wait_for(future, timeout=self.PATIENCE))
        except asyncio.TimeoutError:
            self._pending.pop(request_id, None)
            self.permission_closed.emit(request_id)
            return False

    async def ask(self, questions: list[dict]) -> dict[str, str] | None:
        if not questions:
            return None
        self._seq += 1
        request_id = self._seq
        future = self._loop.create_future()
        self._asking[request_id] = future
        self.question_requested.emit(request_id, questions)
        try:
            return await asyncio.wait_for(future, timeout=600)
        except asyncio.TimeoutError:
            return None
        finally:
            self._asking.pop(request_id, None)
            self.question_closed.emit(request_id)

    def background(self, running: bool, error: bool = False, detail: str = "") -> None:
        if running:
            if self._busy:  # já há uma resposta em curso: os textos entram nela
                return
            self._spontaneous = True
            self._busy = True
            self.busy_changed.emit(True)
        elif self._spontaneous:
            self._spontaneous = False
            self._settle()
            self._busy = False
            self.busy_changed.emit(False)
            self.turn_finished.emit(error, detail)

    def _settle(self) -> None:
        """Fecha o que ficou esperando o usuário: aprovações e perguntas sem resposta."""
        for request_id in list(self._pending):
            self._resolve(request_id, False, False)
        for request_id in list(self._asking):
            self._answer(request_id, None)

    def _answer(self, request_id: int, answers: dict | None) -> None:
        future = self._asking.get(request_id)
        if future is not None and not future.done():
            future.set_result(answers or None)

    # ----------------------------------------------------------- assíncrono
    async def _refresh(self) -> None:
        backend, provider = self._backend, self.provider
        self._statuses = await asyncio.to_thread(providers.statuses, self.settings)
        status = next((s for s in self._statuses if s.id == provider), None)
        if status is not None and not status.available:
            self._catalogs.pop(provider, None)
            self.catalog_changed.emit()
            return
        if self._busy:  # no meio de uma resposta: a lista de modelos espera
            self.catalog_changed.emit()
            return
        try:
            catalog = await backend.catalog()
        except Exception as exc:
            print(f"[mascote] não li os modelos de {provider}: {exc}", file=sys.stderr)
            self.catalog_changed.emit()
            return
        self._catalogs[provider] = self._without_unavailable(provider, catalog)
        if backend is self._backend:
            self._validate(self._catalogs[provider])
        self.catalog_changed.emit()

    async def _reload(self) -> None:
        if self._busy:
            return
        backend = self._backend
        session = backend.session_id
        try:
            await backend.close()
        except Exception as exc:
            print(f"[mascote] ao reabrir o provedor: {exc}", file=sys.stderr)
        backend.resume = session
        await self._refresh()

    # ------------------------------------------------ modelos sem acesso
    def _account_key(self, provider: str, catalog: Catalog | None = None) -> str:
        catalog = catalog if catalog is not None else self._catalogs.get(provider) or Catalog()
        return f"{provider}:{catalog.account}"

    def _without_unavailable(self, provider: str, catalog: Catalog) -> Catalog:
        """O catálogo sem os modelos que esta conta já recusou nos últimos dias. O padrão nunca sai."""
        prefix = self._account_key(provider, catalog) + "|"
        today = datetime.date.today()
        fresh = set()
        for key, day in self._unavailable.items():
            if not key.startswith(prefix):
                continue
            try:
                if (today - datetime.date.fromisoformat(day)).days < UNAVAILABLE_DAYS:
                    fresh.add(key[len(prefix):])
            except ValueError:
                continue
        if not fresh:
            return catalog
        models = [model for model in catalog.models if model.is_default or model.id not in fresh]
        return Catalog(models, catalog.skills, catalog.account)

    def _model_refused(self, detail: str) -> None:
        """A IA disse que a conta não tem o modelo escolhido: volta ao padrão e tira ele da lista."""
        model = self.current_model()
        if model is None or model.is_default or not self.model:
            return
        self._unavailable[f"{self._account_key(self.provider)}|{model.id}"] = datetime.date.today().isoformat()
        self.settings.chat_unavailable_models = dict(self._unavailable)
        try:
            save_settings({"chat_unavailable_models": self.settings.chat_unavailable_models})
        except (OSError, ValueError) as exc:
            print(f"[mascote] não gravei o modelo sem acesso: {exc}", file=sys.stderr)
        catalog = self._catalogs.get(self.provider)
        if catalog is not None:
            self._catalogs[self.provider] = self._without_unavailable(self.provider, catalog)
        self._models[self.provider] = ""
        self._persist()
        self._backend.model = ""
        default = self.catalog().default()
        back = f" ({default.short or default.label})" if default is not None and (default.short or default.label) else ""
        self.notice.emit(f"A sua conta não tem acesso ao {model.label}. Voltei para o modelo padrão{back} "
                         "e tirei ele da lista. Envie de novo.")
        asyncio.run_coroutine_threadsafe(self._apply_async(self._backend, self.model, self.effort), self._loop)
        self.catalog_changed.emit()

    def _validate(self, catalog: Catalog) -> None:
        """Descarta um modelo ou nível guardado que esta conta ou esta máquina não tem mais."""
        changed = False
        if self.model and catalog.models and catalog.model(self.model) is None:
            self.notice.emit(f"O modelo {self.model} não está disponível nesta conta. Voltei para o padrão.")
            self._models[self.provider] = ""
            changed = True
        model = catalog.model(self.model) or catalog.default()
        if self.effort and model is not None and self.effort not in model.efforts:
            self._efforts[self.provider] = ""
            changed = True
        if changed:
            self._persist()
            self._backend.model, self._backend.effort = self.model, self.effort

    async def _set_auto(self, backend, auto: bool) -> None:
        if auto:  # quem estava esperando uma resposta e não é arriscado segue sozinho
            for request_id, (_future, tool, args, must_ask) in list(self._pending.items()):
                if not must_ask and not risky(tool, args):
                    self._resolve(request_id, True, False)
        try:
            await backend.set_auto(auto)
        except Exception as exc:
            print(f"[mascote] troca do modo de permissões: {exc}", file=sys.stderr)
            backend.auto = auto

    async def _apply_async(self, backend, model: str, effort: str) -> None:
        if self._busy:  # vale a partir da próxima mensagem
            backend.model, backend.effort = model, effort
            return
        try:
            await backend.apply(model, effort)
        except Exception as exc:
            print(f"[mascote] troca de modelo: {exc}", file=sys.stderr)
            backend.model, backend.effort = model, effort

    async def _turn(self, text: str, images: list[bytes], quick: tuple[str, str] | None = None) -> None:
        if self._busy:
            return
        self._busy, self._stopped = True, False
        self.busy_changed.emit(True)
        backend = self._backend
        backend.quick = quick
        error, detail = False, ""
        try:
            error, detail = await backend.turn(text, images)
        except Exception as exc:
            error, detail = True, self._friendly(exc)
        finally:
            if self._stopped and detail not in (STEP_LIMIT, LOGIN_NEEDED):
                # O Claude Code devolve a resposta interrompida como erro. Parar foi um pedido, não uma falha.
                error, detail = False, ""
            self._settle()
            self._spontaneous = False
            self._busy = False
            if error and model_unavailable(detail):
                self._model_refused(detail)
            self.busy_changed.emit(False)
            self.turn_finished.emit(error, detail)

    def _friendly(self, exc: BaseException) -> str:
        if self.provider == "claude":
            from .providers.claude import friendly

            return friendly(exc)
        return (str(exc).strip() or type(exc).__name__)[:300]

    async def _interrupt(self) -> None:
        self._settle()
        if self._busy:
            self._stopped = True
            try:
                await self._backend.interrupt()
            except Exception:
                pass

    async def _reset(self, resume: str | None = None) -> None:
        self._always.clear()
        try:
            await self._backend.reset(resume)
        except Exception as exc:
            print(f"[mascote] ao reiniciar a conversa: {exc}", file=sys.stderr)

    @staticmethod
    async def _dispose(backend) -> None:
        try:
            await backend.interrupt()
            await backend.close()
        except Exception as exc:
            print(f"[mascote] ao fechar o provedor: {exc}", file=sys.stderr)

    async def _shutdown(self) -> None:
        await self._dispose(self._backend)

    def _resolve(self, request_id: int, allow: bool, always: bool) -> None:
        entry = self._pending.pop(request_id, None)
        if entry is None:
            return
        future, tool = entry[0], entry[1]
        if allow and always:
            self._always.add(tool)
        if not future.done():
            future.set_result(allow)
        self.permission_closed.emit(request_id)
