"""Quem roda as tarefas do Piu (``tasks``): o mascote, uma por vez, numa conversa separada da do usuário.

A conversa da tarefa não vê nem toca o mouse do usuário, e cada ação que envia algo pede o sim dele, a menos que ele
tenha deixado aquela tarefa concluir sozinha. Vigiar os programas acontece numa thread à parte, sem chamar a IA.
"""

from __future__ import annotations

import sys
import threading
import time
from collections import deque
from dataclasses import replace
from datetime import datetime
from typing import Callable

from PySide6.QtCore import QObject, QTimer, Signal

from . import control, errors, notices, steps, system, tasks, uia
from .chat import PREFIX, ChatSession, risky
from .config import Settings
from .providers.base import LOGIN_NEEDED, STEP_LIMIT

FREE = {"speak", "wait", "wait_for", "tasks_list"}  # não enviam nem gravam nada
HELPERS = {"Agent", "Task", "Skill", "ToolSearch", "TaskStop", "Monitor", "TodoWrite"}  # o que eles fizerem é aprovado à parte


class TaskSession(ChatSession):
    """A conversa de uma execução. ``act``: esta tarefa pode concluir sem perguntar."""

    FIRST = 1_000_000  # os pedidos dela têm números próprios, para o mascote saber de que conversa vêm
    PATIENCE = 600  # quanto espera o sim do usuário

    def __init__(self, settings: Settings, act: bool = False) -> None:
        super().__init__(replace(settings, chat_auto=False))
        self.act = act
        self._typed: list[str] = []  # o que a IA escreveu desde a última pergunta, com o nome de cada campo
        self._seq = self.FIRST
        self._backend.task = True

    def _persist(self) -> None:
        """O modelo escolhido é o do chat do usuário: a tarefa não muda as escolhas dele."""

    async def approve(self, tool: str, summary: str, args: dict | None = None, must_ask: bool = False) -> bool:
        name = tool.removeprefix(PREFIX)
        if name == "run_steps":
            typed = [f"{step.into}: {step.text}" if step.into else step.text
                     for step in steps.parse((args or {}).get("steps")) if step.do == "type" and step.text]
            self._typed = [*self._typed, *typed][-12:]
            if self._typed and (len(self._typed) > len(typed) or max(map(len, typed)) > 60):
                summary += "\n\nO que está escrito:\n" + "\n".join(self._typed)  # inteiro: quem aprova não vê um pedaço
        if not must_ask and not risky(tool, args) and (self.act or name in HELPERS | FREE or not tasks.needs_yes(name, args)):
            return True
        allowed = await self._permission(tool, summary, args, must_ask)  # um sim vale para esta ação, e só uma vez
        if allowed:
            self._typed = []
        return allowed

    async def ask(self, questions: list[dict]) -> dict[str, str] | None:
        return None  # ninguém está olhando: a IA segue pela opção segura, ou para e conta


def _titles() -> list[str]:
    """Os títulos das janelas e das abas abertas. O navegador minimizado não mostra as abas dele."""
    found = []
    for window in system.list_windows():
        found.append(window["title"])
        if window["process"].lower() in control.BROWSERS and not window["minimized"]:
            try:
                found += [tab.name for tab in uia.elements(window["hwnd"], {50019}, visible_only=False, timeout=3) if tab.name]
            except uia.UiaError:
                continue
    return found


def _text(app: str) -> str | None:
    """O texto da janela em que ``app`` está à mostra. Uma aba atrás das outras não entrega o texto dela."""
    for window in system.list_windows():
        if not window["minimized"] and tasks.mentions(f"{window['title']} {window['process']}", app):
            try:
                return control.Control._page_text(window["hwnd"])
            except uia.UiaError:
                return None
    return None


class TaskRunner(QObject):
    changed = Signal()  # a lista ou uma execução mudou
    finished = Signal(object)  # a tarefa, com a execução que acabou em ``runs[0]``
    permission_requested = Signal(int, str, str)
    permission_closed = Signal(int)

    TICK = 1000  # milissegundos
    LOOK = 12.0  # segundos entre duas olhadas nos programas vigiados
    SETTLE = 20.0  # ao abrir, o computador ainda está acordando: espera antes de rodar o que atrasou
    LIMIT = 30 * 60  # segundos que uma execução pode levar

    def __init__(self, settings: Settings, paused: Callable[[], bool] = lambda: False,
                 session: Callable[..., ChatSession] = TaskSession, watcher: tasks.Watcher | None = None) -> None:
        super().__init__()
        self.settings, self.paused = settings, paused
        self.store = tasks.Store(settings.log_dir)
        self.watcher = watcher or tasks.Watcher(notices.recent, _titles, _text)
        self.tasks: list[tasks.Task] = []
        self.current: tasks.Task | None = None
        self.steps: list[str] = []  # o que a execução de agora já fez
        self._make = session
        self._session: ChatSession | None = None
        self._queue: deque[tuple[str, str, str]] = deque()  # (id, motivo, o que aconteceu)
        self._stamp = -1
        self._said: list[str] = []
        self._link: tuple[str, str] = ("", "")  # (conversa no provedor, provedor), para continuar no chat
        self._stopping = ""
        self._began = 0.0
        self._ready = 0.0
        self._lock = threading.Lock()  # a thread que vigia e o relógio dividem o ``watcher``
        self._over = threading.Event()
        self._timer = QTimer(self)
        self._timer.setInterval(self.TICK)
        self._timer.timeout.connect(self.tick)

    # ---------------------------------------------------------------- relógio
    def start(self) -> None:
        self._ready = time.monotonic() + self.SETTLE
        for task in self.store.interrupted():
            self.finished.emit(task)
        self.reload()
        self._timer.start()
        threading.Thread(target=self._watch, name="tarefas", daemon=True).start()

    def reload(self) -> None:
        stamp = self.store.stamp()
        if stamp != self._stamp:
            self._stamp, self.tasks = stamp, self.store.all()
            self.changed.emit()

    def _watch(self) -> None:
        while not self._over.wait(self.LOOK):
            try:
                self.look()
            except Exception as exc:  # um programa fechou no meio da leitura: a próxima olhada resolve
                print(f"[tarefas] não olhei os programas: {type(exc).__name__}: {exc}", file=sys.stderr)

    def look(self) -> None:
        """Uma olhada nos programas que as tarefas acompanham. A que está rodando espera acabar."""
        busy = self.current.id if self.current else ""
        found = [t for t in self.tasks if t.id != busy or t.when == "message"]
        with self._lock:
            self.watcher.poll(found)

    def tick(self) -> None:
        self.reload()
        now = datetime.now()
        if self._session is not None:
            if time.monotonic() - self._began > self.LIMIT and not self._stopping:
                self.stop(f"Parei: passou de {self.LIMIT // 60} minutos.")
            return
        if self.paused() or time.monotonic() < self._ready:
            return
        for task, why in tasks.due(self.tasks, now):
            self._add(task.id, why)
        with self._lock:
            for task in self.tasks:
                if task.on and task.event and not self._waiting(task.id):
                    detail = self.watcher.take(task, now)
                    if detail:
                        self._add(task.id, tasks.spoken_when(task), detail)
        if self._queue:
            self._launch(*self._queue.popleft())

    def _waiting(self, task_id: str) -> bool:
        return any(item[0] == task_id for item in self._queue)

    def _add(self, task_id: str, why: str, detail: str = "") -> None:
        if not self._waiting(task_id):
            self._queue.append((task_id, why, detail))

    # -------------------------------------------------------------- execução
    def run_now(self, task_id: str) -> str:
        """Roda já, ou assim que a de agora acabar. Devolve o que dizer ao usuário."""
        task = self.store.get(task_id)
        if task is None:
            return "Essa tarefa não existe mais."
        if self.current and self.current.id == task_id:
            return f"“{task.name}” já está rodando."
        self._add(task_id, "Você mandou rodar")
        self._ready = 0.0
        if self._session is not None:
            return f"“{task.name}” roda assim que “{self.current.name}” acabar."
        if self.paused():
            return f"“{task.name}” roda quando você liberar a IA."
        QTimer.singleShot(0, self.tick)
        return f"Rodando “{task.name}”."

    def _launch(self, task_id: str, why: str, detail: str) -> None:
        task = self.store.begin(task_id, why)
        if task is None:  # apagada enquanto esperava
            return
        self.current, self._said, self.steps, self._stopping = task, [], [], ""
        self._link, self._began = ("", ""), time.monotonic()
        session = self._session = self._make(self.settings, task.act)
        session.assistant_text.connect(self._said.append)
        session.tool_used.connect(self._on_tool)
        session.session_changed.connect(lambda key, s=session: self._remember(key, s.provider))
        session.permission_requested.connect(self.permission_requested)
        session.permission_closed.connect(self.permission_closed)
        session.turn_finished.connect(self._on_finished)
        self.reload()
        session.send(tasks.request(task, why, detail))

    def _remember(self, key: str, provider: str) -> None:
        self._link = (key, provider)

    def _on_tool(self, summary: str) -> None:
        self.steps.append(summary)
        self._said.clear()  # o resultado é o que ela disser depois da última ação
        self.changed.emit()

    def resolve(self, request_id: int, allow: bool) -> None:
        if self._session is not None:
            self._session.resolve(request_id, allow)

    def stop(self, why: str = "Você parou esta execução.") -> None:
        if self._session is not None:
            self._stopping = why
            self._session.interrupt()

    def _on_finished(self, error: bool, detail: str) -> None:
        task, session = self.current, self._session
        if task is None or session is None:
            return
        text = "\n\n".join(self._said).strip()
        trouble = errors.explain(detail, session.label) if detail else None
        if self._stopping:
            state, text = "stopped", f"{self._stopping}\n\n{text}".strip()
        elif error or not text:
            state = "error"
            problem = ("Parei no limite de passos." if detail == STEP_LIMIT else
                       "O login da IA venceu. Entre de novo pelo chat." if detail == LOGIN_NEEDED else
                       f"{trouble.title}. {trouble.body}" if trouble else "A IA terminou sem dizer o resultado.")
            text = f"{problem}\n\n{text}".strip()
        else:
            state = "ok"
        done = self.store.end(task.id, state, text, session=self._link[0], provider=self._link[1])
        self.current = self._session = None
        with self._lock:
            self.watcher.settle(task.id)
        threading.Thread(target=session.close, name="tarefa-fim", daemon=True).start()  # leva alguns segundos
        self.reload()
        if done is not None:
            self.finished.emit(done)

    def close(self) -> None:
        self._over.set()
        self._timer.stop()
        session, self._session = self._session, None
        if session is not None and self.current is not None:
            self.store.end(self.current.id, "stopped", "O Piu fechou no meio desta execução. Confira até onde ela foi antes de "
                                                       "rodar de novo.")
            session.close()
