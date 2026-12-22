"""Aba MCPs do painel do mascote: os servidores MCP dos modelos locais (Ollama e LM Studio).

Mostra os servidores encontrados (do mascote, do Claude Code, do app do Claude e do LM Studio) com o estado de
cada um, liga e desliga, remove os colados e recebe JSON colado. Antes de ativar o que foi colado, mostra o
comando que ele vai rodar, com os segredos mascarados.
"""

from __future__ import annotations

import os

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import mcpservers, ui

LOCAL_PROVIDERS = ("ollama", "lmstudio")


class Dot(QWidget):
    """A luz de cada servidor: a cor da luz do peito quando conectado, vermelho no erro, apagada desligado."""

    def __init__(self, size: int) -> None:
        super().__init__()
        self.color = ui.BORDER
        self.setFixedSize(size, size)

    def set_color(self, color: str) -> None:
        if color != self.color:
            self.color = color
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.color))
        painter.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))


def _drop(item) -> None:
    """Tira da tela o que estava num item de layout (widget ou layout dentro dele) e o destrói depois."""
    widget, inner = item.widget(), item.layout()  # guardados antes: sem pai, o item já não devolve o widget
    if widget is not None:
        widget.hide()
        widget.setParent(None)
        widget.deleteLater()
    elif inner is not None:
        while inner.count():
            _drop(inner.takeAt(0))
        inner.deleteLater()


def dot_color(settings, server: mcpservers.Server) -> str:
    if not mcpservers.is_enabled(settings, server):
        return ui.BORDER
    current = mcpservers.status(server.name)
    if current is None:
        return ui.FAINT
    return {"ok": ui.LIGHT, "error": ui.DANGER}.get(current[0], ui.MUTED)


class McpPage(QWidget):
    """A página. ``owner`` é o Companion: dá a escala, os botões no estilo do painel, o chat e os avisos."""

    def __init__(self, owner, switch_cls, click_frame_cls) -> None:
        super().__init__()
        self.owner = owner
        self.settings = owner.settings
        self._switch_cls, self._click_cls = switch_cls, click_frame_cls
        self.pending: dict[str, dict] = {}  # o que foi colado e espera "Ativar"
        self.rows: dict[str, tuple] = {}  # nome -> (luz, linha de estado, servidor)
        S = owner.S
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(S(6))
        box.addLayout(owner._page_header("MCPs"))

        scroll = QScrollArea()
        scroll.setObjectName("chatview")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        body = QWidget()
        body.setObjectName("listbody")
        column = QVBoxLayout(body)
        column.setContentsMargins(0, 0, S(8), 0)
        column.setSpacing(S(8))

        intro = QLabel("Ferramentas extras para o Ollama e o LM Studio. Os servidores do Claude Code, do app do "
                       "Claude e do LM Studio já aparecem na lista, desligados até você ligar.")
        intro.setObjectName("note")
        intro.setWordWrap(True)
        column.addWidget(intro)

        # ---- colar: campo, conferir e o erro em português
        paste = QFrame()
        paste.setObjectName("composer")
        paste_box = QVBoxLayout(paste)
        paste_box.setContentsMargins(S(10), S(8), S(8), S(8))
        paste_box.setSpacing(S(6))
        self.field = QPlainTextEdit()
        self.field.setObjectName("mcpfield")
        self.field.setPlaceholderText('Cole aqui o JSON do servidor: {"mcpServers": {...}}, {"nome": {...}} '
                                      "ou o comando claude mcp add-json")
        self.field.setFixedHeight(S(64))
        self.field.setStyleSheet(f"font-family: \"Cascadia Mono\", \"Consolas\"; font-size: {S(11)}px;")
        self.field.textChanged.connect(self._clear_error)
        paste_box.addWidget(self.field)
        actions = QHBoxLayout()
        actions.setSpacing(S(6))
        self.error = QLabel("")
        self.error.setWordWrap(True)
        self.error.setStyleSheet(f"color: {ui.DANGER}; font-size: {S(11)}px;")
        self.error.hide()
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setStyleSheet(f"color: {ui.MUTED}; font-size: {S(11)}px;")
        self.info.hide()
        actions.addWidget(self.error, 1)
        actions.addWidget(self.info, 1)
        self.btn_check = owner._text_button("Conferir", "ghost", self.check,
                                            "Lê o JSON e mostra o que o servidor vai rodar, antes de ativar")
        actions.addWidget(self.btn_check, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        paste_box.addLayout(actions)
        column.addWidget(paste)

        # ---- conferência: o comando mascarado, os nomes das variáveis e o aviso
        self.review = QFrame()
        self.review.setObjectName("approval")
        self.review_box = QVBoxLayout(self.review)
        self.review_box.setContentsMargins(S(12), S(10), S(12), S(10))
        self.review_box.setSpacing(S(6))
        self.review.hide()
        column.addWidget(self.review)

        section = QLabel("Servidores")
        section.setObjectName("section")
        section.setContentsMargins(S(4), S(4), 0, 0)
        column.addWidget(section)
        self.list_box = QVBoxLayout()
        self.list_box.setSpacing(S(3))
        column.addLayout(self.list_box)
        column.addStretch(1)
        scroll.setWidget(body)
        box.addWidget(scroll, 1)

        self._timer = QTimer(self)  # o estado (abrindo, conectado, erro) muda na linha da conversa
        self._timer.timeout.connect(self.update_status)
        self._timer.start(1000)

    # ------------------------------------------------------------------ dados
    @property
    def local(self) -> bool:
        return self.owner.chat.provider in LOCAL_PROVIDERS

    def servers(self) -> list[mcpservers.Server]:
        return mcpservers.discover(self.settings)

    def _changed(self) -> None:
        """Com um modelo local em uso, reabre a conexão para os servidores novos valerem já."""
        if self.local:
            self.owner.chat.reload()

    # ------------------------------------------------------------------ lista
    def refresh(self) -> None:
        S = self.owner.S
        while self.list_box.count():
            _drop(self.list_box.takeAt(0))
        self.rows = {}
        found = self.servers()
        if not found:
            empty = QLabel("Nenhum servidor ainda. Cole um JSON acima ou configure servidores no Claude Code ou "
                           "no LM Studio.")
            empty.setObjectName("note")
            empty.setWordWrap(True)
            empty.setContentsMargins(S(4), 0, 0, 0)
            self.list_box.addWidget(empty)
        for server in found:
            self.list_box.addWidget(self._row(server))

    def _row(self, server: mcpservers.Server) -> QWidget:
        S = self.owner.S
        on = mcpservers.is_enabled(self.settings, server)
        item = self._click_cls()
        item.setObjectName("chatitem")
        item.setProperty("current", "false")
        item.setProperty("server", server.name)
        row = QHBoxLayout(item)
        row.setContentsMargins(S(10), S(7), S(6), S(7))
        row.setSpacing(S(8))
        dot = Dot(S(9))
        dot.set_color(dot_color(self.settings, server))
        row.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        title = QLabel(server.name)
        title.setObjectName("itemtitle")
        texts.addWidget(title)
        command = QLabel(server.command())
        command.setStyleSheet(f"color: {ui.FAINT}; font-family: \"Cascadia Mono\", \"Consolas\"; "
                              f"font-size: {S(10)}px;")
        command.setWordWrap(True)
        command.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        texts.addWidget(command)
        meta = QLabel("")
        meta.setObjectName("itemdate")
        meta.setWordWrap(True)
        texts.addWidget(meta)
        row.addLayout(texts, 1)
        switch = self._switch_cls(on, self.owner.k)
        row.addWidget(switch, 0, Qt.AlignmentFlag.AlignVCenter)
        if server.own:
            remove = self.owner._icon_button("trash", "Remover este servidor", None, 14, ui.FAINT)
            remove.setObjectName("delete")
            remove.clicked.connect(lambda _checked=False, b=remove, n=server.name: self._ask_remove(b, n))
            row.addWidget(remove, 0, Qt.AlignmentFlag.AlignVCenter)
        tip = (f"De: {server.source}. Clique para {'desligar' if on else 'ligar'}."
               + ("" if server.own else " Para tirar da lista, remova no programa de onde ele vem."))
        self.owner.tips.attach(item, tip)
        item.clicked.connect(lambda n=server.name: self._show_info(self.toggle(n)))
        self.rows[server.name] = (dot, meta, server)
        self._fill_meta(meta, server)
        return item

    def _fill_meta(self, meta: QLabel, server: mcpservers.Server) -> None:
        state = mcpservers.status_text(self.settings, server, self.local)
        meta.setText(f"{server.source}  ·  {state}")

    def update_status(self) -> None:
        if not self.isVisible():
            return
        for dot, meta, server in self.rows.values():
            try:
                dot.set_color(dot_color(self.settings, server))
                self._fill_meta(meta, server)
            except RuntimeError:  # a lista foi refeita nesse meio tempo
                pass

    # ---------------------------------------------------------------- ações
    def find(self, name: str) -> mcpservers.Server | None:
        return next((s for s in self.servers() if s.name == name), None)

    def toggle(self, name: str, on: bool | None = None) -> str:
        """Liga ou desliga. Devolve o aviso curto dito ao usuário (também usado pelo menu de gestos)."""
        server = self.find(name)
        if server is None:
            return ""
        on = (not mcpservers.is_enabled(self.settings, server)) if on is None else bool(on)
        try:
            mcpservers.set_enabled(self.settings, name, on)
        except (OSError, ValueError) as exc:
            self._show_error(f"Não gravei no config.json: {exc}")
            return ""
        if not on:
            mcpservers.clear_status([name])
        self._changed()
        self.refresh()
        where = "" if self.local else " Vale quando você usar o Ollama ou o LM Studio."
        return f"{name}: {'ligado' if on else 'desligado'}.{where}"

    def _ask_remove(self, button: QToolButton, name: str) -> None:
        """Primeiro clique arma ("Remover?"), o segundo remove. Sem o segundo, desarma sozinho."""
        if button.property("armed") == "true":
            self.remove(name)
            return
        button.setProperty("armed", "true")
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        button.setText("Remover?")
        button.style().unpolish(button)
        button.style().polish(button)
        self.owner.tips.attach(button, "Clique de novo para remover do arquivo do mascote.")

        def disarm() -> None:
            try:
                if button.property("armed") == "true":
                    button.setProperty("armed", "false")
                    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
                    button.style().unpolish(button)
                    button.style().polish(button)
            except RuntimeError:
                pass

        QTimer.singleShot(3500, disarm)

    def remove(self, name: str) -> bool:
        try:
            removed = mcpservers.remove_server(self.settings, name)
        except (OSError, ValueError) as exc:
            self._show_error(f"Não consegui remover: {exc}")
            return False
        if removed:
            mcpservers.clear_status([name])
            self._changed()
            self._show_info(f"Removi o servidor {name}.")
        self.refresh()
        return removed

    # ---------------------------------------------------------------- colar
    def _clear_error(self) -> None:
        self.error.hide()
        if self.field.toPlainText():
            self.info.hide()

    def _show_error(self, text: str) -> None:
        self.info.hide()
        self.error.setText(text)
        self.error.show()

    def _show_info(self, text: str) -> None:
        if not text:
            return
        self.error.hide()
        self.info.setText(text)
        self.info.show()

    def check(self) -> bool:
        """Lê o que foi colado e mostra a conferência. Nada roda antes de "Ativar"."""
        try:
            servers = mcpservers.parse_pasted(self.field.toPlainText())
        except ValueError as exc:
            self.pending = {}
            self.review.hide()
            self._show_error(str(exc))
            return False
        self.pending = servers
        self._fill_review()
        return True

    def _fill_review(self) -> None:
        S = self.owner.S
        while self.review_box.count():
            _drop(self.review_box.takeAt(0))
        known = {s.name for s in self.servers() if s.own}
        count = len(self.pending)
        title = QLabel("Conferir antes de ativar" if count == 1 else f"Conferir {count} servidores antes de ativar")
        title.setObjectName("problemtitle")
        self.review_box.addWidget(title)
        remote = False
        for name, entry in self.pending.items():
            label = QLabel(name + ("  (substitui o que já existe)" if name in known else ""))
            label.setObjectName("itemtitle")
            self.review_box.addWidget(label)
            what = QLabel(("Abre: " if entry["type"] != "stdio" else "Roda: ") + mcpservers.command_line(entry))
            what.setObjectName("problemdetail")
            what.setWordWrap(True)
            self.review_box.addWidget(what)
            secrets = mcpservers.secrets_line(entry)
            if secrets:
                hidden = QLabel(secrets)
                hidden.setObjectName("itemdate")
                hidden.setWordWrap(True)
                self.review_box.addWidget(hidden)
            remote = remote or entry["type"] != "stdio"
        warning = mcpservers.WARNING
        if remote:
            warning += " Servidores com endereço na internet recebem o que a IA mandar para eles."
        note = QLabel(warning)
        note.setObjectName("problembody")
        note.setWordWrap(True)
        self.review_box.addWidget(note)
        buttons = QHBoxLayout()
        buttons.setSpacing(S(6))
        buttons.addWidget(self.owner._text_button("Ativar", "primary", self.activate,
                                                  "Grava no arquivo do mascote e liga"))
        buttons.addWidget(self.owner._text_button("Cancelar", "ghost", self.cancel, "Não grava nada"))
        buttons.addStretch(1)
        self.review_box.addLayout(buttons)
        self.review.show()

    def cancel(self) -> None:
        self.pending = {}
        self.review.hide()

    def activate(self) -> bool:
        if not self.pending:
            return False
        names = list(self.pending)
        try:
            path = mcpservers.add_servers(self.settings, self.pending)
        except (OSError, ValueError) as exc:
            self._show_error(f"Não gravei o servidor: {exc}")
            return False
        self.pending = {}
        self.review.hide()
        self.field.clear()
        self._changed()
        self.refresh()
        where = "" if self.local else " Ele abre quando você usar o Ollama ou o LM Studio."
        self._show_info(f"Ativei {', '.join(names)}. Gravado em {os.path.basename(path)}.{where}")
        self.owner.tips.attach(self.info, path)
        return True
