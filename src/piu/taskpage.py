"""Página Tarefas do painel: o que o Piu faz sozinho num horário ou quando algo acontece num programa.

Três vistas no mesmo lugar: a lista, uma tarefa (com o que ela já fez) e o formulário. Quem roda é o ``taskrunner``.
"""

from __future__ import annotations

import re
import threading
from dataclasses import replace
from datetime import datetime, timedelta

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QScrollArea, QToolButton, QVBoxLayout, QWidget

from . import shortcuts, taskrunner, tasks, ui, uia
from .mcppage import _drop
from .richtext import ReplyText

ICONS = {"manual": "hand", "message": "chat", "change": "hidden"}  # as outras têm hora: relógio
SHORT = {"manual": "Quando eu mandar", "message": "Chegar mensagem", "change": "Algo mudar"}
# Começos para quem ainda não tem nenhuma: um de cada jeito de disparar.
IDEAS = (
    tasks.Task("Resumo da manhã", "Leia os e-mails que chegaram desde ontem na aba do Gmail e me diga o que precisa de resposta "
               "minha, com quem mandou e o prazo.", when="weekdays", at="08:30"),
    tasks.Task("Rascunho de resposta", "Leia a conversa em que chegou a mensagem nova e escreva uma resposta curta, no meu jeito "
               "de falar. Deixe pronta para eu aprovar.", when="message", app="WhatsApp"),
    tasks.Task("Acompanhar uma página", "Diga o que mudou na página e se preciso fazer alguma coisa.", when="change"),
)
GREETING = {"ok": "Deu certo", "error": "Não terminou", "stopped": "Parada", "running": "Rodando agora"}


def headline(text: str) -> tuple[str, str]:
    """A primeira linha com algo escrito, sem as marcas de formatação, e o resto do texto."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        plain = re.sub(r"[*`]|^[#>\s-]+", "", line).strip()
        if plain:
            return plain, "\n".join(lines[i + 1:]).strip()
    return "", ""


class TaskPage(QWidget):
    """``owner`` é o Companion: dá a escala, os botões no estilo do painel, os avisos e quem roda as tarefas."""

    looked = Signal(str, str)  # o nome procurado e o que se achou

    def __init__(self, owner, switch_cls, click_cls, flow_cls, elide_cls) -> None:
        super().__init__()
        self.owner, self.runner = owner, owner.tasks
        self._switch, self._click, self._flow, self._elide = switch_cls, click_cls, flow_cls, elide_cls
        self.view, self.task_id = "list", ""
        self.draft: tasks.Task | None = None  # o que está no formulário
        self._opened: set[float] = set()  # execuções com o texto aberto
        S = owner.S
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(S(8))
        self.head = QVBoxLayout()
        self.box.addLayout(self.head)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("chatview")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        body = QWidget()
        body.setObjectName("listbody")
        self.column = QVBoxLayout(body)
        self.column.setContentsMargins(0, 0, S(8), S(4))
        self.column.setSpacing(S(8))
        self.scroll.setWidget(body)
        self.box.addWidget(self.scroll, 1)
        self.looked.connect(self._show_looked)

    # ---------------------------------------------------------------- peças
    def _clear(self, title: str, back) -> QHBoxLayout:
        for layout in (self.head, self.column):
            while layout.count():
                _drop(layout.takeAt(0))
        header = self.owner._page_header(title, back)
        self.head.addLayout(header)
        return header

    def _text(self, text: str, name: str = "note", into=None) -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)  # nome, pedido e resultado podem ter sinais de HTML
        label.setObjectName(name)
        label.setWordWrap(True)
        (into or self.column).addWidget(label)
        return label

    def _section(self, text: str) -> None:
        label = self._text(text, "section")
        label.setContentsMargins(0, self.owner.S(6), 0, 0)

    def _option(self, text: str, sub: str, on: bool, slot) -> QWidget:
        """Uma linha com chave, para o que se liga e desliga."""
        S = self.owner.S
        row = self._click()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, S(5), S(2), S(5))
        line.setSpacing(S(10))
        texts = QVBoxLayout()
        texts.setSpacing(1)
        self._text(text, "itemtitle", texts)
        if sub:
            self._text(sub, "note", texts)
        line.addLayout(texts, 1)
        switch = self._switch(on, self.owner.k)
        line.addWidget(switch, 0, Qt.AlignmentFlag.AlignVCenter)
        row.clicked.connect(lambda: slot(not switch.on))
        row.switch = switch
        self.column.addWidget(row)
        return row

    def _choices(self, options: list[tuple[str, object]], current, slot) -> dict[object, QToolButton]:
        holder = QWidget()
        flow = self._flow(holder, self.owner.S(5))
        flow.setContentsMargins(0, 0, 0, 0)
        buttons = {}
        for caption, value in options:
            button = self.owner._text_button(caption, "seg", lambda value=value: slot(value))
            button.setProperty("current", "true" if value == current else "false")
            flow.addWidget(button)
            buttons[value] = button
        policy = holder.sizePolicy()
        policy.setHeightForWidth(True)
        holder.setSizePolicy(policy)
        self.column.addWidget(holder)
        return buttons

    def _field(self, value: str, hint: str, width: int = 0, limit: int = 0) -> QLineEdit:
        field = QLineEdit(value)
        field.setObjectName("popfield")
        field.setPlaceholderText(hint)
        if width:
            field.setFixedWidth(self.owner.S(width))
        if limit:
            field.setMaxLength(limit)
        return field

    # ------------------------------------------------------------------ vistas
    def refresh(self) -> None:
        """Desenha de novo a vista aberta. O formulário fica como está: alguém pode estar escrevendo nele."""
        if self.view == "form" and self.column.count():
            return
        at = self.scroll.verticalScrollBar().value()
        if self.view == "task" and self.runner.store.get(self.task_id) is not None:
            self.open_task(self.task_id)
        else:
            self.show_list()
        QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(at))

    def show_list(self) -> None:
        self.view, self.task_id = "list", ""
        found = self.runner.store.all()
        header = self._clear("Tarefas", None)
        header.addWidget(self.owner._text_button("Nova tarefa", "primary", self.new_task))
        self._text("O Piu faz sozinho o que você deixar aqui, num horário ou quando algo acontece num programa.")
        if any(task.on and task.when != "manual" for task in found):
            self._awake()
        for task in found:
            self.column.addWidget(self._row(task))
        if not found:
            self._section("Para começar")
            for idea in IDEAS:
                self.column.addWidget(self._idea(idea))
        self.column.addStretch(1)

    def _awake(self) -> None:
        """As tarefas só rodam com o mascote aberto e o computador acordado: o que resolve isso fica à mão."""
        frame = QFrame()
        frame.setObjectName("composer")
        outer, self.column = self.column, QVBoxLayout(frame)
        S = self.owner.S
        self.column.setContentsMargins(S(12), S(10), S(10), S(6))
        self.column.setSpacing(0)
        self._text("As tarefas só rodam com o Piu aberto e o computador acordado.")
        self._option("Manter o computador acordado", "", self.owner.settings.tasks_awake, self.owner.set_awake)
        startup = shortcuts.exists("startup")
        if not startup:
            self._option("Abrir o Piu com o Windows", "", startup, lambda on: (self.owner._set_autostart(on), self.refresh()))
        self.column = outer
        self.column.addWidget(frame)

    def _picture(self, task: tasks.Task) -> QLabel:
        S = self.owner.S
        color = ui.LIGHT if task.running else ui.DANGER if task.runs and task.runs[0]["state"] == "error" else (
            ui.MUTED if task.on else ui.FAINT)
        picture = QLabel()
        picture.setPixmap(ui.pixmap(ICONS.get(task.when, "clock"), color, S(16)))
        picture.setFixedSize(S(16), S(16))
        return picture

    def _row(self, task: tasks.Task) -> QWidget:
        S, now = self.owner.S, datetime.now()
        item = self._click()
        item.setObjectName("chatitem")
        item.setProperty("task", task.id)
        row = QHBoxLayout(item)
        row.setContentsMargins(S(10), S(8), S(8), S(8))
        row.setSpacing(S(10))
        row.addWidget(self._picture(task), 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(S(1))
        title = self._elide(task.name)
        title.setObjectName("itemtitle")
        texts.addWidget(title)
        when = self._elide(tasks.spoken_when(task))
        when.setObjectName("note")
        texts.addWidget(when)
        if task.running:
            said = "Rodando agora"
        elif task.on and task.next:
            said = f"Próxima: {tasks.moment(task.next, now)}"
        elif task.runs:
            said = f"Última: {tasks.moment(task.runs[0]['at'], now)}"
        else:
            said = "Ainda não rodou" if task.on else "Desligada"
        last = self._elide(said)
        last.setObjectName("itemnow" if task.running else "itemdate")
        texts.addWidget(last)
        row.addLayout(texts, 1)
        toggle = self._click()
        inner = QVBoxLayout(toggle)
        inner.setContentsMargins(S(6), S(8), S(4), S(8))
        inner.addWidget(self._switch(task.on, self.owner.k))
        toggle.clicked.connect(lambda: self.switch(task.id, not task.on))
        self.owner.tips.attach(toggle, "Desligar" if task.on else "Ligar")
        row.addWidget(toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        item.clicked.connect(lambda: self.open_task(task.id))
        return item

    def _idea(self, idea: tasks.Task) -> QWidget:
        S = self.owner.S
        item = self._click()
        item.setObjectName("chatitem")
        row = QHBoxLayout(item)
        row.setContentsMargins(S(10), S(8), S(8), S(8))
        row.setSpacing(S(10))
        row.addWidget(self._picture(idea), 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(S(1))
        self._text(idea.name, "itemtitle", texts)
        self._text(tasks.spoken_when(idea) if idea.app or not idea.event else "Quando algo mudar numa janela", "note", texts)
        row.addLayout(texts, 1)
        item.clicked.connect(lambda: self.new_task(replace(idea)))
        return item

    # ------------------------------------------------------------- uma tarefa
    def open_task(self, task_id: str) -> None:
        task = self.runner.store.get(task_id)
        if task is None:
            self.show_list()
            return
        if self.task_id != task_id:
            self._opened = {task.runs[0]["at"]} if task.runs else set()  # a última já vem aberta
        self.view, self.task_id = "task", task_id
        S, now = self.owner.S, datetime.now()
        self._clear("Tarefa", self.show_list)
        name = self._text(task.name, "hello")
        name.setStyleSheet(f"font-size: {S(19)}px;")
        when = tasks.spoken_when(task) + "."
        if task.on and task.next:
            when += f" Próxima: {tasks.moment(task.next, now)}."
        self._text(when)

        actions = QHBoxLayout()
        actions.setSpacing(S(6))
        text_button = self.owner._text_button
        if task.running:
            actions.addWidget(text_button("Parar", "primary", self.runner.stop))
        else:
            actions.addWidget(text_button("Rodar agora", "primary", lambda: self.owner._tell(self.runner.run_now(task.id))))
        actions.addWidget(text_button("Editar", "ghost", lambda: self.edit(task.id)))
        actions.addStretch(1)
        self.btn_delete = self.owner._icon_button("trash", "Apagar esta tarefa", None, 15, ui.FAINT)
        self.btn_delete.clicked.connect(lambda _checked=False: self.owner._confirm(
            self.btn_delete, f"Apagar “{uia.shorten(task.name, 28)}”?",
            "O pedido e os resultados guardados se perdem.", "Manter", "Apagar", lambda: self.delete(task.id), above=False))
        actions.addWidget(self.btn_delete)
        self.column.addLayout(actions)

        if task.running:
            self._live()
        if task.when != "manual":
            self._option("Ligada", "", task.on, lambda on: self.switch(task.id, on))
        self._option("Concluir sem me perguntar",
                     "Ela envia, publica e grava o que o pedido diz, sem esperar você." if task.act else
                     "Hoje ela deixa pronto e pede o seu sim antes de enviar, publicar ou gravar.",
                     task.act, lambda on: self.set_act(task.id, on))
        if task.when == "message" and self.runner.watcher.problem:
            self._text(f"Não consigo ler os avisos do Windows: {self.runner.watcher.problem} Por enquanto, vejo só o número "
                       "que aparece no título da janela ou da aba.")
        self._section("Pedido")
        self._text(task.prompt)
        past = [run for run in task.runs if run["state"] != "running"]
        if past:
            self._section("Últimas vezes")
            for run in past:
                self.column.addWidget(self._run(task, run))
        self.column.addStretch(1)

    def _live(self) -> None:
        """O que a execução de agora já fez: as últimas ações, a mais nova embaixo."""
        for step in self.runner.steps[-4:] or ["Começando…"]:
            line = self._elide(step.splitlines()[0])
            line.setObjectName("itemdate")
            self.column.addWidget(line)

    def _run(self, task: tasks.Task, run: dict) -> QWidget:
        S, opened = self.owner.S, run["at"] in self._opened
        item = self._click()
        item.setObjectName("chatitem")
        item.setProperty("current", "true" if opened else "false")
        box = QVBoxLayout(item)
        box.setContentsMargins(S(10), S(8), S(10), S(8))
        box.setSpacing(S(4))
        head = QHBoxLayout()
        said, rest = headline(run["text"])
        said = said or GREETING.get(run["state"], "")
        if opened:
            self._text(said, "itemtitle", head)
            head.setStretch(0, 1)
        else:
            title = self._elide(said)
            title.setObjectName("itemtitle")
            head.addWidget(title, 1)
        date = QLabel(tasks.moment(run["at"], datetime.now()))
        date.setObjectName("itemdate")
        if run["state"] != "ok":
            date.setText(f"{GREETING.get(run['state'], '')}, {date.text()}")
            date.setStyleSheet(f"color: {ui.DANGER if run['state'] == 'error' else ui.MUTED};")
        head.addWidget(date, 0, Qt.AlignmentFlag.AlignTop)
        box.addLayout(head)
        if opened:
            self._text(f"{run.get('why', '')}.", "itemdate", box)
            if rest:
                box.addWidget(ReplyText(rest, self.scroll.viewport().width() - S(8) - S(22), S(12)))
            if run.get("session"):
                line = QHBoxLayout()
                line.addWidget(self.owner._text_button("Continuar no chat", "ghost", lambda: self.owner.continue_run(task, run)))
                line.addStretch(1)
                box.addLayout(line)
        item.clicked.connect(lambda: self._toggle_run(run["at"]))
        return item

    def show_result(self, task: tasks.Task) -> None:
        """Uma execução acabou: o texto dela já fica aberto para quem está na página, ou chegar a ela pelo aviso."""
        self._opened.add(task.runs[0]["at"])
        if self.isVisible():
            self.refresh()

    def _toggle_run(self, at: float) -> None:
        self._opened ^= {at}
        self.refresh()

    # ----------------------------------------------------------- formulário
    def new_task(self, seed: tasks.Task | None = None) -> None:
        self._form(seed or tasks.Task("", "", when="weekdays"), new=True)

    def edit(self, task_id: str) -> None:
        task = self.runner.store.get(task_id)
        if task is not None:
            self._form(task, new=False)

    def _form(self, task: tasks.Task, new: bool) -> None:
        self.view, self.draft, self._new = "form", task, new
        back = self.show_list if new else lambda: self.open_task(task.id)
        S = self.owner.S
        self._clear("Nova tarefa" if new else "Editar tarefa", back)
        self.f_name = self._field(task.name, "Nome, como “Resumo da manhã”", limit=60)
        self.column.addWidget(self.f_name)
        paper = QFrame()
        paper.setObjectName("composer")
        inner = QVBoxLayout(paper)
        inner.setContentsMargins(S(10), S(8), S(8), S(8))
        self.f_prompt = QPlainTextEdit(task.prompt)
        self.f_prompt.setPlaceholderText("O que o Piu deve fazer, onde, e o que contar no fim. Escreva como se fosse para alguém "
                                         "que não viu as suas conversas.")
        self.f_prompt.setFixedHeight(S(104))
        inner.addWidget(self.f_prompt)
        self.column.addWidget(paper)
        self._section("Quando")
        self.b_when = self._choices([(SHORT.get(key, text), key) for key, text in tasks.WHENS.items()], task.when, self.set_when)
        self.f_when = QWidget()
        self.when_box = QVBoxLayout(self.f_when)
        self.when_box.setContentsMargins(0, 0, 0, 0)
        self.when_box.setSpacing(S(6))
        self.column.addWidget(self.f_when)
        self._fill_when()
        self.o_act = self._option("Concluir sem me perguntar",
                                  "Desligado, ele deixa pronto e pede o seu sim antes de enviar, publicar ou gravar.", task.act,
                                  lambda on: (setattr(self, "draft", replace(self.draft, act=on)), self.o_act.switch.set_on(on)))
        self.f_error = self._text("")
        self.f_error.setStyleSheet(f"color: {ui.DANGER};")
        self.f_error.hide()
        self.f_prompt.textChanged.connect(self.f_error.hide)
        line = QHBoxLayout()
        line.setSpacing(S(6))
        line.addWidget(self.owner._text_button("Criar tarefa" if new else "Salvar", "primary", self.save))
        line.addWidget(self.owner._text_button("Cancelar", "ghost", back))
        line.addStretch(1)
        self.column.addLayout(line)
        self.column.addStretch(1)
        self.scroll.verticalScrollBar().setValue(0)
        (self.f_prompt if task.name else self.f_name).setFocus()

    def _read(self) -> tasks.Task:
        """O formulário como está agora."""
        found = {"name": self.f_name.text(), "prompt": self.f_prompt.toPlainText()}
        for key, field in self.f_extra.items():
            found[key] = field.text()
        return replace(self.draft, **found)

    def set_when(self, when: str) -> None:
        self.draft = replace(self._read(), when=when)
        self.f_error.hide()
        for value, button in self.b_when.items():
            self._mark(button, value == when)
        self._fill_when()

    def _mark(self, button: QToolButton, on: bool) -> None:
        button.setProperty("current", "true" if on else "false")
        button.style().unpolish(button)
        button.style().polish(button)

    def _fill_when(self) -> None:
        """Só os campos que a escolha de "Quando" pede."""
        while self.when_box.count():
            _drop(self.when_box.takeAt(0))
        self.f_extra: dict[str, QLineEdit] = {}
        self.f_found = None
        task, S = self.draft, self.owner.S
        outer, self.column = self.column, self.when_box
        try:
            if task.when == "weekly":
                self.b_day = self._choices([(day.capitalize()[:3], i) for i, day in enumerate(tasks.DAYS)], task.day, self.set_day)
            line = QHBoxLayout()
            line.setSpacing(S(8))
            if task.when == "once":
                date = tasks._date(task.date) if task.date else datetime.now() + timedelta(days=1)
                self.f_extra["date"] = self._field(f"{date:%d/%m/%Y}", "DD/MM/AAAA", 96)
            if task.when in ("once", "daily", "weekdays", "weekly", "hourly"):
                self.f_extra["at"] = self._field(task.at, "HH:MM", 64)
            if self.f_extra:
                for key, field in self.f_extra.items():
                    if key == "at":
                        line.addWidget(QLabel("às" if task.when != "hourly" else "aos minutos de", objectName="note"))
                    line.addWidget(field)
                line.addStretch(1)
                self.when_box.addLayout(line)
            if task.event:
                app = self.f_extra["app"] = self._field(task.app, "WhatsApp, Outlook, nome da janela ou da aba", limit=80)
                self.when_box.addWidget(app)
                self.f_found = self._text("Use o nome que aparece no título da janela ou da aba." if task.when == "message" else
                                          "Use o nome que aparece no título da janela. A aba precisa estar à mostra nela.")
                app.editingFinished.connect(self.look)
                self.f_extra["word"] = self._field(
                    task.word, "Só quando tiver esta palavra (opcional), como um nome", limit=60)
                self.when_box.addWidget(self.f_extra["word"])
        finally:
            self.column = outer
        self.f_when.setVisible(self.when_box.count() > 0)

    def set_day(self, day: int) -> None:
        self.draft = replace(self._read(), day=day)
        for value, button in self.b_day.items():
            self._mark(button, value == day)

    def look(self) -> None:
        """Procura agora a janela ou a aba com esse nome, para um nome errado aparecer antes de a tarefa falhar calada."""
        name = " ".join(self.f_extra["app"].text().split()) if "app" in self.f_extra else ""
        if not name:
            return

        def job() -> None:
            try:
                hit = next((title for title in taskrunner._titles() if tasks.mentions(title, name)), "")
            except Exception:  # noqa: BLE001 - é só uma ajuda: sem ela, a tarefa pode ser criada do mesmo jeito
                return
            self.looked.emit(name, hit)

        threading.Thread(target=job, name="tarefa-procura", daemon=True).start()

    def _show_looked(self, name: str, hit: str) -> None:
        if self.view != "form" or self.f_found is None or " ".join(self.f_extra["app"].text().split()) != name:
            return
        self.f_found.setText(f"Encontrei: “{hit[:60]}”." if hit else
                             f"Não há janela nem aba com “{name[:30]}” no título agora. Se o programa só estiver fechado, tudo bem.")

    def save(self) -> bool:
        try:
            task = self.runner.store.save(self._read())
        except tasks.TaskError as exc:
            self.f_error.setText(str(exc))
            self.f_error.show()
            QTimer.singleShot(0, lambda: self.scroll.ensureWidgetVisible(self.f_error))
            return False
        self.view = "list"
        self.runner.reload()
        self.open_task(task.id)
        said = f"Próxima vez: {tasks.moment(task.next, datetime.now())}." if task.next else tasks.spoken_when(task) + "."
        self.owner._tell(("Tarefa criada. " if self._new else "Tarefa salva. ") + said)
        return True

    # ---------------------------------------------------------------- ações
    def switch(self, task_id: str, on: bool) -> str:
        """Liga ou desliga. Devolve o que dizer (também usado pelo menu de gestos)."""
        try:
            task = self.runner.store.switch(task_id, on)
        except tasks.TaskError as exc:
            self.owner._tell(str(exc))
            return str(exc)
        self.runner.reload()
        self.refresh()
        if task is None:
            return ""
        return f"{task.name}: {'ligada' if on else 'desligada'}." + (
            f" Próxima vez: {tasks.moment(task.next, datetime.now())}." if task.next else "")

    def set_act(self, task_id: str, on: bool) -> None:
        self.runner.store.update(task_id, lambda task: replace(task, act=on))
        self.runner.reload()
        self.refresh()

    def delete(self, task_id: str) -> None:
        if self.runner.current is not None and self.runner.current.id == task_id:
            self.runner.stop()
        self.runner.store.delete(task_id)
        self.runner.reload()
        self.show_list()
        self.owner._tell("Tarefa apagada.")
