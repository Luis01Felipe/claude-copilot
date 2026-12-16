"""Mascote: a janela que fica no canto da tela.

É um processo próprio, dono da câmera e do motor de gestos enquanto está aberto.
Mostra a câmera, o estado dos gestos, a lista de comandos e um chat com o Claude:
texto, voz (Whisper local), marcações na tela, texto selecionado e as conversas guardadas. Os servidores MCP
falam com ele por ``ipc``.
"""

from __future__ import annotations

import ctypes
import html
import os
import re
import subprocess
import sys
import threading
import time

from . import ipc, launch


def _prepare_process(log_dir: str) -> None:
    """Ajustes que precisam valer antes de qualquer processo filho ou janela."""
    for key in list(os.environ):
        if key.upper().startswith(ipc._ENV_BLOCK):
            del os.environ[key]
    if sys.stderr is None or sys.stdout is None:  # pythonw: sem console, a saída vai para o registro
        os.makedirs(log_dir, exist_ok=True)
        log = open(os.path.join(log_dir, "companion.log"), "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
    # O chat abre processos de console (Claude Code e o servidor MCP): sem isto, piscaria uma janela preta.
    original = subprocess.Popen.__init__

    def quiet_init(self, *args, **kwargs):
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = quiet_init


from PySide6.QtCore import (  # noqa: E402
    QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal,
)
from PySide6.QtGui import (  # noqa: E402
    QColor, QCursor, QFont, QGuiApplication, QIcon, QImage, QKeySequence, QPainter, QPainterPath, QPen, QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QLayout, QLineEdit, QPlainTextEdit,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QTextBrowser, QToolButton,
    QVBoxLayout, QWidget,
)

from . import screen as screen_mod  # noqa: E402
from . import shortcuts, stt, system, ui, win32_input  # noqa: E402
from .annotate import AnnotationOverlay, build_message  # noqa: E402
from .camera import Camera  # noqa: E402
from .chats import ChatStore, day_group, when  # noqa: E402
from .config import Settings, load_settings, save_settings  # noqa: E402
from .gestures import POSE_PT, GestureEngine, GestureError  # noqa: E402
from .mascot import MascotWidget  # noqa: E402
from .safety import ControlState, HotkeyListener, beep  # noqa: E402
from .speech import Speaker, SpeechError  # noqa: E402

NAME = "Gesto"
MIC_SETTINGS = "ms-settings:privacy-microphone"
SCALES = (0.85, 1.0, 1.15, 1.3, 1.5)
PAGE_CHAT, PAGE_INFO, PAGE_LIST = 0, 1, 2
DARK = "#1B1815"  # traço sobre o botão coral
# Níveis de inteligência, do jeito curto que cabe nos botões do menu.
EFFORTS = {"": "Auto", "off": "Deslig.", "on": "Ligada", "none": "Nenhuma", "minimal": "Mín.", "low": "Baixa",
           "medium": "Média", "high": "Alta", "xhigh": "Extra", "max": "Máx."}


def _key(combo: str) -> str:
    return "+".join(part.capitalize() for part in combo.split("+"))


def _force_foreground(hwnd: int) -> None:
    """Traz a janela para a frente mesmo quando o Windows só deixaria piscar na barra de tarefas."""
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    foreground = user32.GetForegroundWindow()
    if foreground == hwnd:
        return
    ours = kernel32.GetCurrentThreadId()
    theirs = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
    attached = bool(theirs and theirs != ours and user32.AttachThreadInput(ours, theirs, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(ours, theirs, False)


def _modifiers_down() -> bool:
    state = ctypes.windll.user32.GetAsyncKeyState
    return any(state(vk) & 0x8000 for vk in (0x11, 0x12, 0x10, 0x5B, 0x5C))  # ctrl, alt, shift, win


def _discard(widget) -> None:
    """Tira o widget da tela já; a destruição em si fica para o laço de eventos."""
    if widget is not None:
        widget.hide()
        widget.setParent(None)
        widget.deleteLater()


def _clear_layout(layout) -> None:
    while layout is not None and layout.count():
        item = layout.takeAt(0)
        if item.widget() is not None:
            _discard(item.widget())
        elif item.layout() is not None:
            _clear_layout(item.layout())
            item.layout().deleteLater()


def _font(pixels: int, bold: bool = False) -> QFont:
    font = QFont("Segoe UI")
    font.setPixelSize(pixels)
    font.setBold(bold)
    return font


def _fit(label: QLabel, width: int) -> None:
    """Largura fixa e a altura que o texto pede nessa largura: nada se sobrepõe nem muda de lugar."""
    label.ensurePolished()
    label.setFixedWidth(width)
    label.setFixedHeight(max(14, label.heightForWidth(width) + 2))


def _repolish(widget: QWidget) -> None:
    widget.style().unpolish(widget)
    widget.style().polish(widget)


class InputEdit(QPlainTextEdit):
    """Campo de texto que cresce de 1 a 6 linhas."""

    submitted = Signal()
    escaped = Signal()
    focus_changed = Signal(bool)

    def __init__(self, pixels: int) -> None:
        super().__init__()
        self.setFont(_font(pixels))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(2)
        self.textChanged.connect(self._grow)
        self._grow()

    def _grow(self) -> None:
        block, lines = self.document().begin(), 0
        while block.isValid():
            lines += max(1, block.layout().lineCount())
            block = block.next()
        self.setFixedHeight(self.fontMetrics().lineSpacing() * max(1, min(6, lines)) + 8)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._grow()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
            event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        ):
            self.submitted.emit()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.escaped.emit()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.focus_changed.emit(True)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.focus_changed.emit(False)


class ClickFrame(QFrame):
    """Linha clicável. Fica com o clique: se ele subisse até a janela, viraria arrasto e nunca chegaria aqui."""

    clicked = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._down = False

    def mousePressEvent(self, event) -> None:
        self._down = event.button() == Qt.MouseButton.LeftButton
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        down, self._down = self._down, False
        if down and event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        event.accept()


class DragBar(QWidget):
    """Cabeçalho do painel: arrastar por ele move a janela."""

    drag_started = Signal()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_started.emit()


class IconButton(QToolButton):
    """Botão de ícone: o traço clareia quando o mouse está em cima."""

    def __init__(self, name: str, size: int, color: str = ui.MUTED, hover: str = ui.TEXT) -> None:
        super().__init__()
        self._size = size
        self.setIconSize(QSize(size, size))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.set_icon(name, color, hover)

    def set_icon(self, name: str, color: str = ui.MUTED, hover: str = ui.TEXT) -> None:
        self.icon_name = name
        self._icons = (ui.icon(name, color, self._size), ui.icon(name, hover, self._size))
        self.setIcon(self._icons[1 if self.underMouse() else 0])

    def enterEvent(self, event) -> None:
        self.setIcon(self._icons[1])
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.setIcon(self._icons[0])
        super().leaveEvent(event)


class HoverTips(QObject):
    """Dica própria dos botões: aparece mesmo com a janela sem foco e mostra o atalho em destaque."""

    DELAY_MS = 400

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.k = 1.0
        self._target: QWidget | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(lambda: self.show_for(self._target))
        self.window = QWidget(None, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
                              | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.NoDropShadowWindowHint
                              | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        outer = QHBoxLayout(self.window)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        frame = QFrame()
        frame.setObjectName("tip")
        outer.addWidget(frame)
        self._row = QHBoxLayout(frame)
        self.text = QLabel()
        self.text.setObjectName("tiptext")
        self.keys = QLabel()
        self.keys.setObjectName("keycap")
        self._row.addWidget(self.text)
        self._row.addWidget(self.keys)
        self.set_scale(1.0)

    def set_scale(self, scale: float) -> None:
        self.k = scale
        self.window.setStyleSheet(ui.stylesheet(scale))
        self._row.setContentsMargins(round(9 * scale), round(5 * scale), round(7 * scale), round(5 * scale))
        self._row.setSpacing(round(7 * scale))

    def attach(self, widget: QWidget, text: str, keys: str = "") -> None:
        """Liga (ou atualiza) a dica de um botão. ``keys`` é o atalho, mostrado numa tecla ao lado."""
        if widget.property("tip") is None:
            widget.installEventFilter(self)
        widget.setProperty("tip", text)
        widget.setProperty("tip_keys", keys)
        if self._target is widget and self.window.isVisible():
            self.show_for(widget)

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.Enter:
            self._target = watched
            self._timer.start(self.DELAY_MS)
        elif kind in (QEvent.Type.Leave, QEvent.Type.MouseButtonPress, QEvent.Type.Hide, QEvent.Type.Wheel):
            if watched is self._target:
                self.hide()
        return False

    def hide(self) -> None:
        self._timer.stop()
        self._target = None
        self.window.hide()

    def show_for(self, widget: QWidget | None) -> None:
        try:
            if widget is None or not widget.isVisible() or not widget.property("tip"):
                self.window.hide()
                return
            self.text.setText(widget.property("tip"))
            keys = widget.property("tip_keys") or ""
            self.keys.setText(keys)
            self.keys.setVisible(bool(keys))
            self.window.layout().activate()
            self.window.adjustSize()
            size = self.window.sizeHint()
            top = widget.mapToGlobal(QPoint(widget.width() // 2, 0))
            gap = round(7 * self.k)
            area = (QGuiApplication.screenAt(top) or QGuiApplication.primaryScreen()).availableGeometry()
            x = max(area.left() + 4, min(area.right() - size.width() - 4, top.x() - size.width() // 2))
            y = top.y() - size.height() - gap
            if y < area.top() + 4:  # sem espaço em cima: vai para baixo do botão
                y = top.y() + widget.height() + gap
            self.window.move(x, y)
            self.window.show()
            self.window.raise_()
        except RuntimeError:  # o botão foi destruído numa remontagem
            self.hide()


class Switch(QWidget):
    """Chave liga/desliga desenhada, só para mostrar o estado."""

    def __init__(self, on: bool, scale: float, enabled: bool = True) -> None:
        super().__init__()
        self.on = on
        self.live = enabled
        self.setFixedSize(round(28 * scale), round(16 * scale))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_on(self, on: bool) -> None:
        self.on = on
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(1.0 if self.live else 0.45)
        painter.setPen(Qt.PenStyle.NoPen)
        radius = self.height() / 2
        painter.setBrush(QColor(ui.ACCENT if self.on else ui.BORDER))
        painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
        knob = self.height() - 2 * round(self.height() * 0.16)
        x = self.width() - knob - (self.height() - knob) / 2 if self.on else (self.height() - knob) / 2
        painter.setBrush(QColor("#FFFFFF" if self.on else ui.MUTED))
        painter.drawEllipse(QRectF(x, (self.height() - knob) / 2, knob, knob))


class Popover(QWidget):
    """Menu do mascote: linhas com ícone, descrição, atalho e chave, no mesmo estilo do painel."""

    def __init__(self, owner: QWidget, scale: float, min_width: int = 0) -> None:
        super().__init__(owner, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)  # cantos arredondados de verdade
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.k = scale
        self.rows: list[ClickFrame] = []
        self.field: QLineEdit | None = None
        self._list: tuple[QScrollArea, QWidget, int] | None = None
        self.closed = lambda: None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.frame = QFrame()
        self.frame.setObjectName("popover")
        self.frame.setMinimumWidth(min_width)
        outer.addWidget(self.frame)
        self.box = QVBoxLayout(self.frame)
        self.box.setContentsMargins(self.S(6), self.S(6), self.S(6), self.S(6))
        self.box.setSpacing(self.S(1))
        self._target = self.box  # onde entram as próximas linhas

    def S(self, value: float) -> int:
        return round(value * self.k)

    def title(self, text: str) -> None:
        label = QLabel(text.upper())
        label.setObjectName("poptitle")
        label.setContentsMargins(self.S(8), self.S(6), self.S(8), self.S(3))
        self.box.addWidget(label)

    def separator(self) -> None:
        line = QFrame()
        line.setObjectName("popsep")
        line.setFixedHeight(1)
        holder = QVBoxLayout()
        holder.setContentsMargins(self.S(8), self.S(5), self.S(8), self.S(5))
        holder.addWidget(line)
        self.box.addLayout(holder)

    def begin_list(self, max_height: int) -> None:
        """As próximas linhas entram numa lista com rolagem, com no máximo ``max_height`` de altura."""
        area = QScrollArea()
        area.setObjectName("poplist")
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setObjectName("poplistbody")
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(self.S(1))
        area.setWidget(holder)
        self.box.addWidget(area)
        self._list = (area, holder, max_height)
        self._target = column

    def end_list(self) -> None:
        if self._list is not None:
            area, holder, max_height = self._list
            self._target.addStretch(1)
            holder.ensurePolished()
            area.setFixedHeight(max(self.S(30), min(max_height, holder.sizeHint().height())))
        self._list = None
        self._target = self.box

    def filter_field(self, placeholder: str) -> QLineEdit:
        """Campo de busca: esconde as linhas que não têm o texto digitado. Enter escolhe a primeira."""
        field = QLineEdit()
        field.setObjectName("popfield")
        field.setPlaceholderText(placeholder)
        holder = QVBoxLayout()
        holder.setContentsMargins(self.S(2), self.S(2), self.S(2), self.S(5))
        holder.addWidget(field)
        self.box.addLayout(holder)

        def narrow(text: str) -> None:
            words = text.lower().split()
            for row in self.rows:
                row.setVisible(all(word in row.search for word in words))

        def pick() -> None:
            first = next((row for row in self.rows if not row.isHidden()), None)
            if first is not None:
                first.clicked.emit()

        field.textChanged.connect(narrow)
        field.returnPressed.connect(pick)
        self.field = field
        return field

    def row(self, text: str, slot, icon: str | None = None, keys: str = "", sub: str = "",
            checked: bool | None = None, enabled: bool = True, keep_open: bool | None = None,
            selected: bool | None = None) -> ClickFrame:
        """Uma linha. Com ``checked`` vira chave: ``slot`` recebe o novo valor e o menu continua aberto.

        Com ``selected`` é uma opção entre várias: a escolhida ganha a marca à direita.
        """
        S = self.S
        row = ClickFrame()
        row.setObjectName("poprow")
        row.text = text
        row.search = f"{text} {sub}".lower()
        row.checked = checked
        row.selected = selected
        row.setProperty("off", "false" if enabled else "true")
        if not enabled:
            row.setCursor(Qt.CursorShape.ArrowCursor)
        line = QHBoxLayout(row)
        line.setContentsMargins(S(8), S(6), S(8), S(6))
        line.setSpacing(S(9))
        if icon is not None:
            picture = QLabel()
            picture.setPixmap(ui.pixmap(icon, ui.TEXT if enabled else ui.FAINT, S(16)))
            picture.setFixedSize(S(16), S(16))
            line.addWidget(picture)
        texts = QVBoxLayout()
        texts.setSpacing(0)
        label = QLabel(text)
        label.setObjectName("poptext")
        label.setProperty("off", "false" if enabled else "true")
        texts.addWidget(label)
        if sub:
            detail = QLabel(sub)
            detail.setObjectName("popsub")
            texts.addWidget(detail)
        line.addLayout(texts, 1)
        if keys:
            cap = QLabel(keys)
            cap.setObjectName("keycap")
            line.addSpacing(S(10))
            line.addWidget(cap, 0, Qt.AlignmentFlag.AlignVCenter)
        row.switch = None
        if checked is not None:
            row.switch = Switch(checked, self.k, enabled)
            line.addSpacing(S(6))
            line.addWidget(row.switch)
        if selected is not None:
            mark = QLabel()
            mark.setFixedSize(S(14), S(14))
            if selected:
                mark.setPixmap(ui.pixmap("check", ui.ACCENT_HOVER, S(14)))
            line.addSpacing(S(6))
            line.addWidget(mark, 0, Qt.AlignmentFlag.AlignVCenter)
        stay = (checked is not None) if keep_open is None else keep_open

        def fire() -> None:
            if not enabled:
                return
            if checked is None:
                self.close()
                slot()
                return
            row.checked = not row.checked
            row.switch.set_on(row.checked)
            if not stay:
                self.close()
            slot(row.checked)

        row.clicked.connect(fire)
        self.rows.append(row)
        self._target.addWidget(row)
        return row

    def segments(self, text: str, options: list[tuple[str, object]], current, slot) -> None:
        """Uma escolha entre poucas opções, lado a lado."""
        S = self.S
        holder = QWidget()
        box = QVBoxLayout(holder)
        box.setContentsMargins(S(8), S(4), S(8), S(6))
        box.setSpacing(S(6))
        if text:
            label = QLabel(text)
            label.setObjectName("poptext")
            box.addWidget(label)
        line = QHBoxLayout()
        line.setSpacing(S(4))
        self.segment_buttons = []
        for caption, value in options:
            button = QToolButton()
            button.setObjectName("seg")
            button.setText(caption)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setProperty("current", "true" if value == current else "false")
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.clicked.connect(lambda _checked=False, value=value: (self.close(), slot(value)))
            line.addWidget(button)
            self.segment_buttons.append(button)
        box.addLayout(line)
        self.box.addWidget(holder)

    def labels(self) -> list[str]:
        return [row.text for row in self.rows]

    def trigger(self, text: str) -> None:
        next(row for row in self.rows if row.text == text).clicked.emit()

    def closeEvent(self, event) -> None:
        self.closed()
        super().closeEvent(event)

    def _place(self, x: int, y: int, size: QSize) -> None:
        at = QPoint(x, y)
        area = (QGuiApplication.screenAt(at) or QGuiApplication.primaryScreen()).availableGeometry()
        self.move(max(area.left() + 4, min(area.right() - size.width() - 4, x)),
                  max(area.top() + 4, min(area.bottom() - size.height() - 4, y)))
        self.show()

    def open_at(self, button: QWidget, above: bool = False, align_right: bool = False) -> None:
        self.ensurePolished()
        self.adjustSize()
        size = self.sizeHint()
        gap = self.S(6)
        x = button.width() - size.width() if align_right else 0
        corner = button.mapToGlobal(QPoint(x, -size.height() - gap if above else button.height() + gap))
        self._place(corner.x(), corner.y(), size)
        if self.field is not None:
            self.field.setFocus()

    def open_at_point(self, point: QPoint) -> None:
        self.ensurePolished()
        self.adjustSize()
        size = self.sizeHint()
        self._place(point.x() - size.width(), point.y() - size.height(), size)


class ResizeGrip(QWidget):
    """Canto superior esquerdo do painel: arrastar muda o tamanho."""

    dragged = Signal(int, int)
    released = Signal()

    def __init__(self, parent, size: int) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        self._origin: QPoint | None = None

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        unit = self.width() / 18
        painter.setPen(QPen(QColor(ui.FAINT), 1.3 * unit, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(8 * unit, 14 * unit), QPointF(14 * unit, 8 * unit))
        painter.drawLine(QPointF(8 * unit, 10.5 * unit), QPointF(10.5 * unit, 8 * unit))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.globalPosition().toPoint()

    def mouseMoveEvent(self, event) -> None:
        if self._origin is not None:
            delta = event.globalPosition().toPoint() - self._origin
            self.dragged.emit(delta.x(), delta.y())

    def mouseReleaseEvent(self, _event) -> None:
        if self._origin is not None:
            self._origin = None
            self.released.emit()


class ClaudeText(QLabel):
    """Resposta do Claude: texto corrido com Markdown, sem balão."""

    def __init__(self, text: str, width: int, pixels: int) -> None:
        super().__init__()
        self.setObjectName("claudetext")
        self.setFont(_font(pixels))
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.MarkdownText)
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        self.setOpenExternalLinks(True)
        self._width = width
        self.raw = ""
        self.set_text(text)

    def set_text(self, text: str) -> None:
        self.raw = text
        self.setText(text or "…")
        _fit(self, self._width)


class ToolGroup(QWidget):
    """As ações do Claude numa linha só. Clique para ver a lista completa."""

    def __init__(self, items: list[str], width: int, k: float) -> None:
        super().__init__()
        self.items: list[str] = []
        self._width = width
        self._pad = round(16 * k)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(2)
        self.head = QPushButton()
        self.head.setObjectName("tools")
        self.head.setCursor(Qt.CursorShape.PointingHandCursor)
        self.head.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.head.setFixedWidth(width)
        self.head.setToolTip("Clique para ver o que o Claude fez")
        self.head.clicked.connect(self._flip)
        self.body = QLabel()
        self.body.setObjectName("toolsbody")
        self.body.setWordWrap(True)
        self.body.setTextFormat(Qt.TextFormat.PlainText)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.hide()
        box.addWidget(self.head)
        box.addWidget(self.body)
        for item in items:
            self.items.append(item)
        self._update()

    @property
    def expanded(self) -> bool:
        return not self.body.isHidden()

    def add(self, text: str) -> None:
        self.items.append(text)
        self._update()

    def _flip(self) -> None:
        self.body.setVisible(not self.expanded)
        self._update()

    def _update(self) -> None:
        if not self.items:
            return
        count = len(self.items)
        prefix = ("▾  " if self.expanded else "▸  ") + (f"{count} ações  ·  " if count > 1 else "")
        self.head.ensurePolished()
        metrics = self.head.fontMetrics()
        room = self._width - self._pad - metrics.horizontalAdvance(prefix)
        last = " ".join(self.items[-1].split())
        self.head.setText(prefix + metrics.elidedText(last, Qt.TextElideMode.ElideRight, max(40, room)))
        if self.expanded:
            self.body.setText("\n".join("• " + (i if len(i) <= 600 else i[:599] + "…") for i in self.items))
            _fit(self.body, self._width - 4)


class ChatView(QScrollArea):
    link_clicked = Signal(str)

    def __init__(self, width: int, k: float) -> None:
        super().__init__()
        self.k = k
        self.content_width = width
        self.setObjectName("chatview")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)
        self.body = QWidget()
        self.body.setObjectName("chatbody")
        self.column = QVBoxLayout(self.body)
        self.column.setContentsMargins(2, round(6 * k), round(10 * k), round(6 * k))
        self.column.setSpacing(round(10 * k))
        self.thinking = QLabel("")
        self.thinking.setObjectName("thinking")
        self.thinking.hide()
        self.column.addWidget(self.thinking)
        self.column.addStretch(1)
        self.setWidget(self.body)
        self._stick = True
        bar = self.verticalScrollBar()
        bar.valueChanged.connect(lambda value: setattr(self, "_stick", value >= bar.maximum() - 4))
        bar.rangeChanged.connect(lambda _low, high: self._stick and bar.setValue(high))

    def _add(self, widget: QWidget, side: str = "left") -> None:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        if side == "right":
            row.addStretch(1)
        row.addWidget(widget)
        if side == "left":
            row.addStretch(1)
        self.column.insertLayout(self.column.count() - 2, row)
        self._stick = True

    def add_user(self, text: str, attachments: list[str], image: QImage | None) -> None:
        limit = int(self.content_width * 0.84)
        if image is not None and not image.isNull():
            picture = QLabel()
            pixmap = QPixmap.fromImage(image).scaledToWidth(
                min(limit, image.width()), Qt.TransformationMode.SmoothTransformation)
            picture.setPixmap(pixmap)
            picture.setFixedSize(pixmap.size())
            self._add(picture, "right")
        for label in attachments:
            chip = QLabel()
            chip.setObjectName("note")
            chip.ensurePolished()
            chip.setText(chip.fontMetrics().elidedText(f"📎 {label}", Qt.TextElideMode.ElideRight, limit))
            self._add(chip, "right")
        if text:
            bubble = QFrame()
            bubble.setObjectName("user")
            box = QHBoxLayout(bubble)
            pad = round(12 * self.k)
            box.setContentsMargins(pad, round(8 * self.k), pad, round(8 * self.k))
            label = QLabel(text)
            label.setFont(_font(round(13 * self.k)))
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            natural = label.fontMetrics().boundingRect(
                0, 0, limit - 2 * pad, 10000, int(Qt.TextFlag.TextWordWrap), text).width()
            _fit(label, max(12, min(limit - 2 * pad, natural + 6)))
            box.addWidget(label)
            self._add(bubble, "right")

    def add_claude(self, text: str) -> ClaudeText:
        widget = ClaudeText(text, self.content_width, round(13 * self.k))
        self._add(widget)
        return widget

    def add_tools(self, items: list[str]) -> ToolGroup:
        widget = ToolGroup(items, self.content_width, self.k)
        self._add(widget)
        return widget

    def add_note(self, text: str, rich: bool = False) -> None:
        label = QLabel(text if rich else html.escape(text))
        label.setObjectName("note")
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setWordWrap(True)
        label.linkActivated.connect(self.link_clicked.emit)
        _fit(label, self.content_width)
        self._add(label)

    def add_widget(self, widget: QWidget) -> None:
        self._add(widget)

    def set_thinking(self, text: str | None) -> None:
        self.thinking.setText(text or "")
        self.thinking.setVisible(bool(text))

    def clear(self) -> None:
        while self.column.count() > 2:
            row = self.column.takeAt(0).layout()
            _clear_layout(row)
            if row is not None:
                row.deleteLater()


class Companion(QWidget):
    ui_request = Signal(str, object)
    frame_ready = Signal(object)
    hotkey = Signal(str)
    notice = Signal(str)
    gesture_answer = Signal(int, bool)
    mic_event = Signal(object)

    def __init__(self, settings: Settings, chat=None) -> None:
        super().__init__()
        self.settings = settings
        self.state = ControlState(settings.claude_priority_seconds, settings.log_dir)
        self.camera = Camera(settings.camera_index, settings.camera_width, settings.camera_height)
        self.engine = GestureEngine(settings, self.camera, self.state)
        self.engine.frame_sink = self._on_frame
        self.speaker = Speaker(settings.tts_voice, settings.tts_rate, settings.tts_volume)
        self.transcriber = stt.Transcriber(settings)
        self.recorder = stt.Recorder(settings, self.transcriber, lambda *event: self.mic_event.emit(event))
        if chat is None:
            from .chat import ChatSession

            chat = ChatSession(settings)
        self.chat = chat
        self.store = ChatStore(settings.log_dir)
        self.chat_data = self.store.new()
        self.hotkeys = HotkeyListener()
        self.server: ipc.CompanionServer | None = None
        self.voice_on = settings.mascot_speak_replies

        self._approvals: list[tuple[int, str]] = []
        self._attachments: list[dict] = []
        self._stream: ClaudeText | None = None
        self._stream_msg: dict | None = None
        self._stream_dirty = False
        self._tools: ToolGroup | None = None
        self._empty: QWidget | None = None
        self._overlay: AnnotationOverlay | None = None
        self._mic_state = "idle"
        self._talk_until = 0.0
        self._happy_until = 0.0
        self._last_event = 0
        self._command_t = 0.0
        self._last_prompt: str | None = None
        self._foreign_hwnd = 0
        self._grip_start: tuple[int, int] | None = None
        self._quitting = False

        self.setWindowTitle(f"Claude Gesture - {NAME}")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips)  # dicas mesmo com a janela sem foco
        self._anchor: QPoint | None = None  # canto inferior direito da janela, que nunca sai do lugar sozinho
        self._frozen: QSize | None = None  # tamanho fixo da janela enquanto o painel é redimensionado
        self._syncing = False
        self._hold = False
        self.tips = HoverTips(self)
        QVBoxLayout(self)
        self._build()

        self.ui_request.connect(self._on_ui_request)
        self.frame_ready.connect(self._show_frame)
        self.hotkey.connect(self._on_hotkey)
        self.notice.connect(self._note)
        self.gesture_answer.connect(self._answer_approval)
        self.mic_event.connect(self._on_mic_event)
        self.chat.assistant_delta.connect(self._on_delta)
        self.chat.assistant_text.connect(self._on_assistant)
        self.chat.tool_used.connect(self._on_tool)
        self.chat.permission_requested.connect(self._on_permission)
        self.chat.permission_closed.connect(self._on_permission_closed)
        self.chat.turn_finished.connect(self._on_turn_finished)
        self.chat.busy_changed.connect(self._on_busy)
        self.chat.session_changed.connect(self._on_session)
        self.chat.catalog_changed.connect(self._on_catalog)
        self.chat.notice.connect(self._note)
        for sequence, step in (("Ctrl+=", 1), ("Ctrl++", 1), ("Ctrl+-", -1)):
            QShortcut(QKeySequence(sequence), self, activated=lambda step=step: self._step_scale(step))

        self._poll = QTimer(self)
        self._poll.timeout.connect(self._refresh)
        self._poll.start(100)
        self._stream_timer = QTimer(self)
        self._stream_timer.timeout.connect(self._flush_stream)
        self._stream_timer.start(60)
        self._balloon_timer = QTimer(self)
        self._balloon_timer.setSingleShot(True)
        self._balloon_timer.timeout.connect(self._hide_balloon)
        self._refresh()

    # ------------------------------------------------------------ montagem ----
    def S(self, value: float) -> int:
        return round(value * self.k)

    def _icon_button(self, name: str, tip: str, slot=None, size: int = 17, color: str = ui.MUTED,
                     keys: str = "") -> IconButton:
        button = IconButton(name, self.S(size), color, ui.TEXT if color in (ui.MUTED, ui.FAINT) else color)
        self.tips.attach(button, tip, keys)
        if slot is not None:
            button.clicked.connect(lambda _checked=False: slot())
        return button

    def _text_button(self, text: str, name: str, slot, tip: str = "") -> QToolButton:
        button = QToolButton()
        button.setText(text)
        button.setObjectName(name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if tip:
            self.tips.attach(button, tip)
        button.clicked.connect(lambda _checked=False: slot())
        return button

    def _limits(self) -> tuple[int, int, int, int]:
        """Largura e altura mínimas e máximas do painel, em pixels reais."""
        area = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        min_w, min_h = self.S(340), self.S(420)
        return (min_w, min_h, max(min_w, min(self.S(760), area.width() - 60)),
                max(min_h, area.height() - self.S(138) - 50))

    def _build(self) -> None:
        s = self.settings
        self.k = max(0.8, min(1.6, s.mascot_scale))
        S = self.S
        self.setStyleSheet(ui.stylesheet(self.k))
        self.tips.set_scale(self.k)
        min_w, min_h, max_w, max_h = self._limits()
        self.panel_w = max(min_w, min(max_w, S(s.mascot_panel_width)))
        self.panel_h = max(min_h, min(max_h, S(s.mascot_panel_height)))
        inner = self.panel_w - 2 * S(14)

        root = self.layout()
        root.setContentsMargins(S(16), S(14), S(16), S(6))
        root.setSpacing(2)
        root.addStretch(1)  # se a janela estiver maior que o conteúdo, ele fica embaixo, à direita

        self.panel = QFrame()
        self.panel.setObjectName("panel")
        self.panel.setFixedSize(self.panel_w, self.panel_h)
        shadow = QGraphicsDropShadowEffect(self.panel)
        shadow.setBlurRadius(30)
        shadow.setOffset(0, 5)
        shadow.setColor(QColor(0, 0, 0, 130))
        self.panel.setGraphicsEffect(shadow)
        box = QVBoxLayout(self.panel)
        box.setContentsMargins(S(14), S(10), S(14), S(12))
        box.setSpacing(S(8))

        # ---- cabeçalho (arrastar por ele move a janela): conversas | título e estado | ações
        self.header = DragBar()
        self.header.drag_started.connect(self._start_drag)
        header = QHBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(S(2))
        self.btn_list = self._icon_button("menu", "Conversas guardadas", self._toggle_list)
        header.addWidget(self.btn_list)
        titles = QVBoxLayout()
        titles.setContentsMargins(S(4), 0, 0, 0)
        titles.setSpacing(0)
        self.title = QLabel(NAME)
        self.title.setObjectName("title")
        self.status = QLabel("")
        self.status.setObjectName("status")
        titles.addWidget(self.title)
        titles.addWidget(self.status)
        header.addLayout(titles, 1)
        self.btn_new = self._icon_button("newchat", "Nova conversa", self._new_chat)
        header.addWidget(self.btn_new)
        self.btn_menu = self._icon_button("sliders", "Ajustes: gestos, voz e tamanho", self._show_settings_menu)
        header.addWidget(self.btn_menu)
        header.addWidget(self._icon_button("minimize", "Minimizar", lambda: self._set_panel(False),
                                           keys=_key(s.hotkey_mascot)))
        header.addWidget(self._icon_button("close", "Fechar o mascote", self.quit))
        box.addWidget(self.header)
        self._title_width = inner - 5 * S(30) - S(8)

        self.camera_view = QLabel()
        self.camera_view.setObjectName("camera")
        self.camera_size = (inner, min(S(180), inner * 9 // 16))
        self.camera_view.setFixedSize(*self.camera_size)
        self.camera_view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.camera_view.hide()
        box.addWidget(self.camera_view)

        self.pages = QStackedWidget()
        box.addWidget(self.pages, 1)

        # ---- página da conversa
        chat_page = QWidget()
        chat_box = QVBoxLayout(chat_page)
        chat_box.setContentsMargins(0, 0, 0, 0)
        chat_box.setSpacing(S(8))
        self.view = ChatView(inner - S(20), self.k)
        self.view.link_clicked.connect(self._open_link)
        chat_box.addWidget(self.view, 1)

        self.approval = QFrame()
        self.approval.setObjectName("approval")
        approval_box = QVBoxLayout(self.approval)
        approval_box.setContentsMargins(S(12), S(10), S(12), S(10))
        approval_box.setSpacing(S(8))
        self.approval_text = QLabel("")
        self.approval_text.setWordWrap(True)
        self.approval_text.setMaximumHeight(S(130))
        approval_box.addWidget(self.approval_text)
        row = QHBoxLayout()
        row.setSpacing(S(6))
        row.addWidget(self._text_button("Permitir", "primary", lambda: self._decide(True), "Permite só esta ação"))
        row.addWidget(self._text_button("Sempre", "ghost", lambda: self._decide(True, always=True),
                                        "Permite esta ferramenta até o fim da conversa"))
        row.addWidget(self._text_button("Negar", "ghost", lambda: self._decide(False), "Não executa esta ação"))
        row.addStretch(1)
        approval_box.addLayout(row)
        self.approval.hide()
        chat_box.addWidget(self.approval)

        # ---- compositor: anexos, texto e, embaixo, anexar à esquerda, microfone e enviar à direita
        self.composer = QFrame()
        self.composer.setObjectName("composer")
        composer_box = QVBoxLayout(self.composer)
        composer_box.setContentsMargins(S(8), S(9), S(8), S(8))
        composer_box.setSpacing(S(7))
        self.attach_row = QWidget()
        self.attach_box = QHBoxLayout(self.attach_row)
        self.attach_box.setContentsMargins(S(4), 0, 0, 0)
        self.attach_box.setSpacing(S(5))
        self.attach_box.addStretch(1)
        self.attach_row.hide()
        composer_box.addWidget(self.attach_row)
        self.input = InputEdit(S(13))
        self.input.submitted.connect(self._send)
        self.input.escaped.connect(lambda: self._set_panel(False))
        self.input.textChanged.connect(self._update_send)
        self.input.focus_changed.connect(self._composer_focus)
        field = QHBoxLayout()
        field.setContentsMargins(S(5), 0, 0, 0)
        field.addWidget(self.input)
        composer_box.addLayout(field)
        tools = QHBoxLayout()
        tools.setSpacing(S(6))
        round_size = 2 * S(15)  # o dobro do raio do estilo: fica redondo em qualquer escala
        self.btn_attach = self._icon_button("plus", "Anexar", self._show_attach_menu, 16)
        self.btn_attach.setObjectName("plus")
        self.btn_attach.setFixedSize(round_size, round_size)
        tools.addWidget(self.btn_attach)
        self.btn_skills = self._icon_button("spark", "Skills e comandos", self._show_skills_menu, 16)
        self.btn_skills.setObjectName("skills")
        self.btn_skills.setFixedSize(round_size, round_size)
        tools.addWidget(self.btn_skills)
        self.btn_model = QToolButton()
        self.btn_model.setObjectName("modelchip")
        self.btn_model.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_model.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_model.clicked.connect(lambda _checked=False: self._show_model_menu())
        self._chip_width = max(S(70), inner - 2 * S(8) - 4 * round_size - 5 * S(6) - S(6))
        tools.addWidget(self.btn_model)
        self.level = QProgressBar()
        self.level.setRange(0, 100)
        self.level.setTextVisible(False)
        self.level.setFixedSize(S(80), S(4))
        self.level.hide()
        tools.addWidget(self.level)
        self.mic_hint = QLabel("")
        self.mic_hint.setObjectName("hint")
        tools.addWidget(self.mic_hint, 1)
        self.btn_mic = self._icon_button("mic", "Falar", lambda: self.start_dictation(), 18,
                                         keys=_key(s.hotkey_mic))
        self.btn_mic.setObjectName("mic")
        self.btn_mic.setFixedSize(round_size, round_size)
        tools.addWidget(self.btn_mic)
        self.btn_send = self._icon_button("send", "Enviar", self._send_or_stop, 17, DARK, keys="Enter")
        self.btn_send.setObjectName("send")
        self.btn_send.setFixedSize(round_size, round_size)
        tools.addWidget(self.btn_send)
        composer_box.addLayout(tools)
        chat_box.addWidget(self.composer)
        self.pages.addWidget(chat_page)

        # ---- página de comandos
        info_page = QWidget()
        info_box = QVBoxLayout(info_page)
        info_box.setContentsMargins(0, 0, 0, 0)
        info_box.setSpacing(S(4))
        info_box.addLayout(self._page_header("Comandos"))
        self.info = QTextBrowser()
        self.info.setHtml(self._info_html())
        info_box.addWidget(self.info, 1)
        self.pages.addWidget(info_page)

        # ---- página das conversas guardadas
        list_page = QWidget()
        list_box = QVBoxLayout(list_page)
        list_box.setContentsMargins(0, 0, 0, 0)
        list_box.setSpacing(S(8))
        list_box.addLayout(self._page_header("Conversas"))
        self.btn_new_big = QPushButton("  Nova conversa")
        self.btn_new_big.setObjectName("newchat")
        self.btn_new_big.setIcon(ui.icon("plus", ui.ACCENT_HOVER, S(15)))
        self.btn_new_big.setIconSize(QSize(S(15), S(15)))
        self.btn_new_big.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new_big.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_new_big.clicked.connect(lambda _checked=False: self._new_chat())
        list_box.addWidget(self.btn_new_big)
        scroll = QScrollArea()
        scroll.setObjectName("chatview")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setObjectName("listbody")
        self.list_column = QVBoxLayout(holder)
        self.list_column.setContentsMargins(0, 0, S(8), 0)
        self.list_column.setSpacing(S(3))
        self.list_column.addStretch(1)
        scroll.setWidget(holder)
        list_box.addWidget(scroll, 1)
        self.pages.addWidget(list_page)
        self._list_width = inner - S(12)

        self.grip = ResizeGrip(self.panel, S(18))
        self.grip.move(0, 0)
        self.tips.attach(self.grip, "Arraste para mudar o tamanho do painel")
        self.grip.dragged.connect(self._on_grip)
        self.grip.released.connect(self._on_grip_done)
        self.grip.raise_()
        root.addWidget(self.panel, 0, Qt.AlignmentFlag.AlignRight)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(2)
        bottom.addStretch(1)
        self.balloon = QLabel("")
        self.balloon.setObjectName("balloon")
        self.balloon.setWordWrap(True)
        self.balloon.hide()
        bottom.addWidget(self.balloon, 0, Qt.AlignmentFlag.AlignBottom)
        self.mascot = MascotWidget(scale=self.k)
        self.tips.attach(self.mascot, "Clique: abre ou minimiza  ·  Arraste: move  ·  Botão direito: menu")
        self.mascot.clicked.connect(lambda: self._set_panel(not self.panel.isVisible()))
        self.mascot.drag_started.connect(self._start_drag)
        self.mascot.menu_requested.connect(self._show_menu)
        bottom.addWidget(self.mascot, 0, Qt.AlignmentFlag.AlignBottom)
        root.addLayout(bottom)

        self._set_mic_state(self._mic_state)
        self._refresh_attachments()
        self._render_chat()
        self._on_busy(self.chat.busy)
        self._on_catalog()

    def _page_header(self, title: str) -> QHBoxLayout:
        S = self.S
        row = QHBoxLayout()
        row.setSpacing(S(8))
        back = QToolButton()
        back.setObjectName("navbtn")
        back.setText("Voltar")
        back.setIcon(ui.icon("back", ui.MUTED, S(13)))
        back.setIconSize(QSize(S(13), S(13)))
        back.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        back.setCursor(Qt.CursorShape.PointingHandCursor)
        back.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        back.clicked.connect(lambda _checked=False: self._show_page(PAGE_CHAT))
        self.tips.attach(back, "Voltar para a conversa aberta")
        label = QLabel(title)
        label.setObjectName("pagetitle")
        row.addWidget(back)
        row.addWidget(label)
        row.addStretch(1)
        return row

    def _rebuild(self) -> None:
        """Remonta a interface (nova escala ou novo tamanho), mantendo a conversa e o lugar na tela."""
        was_open = self.panel.isVisible() or not self.isVisible()
        page = self.pages.currentIndex()
        draft = self.input.toPlainText()
        focused = self.input.hasFocus()
        self.tips.hide()
        self._hold = True  # a janela só muda de tamanho uma vez, no fim
        self._frozen = None
        self.setUpdatesEnabled(False)
        try:
            _clear_layout(self.layout())
            self._build()
            self.input.setPlainText(draft)
            self._show_page(page)
            self.panel.setVisible(was_open)
            if self._approvals:
                self._fill_approval()
        finally:
            self._hold = False
            self.setUpdatesEnabled(True)
        self._sync_geometry()
        if focused:
            self.input.setFocus()
        self._refresh()

    def _info_html(self) -> str:
        s = self.settings
        commands = {"mic": "liga o microfone", "chat": "abre o chat", "mascot": "mostra ou minimiza o mascote",
                    "annotate": "marca a tela"}

        def rows(pairs) -> str:
            return "".join(
                f"<tr><td style='padding:3px 10px 3px 0; color:{ui.ACCENT_HOVER}; white-space:nowrap'><b>{a}</b></td>"
                f"<td style='padding:3px 0'>{b}</td></tr>" for a, b in pairs
            )

        poses = [
            (POSE_PT.get(pose, pose).capitalize(), commands.get(command, command))
            for pose, command in s.mascot_gesture_commands.items()
        ]
        sections = [
            ("Falar com o Claude", [
                (_key(s.hotkey_mic), "Liga o <b>microfone</b>. A mensagem é enviada quando você para de falar "
                                     "(1 s de silêncio; em falas longas, até 2 s). Aperte de novo para "
                                     "enviar na hora."),
                (_key(s.hotkey_chat), "Abre o <b>chat</b> com o cursor no campo de texto."),
                (_key(s.hotkey_annotate), "<b>Marca a tela</b>: arraste sobre o que interessa, comente e envie."),
                (_key(s.hotkey_selection), "Anexa o <b>texto selecionado</b> em qualquer programa."),
                ("Enter / Shift+Enter", "Envia a mensagem / quebra a linha."),
            ]),
            ("Janela", [
                (_key(s.hotkey_mascot), "Mostra ou minimiza o mascote."),
                ("Esc", "Minimiza o painel."),
                ("Ctrl +  /  Ctrl -", "Aumenta ou diminui a interface."),
                ("Canto de cima, à esquerda", "Arraste para mudar o tamanho do painel."),
                ("Cabeçalho ou mascote", "Arraste para mover a janela."),
                ("Ajustes  >  Abrir com o Windows", "O mascote abre sozinho quando você liga o computador."),
                (_key(s.hotkey_toggle_gestures), "Liga ou desliga os gestos."),
                (_key(s.hotkey_pause_claude), "Pausa ou libera o controle do Claude."),
            ]),
            ("Gestos do mouse", [
                ("Mão aberta", "Move o cursor com o indicador."),
                ("Médio + polegar", "Clique esquerdo."),
                ("Anelar + polegar", "Clique direito."),
                ("Punho fechado", "Segura e arrasta. Abra a mão para soltar."),
                ("Pinça (indicador + polegar)", "Rola: aproxime ou afaste a mão da câmera."),
                ("Polegar para o lado, mão fechada", "Troca o botão do punho (esquerdo / meio)."),
            ]),
            ("Gestos de comando (segure meio segundo)", poses or [("—", "Nenhum configurado.")]),
            ("Responder ao Claude com a mão", [
                ("Joinha", "Sim / permitir."),
                ("Polegar para baixo", "Não / negar."),
                ("Mão aberta", "Parar."),
            ]),
            ("O que o Claude pode fazer", [
                ("Sem perguntar", "Ver a tela, ler arquivos, rodar comandos que só consultam, listar janelas "
                                  "e processos, pesquisar na web."),
                ("Com a sua aprovação", "Comandos que alteram algo, editar arquivos, clicar, digitar, usar a "
                                        "área de transferência e a webcam, abrir e encerrar programas."),
            ]),
        ]
        body = "".join(
            f"<p style='margin:12px 0 4px 0; color:{ui.MUTED}'><b>{title.upper()}</b></p><table>{rows(pairs)}</table>"
            for title, pairs in sections
        )
        return (
            body
            + f"<p style='color:{ui.FAINT}; margin-top:12px'>A voz é transcrita neste computador (Whisper); o áudio "
            "não sai dele. O chat usa o seu login do Claude Code e é separado do app. As conversas ficam "
            "guardadas só neste computador, em logs/chats.</p>"
        )

    # ------------------------------------------------------- tamanho e posição ----
    def place_initial(self) -> None:
        area = QGuiApplication.primaryScreen().availableGeometry()
        self._anchor = QPoint(area.right() - 2, area.bottom() - 4)
        self._sync_geometry()

    def _sync_geometry(self) -> None:
        """Ajusta a janela ao conteúdo num passo só (posição e tamanho juntos), com o canto inferior
        direito parado: tudo o que cresce, cresce para cima e para a esquerda, e o mascote não se mexe."""
        if self._hold or self._anchor is None:
            return
        layout = self.layout()
        layout.activate()
        size = self._frozen or layout.sizeHint()
        rect = QRect(self._anchor.x() - size.width(), self._anchor.y() - size.height(), size.width(), size.height())
        if rect == self.geometry():
            return
        self._syncing = True
        try:
            self.setGeometry(rect)
        finally:
            self._syncing = False
        if self.isVisible():
            self.repaint()  # desenha já no tamanho novo, sem um quadro com o conteúdo antigo fora do lugar

    def event(self, event) -> bool:
        result = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest:
            self._sync_geometry()
        return result

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        if not self._syncing and not self._hold and self._anchor is not None and self._frozen is None:
            geometry = self.geometry()  # o usuário arrastou a janela: o canto passa a ser o novo lugar
            self._anchor = QPoint(geometry.x() + geometry.width(), geometry.y() + geometry.height())

    def _set_panel(self, visible: bool) -> None:
        self.tips.hide()
        self.panel.setVisible(visible)
        if visible:
            self.balloon.hide()
        self._sync_geometry()

    def _hide_balloon(self) -> None:
        self.balloon.hide()
        self._sync_geometry()

    def _start_drag(self) -> None:
        self.tips.hide()
        handle = self.windowHandle()
        if handle is not None:
            handle.startSystemMove()

    def _on_grip(self, dx: int, dy: int) -> None:
        min_w, min_h, max_w, max_h = self._limits()
        if self._grip_start is None:
            self._grip_start = (self.panel_w, self.panel_h)
            self.tips.hide()
            # A janela cresce uma vez só, até caber o maior painel. Durante o arrasto ela não muda:
            # só o painel muda dentro dela. Assim o mascote não sai do lugar nem treme.
            hint = self.layout().sizeHint()
            self._frozen = QSize(hint.width() - self.panel_w + max_w, hint.height() - self.panel_h + max_h)
            effect = self.panel.graphicsEffect()
            if effect is not None:
                effect.setEnabled(False)  # a sombra é cara de redesenhar a cada movimento
            self._sync_geometry()
        self.panel_w = max(min_w, min(max_w, self._grip_start[0] - dx))
        self.panel_h = max(min_h, min(max_h, self._grip_start[1] - dy))
        self.panel.setFixedSize(self.panel_w, self.panel_h)

    def _on_grip_done(self) -> None:
        self._grip_start = None
        self.settings.mascot_panel_width = round(self.panel_w / self.k)
        self.settings.mascot_panel_height = round(self.panel_h / self.k)
        self._save_ui()
        QTimer.singleShot(0, self._rebuild)  # os textos se ajustam à nova largura e a janela volta a servir

    def set_scale(self, scale: float) -> None:
        scale = max(0.8, min(1.6, round(scale, 2)))
        if abs(scale - self.settings.mascot_scale) < 0.005:
            return
        self.settings.mascot_scale = scale
        self._save_ui()
        self._rebuild()

    def _step_scale(self, step: int) -> None:
        nearest = min(range(len(SCALES)), key=lambda i: abs(SCALES[i] - self.settings.mascot_scale))
        self.set_scale(SCALES[max(0, min(len(SCALES) - 1, nearest + step))])

    def _save_ui(self) -> None:
        try:
            save_settings({
                "mascot_scale": self.settings.mascot_scale,
                "mascot_panel_width": self.settings.mascot_panel_width,
                "mascot_panel_height": self.settings.mascot_panel_height,
                "mascot_speak_replies": self.voice_on,
            })
        except (OSError, ValueError) as exc:
            print(f"[mascote] não gravei o config.json: {exc}", file=sys.stderr)

    # ---------------------------------------------------------------- menus ----
    def _open_popover(self, menu: Popover, button: QWidget, above: bool = False, align_right: bool = False) -> None:
        self.tips.hide()
        button.setProperty("active", "true")
        _repolish(button)

        def closed() -> None:
            try:
                button.setProperty("active", "false")
                _repolish(button)
            except RuntimeError:  # o botão já foi trocado numa remontagem
                pass

        menu.closed = closed
        menu.open_at(button, above, align_right)

    def _settings_menu(self) -> Popover:
        s = self.settings
        menu = Popover(self, self.k, self.S(264))
        running = self.engine.running
        menu.title("Gestos")
        menu.row("Gestos pela webcam", lambda _value: self._toggle_gestures(), "hand",
                 _key(s.hotkey_toggle_gestures), checked=running, keep_open=False)
        menu.row("Gestos movem o mouse", lambda value: self.engine.set_control(value), "cursor",
                 checked=self.engine.control_enabled, enabled=running)
        menu.row("Mostrar a câmera", lambda value: setattr(self.engine, "show_preview", bool(value)), "camera",
                 checked=self.engine.show_preview, enabled=running)
        menu.separator()
        menu.title("Chat")
        menu.row("Ler as respostas em voz alta", self._set_voice, "volume", checked=self.voice_on)
        menu.row("Usar skills", lambda value: self._set_chat_option("chat_skills", value), "spark",
                 checked=s.chat_skills)
        if self.chat.provider == "claude":
            menu.row("MCPs da conta do Claude", lambda value: self._set_chat_option("chat_user_mcps", value), "plug",
                     sub="Mais ferramentas, mais uso do plano", checked=s.chat_user_mcps)
        menu.row("Pausar a IA", lambda _value: self._toggle_pause(), "pause",
                 _key(s.hotkey_pause_claude), checked=self.state.paused)
        menu.separator()
        menu.segments("Tamanho da interface", [(f"{round(value * 100)}%", value) for value in SCALES],
                      min(SCALES, key=lambda value: abs(value - s.mascot_scale)), self.set_scale)
        menu.separator()
        menu.row("Abrir com o Windows", self._set_autostart, "power", checked=shortcuts.exists("startup"))
        menu.row("Comandos e atalhos", self.show_commands, "help")
        return menu

    def _set_chat_option(self, key: str, value: bool) -> None:
        """Liga ou desliga uma opção do chat e reabre a conexão com o provedor, mantendo a conversa."""
        setattr(self.settings, key, bool(value))
        try:
            save_settings({key: bool(value)})
        except (OSError, ValueError) as exc:
            print(f"[mascote] não gravei o config.json: {exc}", file=sys.stderr)
        self.chat.reload()

    def _set_autostart(self, enabled: bool) -> None:
        """Liga ou desliga o atalho na pasta Inicializar do Windows (abre só o mascote, minimizado)."""
        try:
            if enabled:
                shortcuts.create("startup")
            else:
                shortcuts.remove("startup")
        except shortcuts.ShortcutError as exc:
            self._note(f"Não consegui mudar a abertura com o Windows: {exc}")
            return
        self._hint("Vou abrir junto com o Windows, só o mascote." if enabled else "Não abro mais com o Windows.")

    def _show_settings_menu(self) -> None:
        self._open_popover(self._settings_menu(), self.btn_menu, align_right=True)

    def _attach_menu(self) -> Popover:
        s = self.settings
        menu = Popover(self, self.k, self.S(250))
        menu.row("Marcar a tela", self.start_annotation, "mark", _key(s.hotkey_annotate),
                 "Arraste sobre o que interessa e comente")
        menu.row("Usar o texto selecionado", self.use_selection, "text", _key(s.hotkey_selection),
                 "Do programa que você estava usando")
        return menu

    def _show_attach_menu(self) -> None:
        self._open_popover(self._attach_menu(), self.btn_attach, above=True)

    # ------------------------------------------------- IA, modelo e skills ----
    def _on_catalog(self) -> None:
        """Mudou o provedor, a lista de modelos ou a escolha: atualiza o botão do compositor."""
        chat = self.chat
        model = chat.current_model()
        name = (model.short or model.label) if model else chat.label
        effort = chat.effort
        if not effort and model is not None and model.default_effort in model.efforts:
            effort = model.default_effort
        parts = ([] if chat.provider == "claude" and model else [chat.label]) + ([name] if model else [])
        if effort and model is not None and model.efforts:
            parts.append(EFFORTS.get(effort, effort))
        full = " · ".join(parts)
        self.btn_model.ensurePolished()
        self.btn_model.setText(self.btn_model.fontMetrics().elidedText(
            full, Qt.TextElideMode.ElideRight, self._chip_width - self.S(16)))
        detail = f"{chat.label}: {model.label}" if model else chat.label
        self.tips.attach(self.btn_model, f"{detail}  ·  clique para trocar a IA, o modelo e a inteligência")
        self._update_placeholder()

    def _model_menu(self) -> Popover:
        chat = self.chat
        menu = Popover(self, self.k, self.S(300))
        catalog = chat.catalog()
        menu.title("IA")
        for status in chat.provider_list():
            current = status.id == chat.provider
            sub = status.reason or (catalog.account if current else "")
            menu.row(status.label, lambda provider=status.id: self._pick_provider(provider), sub=sub,
                     enabled=status.available or current, selected=current)
        menu.separator()
        menu.title("Modelo")
        chosen = chat.current_model()
        if catalog.models:
            menu.begin_list(self.S(210))
            for model in sorted(catalog.models, key=lambda m: m.extra):  # versões antigas no fim
                menu.row(model.label, lambda model_id=model.id: self.chat.set_model(model_id),
                         sub=model.description, selected=chosen is not None and model.id == chosen.id)
            menu.end_list()
        else:
            status = next((s for s in chat.provider_list() if s.id == chat.provider), None)
            waiting = status.reason if status is not None and not status.available else "Procurando os modelos…"
            menu.row(waiting or "Nenhum modelo encontrado", lambda: None, enabled=False)
        efforts = chat.efforts()
        if efforts:
            current = chat.effort
            if not current and chosen is not None and chosen.default_effort in efforts:
                current = chosen.default_effort
            options = [(EFFORTS.get(level, level), level) for level in efforts]
            if not (chosen is not None and chosen.default_effort in efforts):
                options.insert(0, (EFFORTS[""], ""))
            menu.separator()
            menu.segments("Inteligência", options, current, self.chat.set_effort)
        menu.separator()
        menu.row("Procurar de novo", self.chat.refresh, "refresh", sub="IAs instaladas e modelos disponíveis")
        return menu

    def _show_model_menu(self) -> None:
        self._open_popover(self._model_menu(), self.btn_model, above=True)

    def _pick_provider(self, provider: str) -> None:
        if provider == self.chat.provider:
            return
        if self.chat.busy:
            self._hint("Espere a resposta terminar para trocar a IA.")
            return
        if self.chat_data["messages"]:  # a memória da conversa fica na IA que a criou: a outra começa do zero
            self._leave_chat()
            self.chat_data = self.store.new()
            self._stream_msg = None
            self._render_chat()
            self._show_page(PAGE_CHAT)
        if self.chat.set_provider(provider):
            self._hint(f"Agora quem responde é o {self.chat.label}.")

    def _skills_menu(self) -> Popover:
        menu = Popover(self, self.k, self.S(300))
        skills = self.chat.skills()
        if not skills:
            menu.row("Nenhuma skill encontrada", lambda: None, "spark", enabled=False,
                     sub="Ligue “Usar skills” em Ajustes" if not self.settings.chat_skills else
                     f"O {self.chat.label} não tem skills instaladas")
            return menu
        if len(skills) > 8:
            menu.filter_field("Procurar skill ou comando")
        menu.begin_list(self.S(300))
        for skill in sorted(skills, key=lambda item: (item.kind != "command", item.name.lower())):
            description = " ".join(skill.description.split())
            menu.row(f"/{skill.name}", lambda name=skill.name: self._use_skill(name),
                     sub=description if len(description) <= 64 else description[:63] + "…")
        menu.end_list()
        return menu

    def _show_skills_menu(self) -> None:
        self._open_popover(self._skills_menu(), self.btn_skills, above=True)

    def _use_skill(self, name: str) -> None:
        """Põe a skill no começo da mensagem; o usuário completa o pedido e envia."""
        draft = re.sub(r"^/[\w.:-]+\s*", "", self.input.toPlainText())
        self.input.setPlainText(f"/{name} {draft}")
        cursor = self.input.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.input.setTextCursor(cursor)
        self.input.setFocus()

    def _mascot_menu(self) -> Popover:
        s = self.settings
        menu = Popover(self, self.k, self.S(220))
        menu.row("Abrir o chat", self.open_chat, "chat", _key(s.hotkey_chat))
        menu.row("Falar", lambda: self.start_dictation(), "mic", _key(s.hotkey_mic))
        menu.row("Marcar a tela", self.start_annotation, "mark", _key(s.hotkey_annotate))
        menu.row("Nova conversa", lambda: (self._set_panel(True), self._new_chat()), "newchat")
        menu.row("Conversas", lambda: (self._set_panel(True), self._show_page(PAGE_LIST)), "menu")
        menu.separator()
        menu.row("Desligar os gestos" if self.engine.running else "Ligar os gestos", self._toggle_gestures, "hand",
                 _key(s.hotkey_toggle_gestures))
        menu.row("Liberar a IA" if self.state.paused else "Pausar a IA", self._toggle_pause, "pause",
                 _key(s.hotkey_pause_claude))
        menu.row("Comandos e atalhos", self.show_commands, "help")
        menu.separator()
        menu.row("Fechar o mascote", self.quit, "power")
        return menu

    def _show_menu(self, pos: QPoint) -> None:
        self.tips.hide()
        self._mascot_menu().open_at_point(pos)

    def _toggle_list(self) -> None:
        self._show_page(PAGE_CHAT if self.pages.currentIndex() == PAGE_LIST else PAGE_LIST)

    def _show_page(self, page: int) -> None:
        if page == PAGE_LIST:
            self._render_list()
        self.pages.setCurrentIndex(page)
        self.btn_list.setProperty("active", "true" if page == PAGE_LIST else "false")
        _repolish(self.btn_list)
        self.tips.attach(self.btn_list, "Voltar para a conversa" if page == PAGE_LIST else "Conversas guardadas")

    def show_commands(self) -> None:
        self._set_panel(True)
        self._show_page(PAGE_INFO)

    def _open_link(self, url: str) -> None:
        if url.startswith("ms-settings:"):
            os.startfile(url)

    # ------------------------------------------------------------ conversas ----
    def transcript_text(self) -> str:
        lines = []
        for message in self.chat_data["messages"]:
            if message["role"] == "tools":
                lines.extend(message["items"])
            else:
                lines.extend(message.get("attachments") or [])
                lines.append(re.sub(r"<[^>]+>", "", message.get("text", "")))
        return "\n".join(lines)

    def _render_chat(self) -> None:
        streaming = self._stream_msg
        self.view.clear()
        self._stream = self._stream_msg = self._tools = self._empty = None
        messages = self.chat_data["messages"]
        if not messages:
            self._show_empty()
        for message in messages:
            self._render(message)
        if streaming is not None and messages and messages[-1] is streaming:
            self._stream_msg = streaming  # a resposta em andamento continua no mesmo bloco
        else:
            self._stream = None

    def _show_empty(self) -> None:
        S = self.S
        width = self.view.content_width - S(12)
        holder = QWidget()
        box = QVBoxLayout(holder)
        box.setContentsMargins(S(6), S(22), S(6), 0)
        box.setSpacing(S(7))
        hello = QLabel("Como posso ajudar?")
        hello.setObjectName("hello")
        box.addWidget(hello)
        tip = QLabel("Escreva, fale ou marque algo na tela. Eu vejo a tela, rodo comandos e mexo no computador "
                     "com a sua aprovação.")
        tip.setObjectName("note")
        tip.setWordWrap(True)
        _fit(tip, width)
        box.addWidget(tip)
        box.addSpacing(S(8))
        for text, slot in (
            ("O que tem na minha tela agora?", lambda: self._suggest("O que tem na minha tela agora?")),
            ("Marcar algo na tela e comentar", self.start_annotation),
            ("Falar em vez de digitar", lambda: self.start_dictation()),
        ):
            button = QPushButton(text)
            button.setObjectName("suggest")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setFixedWidth(width)
            button.clicked.connect(lambda _checked=False, slot=slot: slot())
            box.addWidget(button)
        self._empty = holder
        self.view.add_widget(holder)

    def _suggest(self, text: str) -> None:
        self.input.setPlainText(text)
        self._send()

    def _render(self, message: dict) -> None:
        if self._empty is not None:
            self.view.clear()
            self._empty = None
        role = message["role"]
        if role != "tools":
            self._tools = None
        if role == "user":
            image = QImage(message["image"]) if message.get("image") else None
            self.view.add_user(message.get("text", ""), message.get("attachments") or [], image)
        elif role == "claude":
            self._stream = self.view.add_claude(message.get("text", ""))
        elif role == "tools":
            self._tools = self.view.add_tools(message["items"])
        else:
            self.view.add_note(message.get("text", ""), bool(message.get("rich")))

    def _push(self, message: dict) -> None:
        self.chat_data["messages"].append(message)
        self._render(message)

    def _save(self) -> None:
        try:
            self.store.save(self.chat_data)
        except OSError as exc:
            print(f"[mascote] não gravei a conversa: {exc}", file=sys.stderr)

    def _note(self, text: str, rich: bool = False) -> None:
        self._flush_stream()
        self._stream = self._stream_msg = None
        self._push({"role": "note", "text": text, "rich": rich})

    def _render_list(self) -> None:
        S = self.S
        while self.list_column.count() > 1:
            _discard(self.list_column.takeAt(0).widget())
        chats = self.store.list()
        if not chats:
            empty = QLabel("Nenhuma conversa guardada ainda. O que você conversar aqui aparece nesta lista.")
            empty.setObjectName("note")
            empty.setWordWrap(True)
            _fit(empty, self._list_width)
            self.list_column.insertWidget(0, empty)
        group = None
        for entry in chats:
            current = entry["id"] == self.chat_data["id"]
            name = day_group(entry["updated"])
            if name != group:  # conversas agrupadas por dia: Hoje, Ontem, Anteriores
                label = QLabel(name.upper())
                label.setObjectName("section")
                label.setContentsMargins(S(10), 0 if group is None else S(8), 0, S(2))
                self.list_column.insertWidget(self.list_column.count() - 1, label)
                group = name
            item = ClickFrame()
            item.setObjectName("chatitem")
            item.setProperty("current", "true" if current else "false")
            item.setProperty("chat_id", entry["id"])
            item.setFixedWidth(self._list_width)
            row = QHBoxLayout(item)
            row.setContentsMargins(S(10), S(7), S(6), S(7))
            row.setSpacing(S(6))
            texts = QVBoxLayout()
            texts.setSpacing(1)
            title = QLabel()
            title.setObjectName("itemtitle")
            title.ensurePolished()
            title.setText(title.fontMetrics().elidedText(
                entry["title"], Qt.TextElideMode.ElideRight, self._list_width - S(92)))
            title.setToolTip(entry["title"])
            count = entry.get("count", 0)
            meta = QHBoxLayout()
            meta.setSpacing(S(6))
            date = QLabel(f"{when(entry['updated'])}  ·  {count} {'mensagem' if count == 1 else 'mensagens'}")
            date.setObjectName("itemdate")
            meta.addWidget(date)
            if current:
                here = QLabel("aberta agora")
                here.setObjectName("itemnow")
                meta.addWidget(here)
            meta.addStretch(1)
            texts.addWidget(title)
            texts.addLayout(meta)
            row.addLayout(texts, 1)
            delete = self._icon_button("trash", "Apagar esta conversa", None, 14, ui.FAINT)
            delete.setObjectName("delete")
            delete.clicked.connect(lambda _checked=False, b=delete, i=entry["id"]: self._ask_delete(b, i))
            row.addWidget(delete)
            item.delete_button = delete
            item.clicked.connect(lambda i=entry["id"]: self._open_chat(i))
            self.list_column.insertWidget(self.list_column.count() - 1, item)

    def _ask_delete(self, button: QToolButton, chat_id: str) -> None:
        """Primeiro clique arma ("Apagar?"), o segundo apaga. Sem o segundo, desarma sozinho."""
        if button.property("armed") == "true":
            self._delete_chat(chat_id)
            return
        button.setProperty("armed", "true")
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        button.setText("Apagar?")
        _repolish(button)
        self.tips.attach(button, "Clique de novo para apagar. Não dá para desfazer.")
        QTimer.singleShot(3500, lambda: self._disarm(button))

    def _disarm(self, button: QToolButton) -> None:
        try:
            if button.property("armed") == "true":
                button.setProperty("armed", "false")
                button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
                _repolish(button)
                self.tips.attach(button, "Apagar esta conversa")
        except RuntimeError:  # a lista já foi refeita
            pass

    def _leave_chat(self) -> None:
        if self.chat.busy:
            self.chat.interrupt()
        self.speaker.stop()
        self._talk_until = 0.0
        self._save()
        self._attachments = []
        self._refresh_attachments()

    def _new_chat(self) -> None:
        self._leave_chat()
        self.chat.reset()
        self.chat_data = self.store.new()
        self._stream_msg = None
        self._render_chat()
        self._show_page(PAGE_CHAT)
        self.input.setFocus()

    def _open_chat(self, chat_id: str) -> None:
        if chat_id == self.chat_data["id"]:
            self._show_page(PAGE_CHAT)
            return
        data = self.store.load(chat_id)
        if data is None:
            self._render_list()
            return
        self._leave_chat()
        # A IA que criou a conversa a retoma com a memória dela. Conversas antigas eram todas do Claude.
        self.chat.reset(data.get("session_id"), data.get("provider") or "claude")
        self.chat_data = data
        self._stream_msg = None
        self._render_chat()
        self._show_page(PAGE_CHAT)

    def _delete_chat(self, chat_id: str) -> None:
        if chat_id == self.chat_data["id"]:
            self.chat_data["messages"] = []  # para não regravar o que acabou de ser apagado
            self._leave_chat()
            self.chat.reset()
            self.chat_data = self.store.new()
            self._stream_msg = None
            self._render_chat()
        self.store.delete(chat_id)
        self._render_list()

    def _on_session(self, session_id: str) -> None:
        self.chat_data["session_id"] = session_id
        self.chat_data["provider"] = self.chat.provider
        self._save()

    # --------------------------------------------------------------- chat ----
    def _send_or_stop(self) -> None:
        if self.chat.busy:
            self.chat.interrupt()
        else:
            self._send()

    def _send(self) -> None:
        text = self.input.toPlainText().strip()
        if self.chat.busy or (not text and not self._attachments):
            return
        parts = [item["text"] for item in self._attachments]
        images = [image for item in self._attachments for image in item["images"]]
        message = {"role": "user", "text": text, "attachments": [item["label"] for item in self._attachments]}
        preview = next((item["preview"] for item in self._attachments if item.get("preview") is not None), None)
        if preview is not None:
            path = self.store.image_path(self.chat_data["id"], len(self.chat_data["messages"]))
            if preview.save(path, "JPG", 85):
                message["image"] = path
        if text:
            parts.append(text)
        self.input.clear()
        self._attachments = []
        self._refresh_attachments()
        self._stream = self._stream_msg = None
        self.speaker.stop()
        self._push(message)
        self._save()
        self.chat.send("\n\n".join(parts), images)

    def _on_busy(self, busy: bool) -> None:
        self.btn_send.set_icon("stop" if busy else "send", DARK, DARK)
        self.tips.attach(self.btn_send, "Parar a resposta" if busy else "Enviar", "" if busy else "Enter")
        self.btn_send.setProperty("mode", "stop" if busy else "send")
        self.view.set_thinking("Pensando…" if busy else None)
        self._update_send()

    def _update_send(self) -> None:
        ready = bool(self.input.toPlainText().strip() or self._attachments)
        self.btn_send.setEnabled(self.chat.busy or ready)

    def _composer_focus(self, focused: bool) -> None:
        self.composer.setProperty("focused", "true" if focused else "false")
        _repolish(self.composer)

    def _flush_stream(self) -> None:
        if self._stream_dirty and self._stream is not None and self._stream_msg is not None:
            self._stream_dirty = False
            self._stream.set_text(self._stream_msg["text"])

    def _on_delta(self, piece: str) -> None:
        if not piece:
            return
        if self._stream_msg is None:
            self._stream_msg = {"role": "claude", "text": ""}
            self._push(self._stream_msg)
        self._stream_msg["text"] += piece
        self._stream_dirty = True  # a tela é atualizada pelo temporizador, não a cada pedaço
        self.view.set_thinking(None)

    def _on_assistant(self, text: str) -> None:
        if self._stream_msg is None:
            self._stream_msg = {"role": "claude", "text": text}
            self._push(self._stream_msg)
        else:
            self._stream_msg["text"] = text
            if self._stream is not None:
                self._stream.set_text(text)
        self._stream = self._stream_msg = None
        self._stream_dirty = False
        if not self.panel.isVisible():
            self._say(text)
        if self.voice_on:
            self._speak(text)
        if self.chat.busy:
            self.view.set_thinking("Pensando…")

    def _on_tool(self, text: str) -> None:
        self._flush_stream()
        self._stream = self._stream_msg = None
        messages = self.chat_data["messages"]
        if messages and messages[-1]["role"] == "tools" and self._tools is not None:
            messages[-1]["items"].append(text)
            self._tools.add(text)
        else:
            self._push({"role": "tools", "items": [text]})
        if self.chat.busy:
            short = " ".join(text.split())
            self.view.set_thinking((short[:46] + "…") if len(short) > 47 else short + "…")

    def _speak(self, text: str) -> None:
        spoken = re.sub(r"```.*?```", " (trecho de código) ", text, flags=re.S)
        spoken = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", spoken)
        spoken = re.sub(r"[*_`#>|]", "", spoken).strip()
        if not spoken or self.recorder.active:
            return
        try:
            self.speaker.speak(spoken[:700], wait=False)
            self._talk_until = time.monotonic() + min(40.0, 1.0 + len(spoken[:700]) / 13)
        except SpeechError as exc:
            self._note(f"Não consegui falar: {exc}")

    def _on_turn_finished(self, error: bool, detail: str) -> None:
        self._flush_stream()
        self._stream = self._stream_msg = None
        if error:
            self._note(f"O chat falhou: {detail or 'erro desconhecido'}")
            if not self.panel.isVisible():
                self._say("O chat falhou. Abra o painel para ver o motivo.")
        self._save()

    # ------------------------------------------------------------- anexos ----
    def _refresh_attachments(self) -> None:
        while self.attach_box.count() > 1:
            _discard(self.attach_box.takeAt(0).widget())
        for index, item in enumerate(self._attachments):
            label = item["label"] if len(item["label"]) <= 30 else item["label"][:29] + "…"
            chip = self._text_button(f"📎 {label}   ✕", "attach",
                                     lambda i=index: self._remove_attachment(i), "Clique para remover")
            self.attach_box.insertWidget(self.attach_box.count() - 1, chip)
        self.attach_row.setVisible(bool(self._attachments))
        self._update_placeholder()
        self._update_send()

    def _update_placeholder(self) -> None:
        texts = {"listening": "Ouvindo… pode falar.", "speech": "Ouvindo… envio quando você parar.",
                 "transcribing": "Transcrevendo…"}
        self.input.setPlaceholderText(texts.get(
            self._mic_state, "Diga o que fazer com o anexo…" if self._attachments else f"Fale com o {self.chat.label}…"))

    def _remove_attachment(self, index: int) -> None:
        if 0 <= index < len(self._attachments):
            del self._attachments[index]
            self._refresh_attachments()

    def attach(self, label: str, text: str, images: list[bytes] | None = None, preview=None) -> None:
        self._attachments.append({"label": label, "text": text, "images": images or [], "preview": preview})
        self._refresh_attachments()

    # ---------------------------------------------------- marcar a tela ----
    def start_annotation(self) -> None:
        if self._overlay is not None:
            return
        target = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        self.hide()  # o mascote não entra na captura
        QTimer.singleShot(160, lambda: self._open_overlay(target))

    def _open_overlay(self, target) -> None:
        overlay = AnnotationOverlay(target)
        overlay.finished.connect(self._on_annotation)
        self._overlay = overlay
        overlay.show()
        overlay.raise_()
        _force_foreground(int(overlay.winId()))
        overlay.activateWindow()
        overlay.setFocus()

    def _monitor_index(self, origin: tuple[int, int]) -> int | None:
        try:
            for monitor in screen_mod.list_monitors():
                if not monitor["all"] and (monitor["left"], monitor["top"]) == tuple(origin):
                    return monitor["index"]
        except screen_mod.ScreenError:
            pass
        return None

    def _on_annotation(self, result) -> None:
        self._overlay = None
        self.show()
        if result is None:
            return
        message = build_message(result, self._monitor_index(result["origin"]), self.settings.screenshot_max_edge)
        self.attach(message["label"], message["text"], message["images"], message["preview"])
        self.open_chat()
        if all(mark["comment"] for mark in result["marks"]) and not self.chat.busy:
            self._send()  # tudo comentado: não há mais o que perguntar

    def use_selection(self) -> None:
        """Copia o texto selecionado no programa em foco e anexa ao chat."""
        tries = {"n": 0}
        user32 = ctypes.windll.user32

        def fire() -> None:
            if _modifiers_down() and tries["n"] < 30:
                tries["n"] += 1
                QTimer.singleShot(60, fire)
                return
            if user32.GetForegroundWindow() == int(self.winId()) and self._foreign_hwnd:
                user32.SetForegroundWindow(self._foreign_hwnd)  # veio do menu: volta ao programa do usuário
                QTimer.singleShot(220, copy)
            else:
                copy()

        def copy() -> None:
            try:
                before = system.clipboard_get()
            except Exception:
                before = None
            try:
                system.clipboard_set("")
                win32_input.press_combo(win32_input.parse_combo("ctrl+c"))
            except Exception as exc:
                self._note(f"Não consegui copiar a seleção: {exc}")
                return
            QTimer.singleShot(220, lambda: collect(before))

        def collect(before) -> None:
            try:
                selected = system.clipboard_get().strip()
            except Exception:
                selected = ""
            if before:
                try:
                    system.clipboard_set(before)  # devolve o que estava na área de transferência
                except Exception:
                    pass
            self.open_chat()
            if not selected:
                self._hint("Não achei texto selecionado. Selecione o texto e tente de novo.")
                return
            clipped = selected[:12000]
            label = "Texto: " + " ".join(clipped.split())
            self.attach(label, f"Texto selecionado por mim na tela:\n<<<\n{clipped}\n>>>")

        QTimer.singleShot(60, fire)

    def _hint(self, text: str, seconds: float = 6.0) -> None:
        """Aviso curto dentro do compositor, que some sozinho."""
        self.mic_hint.setText(self.mic_hint.fontMetrics().elidedText(
            text, Qt.TextElideMode.ElideRight, max(80, self.panel_w - self.S(150))))
        self.mic_hint.setToolTip(text)
        shown = self.mic_hint.text()
        QTimer.singleShot(int(seconds * 1000), lambda: self._clear_hint(shown))

    def _clear_hint(self, shown: str) -> None:
        try:
            if self.mic_hint.text() == shown:
                self.mic_hint.setText("")
        except RuntimeError:  # a interface foi remontada nesse meio tempo
            pass

    # ---------------------------------------------------------- aprovações ----
    def _on_permission(self, request_id: int, _tool: str, summary: str) -> None:
        self._approvals.append((request_id, summary))
        if len(self._approvals) == 1:
            self._show_approval()

    def _fill_approval(self) -> None:
        _request_id, summary = self._approvals[0]
        hint = ""
        if self.engine.running:
            hint = (f"<br><span style='color:{ui.MUTED}; font-size:{self.S(11)}px'>Ou responda com a mão: "
                    "joinha permite, polegar para baixo nega.</span>")
        shown = summary if len(summary) <= 260 else summary[:259] + "…"
        self.approval_text.setText(
            f"<span style='color:{ui.MUTED}'>O Claude quer:</span><br><b>{html.escape(shown)}</b>{hint}")
        self.approval_text.setToolTip(summary)
        self._show_page(PAGE_CHAT)
        self.approval.show()

    def _show_approval(self) -> None:
        request_id, summary = self._approvals[0]
        if self.engine.running:
            threading.Thread(
                target=self._ask_by_gesture, args=(request_id, summary), name="approval-gesture", daemon=True
            ).start()
        self._fill_approval()
        self.show()
        self._set_panel(True)
        self.raise_()
        beep("warn")

    def _ask_by_gesture(self, request_id: int, summary: str) -> None:
        try:
            pose = self.engine.ask(
                {"thumbs_up", "thumbs_down", "open_palm"}, 170, prompt=f"Permitir? {summary[:48]}"
            )
        except GestureError:
            return
        if pose is not None:
            self.gesture_answer.emit(request_id, pose == "thumbs_up")

    def _answer_approval(self, request_id: int, allow: bool) -> None:
        if self._approvals and self._approvals[0][0] == request_id:
            self._decide(allow)

    def _decide(self, allow: bool, always: bool = False) -> None:
        if not self._approvals:
            return
        request_id, summary = self._approvals[0]
        if allow:
            self._happy_until = time.monotonic() + 1.5
        else:
            self._on_tool(f"✕ Negado: {summary}")
        self.chat.resolve(request_id, allow, always)

    def _on_permission_closed(self, request_id: int) -> None:
        was_first = bool(self._approvals) and self._approvals[0][0] == request_id
        self._approvals = [item for item in self._approvals if item[0] != request_id]
        if was_first:
            self.engine.cancel_ask()
            self.approval.hide()
            if self._approvals:
                QTimer.singleShot(400, lambda: self._approvals and self._show_approval())

    # ------------------------------------------------------------ microfone ----
    def _set_mic_state(self, state: str) -> None:
        self._mic_state = state
        recording = state in ("listening", "speech")
        self.btn_mic.set_icon("stop" if recording else "mic", "#FFFFFF" if recording else ui.MUTED,
                              "#FFFFFF" if recording else ui.TEXT)
        self.btn_mic.setEnabled(state != "transcribing")
        self.btn_mic.setProperty("recording", "true" if recording else "false")
        _repolish(self.btn_mic)
        self.tips.attach(self.btn_mic, "Enviar agora" if recording else "Falar", _key(self.settings.hotkey_mic))
        self.level.setVisible(recording)
        self._update_placeholder()

    def start_dictation(self) -> None:
        if self.recorder.active:
            self.recorder.finish()  # segundo toque: envia o que já foi dito
            return
        self.speaker.stop()
        self._talk_until = 0.0
        self.show()
        self._show_page(PAGE_CHAT)
        self._set_panel(True)
        self.raise_()
        self._set_mic_state("listening")
        self.level.setValue(0)
        beep("ok")
        self.recorder.start()

    def _on_mic_event(self, event: tuple) -> None:
        kind = event[0]
        if kind == "level":
            self.level.setValue(int(event[1] * 100))
        elif kind == "speech":
            self._set_mic_state("speech")
        elif kind == "transcribing":
            self._set_mic_state("transcribing")
        elif kind == "text":
            self._set_mic_state("idle")
            current = self.input.toPlainText().strip()
            self.input.setPlainText(f"{current} {event[1]}".strip())
            if self.settings.stt_autosend and not self.chat.busy:
                self._send()
        elif kind == "empty":
            self._set_mic_state("idle")
            if event[1] != "cancelado":
                self._hint(str(event[1]))
        elif kind == "error":
            self._set_mic_state("idle")
            self._note(
                f"{html.escape(str(event[1]))} "
                f"<a href='{MIC_SETTINGS}' style='color:{ui.ACCENT_HOVER}'>Abrir as configurações do microfone</a>",
                rich=True,
            )

    # -------------------------------------------------------- ações do painel ----
    def _toggle_gestures(self) -> None:
        def work() -> None:
            try:
                if self.engine.running:
                    self.engine.stop()
                else:
                    self.engine.start(show_preview=True)
            except GestureError as exc:
                self.notice.emit(f"Gestos: {exc}")

        threading.Thread(target=work, name="gesture-toggle", daemon=True).start()

    def _set_voice(self, enabled: bool) -> None:
        self.voice_on = bool(enabled)
        if not self.voice_on:
            self.speaker.stop()
            self._talk_until = 0.0
        self._save_ui()

    def _toggle_pause(self) -> None:
        paused = self.state.toggle_paused()
        if paused:
            self.speaker.stop()
        beep("stop" if paused else "ok")

    def open_chat(self, focus: bool = True) -> None:
        self.show()
        self._show_page(PAGE_CHAT)
        self._set_panel(True)
        self.raise_()
        if focus:
            _force_foreground(int(self.winId()))
            self.activateWindow()
            self.input.setFocus()

    def _say(self, text: str, seconds: float = 9.0) -> None:
        plain = re.sub(r"[*_`#]", "", text).strip()
        if len(plain) > 220:
            plain = plain[:219] + "…"
        self.balloon.setText(plain)
        self.balloon.ensurePolished()
        width = self.balloon.fontMetrics().horizontalAdvance(plain) + self.S(34)  # uma linha só, se couber
        self.balloon.setFixedWidth(max(self.S(70), min(self.S(240), width)))
        self.balloon.show()
        self._sync_geometry()
        self._balloon_timer.start(int(seconds * 1000))

    # ---------------------------------------------------------- sinais externos ----
    def _on_hotkey(self, name: str) -> None:
        if name == "mascot":
            if not self.isVisible():
                self.show()
                self._set_panel(True)
            else:
                self._set_panel(not self.panel.isVisible())
        elif name == "chat":
            self.open_chat()
        elif name == "mic":
            self.start_dictation()
        elif name == "annotate":
            self.start_annotation()
        elif name == "selection":
            self.use_selection()
        elif name == "pause":
            self._toggle_pause()
        elif name == "gestures":
            self._toggle_gestures()

    def _on_ui_request(self, method: str, payload) -> None:
        if method == "show":
            self.show()
            self.raise_()
            if payload:
                self._note(f"Recado do Claude (app): {payload}")
                if not self.panel.isVisible():
                    self._say(str(payload), 12)
            elif not self.panel.isVisible() and not self.balloon.isVisible():
                self._set_panel(True)
        elif method == "hide":
            self._set_panel(False)
        elif method == "quit":
            self.quit()

    def _on_frame(self, rgb) -> None:  # chamado pela thread do motor
        if rgb is None:
            self.frame_ready.emit(None)
            return
        h, w = rgb.shape[:2]
        self.frame_ready.emit(QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy())

    def _show_frame(self, image) -> None:
        if image is None or not self.panel.isVisible():
            return
        cw, ch = self.camera_size
        scaled = image.scaledToWidth(cw, Qt.TransformationMode.SmoothTransformation)
        top = max(0, (scaled.height() - ch) // 2)
        frame = scaled.copy(0, top, cw, min(ch, scaled.height()))
        rounded = QPixmap(frame.size())
        rounded.fill(Qt.GlobalColor.transparent)
        painter = QPainter(rounded)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(rounded.rect()), self.S(12), self.S(12))
        painter.setClipPath(clip)
        painter.drawImage(0, 0, frame)
        painter.end()
        self.camera_view.setPixmap(rounded)

    def handle_ipc(self, target: str, method: str, args: tuple, kwargs: dict):
        if target == "engine":
            if method in ipc.ENGINE_PROPS:
                return getattr(self.engine, method)
            if method not in ipc.ENGINE_METHODS:
                raise ValueError(f"método desconhecido: {method}")
            result = getattr(self.engine, method)(*args, **kwargs)
            if method == "start" and (kwargs.get("show_preview") or (args and args[0])):
                self.ui_request.emit("show", None)
            return result
        if target == "ui":
            if method == "ping":
                return True
            if method in ("show", "hide", "quit"):
                self.ui_request.emit(method, args[0] if args else None)
                return True
        raise ValueError(f"chamada desconhecida: {target}.{method}")

    # ------------------------------------------------------------- atualização ----
    def _refresh(self) -> None:
        st = self.engine.snapshot_state()
        running = st["running"]
        paused = self.state.paused
        self.camera_view.setVisible(running and st["show_preview"])

        if paused:
            text = f"IA pausada  ·  {_key(self.settings.hotkey_pause_claude)} libera"
        elif running:
            pose = POSE_PT.get(st["pose"], st["pose"]) if st["pose"] else "sem mão"
            text = f"{st['status']}  ·  {pose}"
        elif st["error"]:
            text = f"Gestos com erro: {st['error']}"
        else:
            text = "Gestos desligados"
        for label, full in ((self.status, text), (self.title, self.chat_data.get("title") or NAME)):
            label.ensurePolished()
            label.setText(label.fontMetrics().elidedText(full, Qt.TextElideMode.ElideRight, max(60, self._title_width)))
            label.setToolTip(full)

        foreground = ctypes.windll.user32.GetForegroundWindow()
        if foreground and foreground != int(self.winId()):
            self._foreign_hwnd = foreground

        self.btn_model.setVisible(self._mic_state == "idle" and not self.mic_hint.text())
        self.mascot.set_hand(st["fingers"] if running else None)
        self.mascot.set_light("red" if paused else (st["color"] if running else "gray"))
        now = time.monotonic()
        if paused:
            mood = "paused"
        elif self._approvals or st["ask_prompt"]:
            mood = "asking"
        elif self.recorder.active:
            mood = "listening"
        elif now < self._happy_until:
            mood = "happy"
        elif now < self._talk_until:
            mood = "talking"
        elif self.chat.busy:
            mood = "thinking"
        else:
            mood = "idle"
        self.mascot.set_mood(mood)

        prompt = st["ask_prompt"] if not self._approvals else None
        if prompt != self._last_prompt:  # pergunta por gesto vinda do Claude do app
            self._last_prompt = prompt
            if prompt:
                self._note(f"Pergunta por gesto: {prompt}")
                if not self.panel.isVisible():
                    self._say(prompt, 20)

        if running:
            for event in self.engine.events_since(self._last_event):
                self._last_event = event["id"]
                if event["type"] == "pose" and not self._approvals and not st["ask_prompt"]:
                    command = self.settings.mascot_gesture_commands.get(event.get("pose"))
                    if command == "mic" and self.recorder.active:
                        continue  # o gesto só liga o microfone; visto de novo no meio da fala, não a corta
                    if command and now - self._command_t > 3.0:
                        self._command_t = now
                        self._on_hotkey(command)

    # ---------------------------------------------------------------- ciclo ----
    def start_services(self) -> None:
        s = self.settings
        own = [(s.hotkey_mascot, "mascot"), (s.hotkey_chat, "chat"), (s.hotkey_mic, "mic"),
               (s.hotkey_annotate, "annotate"), (s.hotkey_selection, "selection")]
        for combo, name in own + [(s.hotkey_pause_claude, "pause"), (s.hotkey_toggle_gestures, "gestures")]:
            self.hotkeys.add(combo, lambda name=name: self.hotkey.emit(name))
        self.hotkeys.start()
        if s.hotkey_pause_claude in self.hotkeys.registered:
            self.state.clear_stale_pause()
        missing = [combo for combo, _name in own if combo in self.hotkeys.failed]
        if missing:
            self._note("Atalhos em uso por outro programa: " + ", ".join(_key(c) for c in missing))

        # Deixa tudo pronto antes do primeiro uso: microfone conferido, Whisper e chat carregados.
        if stt.mic_name() is None:
            self._note(
                "Nenhum microfone encontrado. Conecte um e escolha-o como padrão no Windows. "
                f"<a href='{MIC_SETTINGS}' style='color:{ui.ACCENT_HOVER}'>Abrir as configurações do microfone</a>",
                rich=True,
            )
        if not stt.model_ready(s.stt_model):
            self._note(f"O modelo de voz ({s.stt_model}) será baixado no primeiro uso. Pode levar alguns minutos.")
        self.transcriber.preload()
        QTimer.singleShot(1500, self.chat.warm_up)
        # Atalhos criados por versões antigas abriam um terminal junto: são refeitos sem ninguém pedir.
        threading.Thread(target=shortcuts.repair, name="shortcut-repair", daemon=True).start()

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self._poll.stop()
        self._stream_timer.stop()
        self._save()
        self.tips.hide()
        self.hide()
        if self._overlay is not None:
            self._overlay.cancel()
        if self.server is not None:
            self.server.close()
        for step in (self.recorder.cancel, self.chat.close, self.engine.stop, self.hotkeys.stop,
                     self.speaker.stop, win32_input.release_all):
            try:
                step()
            except Exception as exc:
                print(f"[mascote] ao fechar: {exc}", file=sys.stderr)
        QApplication.instance().quit()

    def closeEvent(self, event) -> None:
        event.ignore()
        self.quit()


def main() -> None:
    if sys.platform != "win32":
        print("O mascote só funciona no Windows.", file=sys.stderr)
        sys.exit(1)
    if launch.owns_console():  # aberto por um atalho antigo: reabre sem a janela de terminal e sai
        if launch.start(sys.argv[1:], cwd=os.getcwd()) is not None:
            sys.exit(0)
    settings = load_settings()
    _prepare_process(settings.log_dir)
    if ipc.alive(settings.log_dir, max_age=0):  # já existe um mascote: pede para ele aparecer e sai
        try:
            ipc.call(settings.log_dir, "ui", "show")
            sys.exit(0)
        except ipc.CompanionError:
            pass
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    app.setFont(QFont("Segoe UI", 9))
    if shortcuts.ICON.is_file():
        app.setWindowIcon(QIcon(str(shortcuts.ICON)))
    window = Companion(settings)
    try:
        window.server = ipc.CompanionServer(settings.log_dir, window.handle_ipc)
    except OSError:
        window.chat.close()
        sys.exit(0)
    window.server.start()
    window.start_services()
    if shortcuts.MINIMIZED in sys.argv[1:]:  # aberto junto com o Windows: só o mascote, sem o painel
        window._set_panel(False)
    window.show()
    window.place_initial()
    code = app.exec()
    window.quit()
    sys.exit(code)


if __name__ == "__main__":
    main()
