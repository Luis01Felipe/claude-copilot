"""Mascote: a janela que fica no canto da tela.

É um processo próprio, dono da câmera e do motor de gestos enquanto está aberto.
Mostra a câmera, o estado dos gestos, a lista de comandos e um chat com o Claude:
texto, voz (Whisper local), marcações na tela, texto selecionado e as conversas guardadas. Os servidores MCP
falam com ele por ``ipc``.
"""

from __future__ import annotations

import ctypes
import dataclasses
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
    QBuffer, QEvent, QIODevice, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal,
)
from PySide6.QtGui import (  # noqa: E402
    QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QIcon, QImage, QKeySequence, QPainter, QPainterPath, QPen,
    QPixmap, QRegion, QShortcut,
)
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QFileDialog, QFrame, QHBoxLayout, QLabel, QLayout, QLineEdit, QPlainTextEdit, QProgressBar,
    QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QTextBrowser, QToolButton, QVBoxLayout, QWidget,
)

from . import screen as screen_mod  # noqa: E402
from . import __version__, attachments, errors, memory, shortcuts, stt, system, talk, ui, updater, win32_input  # noqa: E402
from . import accounts, desks, mcpservers, plugin, registration, tasks, uia, wake  # noqa: E402
from .annotate import AnnotationOverlay, build_message, plain_capture  # noqa: E402
from .camera import Camera, list_cameras  # noqa: E402
from .chats import ChatStore, day_group, when  # noqa: E402
from .config import Settings, load_settings, save_settings  # noqa: E402
from .gesture_logic import FingerMenu, HandMarker  # noqa: E402
from .gestures import POSE_PT, GestureEngine, GestureError  # noqa: E402
from . import look as looks  # noqa: E402
from .appearance import LookPicker  # noqa: E402
from .mascot import MascotWidget, face_pixmap, icon_pixmap, set_look  # noqa: E402
from .mcppage import LOCAL_PROVIDERS, McpPage  # noqa: E402
from .richtext import ReplyText  # noqa: E402
from .providers.base import LOGIN_NEEDED, STEP_LIMIT, mascot_context  # noqa: E402
from .safety import ControlState, HotkeyListener, beep  # noqa: E402
from .speech import Speaker, SpeechError  # noqa: E402
from .taskpage import TaskPage, headline  # noqa: E402
from .taskrunner import TaskRunner, TaskSession  # noqa: E402
from .viewer import DeskViewer  # noqa: E402

NAME = talk.DEFAULT_NAME
MIC_SETTINGS = "ms-settings:privacy-microphone"
SCALES = (0.85, 1.0, 1.15, 1.3, 1.5)
PAGE_CHAT, PAGE_INFO, PAGE_LIST, PAGE_MCP, PAGE_TASKS = 0, 1, 2, 3, 4
CONTINUE_LINK = "gesto:continuar"  # link do aviso de pausa no limite de passos
CONTINUE_TEXT = "Continue de onde você parou."
UPDATE_LINK = "gesto:atualizar"  # link do aviso de versão nova
LOGIN_LINK = "gesto:entrar"  # link do aviso de login vencido
TASK_LINK = "gesto:tarefa:"  # link do aviso de uma tarefa que terminou, com o id dela
LOGIN_COMMAND = "claude auth login"


def claude_cli() -> str | None:
    """O Claude Code que o chat usa: o que vem com o SDK ou, na falta dele, o do PATH."""
    import importlib.util
    import shutil

    spec = importlib.util.find_spec("claude_agent_sdk")
    if spec is not None and spec.origin:
        bundled = os.path.join(os.path.dirname(spec.origin), "_bundled", "claude.exe")
        if os.path.isfile(bundled):
            return bundled
    return shutil.which("claude")
GESTURE_LIST = 9  # quantas conversas ou skills o menu de gestos oferece (três partes de três)
GESTURE_MENU_IDLE = 3.0  # segundos sem nenhuma resposta da mão até o menu de gestos fechar sozinho
# Responder à pergunta no fim da resposta da IA: True escolhe a segunda resposta ("Não", "depois").
REPLY_POSES = {"thumbs_up": False, "pointing": False, "thumbs_down": True, "victory": True}
PICTURES = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp")
DARK = ui.INK  # traço sobre o botão creme
EFFORTS = {"": "Automática", "off": "Desligada", "on": "Ligada", "none": "Nenhuma", "minimal": "Mínima",
           "low": "Baixa", "medium": "Média", "high": "Alta", "xhigh": "Extra", "max": "Máxima"}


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


def _cloak(hwnd: int, hidden: bool) -> None:
    """Esconde ou mostra a janela no compositor do Windows, sem mexer nela: nada pisca na barra de
    tarefas, o foco não muda e, se as duas chamadas caem no mesmo quadro, ninguém vê diferença."""
    try:
        value = ctypes.c_int(1 if hidden else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd), 13, ctypes.byref(value), ctypes.sizeof(value))  # 13 = DWMWA_CLOAK
    except (AttributeError, OSError):
        pass


class _BitmapHeader(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("width", ctypes.c_int32), ("height", ctypes.c_int32),
                ("planes", ctypes.c_uint16), ("bits", ctypes.c_uint16), ("compression", ctypes.c_uint32),
                ("image_size", ctypes.c_uint32), ("x_ppm", ctypes.c_int32), ("y_ppm", ctypes.c_int32),
                ("colors", ctypes.c_uint32), ("important", ctypes.c_uint32)]


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _Rect(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def _window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """Onde a janela está na tela, em pixels de verdade: (esquerda, topo, direita, base)."""
    rect = _Rect()
    try:
        if not ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
            return None
    except (AttributeError, OSError):
        return None
    return rect.left, rect.top, rect.right, rect.bottom


def _present(hwnd: int, image: QImage, x: int, y: int) -> bool:
    """Troca posição, tamanho e imagem de uma janela translúcida numa chamada só (UpdateLayeredWindow).

    O Windows aplica as três coisas juntas: não existe quadro com a janela já no lugar novo e a imagem
    antiga, que é o que aparece quando se muda a geometria e se redesenha depois.
    """
    image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    width, height = image.width(), image.height()
    if width <= 0 or height <= 0 or image.bytesPerLine() != width * 4:
        return False
    try:
        gdi, user = ctypes.windll.gdi32, ctypes.windll.user32
    except AttributeError:
        return False
    handle = ctypes.c_void_p
    gdi.CreateCompatibleDC.restype, gdi.CreateCompatibleDC.argtypes = handle, [handle]
    gdi.CreateDIBSection.restype = handle
    gdi.CreateDIBSection.argtypes = [handle, ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(handle), handle, ctypes.c_uint32]
    gdi.SelectObject.restype, gdi.SelectObject.argtypes = handle, [handle, handle]
    gdi.DeleteObject.argtypes, gdi.DeleteDC.argtypes = [handle], [handle]
    user.UpdateLayeredWindow.restype = ctypes.c_int
    user.UpdateLayeredWindow.argtypes = [handle, handle, ctypes.c_void_p, ctypes.c_void_p, handle, ctypes.c_void_p,
                                         ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
    dc = gdi.CreateCompatibleDC(None)
    if not dc:
        return False
    bitmap = previous = None
    try:
        header = _BitmapHeader(ctypes.sizeof(_BitmapHeader), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)  # de cima para baixo
        bits = handle()
        bitmap = gdi.CreateDIBSection(dc, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        if not bitmap or not bits.value:
            return False
        ctypes.memmove(bits.value, bytes(image.constBits()), width * height * 4)
        previous = gdi.SelectObject(dc, bitmap)
        size, origin, target = _Point(width, height), _Point(0, 0), _Point(x, y)
        blend = (ctypes.c_ubyte * 4)(0, 0, 255, 1)  # AC_SRC_OVER, opacidade total, AC_SRC_ALPHA
        if not user.UpdateLayeredWindow(hwnd, None, ctypes.byref(target), ctypes.byref(size), dc,
                                        ctypes.byref(origin), 0, ctypes.byref(blend), 2):  # 2 = ULW_ALPHA
            return False
        # O Windows não avisa a janela desta mudança. Sem o aviso o Qt segue com a geometria antiga e,
        # no desenho seguinte, devolve a janela para lá. WM_MOVE e WM_SIZE fazem o Qt reler a posição.
        user.SendMessageW.restype = ctypes.c_ssize_t
        user.SendMessageW.argtypes = [handle, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        user.SendMessageW(hwnd, 0x0003, 0, ((y & 0xFFFF) << 16) | (x & 0xFFFF))  # WM_MOVE
        user.SendMessageW(hwnd, 0x0005, 0, ((height & 0xFFFF) << 16) | (width & 0xFFFF))  # WM_SIZE, SIZE_RESTORED
        return True
    except (OSError, ValueError, ctypes.ArgumentError):
        return False
    finally:
        if previous:
            gdi.SelectObject(dc, previous)
        if bitmap:
            gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)


def _snapshot(widget: QWidget) -> QImage:
    """Retrato do widget sobre fundo transparente, em pixels reais.

    ``QWidget.grab`` pinta antes o fundo da paleta (cinza-escuro) em todo widget que não é a própria
    janela translúcida: usado como quadro de passagem, esse retrato mostrava o mascote dentro de um
    quadrado preto por um instante ao abrir o painel.
    """
    ratio = widget.devicePixelRatioF()
    image = QImage(max(1, round(widget.width() * ratio)), max(1, round(widget.height() * ratio)),
                   QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.GlobalColor.transparent)
    widget.render(image, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
    return image


def _monitor_at(x: int, y: int, monitors: list[dict]) -> dict | None:
    """O monitor, na numeração de `screenshot`, que contém o ponto (em pixels reais)."""
    for monitor in monitors:
        if (not monitor["all"] and monitor["left"] <= x < monitor["left"] + monitor["width"]
                and monitor["top"] <= y < monitor["top"] + monitor["height"]):
            return monitor
    return None


def _own_window(hwnd: int) -> bool:
    """A janela é deste processo (o mascote, um menu dele, a marcação da tela)?"""
    pid = ctypes.c_ulong(0)
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value == os.getpid()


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


_font = ui.font
_fit = ui.fit


def _sentence(text: str) -> str:
    text = " ".join(str(text).split())
    return text if not text or text[-1] in ".!?…" else text + "."


def _repolish(widget: QWidget) -> None:
    widget.style().unpolish(widget)
    widget.style().polish(widget)


class FlowLayout(QLayout):
    """Põe os itens lado a lado e passa para a linha de baixo quando a largura acaba (os anexos do chat)."""

    def __init__(self, parent: QWidget | None = None, gap: int = 0) -> None:
        super().__init__(parent)
        self._items: list = []
        self._gap = gap

    def addItem(self, item) -> None:  # noqa: N802 (nome do Qt)
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _arrange(self, rect: QRect, apply: bool) -> int:
        """Distribui os itens em ``rect`` e devolve a altura que eles ocupam."""
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x, y, row = area.x(), area.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            width = min(hint.width(), max(1, area.width()))
            if x > area.x() and x + width > area.x() + area.width():
                x, y, row = area.x(), y + row + self._gap, 0
            if apply:
                item.setGeometry(QRect(x, y, width, hint.height()))
            x += width + self._gap
            row = max(row, hint.height())
        return y + row - rect.y() + margins.bottom()


def short_name(label: str, limit: int = 26) -> str:
    """Encurta o nome de um anexo sem perder a extensão: "medição-de-outu….pdf"."""
    if len(label) <= limit:
        return label
    stem, extension = os.path.splitext(label)
    if 0 < len(extension) <= 6:
        return stem[:limit - len(extension) - 1] + "…" + extension
    return label[:limit - 1] + "…"


INK_SAMPLE = "ÁÂÃÇÉÊÍÓÔÕÚÀgjpqyç"  # as letras do português que mais sobem e descem


def ink_margins(metrics: QFontMetrics) -> tuple[int, int]:
    """Quanto o desenho das letras passa da altura da fonte, em cima e embaixo.

    Algumas fontes (a Bahnschrift dos títulos é uma) desenham acentos e pernas de g e p fora da faixa
    ascent + descent. Um rótulo da altura da fonte corta esses pedaços: estas folgas os devolvem.
    """
    ink = metrics.tightBoundingRect(INK_SAMPLE)
    return max(0, -ink.top() - metrics.ascent()), max(0, ink.bottom() + 1 - metrics.descent())


class ElideLabel(QLabel):
    """Uma linha só, na largura que o layout der: o que não cabe termina em reticências.

    A altura é a da fonte mais o que os acentos e as pernas das letras passam dela: nada sai cortado.
    """

    def __init__(self, text: str = "") -> None:
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)  # um título com <b> é texto, não formatação
        self._full = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(1)
        self.set_full(text)

    def full(self) -> str:
        return self._full

    def set_full(self, text: str, tip: bool = False) -> None:
        if tip:
            self.setToolTip(text)
        if text != self._full:
            self._full = text
            self._elide()

    def sizeHint(self) -> QSize:
        self.ensurePolished()
        top, bottom = ink_margins(self.fontMetrics())
        margins = self.contentsMargins()
        return QSize(1, self.fontMetrics().height() + max(top, margins.top()) + max(bottom, margins.bottom()))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._fit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def _fit(self) -> None:
        """Abre espaço em cima e embaixo para o que a fonte desenha fora da altura dela."""
        top, bottom = ink_margins(self.fontMetrics())
        margins = self.contentsMargins()
        if (margins.top(), margins.bottom()) != (top, bottom):
            self.setContentsMargins(margins.left(), top, margins.right(), bottom)
        self._elide()

    def _elide(self) -> None:
        self.ensurePolished()
        width = max(1, self.contentsRect().width())
        self.setText(self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, width))


class TitleBlock(QWidget):
    """O título do painel e, embaixo, a linha de estado, que só aparece às vezes.

    A altura é sempre a das duas linhas: a linha de estado aparecer ou sumir não muda o cabeçalho nem
    empurra a conversa. Sozinho, o título fica no meio da altura, alinhado com os botões.
    """

    def __init__(self, title: ElideLabel, status: ElideLabel, indent: int) -> None:
        super().__init__()
        self.title, self.status = title, status
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        box = QVBoxLayout(self)
        box.setContentsMargins(indent, 0, 0, 0)
        box.setSpacing(0)
        box.addStretch(1)
        box.addWidget(title)
        box.addWidget(status)
        box.addStretch(1)

    def sizeHint(self) -> QSize:
        margins = self.layout().contentsMargins()
        return QSize(1, self.title.sizeHint().height() + self.status.sizeHint().height()
                     + margins.top() + margins.bottom())

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()


class InputEdit(QPlainTextEdit):
    """Campo de texto que cresce de 1 a 6 linhas."""

    submitted = Signal()
    escaped = Signal()
    focus_changed = Signal(bool)
    image_pasted = Signal(QImage)  # uma imagem colada ou solta no campo: vira anexo
    files_dropped = Signal(list)  # arquivos e pastas colados ou soltos no campo: viram anexos

    def __init__(self, pixels: int) -> None:
        super().__init__()
        self.intercept = None  # quem está por cima do campo (a lista do "/") vê as teclas primeiro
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
        if self.intercept is not None and self.intercept(event):
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
            event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        ):
            self.submitted.emit()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.escaped.emit()
            return
        super().keyPressEvent(event)

    @staticmethod
    def _pictures(source) -> list[QImage]:
        """As imagens que vêm na área de transferência ou no arrasto: um print, ou arquivos de imagem."""
        if source.hasImage():
            image = source.imageData()
            if isinstance(image, QPixmap):
                image = image.toImage()
            return [image] if isinstance(image, QImage) and not image.isNull() else []
        found = []
        for url in source.urls() if source.hasUrls() else []:
            path = url.toLocalFile()
            if path.lower().endswith(PICTURES):
                image = QImage(path)
                if not image.isNull():
                    found.append(image)
        return found

    @staticmethod
    def _files(source) -> list[str]:
        """Os arquivos e pastas que vêm na área de transferência ou no arrasto, fora as imagens."""
        if source.hasImage() or not source.hasUrls():
            return []
        paths = [url.toLocalFile() for url in source.urls() if url.isLocalFile()]
        return [path for path in paths if path and not path.lower().endswith(PICTURES)]

    def canInsertFromMimeData(self, source) -> bool:
        return bool(self._pictures(source) or self._files(source)) or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source) -> None:
        # Um print colado com Ctrl+V vira anexo. Sem isto o campo, que é só de texto, o descartava calado.
        pictures, files = self._pictures(source), self._files(source)
        if not pictures and not files:
            super().insertFromMimeData(source)
            return
        for image in pictures:
            self.image_pasted.emit(image)
        if files:  # um PDF, uma planilha, uma pasta: a IA recebe o caminho e lê por ele
            self.files_dropped.emit(files)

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


class Composer(QFrame):
    """Caixa da mensagem: um clique em qualquer ponto dela leva o cursor ao campo de texto."""

    def __init__(self) -> None:
        super().__init__()
        self.field: QWidget | None = None
        self.setCursor(Qt.CursorShape.IBeamCursor)

    def mousePressEvent(self, event) -> None:
        if self.field is not None and event.button() == Qt.MouseButton.LeftButton:
            self.field.setFocus()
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
            # O layout de fora só sabe do texto novo depois que o de dentro é refeito. Lido antes disso,
            # o tamanho era o da dica anterior e a dica aparecia deslocada para o lado.
            self._row.invalidate()
            self._row.activate()
            outer = self.window.layout()
            outer.invalidate()
            size = outer.sizeHint()
            self.window.setFixedSize(size)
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
        painter.setBrush(QColor(ui.INK if self.on else ui.MUTED))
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
        self.back: ClickFrame | None = None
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

    def title(self, text: str, strong: bool = False) -> None:
        label = QLabel(text)
        label.setObjectName("pophead" if strong else "poptitle")
        label.setContentsMargins(self.S(8), self.S(6), self.S(8), self.S(3))
        self.box.addWidget(label)

    def header(self, text: str, back) -> None:
        """Topo de uma lista aberta a partir de outra: o clique volta para a anterior."""
        S = self.S
        head = ClickFrame()
        head.setObjectName("poprow")
        line = QHBoxLayout(head)
        line.setContentsMargins(S(5), S(6), S(8), S(6))
        line.setSpacing(S(5))
        arrow = QLabel()
        arrow.setPixmap(ui.pixmap("back", ui.MUTED, S(14)))
        arrow.setFixedSize(S(14), S(14))
        label = QLabel(text)
        label.setObjectName("pophead")
        line.addWidget(arrow)
        line.addWidget(label, 1)
        head.clicked.connect(lambda: (self.close(), back()))
        self.back = head
        self.box.addWidget(head)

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

    def entry(self, value: str, placeholder: str, submit, limit: int = 0) -> QLineEdit:
        """Um campo de texto. Enter entrega o que foi escrito e fecha o menu."""
        field = QLineEdit(value)
        field.setObjectName("popfield")
        field.setPlaceholderText(placeholder)
        if limit:
            field.setMaxLength(limit)
        field.selectAll()
        holder = QVBoxLayout()
        holder.setContentsMargins(self.S(6), self.S(2), self.S(6), self.S(4))
        holder.addWidget(field)
        self.box.addLayout(holder)
        field.returnPressed.connect(lambda: (self.close(), submit(field.text())))
        self.field = field
        return field

    def note(self, text: str) -> None:
        label = QLabel(text)
        label.setObjectName("popsub")
        label.setWordWrap(True)
        label.setContentsMargins(self.S(8), 0, self.S(8), self.S(6))
        self.box.addWidget(label)

    def row(self, text: str, slot, icon: str | None = None, keys: str = "", sub: str = "",
            checked: bool | None = None, enabled: bool = True, keep_open: bool | None = None,
            selected: bool | None = None, value: str = "", opens: bool = False, find: str = "") -> ClickFrame:
        """Uma linha. Com ``checked`` vira chave: ``slot`` recebe o novo valor e o menu continua aberto.

        Com ``selected`` é uma opção entre várias: a escolhida ganha a marca à direita. ``value`` é a
        escolha em vigor, mostrada à direita; ``opens`` põe a seta de quem abre outra lista. ``find``
        são palavras a mais para a busca, que não aparecem na linha.
        """
        S = self.S
        row = ClickFrame()
        row.setObjectName("poprow")
        row.text = text
        row.value = value
        row.search = f"{text} {sub} {find}".lower()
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
        if value:
            chosen = QLabel(value)
            chosen.setObjectName("popvalue")
            line.addSpacing(S(14))
            line.addWidget(chosen, 0, Qt.AlignmentFlag.AlignVCenter)
        if opens:
            arrow = QLabel()
            arrow.setPixmap(ui.pixmap("forward", ui.FAINT, S(13)))
            arrow.setFixedSize(S(13), S(13))
            line.addWidget(arrow, 0, Qt.AlignmentFlag.AlignVCenter)
        row.switch = None
        if checked is not None:
            row.switch = Switch(checked, self.k, enabled)
            line.addSpacing(S(6))
            line.addWidget(row.switch)
        if selected is not None:
            mark = QLabel()
            mark.setFixedSize(S(14), S(14))
            if selected:
                mark.setPixmap(ui.pixmap("check", ui.LIGHT, S(14)))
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


class GestureRow(QFrame):
    """Uma opção do menu de gestos: o número que a escolhe, o nome e o valor atual."""

    clicked = Signal()

    def __init__(self, number: int, label: str, value: str, enabled: bool, scale: float) -> None:
        super().__init__()
        S = lambda v: round(v * scale)  # noqa: E731
        self.enabled = enabled
        self._progress: float | None = None  # None: não é a opção que a mão pede agora
        self._radius = S(8)
        self.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)
        row = QHBoxLayout(self)
        row.setContentsMargins(S(7), S(6), S(9), S(6))
        row.setSpacing(S(9))
        badge = QLabel(str(number))
        badge.setObjectName("gmbadge")
        badge.setProperty("off", "false" if enabled else "true")
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setFixedSize(S(22), S(22))
        row.addWidget(badge)
        text = QLabel(label if len(label) <= 34 else label[:33] + "…")
        text.setObjectName("poptext")
        text.setProperty("off", "false" if enabled else "true")
        row.addWidget(text, 1)
        self.value = QLabel(value if len(value) <= 22 else value[:21] + "…")
        self.value.setObjectName("popvalue")
        self.value.setVisible(bool(value))
        row.addWidget(self.value)

    def set_progress(self, progress: float | None) -> None:
        if progress != self._progress:
            self._progress = progress
            self.update()

    def paintEvent(self, _event) -> None:  # a linha enche enquanto o gesto é segurado
        if self._progress is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), self._radius, self._radius)
        painter.setClipPath(path)
        painter.fillRect(self.rect(), QColor(ui.HOVER))
        fill = QColor(ui.LIGHT)
        fill.setAlpha(110)
        painter.fillRect(QRect(0, 0, round(self.width() * self._progress), self.height()), fill)
        painter.end()

    def mousePressEvent(self, event) -> None:
        if self.enabled and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()


class GestureMenu(QWidget):
    """O menu de gestos: até quatro opções numeradas, escolhidas pelo número de dedos.

    A janela não pega o foco: não fecha quando o usuário clica em outro lugar e não tira o teclado
    do programa que ele está usando. As linhas também aceitam o clique do mouse.
    """

    picked = Signal(object)  # o número da opção, ou "back"

    def __init__(self, owner: QWidget, scale: float) -> None:
        super().__init__(owner, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.k = scale
        self.rows: dict[int, GestureRow] = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        frame = QFrame()
        frame.setObjectName("popover")
        frame.setFixedWidth(self.S(292))
        outer.addWidget(frame)
        self.box = QVBoxLayout(frame)
        self.box.setContentsMargins(self.S(7), self.S(8), self.S(7), self.S(8))
        self.box.setSpacing(self.S(2))
        head = QHBoxLayout()
        head.setContentsMargins(self.S(7), 0, self.S(9), self.S(4))
        self.heading = QLabel()
        self.heading.setObjectName("pophead")
        head.addWidget(self.heading, 1)
        self.part = QLabel()
        self.part.setObjectName("gmnote")
        head.addWidget(self.part)
        self.box.addLayout(head)
        self.column = QVBoxLayout()
        self.column.setSpacing(self.S(2))
        self.box.addLayout(self.column)
        self.foot = QLabel()
        self.foot.setObjectName("gmnote")
        self.foot.setContentsMargins(self.S(7), self.S(5), self.S(7), 0)
        self.box.addWidget(self.foot)
        self.timer = MenuCountdown(self.k)  # quanto falta para o menu fechar sozinho
        self.box.addWidget(self.timer)

    def S(self, value: float) -> int:
        return round(value * self.k)

    def set_page(self, title: str, part: str, rows: list[tuple[int, str, str, bool]], back: str) -> None:
        """Mostra uma página: ``rows`` são (número, nome, valor, pode escolher); ``back`` diz o que o
        polegar para baixo faz ("volta" ou "fecha")."""
        self.heading.setText(title)
        self.part.setText(part)
        while self.column.count():
            _discard(self.column.takeAt(0).widget())
        self.rows = {}
        for number, label, value, enabled in rows:
            row = GestureRow(number, label, value, enabled, self.k)
            row.clicked.connect(lambda number=number: self.picked.emit(number))
            self.column.addWidget(row)
            self.rows[number] = row
        self.foot.setText(f"Dedos escolhem. Polegar para baixo {back}.")
        self.timer.set_left(1.0)
        self.highlight(None, 0.0)
        self.adjustSize()

    def highlight(self, candidate, progress: float) -> None:
        """Mostra o que a mão está pedindo agora (um número ou "back") e quanto já foi segurado."""
        for number, row in self.rows.items():
            row.set_progress(progress if number == candidate and row.enabled else None)
        current = "true" if candidate == "back" else "false"
        if self.foot.property("current") != current:
            self.foot.setProperty("current", current)
            self.foot.style().unpolish(self.foot)
            self.foot.style().polish(self.foot)

    def labels(self) -> list[str]:
        return [row.findChild(QLabel, "poptext").text() for _number, row in sorted(self.rows.items())]

    def place(self, anchor: QRect, area: QRect) -> None:
        """Sempre no mesmo canto: no alto da tela do mascote, do lado em que ele está. O lugar não depende
        do tamanho do painel nem da página, então a mão encontra o menu sempre ali."""
        self.adjustSize()
        size, margin = self.sizeHint(), self.S(18)
        if anchor.center().x() >= area.center().x():
            x = area.right() - margin - size.width()
        else:
            x = area.left() + margin
        self.move(max(area.left(), x), area.top() + margin)


class MenuCountdown(QWidget):
    """A linha fina embaixo do menu de gestos: encolhe até o menu fechar sozinho."""

    def __init__(self, scale: float) -> None:
        super().__init__()
        self.k = scale
        self.left = 1.0
        self.setFixedHeight(max(3, round(9 * scale)))

    def set_left(self, fraction: float) -> None:
        fraction = max(0.0, min(1.0, fraction))
        if abs(fraction - self.left) > 0.005:
            self.left = fraction
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        side, thick = round(7 * self.k), max(2.0, 3 * self.k)
        y = self.height() - thick
        width = self.width() - 2 * side
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(ui.BORDER))
        painter.drawRoundedRect(QRectF(side, y, width, thick), thick / 2, thick / 2)
        painter.setBrush(QColor(ui.LIGHT))
        painter.drawRoundedRect(QRectF(side, y, width * self.left, thick), thick / 2, thick / 2)


class SlashMenu(QFrame):
    """Skills e comandos que combinam com o "/" digitado. Fica sobre a conversa, logo acima do campo,
    e não tira o foco dele: as setas, o Enter e o Esc chegam aqui pelo próprio campo."""

    picked = Signal(str)
    VISIBLE = 6

    def __init__(self, parent: QWidget, scale: float) -> None:
        super().__init__(parent)
        self.k = scale
        self.setObjectName("popover")
        self.names: list[str] = []
        self.rows: list[ClickFrame] = []
        self.index = 0
        pad = round(5 * scale)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(pad, pad, pad, pad)
        self.area = QScrollArea()
        self.area.setObjectName("poplist")
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.area.verticalScrollBar().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.area.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setObjectName("poplistbody")
        self.column = QVBoxLayout(holder)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(round(1 * scale))
        self.column.addStretch(1)
        self.area.setWidget(holder)
        outer.addWidget(self.area)
        self.hide()

    def set_items(self, items: list[tuple[str, str]]) -> None:
        """``items`` são pares (nome, descrição), na ordem em que aparecem."""
        names = [name for name, _description in items]
        if names == self.names:
            return
        S = lambda value: round(value * self.k)  # noqa: E731
        while self.column.count() > 1:
            _discard(self.column.takeAt(0).widget())
        self.names, self.rows = names, []
        for position, (name, description) in enumerate(items):
            row = ClickFrame()
            row.setObjectName("slashrow")
            line = QHBoxLayout(row)
            line.setContentsMargins(S(8), S(6), S(8), S(6))
            line.setSpacing(S(10))
            label = QLabel(f"/{name}")
            label.setObjectName("poptext")
            detail = ElideLabel(description)
            detail.setObjectName("popsub")
            line.addWidget(label)
            line.addWidget(detail, 1)
            row.clicked.connect(lambda name=name: self.picked.emit(name))
            row.installEventFilter(self)
            self.column.insertWidget(position, row)
            self.rows.append(row)
        self.index = -1
        self.select(0)

    def fit_height(self) -> int:
        """A altura que mostra até ``VISIBLE`` linhas inteiras."""
        if not self.rows:
            return 0
        self.area.widget().ensurePolished()  # as letras só têm o tamanho do tema depois disto
        shown = min(self.VISIBLE, len(self.rows))
        inside = shown * self.rows[0].sizeHint().height() + (shown - 1) * self.column.spacing()
        self.area.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded if len(self.rows) > shown else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        margins = self.layout().contentsMargins()
        return inside + margins.top() + margins.bottom()

    def current(self) -> str:
        return self.names[self.index] if 0 <= self.index < len(self.names) else ""

    def select(self, index: int) -> None:
        if not self.rows:
            return
        index %= len(self.rows)
        if index == self.index:
            return
        for position in (self.index, index):
            if 0 <= position < len(self.rows):
                self.rows[position].setProperty("current", "true" if position == index else "false")
                _repolish(self.rows[position])
        self.index = index
        self.area.ensureWidgetVisible(self.rows[index], 0, 0)

    def step(self, delta: int) -> None:
        self.select(self.index + delta)

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.HoverMove and watched in self.rows:
            self.select(self.rows.index(watched))  # o mouse só escolhe quando se mexe, não quando a lista rola
        return False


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
        self.head.setToolTip("Clique para ver o que a IA fez")
        self._icon = round(12 * k)
        self.head.setIconSize(QSize(self._icon, self._icon))
        self.head.clicked.connect(self._flip)
        self.body = QLabel()
        self.body.setObjectName("toolsbody")
        self.body.setWordWrap(True)
        self.body.setTextFormat(Qt.TextFormat.PlainText)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.setCursor(Qt.CursorShape.IBeamCursor)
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

    def set_width(self, width: int) -> None:
        self._width = width
        self.head.setFixedWidth(width)
        self._update()

    def _flip(self) -> None:
        self.body.setVisible(not self.expanded)
        self._update()

    def _update(self) -> None:
        if not self.items:
            return
        count = len(self.items)
        self.head.setIcon(ui.icon("down" if self.expanded else "forward", ui.FAINT, self._icon))
        prefix = f"{count} ações: " if count > 1 else ""
        self.head.ensurePolished()
        metrics = self.head.fontMetrics()
        room = self._width - self._pad - metrics.horizontalAdvance(prefix)
        last = " ".join(self.items[-1].split())
        self.head.setText(prefix + metrics.elidedText(last, Qt.TextElideMode.ElideRight, max(40, room)))
        if self.expanded:
            self.body.setText("\n".join(i if len(i) <= 600 else i[:599] + "…" for i in self.items))
            _fit(self.body, self._width - 4)


class ProblemCard(QFrame):
    """Um aviso de problema: o rosto do mascote diz o tom, o título diz o que houve, a frase diz o que fazer,
    e os botões resolvem. O erro original fica em "Ver detalhes", para quem quiser copiar."""

    def __init__(self, message: dict, k: float, act) -> None:
        super().__init__()
        self.setObjectName("problem")
        self.k = k
        self.kind = message.get("kind", "other")
        S = lambda value: round(value * k)  # noqa: E731
        row = QHBoxLayout(self)
        row.setContentsMargins(S(12), S(11), S(12), S(11))
        row.setSpacing(S(11))
        self.face = QLabel()
        self.mood = message.get("mood") or "oops"
        self.face.setPixmap(face_pixmap(self.mood, S(34)))
        self.face.setFixedSize(S(34), S(34))
        row.addWidget(self.face, 0, Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setSpacing(S(3))
        self.title = QLabel(message.get("title") or "Não consegui responder")
        self.title.setObjectName("problemtitle")
        self.title.setWordWrap(True)
        self.body = QLabel(message.get("text", ""))
        self.body.setObjectName("problembody")
        self.body.setWordWrap(True)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        column.addWidget(self.title)
        column.addWidget(self.body)
        self.buttons: dict[str, QToolButton] = {}
        self.actions_row = QWidget()
        line = FlowLayout(self.actions_row, S(6))  # botões demais para a largura passam para a linha de baixo
        line.setContentsMargins(0, S(5), 0, 0)
        for index, action in enumerate(message.get("actions") or []):
            button = QToolButton()
            button.setObjectName("primary" if index == 0 else "ghost")
            button.setText(errors.LABELS.get(action, action))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(lambda _checked=False, action=action: act(action))
            self.buttons[action] = button
            line.addWidget(button)
        self.detail = message.get("detail") or ""
        self.more = None
        if self.detail:
            self.more = QToolButton()
            self.more.setObjectName("textlink")
            self.more.setText("Ver detalhes")
            self.more.setCursor(Qt.CursorShape.PointingHandCursor)
            self.more.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.more.clicked.connect(lambda _checked=False: self._flip())
            line.addWidget(self.more)
        if self.buttons or self.more is not None:
            column.addWidget(self.actions_row)
        else:
            self.actions_row.hide()
        self.text = QLabel(self.detail[:4000])
        self.text.setObjectName("problemdetail")
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.TextFormat.PlainText)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.text.setCursor(Qt.CursorShape.IBeamCursor)
        self.text.hide()
        column.addWidget(self.text)
        row.addLayout(column, 1)
        self._width = 0

    @property
    def expanded(self) -> bool:
        return not self.text.isHidden()

    def _flip(self) -> None:
        if self.more is None:
            return
        self.text.setVisible(not self.expanded)
        self.more.setText("Esconder detalhes" if self.expanded else "Ver detalhes")
        self.set_width(self._width)

    def set_width(self, width: int) -> None:
        self._width = width
        S = lambda value: round(value * self.k)  # noqa: E731
        room = width - S(12) * 2 - S(34) - S(11)
        for label in (self.title, self.body, self.text):
            _fit(label, room)
        for button in self.actions_row.findChildren(QToolButton):
            button.ensurePolished()
            button.adjustSize()
        self.actions_row.setFixedSize(room, self.actions_row.layout().heightForWidth(room))
        self.setFixedWidth(width)
        self.layout().activate()
        self.setFixedHeight(self.layout().sizeHint().height())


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
        self._refits: list = []  # um por item: recebe a largura nova quando o painel muda de tamanho
        self._stick = True
        bar = self.verticalScrollBar()
        bar.valueChanged.connect(lambda value: setattr(self, "_stick", value >= bar.maximum() - 4))
        bar.rangeChanged.connect(lambda _low, high: self._stick and bar.setValue(high))

    def _add(self, widget: QWidget, side: str = "left", refit=None) -> None:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        if side == "right":
            row.addStretch(1)
        row.addWidget(widget)
        if side == "left":
            row.addStretch(1)
        self.column.insertLayout(self.column.count() - 2, row)
        if refit is not None:
            self._refits.append(refit)
        self._stick = True

    def set_content_width(self, width: int) -> None:
        """O painel mudou de largura: cada item se ajusta, sem remontar a conversa."""
        if width == self.content_width:
            return
        self.content_width = width
        for refit in self._refits:
            refit(width)

    def add_user(self, text: str, attachments: list[str], image: QImage | None) -> None:
        share = 0.84  # o balão do usuário ocupa no máximo esta parte da largura
        if image is not None and not image.isNull():
            picture = QLabel()
            source = QPixmap.fromImage(image)

            def fit_picture(width: int) -> None:
                pixmap = source.scaledToWidth(
                    min(int(width * share), source.width()), Qt.TransformationMode.SmoothTransformation)
                picture.setPixmap(pixmap)
                picture.setFixedSize(pixmap.size())

            fit_picture(self.content_width)
            self._add(picture, "right", fit_picture)
        for label in attachments:
            chip = QLabel()
            chip.setObjectName("note")
            chip.ensurePolished()

            def fit_chip(width: int, chip=chip, label=label) -> None:
                chip.setText(chip.fontMetrics().elidedText(
                    f"Anexo: {label}", Qt.TextElideMode.ElideRight, int(width * share)))

            fit_chip(self.content_width)
            self._add(chip, "right", fit_chip)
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
            label.setCursor(Qt.CursorShape.IBeamCursor)

            def fit_bubble(width: int) -> None:
                room = int(width * share) - 2 * pad
                natural = label.fontMetrics().boundingRect(
                    0, 0, room, 10000, int(Qt.TextFlag.TextWordWrap), text).width()
                _fit(label, max(12, min(room, natural + 6)))

            fit_bubble(self.content_width)
            box.addWidget(label)
            self._add(bubble, "right", fit_bubble)

    def add_claude(self, text: str) -> ReplyText:
        widget = ReplyText(text, self.content_width, round(13 * self.k))
        self._add(widget, refit=widget.set_width)
        return widget

    def add_tools(self, items: list[str]) -> ToolGroup:
        widget = ToolGroup(items, self.content_width, self.k)
        self._add(widget, refit=widget.set_width)
        return widget

    def add_problem(self, message: dict, act) -> ProblemCard:
        card = ProblemCard(message, self.k, act)
        self._add(card, refit=card.set_width)
        card.set_width(self.content_width)  # depois de entrar no painel: só então vale a fonte do estilo
        return card

    def add_note(self, text: str, rich: bool = False) -> None:
        label = QLabel(text if rich else html.escape(text))
        label.setObjectName("note")
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setWordWrap(True)
        label.linkActivated.connect(self.link_clicked.emit)
        _fit(label, self.content_width)
        self._add(label, refit=lambda width: _fit(label, width))

    def add_widget(self, widget: QWidget, refit=None) -> None:
        self._add(widget, refit=refit)

    def set_thinking(self, text: str | None) -> None:
        self.thinking.setText(text or "")
        self.thinking.setVisible(bool(text))

    def clear(self) -> None:
        self._refits = []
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
    told = Signal(str)  # de outra thread: uma frase curta no balão do mascote
    session_changed = Signal(dict)  # da thread dos gestos: o que gravar no config.json
    gesture_answer = Signal(int, bool)
    mic_event = Signal(object)
    update_checked = Signal(object, str, str)  # o que a conferência achou, quem pediu, erro
    wake_heard = Signal(str)  # da escuta do "Oi {nome}": o pedido dito junto, se houve
    wake_error = Signal(str)
    task_call = Signal(object)  # da thread das chamadas de outros processos: um pedido à lista de tarefas

    def __init__(self, settings: Settings, chat=None) -> None:
        super().__init__()
        self.settings = settings
        self.look = looks.Look.from_settings(settings)
        set_look(self.look)
        self._apply_icon()
        # o ícone dos atalhos (menu Iniciar, área de trabalho, barra de tarefas) segue a aparência, um
        # instante depois da última troca, para quem passa pelas opções não refazer os atalhos a cada clique
        self._icon_timer = QTimer(self)
        self._icon_timer.setSingleShot(True)
        self._icon_timer.setInterval(1200)
        self._icon_timer.timeout.connect(self.sync_shortcut_icon)
        self.state = ControlState(settings.claude_priority_seconds, settings.log_dir)
        self.camera = Camera(settings.camera_index, settings.camera_width, settings.camera_height)
        self.engine = GestureEngine(settings, self.camera, self.state)
        self.engine.frame_sink = self._on_frame
        self.speaker = Speaker(settings.tts_voice, settings.tts_rate, settings.tts_volume)
        self.transcriber = stt.Transcriber(settings)
        self.recorder = stt.Recorder(settings, self.transcriber, self._mic_callback)
        self.wake = wake.WakeListener(self.transcriber, self.mascot_name, on_wake=self.wake_heard.emit,
                                      busy=self._mic_taken, on_error=self.wake_error.emit)
        if chat is None:
            from .chat import ChatSession

            chat = ChatSession(settings)
        self.chat = chat
        self.store = ChatStore(settings.log_dir)
        self.chat_data = self.store.new()
        self.tasks = TaskRunner(settings, lambda: self.state.paused)
        self.hotkeys = HotkeyListener()
        self.server: ipc.CompanionServer | None = None
        self.voice_on = settings.mascot_speak_replies

        self._approvals: list[tuple[int, str]] = []
        # Perguntas com opções que a IA fez e esperam a resposta: cada uma tem o id do pedido, as
        # perguntas, qual está na tela, as respostas já dadas e as opções marcadas (múltipla escolha).
        self._questions: list[dict] = []
        self._attachments: list[dict] = []
        self._stream: ReplyText | None = None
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
        self._capturing = False  # captura de tela pelo gesto em andamento
        self._marker: HandMarker | None = None  # marcação da tela comandada pelas mãos
        self._hand_frame = -1  # último quadro da câmera já entregue à marcação
        self._mark_dictation = False  # o microfone está ditando o comentário de uma marcação
        self._name_dictation = False  # o microfone está ouvindo o nome novo do mascote
        self._name_menu: Popover | None = None
        self._cameras: list[str] | None = None  # nomes lidos do Windows na primeira vez que a lista é aberta
        self._look_menu: Popover | None = None
        self._awake = False  # o Windows está impedido de suspender, por causa das tarefas
        self._step_limited = False  # a IA parou no limite de passos e espera um "continue"
        self._login_needed = False  # o login do Claude Code venceu: a IA só volta depois de entrar de novo
        self._last_text = ""  # texto da última mensagem enviada, para devolver ao campo se ela não foi atendida
        self._last_sent: tuple[str, list] | None = None  # o que foi para a IA na última vez: "Tentar de novo"
        self._oops_until = 0.0  # o mascote fica sem graça por um instante depois de um problema
        self._answer = None  # a última resposta da IA na tela: ganha o botão "Copiar" quando termina
        self._update: updater.Found | None = None  # release mais nova já conferida
        self._update_told = ""  # release já avisada nesta sessão
        self._update_busy = False  # conferência em andamento
        self._update_timer = QTimer(self)
        self._update_timer.setInterval(updater.CHECK_EVERY * 1000)
        self._update_timer.timeout.connect(lambda: self.check_update("timer"))
        self.update_checked.connect(self._on_update_checked)
        self.wake_heard.connect(self._on_wake)
        self.wake_error.connect(self._on_wake_error)
        self._gmenu: GestureMenu | None = None  # menu de gestos aberto
        self._finger = FingerMenu()
        self._menu_path: list[list] = []  # páginas abertas, da raiz à atual: [nome, parte]
        self._menu_slots: dict = {}  # número mostrado -> opção
        self._menu_seen: float | None = None  # última vez em que a mão pediu alguma opção
        self._hand_timer = QTimer(self)
        self._hand_timer.setInterval(33)
        self._hand_timer.timeout.connect(self._hand_tick)
        self._last_prompt: str | None = None
        self._desks: list[desks.Seen] = []  # as telas invisíveis abertas agora
        self.viewer: DeskViewer | None = None  # a janela em que o usuário assiste a elas
        self._asking: Popover | None = None  # a última pergunta antes de fechar
        self._desks_t = 0.0
        self._foreign_hwnd = 0  # a última janela em primeiro plano que não é do mascote
        self._spoken = False  # o texto no campo veio do microfone
        # Modo conversa: depois de responder, o mascote ouve de novo; falar por cima da voz o interrompe.
        self.talk_on = bool(settings.talk_mode)
        self._sentences: talk.Sentences | None = None  # corta em frases a resposta que está chegando
        self._voice_muted = False  # o usuário tomou a palavra: o resto desta resposta não é lido
        self._question_said = False  # a pergunta da IA já foi entregue à voz (lido na thread do microfone)
        self._talk_held = False  # a marcação da tela tirou o microfone da conversa: volta quando ela fechar
        self._reply_open = False  # há uma resposta pedida que ainda não acabou (lido na thread do microfone)
        self._barged = False  # a gravação em curso começou com o usuário falando por cima da voz
        self._false_barges = 0  # interrupções desta resposta que não eram fala
        self._send_when_free = False  # o que foi dito vai assim que a resposta interrompida parar
        self._turn_tools = 0  # ferramentas usadas na resposta em curso
        self._after_task = False  # a última resposta usou ferramentas
        self._times = talk.Stopwatch()  # quanto demora cada etapa entre a fala e a resposta
        self._last_times: dict | None = None
        self.speaker.on_start = lambda: self._times.mark("voice")
        self._where: dict = {}  # monitor em que o mascote está, para a IA se situar
        self._where_rect: tuple | None = None
        self._where_t = 0.0
        self._grip_start: tuple[int, int] | None = None
        self._reflow_due = False
        self._slash_closed = False  # o usuário fechou a lista do "/" com Esc: ela só volta num "/" novo
        self._typing = False  # o cursor está no campo de texto
        self._quitting = False

        self.setWindowTitle(self.mascot_name())
        # Sem isto, um clique no campo de texto faz o Qt chamar o teclado virtual do Windows, e com ele
        # pode vir o iniciador da digitação por voz: a barrinha escura com o microfone e "…" no canto da
        # tela. O mascote tem o microfone dele; o do Windows só atrapalha.
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_DisableNativeVirtualKeyboard)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips)  # dicas mesmo com a janela sem foco
        self._anchor: QPoint | None = None  # canto inferior direito da janela, que nunca sai do lugar sozinho
        self._position_timer = QTimer(self)  # grava o lugar novo depois que o mascote para de mexer
        self._position_timer.setSingleShot(True)
        self._position_timer.setInterval(1500)
        self._position_timer.timeout.connect(self._save_position)
        # Confere de tempos em tempos se a janela está mesmo no monitor do canto guardado. Com monitores de
        # escalas diferentes, o Windows pode deixá-la em outro monitor sem o Qt saber.
        self._place_guard = QTimer(self)
        self._place_guard.setInterval(3000)
        self._place_guard.timeout.connect(self._fix_native_place)
        self._place_guard.start()
        self._frozen: QSize | None = None  # tamanho fixo da janela enquanto o painel é redimensionado
        self._syncing = False
        self._hold = False
        self._mascot_spot: QPoint | None = None  # do canto de baixo, à direita, da janela até o mascote
        self.tips = HoverTips(self)
        # Sem isto o Qt cresce a janela sozinho (para baixo e para a direita) quando o conteúdo não cabe,
        # antes de ela ir para o lugar certo: por um instante ela some. Só _sync_geometry muda o tamanho.
        QVBoxLayout(self).setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self._build()

        self.ui_request.connect(self._on_ui_request)
        self.frame_ready.connect(self._show_frame)
        self.hotkey.connect(self._on_hotkey)
        self.notice.connect(self._note)
        self.told.connect(self._tell)
        self.session_changed.connect(lambda changes: self._save_session(**changes))
        self.gesture_answer.connect(self._answer_approval)
        self.mic_event.connect(self._on_mic_signal)
        self.chat.assistant_delta.connect(self._on_delta)
        self.chat.assistant_text.connect(self._on_assistant)
        self.chat.tool_used.connect(self._on_tool)
        self.chat.permission_requested.connect(self._on_permission)
        self.chat.permission_closed.connect(self._on_permission_closed)
        self.tasks.permission_requested.connect(self._on_permission)
        self.tasks.permission_closed.connect(self._on_permission_closed)
        self.tasks.changed.connect(self._on_tasks_changed)
        self.tasks.finished.connect(self._on_task_finished)
        self.task_call.connect(self._on_task_call)
        self.chat.question_requested.connect(self._on_question)
        self.chat.question_closed.connect(self._on_question_closed)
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
        inner = self._measure()

        root = self.layout()
        root.setContentsMargins(S(16), S(14), S(16), S(6))
        root.setSpacing(2)
        root.addStretch(1)  # se a janela estiver maior que o conteúdo, ele fica embaixo, à direita

        self.panel = QFrame()
        self.panel.setObjectName("panel")
        self.panel.setFixedSize(self.panel_w, self.panel_h)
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
        self.title = ElideLabel(self.mascot_name())
        self.title.setObjectName("title")
        self.status = ElideLabel("")
        self.status.setObjectName("status")
        self.status.hide()  # só aparece com os gestos ligados, a IA pausada ou um erro dos gestos
        self.titles = TitleBlock(self.title, self.status, S(4))
        header.addWidget(self.titles, 1)
        self.btn_new = self._icon_button("newchat", "Nova conversa", self._new_chat)
        header.addWidget(self.btn_new)
        self.btn_menu = self._icon_button("sliders", "Ajustes: gestos, voz e tamanho", self._show_settings_menu)
        header.addWidget(self.btn_menu)
        header.addWidget(self._icon_button("minimize", "Minimizar", lambda: self._set_panel(False),
                                           keys=_key(s.hotkey_mascot)))
        self.btn_close = self._icon_button("close", "Fechar o mascote", self.ask_quit)
        header.addWidget(self.btn_close)
        box.addWidget(self.header)

        self.camera_view = QLabel()
        self.camera_view.setObjectName("camera")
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
        self.approval_text.setAlignment(Qt.AlignmentFlag.AlignTop)
        # Uma sequência de passos pode ser longa: o pedido rola, em vez de esconder o fim de quem vai aprovar.
        self.approval_area = QScrollArea()
        self.approval_area.setObjectName("poplist")
        self.approval_area.setWidgetResizable(True)
        self.approval_area.setFrameShape(QFrame.Shape.NoFrame)
        self.approval_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.approval_area.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setObjectName("poplistbody")
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.approval_text)
        self.approval_area.setWidget(holder)
        approval_box.addWidget(self.approval_area)
        row = QHBoxLayout()
        row.setSpacing(S(6))
        row.addWidget(self._text_button("Permitir", "primary", lambda: self._decide(True), "Permite só esta ação"))
        self.btn_always = self._text_button("Sempre", "ghost", lambda: self._decide(True, always=True),
                                            "Permite esta ferramenta até o fim da conversa")
        row.addWidget(self.btn_always)
        row.addWidget(self._text_button("Negar", "ghost", lambda: self._decide(False), "Não executa esta ação"))
        row.addStretch(1)
        approval_box.addLayout(row)
        self.approval.hide()
        chat_box.addWidget(self.approval)

        self.question = QFrame()  # pergunta da IA com opções: clique, dedos ou resposta escrita
        self.question.setObjectName("approval")
        question_box = QVBoxLayout(self.question)
        question_box.setContentsMargins(S(12), S(10), S(12), S(10))
        question_box.setSpacing(S(6))
        self.question_text = QLabel("")
        self.question_text.setWordWrap(True)
        question_box.addWidget(self.question_text)
        self.question_options = QVBoxLayout()
        self.question_options.setSpacing(S(4))
        question_box.addLayout(self.question_options)
        self.question.hide()
        chat_box.addWidget(self.question)

        # ---- as telas invisíveis em que a IA está trabalhando: só aparece quando há alguma
        self.deskbar = ClickFrame()
        self.deskbar.setObjectName("deskbar")
        line = QHBoxLayout(self.deskbar)
        line.setContentsMargins(S(8), S(5), S(8), S(5))
        line.setSpacing(S(7))
        picture = QLabel()
        picture.setPixmap(ui.pixmap("hidden", ui.LIGHT, S(15)))
        picture.setFixedSize(S(15), S(15))
        line.addWidget(picture)
        self.desk_text = ElideLabel("")
        self.desk_text.setObjectName("desktext")
        line.addWidget(self.desk_text, 1)
        arrow = QLabel()
        arrow.setPixmap(ui.pixmap("forward", ui.FAINT, S(12)))
        arrow.setFixedSize(S(12), S(12))
        line.addWidget(arrow)
        self.deskbar.clicked.connect(self.watch_desks)
        self.tips.attach(self.deskbar, "Assistir ao que a IA faz")
        self.deskbar.hide()
        self._desks, self._desks_t = [], 0.0  # depois de uma remontagem, a linha volta na próxima leitura
        chat_box.addWidget(self.deskbar)

        # ---- compositor: anexos, texto e, embaixo, o + à esquerda; modelo, microfone e enviar à direita
        self.composer = Composer()
        self.composer.setObjectName("composer")
        composer_box = QVBoxLayout(self.composer)
        composer_box.setContentsMargins(S(8), S(9), S(8), S(8))
        composer_box.setSpacing(S(7))
        self.attach_row = QWidget()
        self.attach_box = FlowLayout(self.attach_row, S(5))  # muitos anexos quebram em linhas
        self.attach_box.setContentsMargins(S(4), 0, 0, 0)
        self.attach_row.hide()
        composer_box.addWidget(self.attach_row)
        self.input = InputEdit(S(13))
        self._typing = False
        self.input.intercept = self._slash_key
        self.input.submitted.connect(self._send)
        self.input.image_pasted.connect(self.attach_image)
        self.input.files_dropped.connect(self.attach_files)
        self.input.escaped.connect(lambda: self._set_panel(False))
        self.input.textChanged.connect(self._update_send)
        self.input.textChanged.connect(self._update_slash)
        self.input.focus_changed.connect(self._composer_focus)
        self.composer.field = self.input
        field = QHBoxLayout()
        field.setContentsMargins(S(5), 0, 0, 0)
        field.addWidget(self.input)
        composer_box.addLayout(field)
        tools = QHBoxLayout()
        tools.setSpacing(S(6))
        round_size = 2 * S(15)  # o dobro do raio do estilo: fica redondo em qualquer escala
        self.btn_attach = self._icon_button("plus", "Anexar e usar skills", self._show_attach_menu, 16)
        self.btn_attach.setObjectName("plus")
        self.btn_attach.setFixedSize(round_size, round_size)
        tools.addWidget(self.btn_attach)
        self.level = QProgressBar()
        self.level.setRange(0, 100)
        self.level.setTextVisible(False)
        self.level.setFixedSize(S(80), S(4))
        self.level.hide()
        tools.addWidget(self.level)
        self.mic_hint = ElideLabel("")
        self.mic_hint.setObjectName("hint")
        tools.addWidget(self.mic_hint, 1)
        self.btn_model = QToolButton()
        self.btn_model.setObjectName("modelchip")
        self.btn_model.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_model.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_model.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_model.setLayoutDirection(Qt.LayoutDirection.RightToLeft)  # a seta fica depois do nome
        self.btn_model.setIcon(ui.icon("down", ui.FAINT, S(11)))
        self.btn_model.setIconSize(QSize(S(11), S(11)))
        self.btn_model.clicked.connect(lambda _checked=False: self._show_model_menu())
        tools.addWidget(self.btn_model)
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
        self.btn_new_big.setIcon(ui.icon("plus", ui.LIGHT, S(15)))
        self.btn_new_big.setIconSize(QSize(S(15), S(15)))
        self.btn_new_big.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new_big.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_new_big.clicked.connect(lambda _checked=False: self._new_chat())
        list_box.addWidget(self.btn_new_big)
        self.btn_tasks = QPushButton("  Tarefas")
        self.btn_tasks.setObjectName("newchat")
        self.btn_tasks.setIcon(ui.icon("clock", ui.LIGHT, S(15)))
        self.btn_tasks.setIconSize(QSize(S(15), S(15)))
        self.btn_tasks.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_tasks.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_tasks.clicked.connect(lambda _checked=False: self.show_tasks())
        list_box.addWidget(self.btn_tasks)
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

        # ---- página dos servidores MCP dos modelos locais
        self.mcp_page = McpPage(self, Switch, ClickFrame)
        self.pages.addWidget(self.mcp_page)

        # ---- página das tarefas agendadas
        self.task_page = TaskPage(self, Switch, ClickFrame, FlowLayout, ElideLabel)
        self.pages.addWidget(self.task_page)

        self.slash = SlashMenu(self.panel, self.k)
        self.slash.picked.connect(self._use_skill)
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

    def _page_header(self, title: str, slot=None) -> QHBoxLayout:
        """O título de uma página e o Voltar. ``slot``: para onde ele volta; sem ele, para a conversa."""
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
        back.clicked.connect(lambda _checked=False: slot() if slot else self._show_page(PAGE_CHAT))
        self.tips.attach(back, "Voltar" if slot else "Voltar para a conversa aberta")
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
        if self.viewer is not None:
            self.viewer.set_scale(self.k)
        if focused:
            self.input.setFocus()
        self._refresh()

    def _info_html(self) -> str:
        s = self.settings
        commands = {"mic": "Liga o microfone.", "chat": "Abre o chat.", "mascot": "Mostra ou minimiza o mascote.",
                    "talk": "Liga ou desliga o modo conversa.",
                    "annotate": "Abre a marcação da tela.", "capture": "Captura a tela e anexa ao chat."}

        def what(text: str) -> str:
            """Tecla vira tecla; gesto e lugar ficam como texto."""
            if re.match(r"(Ctrl|Alt|Shift|Esc|Enter|/$)", text):
                return (f"<span style='background:{ui.RAISED}; color:{ui.TEXT}; font-family:Cascadia Mono, Consolas; "
                        f"font-size:{self.S(11)}px'>&nbsp;{text}&nbsp;</span>")
            return f"<span style='color:{ui.TEXT}'>{text}</span>"

        def rows(pairs) -> str:
            return "".join(
                f"<tr><td width='42%' style='padding:5px 12px 5px 0'>{what(a)}</td>"
                f"<td style='padding:5px 0; color:{ui.MUTED}'>{b}</td></tr>" for a, b in pairs
            )

        poses = [
            (f"{POSE_PT.get(pose, pose).capitalize()}, segurando meio segundo", commands.get(command, command))
            for pose, command in s.mascot_gesture_commands.items()
        ]
        sections = [
            ("Falar com a IA", [
                (_key(s.hotkey_mic), "Liga o <b>microfone</b>. A mensagem é enviada quando você para de falar "
                                     "(1 s de silêncio; em falas longas, até 2 s). Aperte de novo para "
                                     "enviar na hora."),
                (_key(s.hotkey_chat), "Abre o <b>chat</b> com o cursor no campo de texto."),
                (_key(s.hotkey_annotate), "<b>Marca a tela</b>: arraste sobre o que interessa, comente e envie."),
                (_key(s.hotkey_selection), "Anexa o <b>texto selecionado</b> em qualquer programa. No Explorador "
                                           "de Arquivos, anexa os <b>arquivos selecionados</b>."),
                ("Enter / Shift+Enter", "Envia a mensagem / quebra a linha."),
                ("/", "Lista as <b>skills</b> e os comandos. As setas escolhem e o Enter confirma. "
                      "A mesma lista abre no botão +."),
                ("Ctrl+V", "Com um print ou uma imagem copiada, <b>anexa a imagem</b> à mensagem. Arquivos "
                           "copiados também viram anexos."),
                ("Arrastar", "Solte no campo um <b>arquivo ou uma pasta</b> (PDF, planilha, documento) para "
                             "anexar. O botão + também abre o seletor de arquivos."),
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
            ("Enquanto a IA trabalha", [
                ("Ajustes  >  Trabalhar sem o meu mouse", "A IA clica e digita nas janelas sem mover o seu mouse nem trazê-las "
                                                          "para a frente."),
                ("Linha acima do campo de texto", "Aparece quando a IA abre uma <b>tela invisível</b>. Clique para "
                                                  "assistir ao vivo. O anel mostra onde a IA acabou de agir."),
                ("Fechar tela, na janela de assistir", "Encerra a tela depois de você confirmar. Fechar a janela de "
                                                       "assistir não para a IA."),
            ]),
            ("Gestos do copiloto", [
                ("Moldura com as duas mãos", "Faça um L com cada mão, como quem enquadra uma foto, e segure "
                                             "meio segundo. Abre a <b>marcação da tela</b> em que o mascote "
                                             "está."),
                ("Moldura, com a marcação aberta", "A moldura vira um retângulo na tela. Mova as mãos para "
                                                   "levá-lo, afaste-as para aumentá-lo e <b>segure parada</b> "
                                                   "para fixar a marcação."),
                ("Gesto do microfone, na marcação", "<b>Dita o comentário</b> da última marcação."),
                ("Joinha, na marcação", "<b>Envia</b> as marcações ao chat. Sem nenhuma, envia a tela inteira."),
                ("Polegar para baixo, na marcação", "<b>Desfaz</b> a última marcação. Sem nenhuma, fecha."),
                ("Passar a mão aberta para um lado", "Leva o mascote para a <b>tela desse lado</b>. Com uma "
                                                     "tela só, ele vai para o canto desse lado."),
                ("Mão aberta parada", "Segure a mão aberta, sem mexer, por quase um segundo. Abre o <b>menu de "
                                      "gestos</b>: parar ou pausar a IA, nova conversa, modelo, permissões, "
                                      "conversas, skills e ajustes."),
                ("Dedos, com o menu aberto", "Mostre <b>1, 2, 3 ou 4 dedos</b> para escolher a opção com esse "
                                             "número. <b>Polegar para baixo</b> volta ou fecha."),
            ] + poses),
            ("Responder à IA com a mão", [
                ("Joinha", "Permite o pedido na tela. Se a resposta terminou numa pergunta de sim ou não "
                           "(“Posso enviar?”), <b>manda “Sim”</b> no chat."),
                ("Polegar para baixo", "Nega o pedido. Na pergunta de sim ou não, <b>manda “Não”</b>."),
                ("Escolha entre duas opções", "Em “Envio agora ou depois?”, <b>joinha ou 1 dedo</b> manda "
                                              "“Agora” e <b>polegar para baixo ou 2 dedos</b> manda “Depois”. "
                                              "Na de sim ou não, 1 dedo é sim e 2 dedos, não."),
                ("Gesto do microfone, com ele aberto", "<b>Encerra a fala e envia</b> na hora."),
                ("Mão aberta", "Parar."),
            ]),
            ("O que o Claude pode fazer", [
                ("Sem perguntar", "Ver a tela, ler arquivos, rodar comandos que só consultam, listar janelas "
                                  "e processos, pesquisar na web."),
                ("Com a sua aprovação", "Comandos que alteram algo, editar arquivos, clicar, digitar, usar a "
                                        "área de transferência e a webcam, abrir e encerrar programas."),
                ("Modo automático", "No botão do modelo, em <b>Permissões</b>. A IA age sem perguntar a cada "
                                    "passo. O que é arriscado é barrado ou ainda pede a sua confirmação. "
                                    f"{_key(s.hotkey_pause_claude)} pausa na hora."),
            ]),
        ]
        body = "".join(
            f"<p style='margin:16px 0 4px 0; color:{ui.TEXT}; font-family:Bahnschrift SemiBold; "
            f"font-size:{self.S(14)}px'>{title}</p><table width='100%' cellspacing='0'>{rows(pairs)}</table>"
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
        """Põe o mascote onde ele estava ao fechar. Se aquele monitor não existe mais, vai para o canto
        do monitor principal."""
        area = QGuiApplication.primaryScreen().availableGeometry()
        spot = QPoint(area.right() - 2, area.bottom() - 4)
        saved = self.settings.mascot_position
        if isinstance(saved, list) and len(saved) == 2 and all(isinstance(v, int) for v in saved):
            point = QPoint(saved[0], saved[1])
            if any(screen.availableGeometry().adjusted(-8, -8, 8, 8).contains(point)
                   for screen in QGuiApplication.screens()):
                spot = point
        self._anchor = spot
        self._sync_geometry()

    def _measure(self) -> int:
        """As medidas que dependem da largura do painel. Devolve a largura útil, sem as margens."""
        S = self.S
        inner = self.panel_w - 2 * S(14)
        self.camera_size = (inner, min(S(180), inner * 9 // 16))
        self._chip_width = max(S(70), inner - S(160))  # o que sobra depois do +, do microfone e do enviar
        return inner

    def _reflow(self) -> None:
        """O painel mudou de tamanho: textos, câmera e botões se ajustam sem remontar nada."""
        self._reflow_due = False
        inner = self._measure()
        self.camera_view.setFixedSize(*self.camera_size)
        self.view.set_content_width(inner - self.S(20))
        self._on_catalog()
        self.panel.layout().activate()
        self._place_slash()
        self.update()  # a sombra acompanha o painel

    def paintEvent(self, _event) -> None:
        """A sombra do painel, desenhada direto na janela. Um efeito gráfico no painel faria cada realce
        de botão e cada letra digitada redesenharem o painel inteiro."""
        if not self.panel.isVisible():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        rect = QRectF(self.panel.geometry()).translated(0, self.S(4))
        radius, spread = self.S(18), max(4, self.S(13))
        for step in range(spread, 0, -1):  # camadas finas, da mais larga à mais justa: a soma dá o esfumado
            painter.setBrush(QColor(0, 0, 0, round(2 + 9 * (1 - step / spread) ** 2)))
            painter.drawRoundedRect(rect.adjusted(-step, -step, step, step), radius + step, radius + step)

    def _sync_geometry(self) -> None:
        """Ajusta a janela ao conteúdo num passo só (posição e tamanho juntos), com o canto inferior
        direito parado: tudo o que cresce, cresce para cima e para a esquerda, e o mascote não se mexe."""
        if self._hold or self._anchor is None or self._syncing:
            return
        layout = self.layout()
        layout.activate()
        content = layout.sizeHint()
        size = self._frozen or content
        rect = QRect(self._anchor.x() - size.width(), self._anchor.y() - size.height(), size.width(), size.height())
        old = self.geometry()
        if rect == old:
            self._note_mascot_spot()
            return
        visible = self.isVisible()
        hwnd = int(self.winId()) if visible else 0
        self._syncing = True
        cloaked = False
        try:
            # O Windows move a janela na hora, ainda com o desenho antigo, e o novo chega depois: sem
            # cuidado, por um quadro o mascote aparece fora do lugar ou some. Com o canto parado, a janela
            # vai para a geometria nova já com a imagem certa, numa chamada só. Se isso não der (o canto
            # mudou, ou o Windows recusou), ela fica escondida até o desenho novo chegar.
            if visible and rect.bottomRight() == old.bottomRight() and self._swap(hwnd, old, rect, content):
                pass
            elif visible:
                try:
                    ctypes.windll.dwmapi.DwmFlush()
                except (AttributeError, OSError):
                    pass
                _cloak(hwnd, True)
                cloaked = True
            self.setGeometry(rect)
            if visible:
                self.repaint()  # desenha já no tamanho novo
        finally:
            self._syncing = False
            if cloaked:
                _cloak(hwnd, False)
        self._note_mascot_spot()

    def _native_screen_ok(self) -> bool:
        """True quando a janela está, para o Windows, no monitor onde fica o canto guardado. Sem como
        saber (janela escondida, canto fora das telas), considera que está."""
        if self._anchor is None or not self.isVisible():
            return True
        native = _window_rect(int(self.winId()))
        corner = self._anchor - QPoint(1, 1)
        screen = QGuiApplication.screenAt(corner)
        if native is None or screen is None:
            return True
        # No Windows o Qt mantém o canto de cima, à esquerda, de cada tela em pixels de verdade; dentro dela,
        # as medidas são multiplicadas pela escala.
        origin, ratio = screen.geometry().topLeft(), screen.devicePixelRatio()
        expected = _Point(origin.x() + round((corner.x() - origin.x()) * ratio),
                          origin.y() + round((corner.y() - origin.y()) * ratio))
        actual = _Point(native[2] - 1, native[3] - 1)
        try:
            user32 = ctypes.windll.user32
            user32.MonitorFromPoint.restype = ctypes.c_void_p
            user32.MonitorFromPoint.argtypes = [_Point, ctypes.c_uint32]
            return user32.MonitorFromPoint(expected, 2) == user32.MonitorFromPoint(actual, 2)  # 2 = o mais próximo
        except (AttributeError, OSError, ctypes.ArgumentError):
            return True

    def _fix_native_place(self) -> bool:
        """Devolve a janela ao monitor do canto guardado se o Windows a deixou em outro. True se corrigiu."""
        if self._hold or self._syncing or self._frozen is not None or self._native_screen_ok():
            return False
        screen = QGuiApplication.screenAt(self._anchor - QPoint(1, 1))
        # Esconder e mostrar de novo é como a janela abre no lugar certo: o Qt recria a posição e a escala a
        # partir do canto guardado. Mover a janela visível entre telas de escalas diferentes deixa a escala errada.
        self._syncing = True  # nada disso conta como o usuário arrastando o mascote
        try:
            self.hide()
            handle = self.windowHandle()
            if handle is not None and screen is not None:
                handle.setScreen(screen)
            size = self._frozen or self.layout().sizeHint()
            self.setGeometry(QRect(self._anchor.x() - size.width(), self._anchor.y() - size.height(),
                                   size.width(), size.height()))
            self.show()
        finally:
            self._syncing = False
        print(f"[mascote] a janela estava em outro monitor; voltou para {screen.name() if screen else '?'}",
              file=sys.stderr)
        return True

    def _note_mascot_spot(self) -> None:
        """Guarda onde o mascote fica em relação ao canto parado, enquanto o conteúdo está bem arrumado."""
        hint = self.layout().sizeHint()
        if hint.width() <= self.width() and hint.height() <= self.height():
            corner = self.mascot.mapTo(self, QPoint(0, 0))
            self._mascot_spot = QPoint(self.width() - corner.x(), self.height() - corner.y())

    def _swap(self, hwnd: int, old: QRect, rect: QRect, content: QSize) -> bool:
        """Leva a janela de ``old`` a ``rect`` (mesmo canto de baixo, à direita) sem quadro errado no meio.

        Se o conteúdo novo cabe na janela atual, ele já está arrumado nela, encostado no canto: a imagem
        nova é esse desenho, recortado ou com folga transparente. Se não cabe (o painel acabou de abrir),
        a imagem de passagem é só o mascote no lugar dele; o resto chega no desenho seguinte.
        """
        native = _window_rect(hwnd)
        if native is None:
            return False
        ratio = self.devicePixelRatioF()
        width, height = max(1, round(rect.width() * ratio)), max(1, round(rect.height() * ratio))
        if content.width() <= old.width() and content.height() <= old.height():
            shot = self.grab().toImage()
            left, top = width - shot.width(), height - shot.height()
        elif self._mascot_spot is not None:
            shot = _snapshot(self.mascot)  # sem o fundo da paleta: o resto da janela fica transparente
            left = width - round(self._mascot_spot.x() * ratio)
            top = height - round(self._mascot_spot.y() * ratio)
        else:
            return False
        shot.setDevicePixelRatio(1.0)
        frame = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        frame.fill(Qt.GlobalColor.transparent)
        painter = QPainter(frame)
        painter.drawImage(left, top, shot)
        painter.end()
        return _present(hwnd, frame, native[2] - width, native[3] - height)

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
            self._position_timer.start()

    def _set_panel(self, visible: bool) -> None:
        self.tips.hide()
        if bool(visible) != self.settings.mascot_panel_open and not getattr(self, "_quitting", False):
            self._save_session(mascot_panel_open=bool(visible))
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
            self._sync_geometry()
        size = (max(min_w, min(max_w, self._grip_start[0] - dx)), max(min_h, min(max_h, self._grip_start[1] - dy)))
        if size == (self.panel_w, self.panel_h):
            return
        self.panel_w, self.panel_h = size
        self.panel.setFixedSize(self.panel_w, self.panel_h)
        if not self._reflow_due:  # vários movimentos do mouse entre dois quadros viram um ajuste só
            self._reflow_due = True
            QTimer.singleShot(0, self._reflow)

    def _on_grip_done(self) -> None:
        if self._grip_start is None:
            return
        self._grip_start = None
        self.settings.mascot_panel_width = round(self.panel_w / self.k)
        self.settings.mascot_panel_height = round(self.panel_h / self.k)
        self._save_ui()
        self._reflow()
        self._frozen = None  # a janela volta a ter o tamanho do conteúdo, de uma vez
        self._sync_geometry()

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
                "talk_mode": self.talk_on,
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
        menu.row("Nome", self._show_name_menu, "name", value=short_name(self.mascot_name(), 16), opens=True)
        menu.row("Aparência", self._show_look_menu, "palette", value=self.look.summary(), opens=True)
        menu.separator()
        menu.title("Gestos")
        menu.row("Gestos pela webcam", lambda _value: self._toggle_gestures(), "hand",
                 _key(s.hotkey_toggle_gestures), checked=running, keep_open=False)
        menu.row("Câmera", self._show_camera_menu, "camera", value=short_name(self._camera_name(), 16),
                 opens=True)
        menu.row("Mostrar a câmera", self._set_preview, "camera",
                 checked=self.engine.show_preview, enabled=running)
        menu.row("Menu pela mão aberta", self._set_gesture_menu, "menu", checked=s.mascot_gesture_menu,
                 enabled=running)
        menu.separator()
        menu.title("Chat")
        menu.row("Ler as respostas em voz alta", self._set_voice, "volume", checked=self.voice_on)
        menu.row("Modo conversa", self._set_talk, "mic", sub=self._talk_sub(), checked=self.talk_on,
                 keep_open=False)
        menu.row(self._wake_label(), self._set_wake, "mic", sub="Microfone sempre aberto, só neste PC",
                 checked=s.wake_word)
        menu.row("Usar skills", lambda value: self._set_chat_option("chat_skills", value), "spark",
                 checked=s.chat_skills)
        if self.chat.provider == "claude":
            menu.row("MCPs da conta do Claude", lambda value: self._set_chat_option("chat_user_mcps", value), "plug",
                     sub="Mais ferramentas, mais uso do plano", checked=s.chat_user_mcps)
            menu.row("Navegador do Chrome", lambda value: self._set_chat_option("chat_browser", value), "globe",
                     sub="Pela extensão Claude in Chrome", checked=s.chat_browser)
        else:
            menu.row("MCPs dos modelos locais", self.show_mcps, "plug", sub="Ollama e LM Studio", opens=True)
        menu.row("Trabalhar sem o meu mouse", self._set_quiet, "cursor",
                 sub="A IA age nas janelas sem interromper você", checked=s.quiet_first)
        menu.row("Telas invisíveis", self.watch_desks, "hidden", value=self._desks_label())
        menu.row("Contas do Piu", self._show_accounts_menu, "key", value=self._accounts_label(), opens=True)
        menu.row("Pausar a IA", lambda _value: self._toggle_pause(), "pause",
                 _key(s.hotkey_pause_claude), checked=self.state.paused)
        menu.separator()
        menu.segments("Tamanho da interface", [(f"{round(value * 100)}%", value) for value in SCALES],
                      min(SCALES, key=lambda value: abs(value - s.mascot_scale)), self.set_scale)
        menu.separator()
        menu.row("Abrir com o Windows", self._set_autostart, "power", checked=shortcuts.exists("startup"))
        menu.row("Atualizar sozinho", self._set_auto_update, "refresh", sub=f"Versão {__version__}",
                 checked=s.auto_update)
        menu.row(self._update_label(), self._update_action, "down")
        menu.row("Comandos e atalhos", self.show_commands, "help")
        return menu

    # -------------------------------------------------------- contas do Piu ----
    def _accounts_label(self) -> str:
        return "Prontas" if accounts.ready(accounts.folder(self.settings)) else "Nenhuma ainda"

    def _show_accounts_menu(self) -> Popover:
        s, menu = self.settings, Popover(self, self.k, self.S(292))
        ready = accounts.ready(accounts.folder(s))
        menu.title("Contas do Piu")
        menu.note("Um navegador só do Piu. Você entra nele uma vez, e a IA trabalha com essas contas numa tela invisível, sem "
                  "tocar no seu.")
        menu.row("Abrir e entrar nas contas", self.open_accounts, "globe")
        menu.row("Trazer as senhas do meu navegador", lambda: self.open_accounts("import"), "down",
                 sub="Você escolhe o que trazer, na página do navegador")
        menu.separator()
        menu.row("Entrar sozinho", lambda value: self._set_accounts("accounts_login", value), "key",
                 sub="O navegador preenche a senha salva. A IA não a vê", checked=s.accounts_login)
        menu.row("Preencher códigos", lambda value: self._set_accounts("accounts_codes", value), "name",
                 sub="Os que chegam por e-mail ou num aviso do Windows", checked=s.accounts_codes)
        menu.segments("E-mail em que os códigos chegam", [(label, key) for key, (label, _url) in accounts.MAILS.items()],
                      s.accounts_mail, lambda key: self._set_accounts("accounts_mail", key))
        if ready:
            menu.separator()
            menu.row("Apagar estas contas", self._ask_erase_accounts, "trash")
        self._open_popover(menu, self.btn_menu, align_right=True)
        return menu

    def _set_accounts(self, key: str, value) -> None:
        """A tela das contas relê estes ajustes a cada passo."""
        setattr(self.settings, key, value)
        self._save_session(**{key: value})

    def open_accounts(self, page: str = "") -> None:
        """Abre o navegador do Piu à vista, para o usuário entrar nas contas."""
        try:
            name = accounts.open_for_user(self.settings, page)
        except (accounts.AccountsError, OSError) as exc:
            self._tell(str(exc))
            return
        self._tell(f"Abri o navegador do Piu ({name}). Quando terminar, feche-o: só então a IA pode usar as contas.")

    def _ask_erase_accounts(self) -> None:
        self._confirm(self.btn_menu, "Apagar as contas do Piu?",
                      "Ele sai de todos os sites, e as senhas salvas nesse navegador se perdem. O seu navegador fica como está.",
                      "Manter", "Apagar", self.erase_accounts, above=False)

    def erase_accounts(self) -> None:
        try:
            accounts.erase(self.settings)
        except accounts.AccountsError as exc:
            self._tell(str(exc))
            return
        self._tell("Apaguei as contas do Piu.")

    def _desks_label(self) -> str:
        return {0: "Nenhuma aberta", 1: "1 aberta"}.get(len(self._desks), f"{len(self._desks)} abertas")

    def _look_for_desks(self) -> None:
        """Atualiza a linha das telas invisíveis. Ela some quando a última fecha."""
        found = desks.seen(self.settings.log_dir)
        known = {d.key for d in self._desks}
        fresh = [d for d in found if d.key not in known]
        if fresh and not self.panel.isVisible() and not (self.viewer and self.viewer.isVisible()):
            self._say(f"Trabalhando na tela invisível “{uia.shorten(fresh[0].name, 28)}”. Para ver: botão direito em mim, "
                      "Telas invisíveis.", 6)
        changed = [d.key for d in found] != [d.key for d in self._desks]
        self._desks = found
        if len(found) == 1:
            text = f"Tela invisível “{found[0].name}”: {found[0].doing}"  # o passo de agora
        else:
            text = f"{len(found)} telas invisíveis: " + ", ".join(d.name for d in found)
        self.desk_text.set_full(text if found else "")
        if changed:
            self.deskbar.setVisible(bool(found))
            self._reflow()
        if self.viewer is not None and self.viewer.isVisible():
            self.viewer.set_desks(found)

    def watch_desks(self, activate: bool = True, full: bool = False) -> None:
        """Abre a janela em que se assiste às telas invisíveis. ``activate`` falso não tira o teclado do usuário."""
        if self.viewer is None:
            self.viewer = DeskViewer(self.settings.log_dir, self.k, ElideLabel)
            self.viewer.close_asked.connect(self._ask_close_desk)
            self.viewer.close_all_asked.connect(self._ask_close_desks)
        self._look_for_desks()
        self.viewer.set_desks(self._desks)
        self.viewer.open_on((self.screen() or QGuiApplication.primaryScreen()).availableGeometry(), activate)
        if full:
            self.viewer.fill(True)

    def _confirm(self, button: QWidget, title: str, why: str, keep: str, close: str, run, above: bool = True) -> None:
        """Pergunta antes de fechar o que a IA está usando. Clicar fora ou apertar Esc deixa como está, e a opção
        segura fica mais perto do botão: um clique repetido não fecha nada."""
        menu = Popover(button.window(), self.k, self.S(260))
        menu.title(title, strong=True)
        menu.note(why)
        rows = [(close, run, "close"), (keep, lambda: None, "check")]
        for text, slot, icon in rows if above else reversed(rows):
            menu.row(text, slot, icon)
        self._asking = menu
        self._open_popover(menu, button, above=above, align_right=True)

    def _desk_risk(self, desk: desks.Seen) -> str:
        return ("A IA está no meio de uma tarefa nela. " if desk.working else "") + "O que está aberto nela se perde."

    def _ask_close_desk(self, desk: desks.Seen, button: QWidget) -> None:
        self._confirm(button, f"Fechar a tela “{uia.shorten(desk.name, 28)}”?", self._desk_risk(desk), "Manter aberta",
                      "Fechar a tela", lambda: self.close_desk(desk))

    def _ask_close_desks(self, button: QWidget) -> None:
        self._confirm(button, f"Fechar as {len(self._desks)} telas?", "O que está aberto nelas se perde.", "Manter abertas",
                      "Fechar todas", self.close_desks)

    def close_desk(self, desk: desks.Seen) -> None:
        desk.close(self.settings.log_dir)
        self._tell(f"Fechei a tela invisível “{desk.name}”.")

    def close_desks(self) -> None:
        for desk in self._desks:
            desk.close(self.settings.log_dir)
        self._tell("Fechei as telas invisíveis.")

    def _own_desks(self) -> list[desks.Seen]:
        """As telas da IA do mascote: elas fecham junto com ele."""
        return [desk for desk in desks.seen(self.settings.log_dir) if desk.chat]

    def ask_quit(self) -> None:
        """Fecha o mascote. Se a IA dele estiver usando telas invisíveis, pergunta antes."""
        own, task = self._own_desks(), self.tasks.current
        if not own and task is None:
            self.quit()
            return
        self.show()
        opened = self.panel.isVisible()
        why = (f"A tarefa “{uia.shorten(task.name, 28)}” para no meio, com o que ela está fazendo." if task is not None else
               self._quit_risk(own))
        self._confirm(self.btn_close if opened else self.mascot, "Fechar o mascote?", why, "Manter aberto",
                      "Fechar mesmo assim", self.quit, above=not opened)

    def _quit_risk(self, own: list[desks.Seen]) -> str:
        return (f"A tela invisível “{uia.shorten(own[0].name, 28)}” fecha junto, com o que a IA está fazendo nela."
                if len(own) == 1 else f"{len(own)} telas invisíveis fecham junto, com o que a IA está fazendo nelas.")

    def _set_quiet(self, enabled: bool) -> None:
        """A IA age nas janelas sem o mouse do usuário? O servidor relê este ajuste a cada sequência."""
        self.settings.quiet_first = bool(enabled)
        try:
            save_settings({"quiet_first": bool(enabled)})
        except (OSError, ValueError) as exc:
            print(f"[mascote] não gravei o config.json: {exc}", file=sys.stderr)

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

    # ------------------------------------------------------ atualização ----
    def _update_ready(self) -> bool:
        found = self._update
        return found is not None and found.release is not None and not found.blocked

    def _update_label(self) -> str:
        return f"Atualizar para a {self._update.release.version}" if self._update_ready() else "Procurar atualização"

    def _update_action(self, *_args) -> None:
        if self._update_ready():
            self.apply_update()
        else:
            self.check_update("manual")

    def _set_auto_update(self, enabled: bool) -> None:
        self.settings.auto_update = bool(enabled)
        try:
            save_settings({"auto_update": bool(enabled)})
        except (OSError, ValueError) as exc:
            print(f"[mascote] não gravei o config.json: {exc}", file=sys.stderr)
        if enabled:
            self._update_timer.start()
        else:
            self._update_timer.stop()
        self._tell("Vou me atualizar sozinho ao abrir." if enabled
                   else "Não confiro mais sozinho. Procure a atualização em Ajustes.")

    def check_update(self, origin: str = "manual") -> None:
        """Confere no GitHub se saiu uma release mais nova, sem travar a janela.

        ``origin`` diz quem pediu: ``startup`` (ao abrir: instala sozinho), ``timer`` (só avisa),
        ``manual`` (o usuário pediu: avisa o resultado) ou ``apply`` (instala assim que achar)."""
        if self._update_busy:
            return
        self._update_busy = True
        if origin in ("manual", "apply"):
            self._tell("Conferindo se há versão nova…")
        log_dir = self.settings.log_dir

        def work() -> None:
            found, error = None, ""
            try:
                found = updater.find(log_dir)
            except updater.UpdateError as exc:
                error = str(exc)
            except Exception as exc:  # a conferência nunca derruba o mascote
                error = f"erro inesperado ({exc})"
            self.update_checked.emit(found, origin, error)

        threading.Thread(target=work, name="update-check", daemon=True).start()

    def _on_update_checked(self, found, origin: str, error: str) -> None:
        self._update_busy = False
        asked = origin in ("manual", "apply")
        if found is None:
            if asked:
                self._note(f"Não consegui conferir se há versão nova: {error}.")
            else:
                print(f"[mascote] atualização: {error}", file=sys.stderr)
            return
        if found.release is None:
            self._update = None
            if asked:
                self._tell(f"Você já tem a versão mais recente ({found.current}).")
            return
        release = found.release
        self._update = found
        again = self._update_told == release.tag
        self._update_told = release.tag
        if found.blocked:
            if asked or not again:
                self._note(f"Saiu a versão {release.version}, mas não posso instalar sozinho: {found.blocked}.")
            return
        last = updater.read_state(self.settings.log_dir).get("result") or {}
        failed_before = last.get("ok") is False and last.get("tag") == release.tag
        on_open = origin == "startup" and self.settings.auto_update and not failed_before
        if (on_open or origin == "apply") and not self.chat.busy:
            self.apply_update()
            return
        if asked or not again:
            self._note(
                f"Saiu a versão {release.version}. "
                f"<a href='{UPDATE_LINK}' style='color:{ui.LINK}'>Atualizar agora</a>",
                rich=True,
            )
            if not self.panel.isVisible():
                self._say(f"Saiu a versão {release.version}. Abra o painel para atualizar.", 12)

    def apply_update(self) -> None:
        """Instala a release já conferida: sobe o processo que troca os arquivos e fecha o mascote."""
        if not self._update_ready():
            self.check_update("apply")
            return
        if self.chat.busy:
            self._tell("Espere a resposta terminar para atualizar.")
            return
        found = self._update
        if not updater.spawn_apply(found.release, found.kind, self.settings.log_dir, os.getpid(), sys.argv[1:]):
            self._note("Não consegui iniciar a atualização. Rode atualizar.cmd na pasta do projeto.")
            return
        self._update = None
        self._say(f"Atualizando para a versão {found.release.version}. Volto em instantes.", 20)
        QTimer.singleShot(1500, self.quit)

    def _report_update(self) -> None:
        """Ao abrir: conta como terminou a última atualização, uma vez só."""
        log_dir = self.settings.log_dir
        result = updater.read_state(log_dir).get("result") or {}
        if not result or result.get("seen"):
            return
        updater.write_state(log_dir, result=dict(result, seen=True))
        version = str(result.get("version") or "")
        if result.get("ok"):
            self._note(f"Atualizei para a versão {version}. Reinicie o app do Claude para as ferramentas "
                       "dele usarem a versão nova.")
            if not self.panel.isVisible():
                self._say(f"Atualizei para a versão {version}.", 8)
        else:
            self._problem(errors.Problem(
                "update", f"A atualização para a {version} não terminou",
                f"Continuo na versão {__version__}, que funciona. Tente de novo ou rode atualizar.cmd na pasta "
                "do projeto.", [errors.UPDATE], "oops", str(result.get("detail") or "")))

    def _show_settings_menu(self) -> None:
        self._open_popover(self._settings_menu(), self.btn_menu, align_right=True)

    # --------------------------------------------------------------- nome ----
    def mascot_name(self) -> str:
        return talk.clean_name(self.settings.mascot_name) or NAME

    def named(self) -> bool:
        return bool(talk.clean_name(self.settings.mascot_name))

    def _speaker_name(self) -> str:
        """Quem fala nos pedidos e nas perguntas: o nome do mascote (Piu, se o usuário não deu outro)."""
        return self.mascot_name()

    def _show_name_menu_here(self) -> None:
        """O mesmo campo do nome, aberto a partir da tela vazia."""
        menu = Popover(self, self.k, self.S(264))
        menu.title("Nome do mascote")
        menu.entry(self.settings.mascot_name, NAME, self.set_name, talk.NAME_MAX)
        menu.note("Enter salva. Dá para dizer também: “vou te chamar de …”.")
        self._name_menu = menu
        self._open_popover(menu, self.composer, above=True)

    # ------------------------------------------------------------- câmera ----
    def cameras(self, fresh: bool = False) -> list[str]:
        """Os nomes das câmeras deste computador, na ordem dos números do `camera_index`."""
        if fresh or self._cameras is None:
            self._cameras = list_cameras()
        names = list(self._cameras)
        index = self.settings.camera_index
        while len(names) <= index:  # a câmera guardada não apareceu na lista: ela continua escolhível
            names.append(f"Câmera {len(names) + 1}")
        return names

    def _camera_name(self) -> str:
        names = self._cameras or []
        index = self.settings.camera_index
        return names[index] if 0 <= index < len(names) else f"Câmera {index + 1}"

    def _show_camera_menu(self) -> Popover:
        menu = Popover(self, self.k, self.S(264))
        menu.title("Câmera dos gestos")
        for index, name in enumerate(self.cameras(fresh=True)):
            menu.row(name, lambda index=index: self.set_camera(index), "camera",
                     selected=index == self.settings.camera_index, keep_open=False)
        menu.note("A troca vale na hora, mesmo com os gestos ligados.")
        self._open_popover(menu, self.btn_menu, align_right=True)
        return menu

    def set_camera(self, index: int) -> None:
        """Troca a câmera dos gestos e grava a escolha. Abrir a câmera nova leva um instante: fica numa
        thread, e se ela não abrir a anterior continua."""
        old = self.settings.camera_index
        if index == old:
            return
        self.settings.camera_index = index
        try:
            save_settings({"camera_index": index})
        except (OSError, ValueError) as exc:
            print(f"[mascote] não gravei o config.json: {exc}", file=sys.stderr)
        name = self._camera_name()

        def work() -> None:
            try:
                self.camera.switch(index)
            except Exception as exc:  # noqa: BLE001 - o motivo vai para o aviso
                self.settings.camera_index = old
                try:
                    save_settings({"camera_index": old})
                except (OSError, ValueError):
                    pass
                self.notice.emit(f"A câmera “{name}” não abriu, então continuo com a anterior. {exc}")
                return
            self.told.emit(f"Câmera dos gestos: {name}.")

        threading.Thread(target=work, name="camera-switch", daemon=True).start()

    def _show_name_menu(self) -> None:
        menu = Popover(self, self.k, self.S(264))
        menu.title("Nome do mascote")
        menu.entry(self.settings.mascot_name, NAME, self.set_name, talk.NAME_MAX)
        menu.note(f"Enter salva. Vazio volta a “{NAME}”. Dá para dizer também: “vou te chamar de …”.")
        self._name_menu = menu
        self._open_popover(menu, self.btn_menu, align_right=True)

    def set_name(self, name: str, quiet: bool = False) -> None:
        """Dá um nome ao mascote. Ele aparece no painel e a IA passa a atender por ele já na próxima mensagem."""
        name = talk.clean_name(name)
        if name == NAME:
            name = ""
        self.settings.mascot_name = name
        try:
            save_settings({"mascot_name": name})
        except (OSError, ValueError) as exc:
            print(f"[mascote] não gravei o config.json: {exc}", file=sys.stderr)
        self.setWindowTitle(self.mascot_name())
        self._update_placeholder()
        if self._empty is not None:
            self._render_chat()
        self._refresh()
        self._happy_until = time.monotonic() + 1.5
        if not quiet:
            self._tell(f"Agora eu me chamo {name}." if name else f"Voltei a me chamar {NAME}.")

    # ----------------------------------------------------------- aparência ----
    def _show_look_menu(self) -> None:
        """Ajustes > Aparência: o mascote em prévia e as escolhas, que já valem a cada clique."""
        menu = Popover(self, self.k, self.S(272))
        menu.title("Aparência")
        picker = LookPicker(self.look, self.k, self.mascot.light)
        picker.changed.connect(self.set_look)
        menu.box.addWidget(picker)
        menu.note("Dá para pedir também: “modelo pinguim”, “fica azul”, “põe óculos”, “tema DJ”.")
        self._look_menu = menu
        self._open_popover(menu, self.btn_menu, align_right=True)

    def set_look(self, look: looks.Look) -> None:
        """Troca a aparência do mascote: o corpo, o rosto dos avisos e o ícone da janela mudam na hora."""
        look = looks.Look.of(look.color, look.eyes, look.accessory, look.design)
        self.look = look
        set_look(look)
        changes = look.config()
        for key, value in changes.items():
            setattr(self.settings, key, value)
        try:
            save_settings(changes)
        except (OSError, ValueError) as exc:
            print(f"[mascote] não gravei o config.json: {exc}", file=sys.stderr)
        self.mascot.set_look(look)
        for card in self.findChildren(ProblemCard):
            card.face.setPixmap(face_pixmap(card.mood, card.face.width()))
        self._apply_icon()
        self._icon_timer.start()
        self._happy_until = time.monotonic() + 1.5

    def _apply_icon(self) -> None:
        """O ícone da janela e da barra de tarefas acompanha a aparência; o padrão usa o arquivo do app."""
        app = QApplication.instance()
        if app is None:
            return
        if self.look == looks.Look() and shortcuts.ICON.is_file():
            app.setWindowIcon(QIcon(str(shortcuts.ICON)))
            return
        icon = QIcon()
        for side in (16, 24, 32, 48, 64, 128, 256):
            icon.addPixmap(icon_pixmap(side, self.look))
        app.setWindowIcon(icon)

    def sync_shortcut_icon(self) -> threading.Thread:
        """Grava o ícone com a aparência de agora e troca o dos atalhos, se ele mudou. O desenho é feito
        aqui (o Qt só desenha na thread da janela); o arquivo e os atalhos, numa thread à parte."""
        picture = icon_pixmap(256, self.look)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        picture.save(buffer, "PNG")
        png = bytes(buffer.data())
        folder = shortcuts.icon_folder(self.settings.log_dir)

        def work() -> None:
            try:
                path, created = shortcuts.icon_for(png, folder)
                if created:
                    shortcuts.set_icon(path)
            except (shortcuts.ShortcutError, OSError, ValueError) as exc:
                print(f"[mascote] não troquei o ícone dos atalhos: {exc}", file=sys.stderr)

        worker = threading.Thread(target=work, name="shortcut-icon", daemon=True)
        worker.start()
        return worker

    def start_name_dictation(self) -> None:
        """Ditar o nome, sem teclado: o próximo texto do microfone vira o nome do mascote."""
        if self.recorder.active:
            self.recorder.cancel()
        self.speaker.stop()
        self._name_dictation = True
        self._set_panel(True)
        self._show_page(PAGE_CHAT)
        self._set_mic_state("listening")
        self._hint("Diga o meu nome novo.", 10)
        beep("ok")
        self.recorder.start()

    def _on_name_mic(self, event: tuple) -> None:
        kind = event[0]
        if kind == "level":
            self.level.setValue(int(event[1] * 100))
            return
        if kind in ("speech", "transcribing", "listening"):
            self._set_mic_state("transcribing" if kind == "transcribing" else "speech")
            return
        if kind == "barge":
            return
        self._name_dictation = False
        self._set_mic_state("idle")
        if kind == "text":
            said = str(event[1])
            name = talk.naming(said) or talk.clean_name(re.sub(r"^(?:o\s+)?(?:meu|seu)\s+nome\s+(?:e|é)\s+", "",
                                                                  said, flags=re.IGNORECASE))
            if name:
                self.set_name(name)
                return
        self._hint("Não ouvi o nome. Tente de novo.")

    def _attach_menu(self) -> Popover:
        s = self.settings
        menu = Popover(self, self.k, self.S(236))
        menu.row("Marcar a tela", self.start_annotation, "mark", _key(s.hotkey_annotate))
        menu.row("Anexar arquivo", self.pick_files, "file")
        menu.row("Usar a seleção", self.use_selection, "text", _key(s.hotkey_selection))
        menu.separator()
        menu.row("Skills", self._show_skills_menu, "spark", opens=True)
        return menu

    def _show_attach_menu(self) -> None:
        self._open_popover(self._attach_menu(), self.btn_attach, above=True)

    # ------------------------------------------------- IA, modelo e skills ----
    def _effort_now(self) -> str:
        """O nível de inteligência em vigor: o escolhido ou, sem escolha, o padrão do modelo."""
        chat = self.chat
        model = chat.current_model()
        if not chat.effort and model is not None and model.default_effort in model.efforts:
            return model.default_effort
        return chat.effort

    def _on_catalog(self) -> None:
        """Mudou o provedor, a lista de modelos ou a escolha: atualiza o botão do compositor."""
        chat = self.chat
        model = chat.current_model()
        name = (model.short or model.label) if model else chat.label
        effort = self._effort_now()
        parts = ([] if chat.provider == "claude" and model else [chat.label]) + ([name] if model else [])
        if effort and model is not None and model.efforts:
            parts.append(EFFORTS.get(effort, effort))
        if chat.auto:
            parts.append("Auto")  # quem olha o campo de texto vê que a IA está agindo sem perguntar
        full = " · ".join(parts)
        if self.btn_model.property("auto") != ("true" if chat.auto else "false"):
            self.btn_model.setProperty("auto", "true" if chat.auto else "false")
            _repolish(self.btn_model)
        self.btn_model.ensurePolished()
        self.btn_model.setText(self.btn_model.fontMetrics().elidedText(
            full, Qt.TextElideMode.ElideRight, self._chip_width - self.S(30)))
        detail = f"{chat.label}: {model.label}" if model else chat.label
        if chat.auto:
            detail += ", no modo automático"
        self.tips.attach(self.btn_model,
                         f"{detail}. Clique para trocar o modelo, a inteligência, as permissões ou a IA")
        self._update_placeholder()

    def _model_menu(self, page: str = "models") -> Popover:
        """O menu do modelo, uma lista curta por vez: modelos (com a inteligência, as permissões e a IA
        no fim), ``more`` (versões antigas), ``effort`` (níveis de inteligência), ``permission`` (perguntar
        antes ou modo automático) e ``provider`` (as IAs)."""
        chat = self.chat
        catalog = chat.catalog()
        chosen = chat.current_model()
        menu = Popover(self, self.k, self.S(216))
        menu.page = page
        home = self._show_model_menu

        def model_row(model) -> None:
            row = menu.row(model.label, lambda model_id=model.id: self.chat.set_model(model_id),
                           selected=chosen is not None and model.id == chosen.id, find=model.description)
            if model.description:
                self.tips.attach(row, model.description)

        if page == "more":
            menu.header("Mais modelos", home)
            menu.begin_list(self.S(230))
            for model in catalog.models:
                if model.extra:
                    model_row(model)
            menu.end_list()
            return menu
        if page == "effort":
            menu.header("Inteligência", home)
            efforts = chat.efforts()
            current = self._effort_now()
            levels = list(efforts)
            if not (chosen is not None and chosen.default_effort in efforts):
                levels.insert(0, "")  # sem padrão do modelo, a IA escolhe sozinha
            for level in levels:
                menu.row(EFFORTS.get(level, level), lambda level=level: self.chat.set_effort(level),
                         selected=level == current)
            return menu
        if page == "permission":
            menu.header("Permissões", home)
            checker = ("A verificação de segurança do Claude aprova ou barra cada ação"
                       if chat.provider == "claude" else "Só confirma o que é difícil de desfazer")
            menu.row("Perguntar antes", lambda: self._pick_auto(False), selected=not chat.auto,
                     sub="Comandos, edições e cliques pedem aprovação")
            menu.row("Automático", lambda: self._pick_auto(True), selected=chat.auto, sub=checker)
            return menu
        if page == "provider":
            menu.header("IA", home)
            for status in chat.provider_list():
                current = status.id == chat.provider
                menu.row(status.label, lambda provider=status.id: self._pick_provider(provider),
                         sub=status.reason or (catalog.account if current else ""),
                         enabled=status.available or current, selected=current)
            menu.separator()
            menu.row("Procurar de novo", self.chat.refresh, "refresh")
            return menu

        main = [model for model in catalog.models if not model.extra]
        older = [model for model in catalog.models if model.extra]
        if catalog.models:
            menu.begin_list(self.S(230))
            for model in main or older:
                model_row(model)
            menu.end_list()
            if main and older:
                menu.row("Mais modelos", lambda: self._show_model_menu("more"), opens=True,
                         value=chosen.label if chosen is not None and chosen.extra else "")
        else:
            status = next((s for s in chat.provider_list() if s.id == chat.provider), None)
            waiting = status.reason if status is not None and not status.available else "Procurando os modelos…"
            menu.row(waiting or "Nenhum modelo encontrado", lambda: None, enabled=False)
        menu.separator()
        if chat.efforts():
            effort = self._effort_now()
            menu.row("Inteligência", lambda: self._show_model_menu("effort"), opens=True,
                     value=EFFORTS.get(effort, effort))
        menu.row("Permissões", lambda: self._show_model_menu("permission"), opens=True,
                 value="Automático" if chat.auto else "Perguntar")
        menu.row("IA", lambda: self._show_model_menu("provider"), opens=True, value=chat.label)
        return menu

    def _show_model_menu(self, page: str = "models") -> None:
        self._open_popover(self._model_menu(page), self.btn_model, above=True, align_right=True)

    def _pick_auto(self, auto: bool) -> None:
        """Liga ou desliga o modo automático: a IA age sem pedir aprovação a cada passo."""
        if auto == self.chat.auto:
            return
        self.chat.set_auto(auto)
        self._tell(f"Modo automático: ajo sem perguntar. {_key(self.settings.hotkey_pause_claude)} pausa na hora."
                   if auto else "Volto a perguntar antes de agir.")

    def _pick_provider(self, provider: str) -> None:
        if provider == self.chat.provider:
            return
        if self.chat.busy:
            self._tell("Espere a resposta terminar para trocar a IA.")
            return
        if self.chat_data["messages"]:  # a memória da conversa fica na IA que a criou: a outra começa do zero
            self._leave_chat()
            self.chat_data = self.store.new()
            self._stream_msg = None
            self._render_chat()
            self._show_page(PAGE_CHAT)
        if self.chat.set_provider(provider):
            self._tell(f"Agora quem responde é o {self.chat.label}.")

    def _skills_menu(self) -> Popover:
        menu = Popover(self, self.k, self.S(280))
        menu.header("Skills", self._show_attach_menu)
        skills = self.chat.skills()
        if not skills:
            menu.row("Nenhuma skill encontrada", lambda: None, enabled=False,
                     sub="Ligue “Usar skills” em Ajustes" if not self.settings.chat_skills else
                     f"O {self.chat.label} não tem skills instaladas")
            return menu
        if len(skills) > 8:
            menu.filter_field("Procurar skill ou comando")
        menu.begin_list(self.S(264))
        for skill in sorted(skills, key=lambda item: (item.kind != "command", item.name.lower())):
            description = " ".join(skill.description.split())
            menu.row(f"/{skill.name}", lambda name=skill.name: self._use_skill(name),
                     sub=description if len(description) <= 46 else description[:45] + "…", find=description)
        menu.end_list()
        return menu

    def _show_skills_menu(self) -> None:
        self._open_popover(self._skills_menu(), self.btn_attach, above=True)

    # ------------------------------------------------- skills pelo "/" ----
    def _update_slash(self) -> None:
        """Mostra, acima do campo, as skills e os comandos que combinam com o "/" que está sendo digitado."""
        match = re.fullmatch(r"/([\w.:-]*)", self.input.toPlainText())
        if match is None:
            self._slash_closed = False
            self.slash.hide()
            return
        if self._slash_closed or not self._typing or self.pages.currentIndex() != PAGE_CHAT:
            self.slash.hide()
            return
        word = match.group(1).lower()
        found = [skill for skill in self.chat.skills() if word in skill.name.lower()]
        found.sort(key=lambda skill: (not skill.name.lower().startswith(word), skill.kind != "command",
                                      skill.name.lower()))
        if not found:
            self.slash.hide()
            return
        self.slash.set_items([(skill.name, " ".join(skill.description.split())) for skill in found[:40]])
        self._place_slash()
        self.slash.show()
        self.slash.raise_()

    def _place_slash(self) -> None:
        if self.slash.isHidden() and not self.slash.names:
            return
        corner = self.composer.mapTo(self.panel, QPoint(0, 0))
        height = min(self.slash.fit_height(), max(self.S(40), corner.y() - self.S(50)))
        self.slash.setGeometry(corner.x(), corner.y() - self.S(6) - height, self.composer.width(), height)

    def _slash_key(self, event) -> bool:
        """Com a lista do "/" aberta, as setas andam por ela, Enter ou Tab escolhem e Esc fecha."""
        if not self.slash.isVisible():
            return False
        key = event.key()
        if key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            self.slash.step(1 if key == Qt.Key.Key_Down else -1)
            return True
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab):
            self._use_skill(self.slash.current())
            return True
        if key == Qt.Key.Key_Escape:
            self._slash_closed = True
            self.slash.hide()
            return True
        return False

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
        menu.row("Tarefas", self.show_tasks, "clock", value=self._tasks_label())
        menu.row("Telas invisíveis", self.watch_desks, "hidden", value=self._desks_label())
        menu.separator()
        menu.row("Desligar os gestos" if self.engine.running else "Ligar os gestos", self._toggle_gestures, "hand",
                 _key(s.hotkey_toggle_gestures))
        menu.row("Liberar a IA" if self.state.paused else "Pausar a IA", self._toggle_pause, "pause",
                 _key(s.hotkey_pause_claude))
        menu.row("Comandos e atalhos", self.show_commands, "help")
        menu.separator()
        menu.row("Fechar o mascote", self.ask_quit, "power")
        return menu

    def _show_menu(self, pos: QPoint) -> None:
        self.tips.hide()
        self._mascot_menu().open_at_point(pos)

    def _toggle_list(self) -> None:
        self._show_page(PAGE_CHAT if self.pages.currentIndex() == PAGE_LIST else PAGE_LIST)

    def _show_page(self, page: int) -> None:
        if page == PAGE_LIST:
            self._render_list()
        elif page == PAGE_MCP:
            self.mcp_page.refresh()
        elif page == PAGE_TASKS:
            self.task_page.refresh()
        self.pages.setCurrentIndex(page)
        self._update_slash()
        self.btn_list.setProperty("active", "true" if page == PAGE_LIST else "false")
        _repolish(self.btn_list)
        self.tips.attach(self.btn_list, "Voltar para a conversa" if page == PAGE_LIST else "Conversas guardadas")

    def show_commands(self) -> None:
        self._set_panel(True)
        self._show_page(PAGE_INFO)

    def show_mcps(self) -> None:
        """Abre a aba dos servidores MCP dos modelos locais."""
        self._set_panel(True)
        self._show_page(PAGE_MCP)

    # ------------------------------------------------------------- tarefas ----
    def show_tasks(self, task_id: str = "") -> None:
        """Abre a página Tarefas, na lista ou numa tarefa."""
        self._set_panel(True)
        if self.task_page.view == "task":
            self.task_page.view = "list"  # um formulário pela metade continua onde estava
        self._show_page(PAGE_TASKS)
        if task_id:
            self.task_page.open_task(task_id)

    def _tasks_label(self) -> str:
        on = sum(1 for task in self.tasks.tasks if task.on and task.when != "manual")
        return f"{on} ligada" + ("s" if on != 1 else "") if on else "Nenhuma ligada"

    def _on_tasks_changed(self) -> None:
        self._stay_awake()
        if self.pages.currentIndex() == PAGE_TASKS:
            self.task_page.refresh()

    def _on_task_finished(self, task) -> None:
        """O resultado chega até o usuário, sem abrir o painel na frente do que ele faz. "Nada a fazer" fica só no histórico."""
        run = task.runs[0]
        self.task_page.show_result(task)
        said = headline(run["text"])[0]
        if run["state"] == "stopped" or (run["state"] == "ok" and said.lower().startswith(tasks.NOTHING.lower())):
            return
        self._happy_until = time.monotonic() + (1.5 if run["state"] == "ok" else 0)
        self._note(f"Tarefa <b>{html.escape(task.name)}</b>: {html.escape(said)} "
                   f"<a href='{TASK_LINK}{task.id}' style='color:{ui.LINK}'>Ver</a>", rich=True)
        if not self.panel.isVisible() or self.pages.currentIndex() != PAGE_CHAT:
            self._say(f"{task.name}: {said}", 15)

    def set_awake(self, on: bool) -> None:
        self.settings.tasks_awake = bool(on)
        try:
            save_settings({"tasks_awake": bool(on)})
        except (OSError, ValueError) as exc:
            print(f"[mascote] não gravei o config.json: {exc}", file=sys.stderr)
        self._stay_awake()
        self.task_page.refresh()

    def _stay_awake(self) -> None:
        """Segura a suspensão do Windows enquanto há tarefa ligada. A tela pode apagar, e fechar o Piu solta."""
        wanted = self.settings.tasks_awake and any(t.on and t.when != "manual" for t in self.tasks.tasks)
        if wanted != self._awake:
            self._awake = wanted
            system.keep_awake(wanted)

    def continue_run(self, task, run: dict) -> None:
        """Leva o resultado de uma tarefa para o chat, com a memória dela, para o usuário responder."""
        chat_id = f"tarefa-{task.id}-{int(run['at'])}"
        if self.store.load(chat_id) is None:
            data = {**self.store.new(), "id": chat_id, "title": f"Tarefa: {task.name}", "session_id": run.get("session"),
                    "provider": run.get("provider") or "claude",
                    "messages": [{"role": "user", "text": task.prompt}, {"role": "assistant", "text": run["text"]}]}
            self.store.save(data)
        self._open_chat(chat_id)
        self.input.setFocus()

    def _open_link(self, url: str) -> None:
        if url == CONTINUE_LINK:
            self._continue_task()
        elif url == UPDATE_LINK:
            self.apply_update()
        elif url == LOGIN_LINK:
            self._open_login()
        elif url.startswith(TASK_LINK):
            self.show_tasks(url.removeprefix(TASK_LINK))
        elif url.startswith("ms-settings:"):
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
        self._stream = self._stream_msg = self._tools = self._empty = self._answer = None
        messages = self.chat_data["messages"]
        if not messages:
            self._show_empty()
        for message in messages:
            self._render(message)
        if streaming is not None and messages and messages[-1] is streaming:
            self._stream_msg = streaming  # a resposta em andamento continua no mesmo bloco
        else:
            self._stream = None
            if self._answer is not None and not self.chat.busy:
                self._answer.offer_copy()

    def _show_empty(self) -> None:
        S = self.S
        holder = QWidget()
        box = QVBoxLayout(holder)
        box.setContentsMargins(S(6), S(22), S(6), 0)
        box.setSpacing(S(7))
        box.addStretch(2)
        name = self.mascot_name()
        hello = QLabel(f"Oi, eu sou {name}." if self.named() else f"Oi, eu sou o {name}.")
        hello.setObjectName("hello")
        hello.setWordWrap(True)
        box.addWidget(hello)
        tip = QLabel("Escreva, fale ou marque algo na tela. Eu vejo a tela, rodo comandos e mexo no computador "
                     "com a sua aprovação.")
        tip.setObjectName("note")
        tip.setWordWrap(True)
        box.addWidget(tip)
        box.addSpacing(S(12))
        buttons = []
        options = [
            ("spark", "O que tem na minha tela agora?", lambda: self._suggest("O que tem na minha tela agora?")),
            ("mark", "Marcar algo na tela e comentar", self.start_annotation),
            ("mic", "Falar em vez de digitar", lambda: self.start_dictation()),
        ]
        if not self.named():
            options.append(("name", "Dar um nome para mim", self._show_name_menu_here))
        for icon_name, text, slot in options:
            button = QPushButton("  " + text)
            button.setObjectName("suggest")
            button.setIcon(ui.icon(icon_name, ui.MUTED, S(15)))
            button.setIconSize(QSize(S(15), S(15)))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(lambda _checked=False, slot=slot: slot())
            box.addWidget(button)
            buttons.append(button)
        box.addStretch(3)

        def refit(content: int) -> None:
            _fit(hello, content - S(12))
            _fit(tip, content - S(12))
            for button in buttons:
                button.setFixedWidth(content - S(12))
            holder.setMinimumHeight(max(0, self.view.viewport().height() - S(16)))

        self._empty = holder
        self.view.add_widget(holder, refit)
        refit(self.view.content_width)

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
        if role == "user" and self._answer is not None:  # a resposta anterior terminou: ganha o "Copiar"
            self._answer.offer_copy()
            self._answer = None
        if role == "user":
            image = QImage(message["image"]) if message.get("image") else None
            self.view.add_user(message.get("text", ""), message.get("attachments") or [], image)
        elif role == "claude":
            self._stream = self._answer = self.view.add_claude(message.get("text", ""))
        elif role == "tools":
            self._tools = self.view.add_tools(message["items"])
        elif role == "problem":
            self.view.add_problem(message, self._problem_action)
        else:
            old = errors.from_note(message.get("text", ""), self._who_ai())  # conversa de antes dos cartões
            if old is not None:
                self.view.add_problem(old.message(), self._problem_action)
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

    def _problem(self, problem: errors.Problem, spoken: str = "") -> None:
        """Mostra um aviso de problema e faz a cara do mascote combinar com ele."""
        self._flush_stream()
        self._stream = self._stream_msg = None
        self._push(problem.message())
        self._oops_until = time.monotonic() + 4.0
        if not self.panel.isVisible():
            self._say(spoken or f"{problem.title}. Abra o painel para ver.", 12)

    def _who_ai(self) -> str:
        return f"o {self.chat.label}"

    def _retryable(self) -> bool:
        messages = self.chat_data["messages"]
        return (not self.chat.busy and bool(messages) and messages[-1].get("role") == "problem"
                and errors.RETRY in (messages[-1].get("actions") or []))

    def _problem_action(self, action: str) -> None:
        if action == errors.RETRY:
            self._retry()
        elif action == errors.LOGIN:
            self._open_login()
        elif action == errors.CONTINUE:
            self._continue_task()
        elif action == errors.COMPACT:
            if not self.chat.busy:
                self.input.setPlainText("/compact")
                self._send()
        elif action == errors.NEW:
            self._new_chat()
        elif action == errors.MODEL:
            self._show_model_menu()
        elif action == errors.MIC:
            os.startfile(MIC_SETTINGS)
        elif action == errors.UPDATE:
            self.apply_update()

    def _retry(self) -> None:
        """Manda de novo a última mensagem, com os anexos, sem repetir o balão dela na conversa."""
        if self.chat.busy:
            return
        sent = self._last_sent
        if sent is None:  # conversa reaberta: os anexos já não estão na memória, o texto ainda está
            last = next((m for m in reversed(self.chat_data["messages"]) if m.get("role") == "user"), None)
            if last is None or not last.get("text"):
                return
            sent = (last["text"], [])
        self._step_limited = self._login_needed = False
        self._stream = self._stream_msg = None
        self._turn_tools = 0
        self._reply_open = True
        self.chat.send(sent[0], sent[1], self._context())
        self._hint("Tentando de novo…")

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
            self.list_column.insertWidget(0, empty)
        group = None
        for entry in chats:
            current = entry["id"] == self.chat_data["id"]
            name = day_group(entry["updated"])
            if name != group:  # conversas agrupadas por dia: Hoje, Ontem, Anteriores
                label = QLabel(name)
                label.setObjectName("section")
                label.setContentsMargins(S(10), 0 if group is None else S(8), 0, S(2))
                self.list_column.insertWidget(self.list_column.count() - 1, label)
                group = name
            item = ClickFrame()
            item.setObjectName("chatitem")
            item.setProperty("current", "true" if current else "false")
            item.setProperty("chat_id", entry["id"])
            row = QHBoxLayout(item)
            row.setContentsMargins(S(10), S(7), S(6), S(7))
            row.setSpacing(S(6))
            texts = QVBoxLayout()
            texts.setSpacing(1)
            title = ElideLabel()
            title.setObjectName("itemtitle")
            title.set_full(entry["title"], tip=True)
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
        self._login_needed = False
        self._step_limited = False
        if self.chat.busy:
            self.chat.interrupt()
        if self.recorder.guarding:
            self.recorder.cancel()
        self._send_when_free = False
        self._sentences = None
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

    def _open_login(self) -> None:
        """Abre um terminal no login do Claude Code. É o único jeito: o login pede o navegador e a conta."""
        cli = claude_cli()
        if cli is None:
            self._note(f"Não achei o Claude Code neste computador. Instale-o e rode `{LOGIN_COMMAND}` num terminal.")
            return
        try:
            subprocess.Popen(["cmd.exe", "/k", cli, "auth", "login"], creationflags=subprocess.CREATE_NEW_CONSOLE,
                             cwd=os.path.expanduser("~"))
        except OSError as exc:
            self._note(f"Não consegui abrir o terminal ({exc}). Rode `{LOGIN_COMMAND}` num terminal.")
            return
        self._tell("Abri o login num terminal. Depois de entrar, envie a mensagem de novo.")

    def _continue_task(self) -> None:
        """Manda a IA seguir de onde parou (depois da pausa no limite de passos)."""
        if self.chat.busy:
            return
        if not self.input.toPlainText().strip():
            self.input.setPlainText(CONTINUE_TEXT)
        self._send()  # se já havia um rascunho no campo, ele vai no lugar do "continue"

    def _send(self) -> None:
        text = self.input.toPlainText().strip()
        if text and self._question() is not None:
            # A IA está esperando uma resposta: o que foi escrito ou ditado vale como "outra resposta".
            self.input.clear()
            self._spoken = False
            self._answer_question(text)
            return
        if self.chat.busy or (not text and not self._attachments):
            return
        self._step_limited = False
        self._login_needed = False
        self._last_text = text
        named = talk.naming(text)
        if named:  # "vou te chamar de Eric Jr": o nome muda já, e a mensagem segue para a IA responder
            self.set_name(named, quiet=True)
        wanted = looks.request(text, self.look)
        if wanted is not None and wanted != self.look:  # "fica azul": muda já, e a IA responde em seguida
            self.set_look(wanted)
        attached = len(self._attachments)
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
        self._talk_until = 0.0
        self._sentences = None
        self._voice_muted = self._send_when_free = False
        self._false_barges = 0
        self._push(message)
        self._save()
        spoken, self._spoken = self._spoken, False
        talking = spoken and self.talk_on
        # Conversa curta, que não pede nada ao computador, vai para o modelo rápido; o resto, para o
        # modelo escolhido. Quem decide é só o que foi dito: ver ``talk.quick_turn``.
        quick = talking and talk.quick_turn(text, attached, self._after_task) and self.chat.quick_profile() is not None
        self._turn_tools = 0
        self._reply_open = True
        self._times.mark("sent")
        self._times.note(quick=bool(quick))
        self._last_sent = ("\n\n".join(parts), images)
        if quick:
            self.chat.send("\n\n".join(parts), images, self._context(spoken, talking), quick=True)
        else:
            self.chat.send("\n\n".join(parts), images, self._context(spoken, talking))
        if self.talk_on:
            self._listen_after_reply()

    # ------------------------------------------------------ modo conversa ----
    def _mic_callback(self, *event) -> None:
        """Avisos do microfone, na thread dele. Calar a voz não espera a fila da interface: cada
        centésimo com a voz saindo é eco em cima do que o usuário está dizendo."""
        if event[0] == "barge":
            if event[1] == "pause":
                self.speaker.pause()
            elif event[1] == "resume":
                self.speaker.resume()
        self.mic_event.emit((self.recorder.serial, event))

    def _on_mic_signal(self, item: tuple) -> None:
        """Na thread da interface. Um aviso que já estava na fila quando a gravação foi cancelada não vale."""
        serial, event = item
        if serial == self.recorder.serial:
            self._on_mic_event(event)

    def _reply_state(self) -> str:
        """Como está a resposta do mascote, para o microfone do modo conversa (chamado na thread dele):
        "playing" com a voz saindo, "pending" enquanto ela não acabou, "done" quando é a vez do usuário."""
        speaker = self.speaker
        if speaker.speaking and not speaker.paused:
            return "playing"
        if speaker.busy:
            return "pending"
        # Com uma pergunta da IA já lida, a vez é do usuário, mesmo com a resposta por terminar.
        return "pending" if self._reply_open and not self._question_said else "done"

    def _listen_after_reply(self, barge: bool | None = None) -> None:
        """Modo conversa: enquanto o mascote responde, o microfone vigia se o usuário fala por cima da
        voz; quando a resposta acaba, ouve a fala seguinte sem ninguém pedir."""
        if self._mark_dictation or self._overlay is not None:
            return  # a marcação da tela tem o microfone dela
        if self.recorder.listening:
            self.recorder.cancel()  # a mensagem foi escrita com o microfone aberto: ele recomeça depois
        s = self.settings
        self.recorder.start(watch=self._reply_state, silence=s.talk_silence_seconds, wait=s.talk_wait_seconds,
                            barge=barge)

    def _resume_talk(self) -> None:
        """Devolve o microfone à conversa, depois que a marcação da tela fechou."""
        if self.talk_on and not self.recorder.active and not self._quitting:
            self._listen_after_reply()

    def _take_the_floor(self) -> None:
        """O usuário tomou a palavra: a voz para e o que falta desta resposta não é lido."""
        self.speaker.stop()
        self._talk_until = 0.0
        self._sentences = None
        self._voice_muted = True

    def _set_talk(self, enabled: bool) -> None:
        """Liga ou desliga o modo conversa. Ligado, as respostas são lidas e o microfone abre já."""
        self.talk_on = self.settings.talk_mode = bool(enabled)
        if self.talk_on:
            self.voice_on = True
        elif self.recorder.guarding:
            self.recorder.cancel()
        self._save_ui()
        self._set_mic_state(self._mic_state)
        if not self.talk_on:
            self._tell("Modo conversa desligado.")
            return
        self._tell("Modo conversa ligado. Fale depois do bipe. Para eu parar de ouvir, diga “tchau”.")
        if not self.chat.busy and not self.recorder.active and self._overlay is None:
            self.start_dictation()

    # ------------------------------------------------------- "Oi {nome}" ----
    def _wake_label(self) -> str:
        return f"Ouvir “Oi {self.mascot_name()}”"

    def _mic_taken(self) -> bool:
        """O mascote está usando o microfone ou falando: a escuta do "Oi {nome}" solta o microfone."""
        try:
            return bool(self._quitting or self.recorder.active or self.speaker.busy or self._overlay is not None
                        or self._mark_dictation or self._name_dictation)
        except AttributeError:  # ainda abrindo
            return True

    def _set_wake(self, enabled: bool) -> None:
        """Liga ou desliga a escuta do "Oi {nome}"."""
        self.settings.wake_word = bool(enabled)
        self._save_session(wake_word=self.settings.wake_word)
        name = self.mascot_name()
        if self.settings.wake_word:
            self.wake.start()
            self._tell(f"Diga “Oi {name}” para me chamar. O microfone fica aberto, e o áudio não sai do computador.")
        else:
            self.wake.stop()
            self._tell(f"Parei de ouvir o “Oi {name}”.")

    def _on_wake(self, rest: str) -> None:
        """Ouvi "Oi {nome}": o mascote vem para a tela do usuário e ouve o pedido. Se o pedido veio junto
        ("Oi Piu, abre o bloco de notas"), ele vai direto para o chat."""
        if self._quitting or not self.settings.wake_word:
            return
        self.summon()
        if len(rest.split()) >= 2:
            self._show_page(PAGE_CHAT)
            self._on_mic_event(("text", rest))
            return
        self.start_dictation()

    def _on_wake_error(self, error: str) -> None:
        print(f"[mascote] escuta do “Oi”: {error}", file=sys.stderr)
        self._note(f"Não consegui ouvir o “Oi {self.mascot_name()}”: {error}.")

    def _talk_sub(self) -> str:
        """A linha pequena do ajuste: o tempo da última fala medida, ou o que o modo faz."""
        if self._last_times is None:
            return "Ouve de novo depois de responder"
        until = "até a voz" if "voice" in self._last_times else "até o texto"
        return f"Última fala: {self._last_times['total']:.1f} s {until}".replace(".", ",", 1)

    def _log_times(self, heard: float | None = None) -> None:
        """Guarda os tempos da fala que acabou de ser respondida (só números, em logs/latency.jsonl).
        ``heard`` diz qual era a fala: se outra já começou, os tempos em curso são da outra."""
        if self._times.marks.get("heard") != heard:
            return
        report = self._times.report()
        if report is None:
            return
        self._times.clear()
        self._last_times = report
        talk.log_times(self.settings.log_dir, report)

    # ------------------------------------------- contexto para a IA ----
    def _locate(self) -> None:
        """Descobre em que monitor o mascote está. Refaz a conta só quando a janela muda de lugar."""
        rect = _window_rect(int(self.winId()))
        now = time.monotonic()
        if rect is None or (rect == self._where_rect and now - self._where_t < 5.0):
            return
        self._where_rect, self._where_t = rect, now
        try:
            monitors = screen_mod.list_monitors()
        except Exception:  # sem acesso à tela (sessão bloqueada, área de trabalho remota fechada)
            return
        # O mascote fica no canto de baixo, à direita, da janela: é ele que diz a tela, não o painel.
        ratio = self.devicePixelRatioF()
        center = self.mascot.mapTo(self, self.mascot.rect().center())
        x = rect[2] - round((self.width() - center.x()) * ratio)
        y = rect[3] - round((self.height() - center.y()) * ratio)
        found = _monitor_at(x, y, monitors)
        self._where = {} if found is None else {
            "monitor": found["index"], "monitors": sum(1 for monitor in monitors if not monitor["all"]),
            "size": (found["width"], found["height"]), "primary": found["primary"]}

    def where(self) -> dict:
        """Monitor em que o mascote está, na numeração de `screenshot`. Vazio se não deu para saber."""
        return dict(self._where)

    def _context(self, spoken: bool = False, talking: bool = False) -> str:
        """O que a IA precisa saber a cada mensagem: a tela em que está, a janela em uso e o modo."""
        self._locate()
        title = ""
        if self._foreign_hwnd and ctypes.windll.user32.IsWindow(self._foreign_hwnd):
            title = system._title(self._foreign_hwnd)
        return mascot_context({**self._where, "window": title, "auto": self.chat.auto, "spoken": spoken,
                               "talk": talking, "gestures": self.engine.running, "voice": self.voice_on,
                               "name": self.mascot_name(),
                               "look": "" if self.look == looks.Look() else self.look.describe(),
                               "memory": memory.context(self.settings.log_dir)})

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
        self._typing = focused
        self.composer.setProperty("focused", "true" if focused else "false")
        _repolish(self.composer)
        self._update_slash()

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
        self._times.mark("first")
        if self.voice_on and not self._voice_muted:
            # A voz não espera a resposta acabar: cada frase é lida assim que fica pronta.
            if self._sentences is None:
                self._sentences = talk.Sentences()
            for sentence in self._sentences.feed(piece):
                self._speak_sentence(sentence)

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
        self._times.mark("first")
        if self.voice_on and not self._voice_muted:
            # O que ainda não foi lido enquanto a resposta chegava: o fim dela, ou ela inteira.
            for sentence in (self._sentences or talk.Sentences()).finish(text):
                self._speak_sentence(sentence)
        self._sentences = None
        if self.chat.busy:
            self.view.set_thinking("Pensando…")

    def _on_tool(self, text: str) -> None:
        self._flush_stream()
        self._stream = self._stream_msg = None
        self._turn_tools += 1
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
        """Lê um texto inteiro em voz alta."""
        for sentence in talk.Sentences().finish(text):
            self._speak_sentence(sentence)

    def _speak_sentence(self, sentence: str) -> None:
        """Põe uma frase na fila da voz. Com o usuário falando, o mascote fica calado."""
        if not sentence or self.recorder.listening:
            return
        try:
            self.speaker.speak(sentence, wait=False)
            now = time.monotonic()
            self._talk_until = min(now + 40.0, max(now, self._talk_until) + 0.4 + len(sentence) / 13)
        except SpeechError as exc:
            self._problem(errors.Problem("voice", "Não consegui falar em voz alta",
                                         "A resposta continua no painel. Confira a saída de som do Windows.",
                                         [], "oops", str(exc)))

    def _on_turn_finished(self, error: bool, detail: str) -> None:
        self._flush_stream()
        if self._answer is not None:
            self._answer.offer_copy()
        if not error:  # a pergunta de sim ou não pode ser respondida com o polegar
            QTimer.singleShot(0, self._offer_yes_no)
        self._stream = self._stream_msg = None
        self._sentences = None
        self._voice_muted = False  # valia só para esta resposta: o que a IA disser depois é lido
        self._after_task = self._turn_tools > 0
        if detail != STEP_LIMIT:  # no limite de passos, a tarefa continua com o "continue" do usuário
            desks.turn_over(self.settings.log_dir)
        if error and detail != STEP_LIMIT and self.recorder.guarding:
            self.recorder.cancel()  # a resposta falhou: não há conversa para continuar ouvindo
        heard = self._times.marks.get("heard")
        QTimer.singleShot(700, lambda: self._log_times(heard))  # a voz da última frase pode começar logo depois
        if self._send_when_free:  # o usuário falou por cima: agora que a resposta parou, a fala dele segue
            self._send_when_free = False
            QTimer.singleShot(0, self._send)
        if error and detail == STEP_LIMIT:  # não é falha: a IA parou para o usuário conferir o andamento
            self._step_limited = True
            steps = self.settings.chat_max_steps
            self._problem(errors.Problem(
                "steps", "Parei para você conferir o andamento",
                f"Foram {steps} passos seguidos. Nada se perdeu: continue de onde parei quando quiser.",
                [errors.CONTINUE], "asking"),
                "Parei para você conferir o andamento. Diga “continue” para eu seguir.")
            self._oops_until = 0.0
            if self.voice_on:
                self._speak("Parei para você conferir o andamento. Diga continue para eu seguir.")
        elif error and detail == LOGIN_NEEDED:  # a mensagem nem chegou à IA: o login precisa ser refeito
            self._login_needed = True
            back = bool(self._last_text) and not self.input.toPlainText().strip()
            if back:
                self.input.setPlainText(self._last_text)  # pronta para reenviar depois do login
            self._problem(errors.Problem(
                "login", "O login do Claude Code venceu",
                "A IA não recebeu a sua mensagem. Entrar de novo abre um terminal: confirme a conta no "
                "navegador e envie outra vez" + ("; a mensagem voltou para o campo." if back else "."),
                [errors.LOGIN], "asking"),
                "O login do Claude venceu. Abra o painel para entrar de novo.")
            if self.voice_on:
                self._speak("O login do Claude venceu. Abra o painel para entrar de novo.")
        elif error:
            problem = errors.explain(detail or "erro desconhecido", self._who_ai())
            self._problem(problem, f"{problem.title}. Abra o painel para ver.")
            if self.voice_on and not self.recorder.listening:
                self._speak(problem.title + ".")
        self._reply_open = False  # só depois dos avisos falados: antes, o microfone abriria por cima deles
        self._save()

    # ------------------------------------------------------------- anexos ----
    def _refresh_attachments(self) -> None:
        while self.attach_box.count():
            _discard(self.attach_box.takeAt(0).widget())
        for index, item in enumerate(self._attachments):
            chip = self._text_button(f" {short_name(item['label'])}   ✕", "attach",
                                     lambda i=index: self._remove_attachment(i),
                                     f"{item['label']}. Clique para remover")
            chip.setIcon(ui.icon("file", ui.MUTED, self.S(13)))
            chip.setIconSize(QSize(self.S(13), self.S(13)))
            chip.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            self.attach_box.addWidget(chip)
        self.attach_row.setVisible(bool(self._attachments))
        self.attach_row.updateGeometry()
        self._update_placeholder()
        self._update_send()

    def _update_placeholder(self) -> None:
        texts = {"listening": "Ouvindo… pode falar.", "speech": "Ouvindo… envio quando você parar.",
                 "transcribing": "Transcrevendo…"}
        self.input.setPlaceholderText(texts.get(
            self._mic_state, "Diga o que fazer com o anexo…" if self._attachments else f"Fale com {self.mascot_name() if self.named() else 'o ' + self.mascot_name()}…"))

    def _remove_attachment(self, index: int) -> None:
        if 0 <= index < len(self._attachments):
            del self._attachments[index]
            self._refresh_attachments()

    def attach(self, label: str, text: str, images: list[bytes] | None = None, preview=None) -> None:
        self._attachments.append({"label": label, "text": text, "images": images or [], "preview": preview})
        self._refresh_attachments()

    def attach_image(self, image: QImage, source: str = "") -> None:
        """Anexa uma imagem colada ou solta no campo de texto (um print, uma foto de erro). ``source``
        é o caminho do arquivo, quando ela veio de um."""
        if image.isNull():
            return
        data, preview = plain_capture(image, self.settings.screenshot_max_edge)
        size = f"{image.width()}x{image.height()}"
        if source:
            self.attach(os.path.basename(source), f"Imagem anexada por mim: {source} ({size}). A imagem está "
                                                  "anexada.", [data], preview)
            return
        self.attach("Imagem colada", f"Imagem colada pelo usuário ({size}). A imagem está anexada.", [data], preview)

    def pick_files(self) -> None:
        """Abre o seletor de arquivos do Windows e anexa o que for escolhido."""
        paths, _filter = QFileDialog.getOpenFileNames(self, "Anexar arquivos", os.path.expanduser("~"))
        if paths:
            self.attach_files(paths)

    def attach_files(self, paths) -> None:
        """Anexa arquivos e pastas. A IA recebe o caminho de cada um e lê por ele; uma imagem vai também
        como imagem."""
        paths = [str(path) for path in paths or [] if path]
        added = 0
        for path in paths[:attachments.MAX_FILES]:
            if attachments.is_picture(path):
                image = QImage(path)
                if not image.isNull():
                    self.attach_image(image, os.path.abspath(path))
                    added += 1
                    continue
            note = attachments.describe(path)
            if note is not None:
                self.attach(*note)
                added += 1
        if added:
            self.open_chat()
        if len(paths) > attachments.MAX_FILES:
            self._hint(f"Anexei os {attachments.MAX_FILES} primeiros. Para mais arquivos, anexe a pasta.")
        elif not added:
            self._hint("Não consegui abrir o que foi anexado.")

    # ---------------------------------------------------- marcar a tela ----
    def start_annotation(self, hands: bool = False) -> None:
        """Abre a marcação da tela. Com ``hands`` (gesto da moldura) ela abre na tela do mascote e é
        comandada pelas mãos; sem, abre na tela do cursor."""
        if self._overlay is not None or self._capturing:
            return
        self.close_gesture_menu()
        if self.talk_on and self.recorder.active:
            self._talk_held = True  # o microfone passa a ser da marcação, para ditar os comentários
            self.recorder.cancel()
        if hands:
            target = self.screen() or QGuiApplication.primaryScreen()
        else:
            target = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        self._capturing = True
        self.hide()  # o mascote não entra na captura
        QTimer.singleShot(160, lambda: self._open_overlay(target, hands))

    def _open_overlay(self, target, hands: bool = False) -> None:
        self._capturing = False
        mic_poses = [pose for pose, command in self.settings.mascot_gesture_commands.items() if command == "mic"]
        gesture = POSE_PT.get(mic_poses[0], mic_poses[0]) if hands and mic_poses else ""
        overlay = AnnotationOverlay(target, hands=hands, mic_gesture=gesture)
        overlay.finished.connect(self._on_annotation)
        overlay.dictate.connect(self._dictate_mark)
        overlay.dictation_stop.connect(self._stop_mark_dictation)
        self._overlay = overlay
        overlay.show()
        overlay.raise_()
        _force_foreground(int(overlay.winId()))
        overlay.activateWindow()
        overlay.setFocus()
        if hands:
            self._marker = HandMarker(mic_poses)
            self._marker.reset(time.monotonic() + 0.8)  # a moldura que abriu não vira a primeira marcação
            self._hand_frame = -1
            self._hand_timer.start()
            beep("ok")

    # ---------------------------------------------------- menu de gestos ----
    def _tell(self, text: str) -> None:
        """Um aviso curto onde o usuário está olhando: no painel, se aberto; senão, no balão."""
        if self.panel.isVisible():
            self._hint(text)
        else:
            self._say(text, 5)

    def _menu_items(self, page: str) -> tuple[str, list[dict]]:
        """Título e opções de uma página do menu de gestos. Cada opção tem ``label`` e pode ter ``value``
        (o estado atual), ``run`` (o que fazer), ``go`` (a página que abre), ``stay`` (o menu continua
        aberto depois de ``run``) e ``enabled``."""
        chat, s = self.chat, self.settings

        def on_off(value) -> str:
            return "Ligado" if value else "Desligado"

        def mark(selected: bool) -> str:
            return "Atual" if selected else ""

        if page == "question":
            question = self._question()
            if question is None:
                return "Pergunta", [{"label": "Nenhuma pergunta aberta", "enabled": False}]
            multi = bool(question.get("multiSelect"))
            picked = self._questions[0]["picked"]
            items = [{"label": label, "value": "Marcada" if multi and label in picked else "", "stay": multi,
                      "run": lambda label=label: self._pick_option(label)} for label, _ in self._question_options()]
            if multi:
                items.append({"label": "Confirmar", "run": self._confirm_question})
            if len(items) < 4:  # com quatro opções, cada dedo é uma delas; recusar fica no painel
                items.append({"label": "Não responder", "run": lambda: self._answer_question(None)})
            title = " ".join(str(question["question"]).split())
            return (title if len(title) <= 44 else title[:43] + "…"), items
        if page == "ai":
            chosen = chat.current_model()
            items = [{"label": "Modelo", "go": "models", "value": chosen.label if chosen is not None else ""}]
            if chat.efforts():
                effort = self._effort_now()
                items.append({"label": "Inteligência", "go": "effort", "value": EFFORTS.get(effort, effort)})
            items.append({"label": "Permissões", "go": "permission",
                          "value": "Automático" if chat.auto else "Perguntar"})
            items.append({"label": "IA", "go": "provider", "value": chat.label})
            return "Modelo e permissões", items
        if page == "models":
            chosen = chat.current_model()
            models = sorted(chat.catalog().models, key=lambda model: bool(model.extra))  # os antigos por último
            items = [{"label": model.label, "value": mark(chosen is not None and model.id == chosen.id),
                      "run": lambda model=model: (chat.set_model(model.id), self._tell(f"Modelo: {model.label}."))}
                     for model in models]
            return "Modelo", items or [{"label": "Procurando os modelos…", "enabled": False}]
        if page == "effort":
            chosen = chat.current_model()
            efforts = chat.efforts()
            levels = list(efforts)
            if not (chosen is not None and chosen.default_effort in efforts):
                levels.insert(0, "")  # sem padrão do modelo, a IA escolhe sozinha
            current = self._effort_now()
            return "Inteligência", [
                {"label": EFFORTS.get(level, level), "value": mark(level == current),
                 "run": lambda level=level: (chat.set_effort(level),
                                             self._tell(f"Inteligência: {EFFORTS.get(level, level)}."))}
                for level in levels]
        if page == "permission":
            return "Permissões", [
                {"label": "Perguntar antes", "value": mark(not chat.auto), "run": lambda: self._pick_auto(False)},
                {"label": "Automático", "value": mark(chat.auto), "run": lambda: self._pick_auto(True)},
                {"label": "Trabalhar sem o meu mouse", "value": on_off(s.quiet_first), "stay": True,
                 "run": lambda: self._set_quiet(not s.quiet_first)},
            ]
        if page == "provider":
            return "IA", [
                {"label": status.label, "value": mark(status.id == chat.provider),
                 "enabled": status.available or status.id == chat.provider,
                 "run": lambda provider=status.id: self._pick_provider(provider)}
                for status in chat.provider_list()]
        if page == "chats":
            items = [{"label": entry.get("title") or "Conversa sem título", "value": when(entry["updated"]),
                      "run": lambda chat_id=entry["id"]: (self._set_panel(True), self._open_chat(chat_id))}
                     for entry in self.store.list(GESTURE_LIST)]
            return "Conversas e tarefas", [{"label": "Tarefas", "go": "tasks", "value": self._tasks_label()},
                                           *(items or [{"label": "Nenhuma conversa guardada", "enabled": False}])]
        if page == "skills":
            skills = sorted(chat.skills(), key=lambda item: (item.kind != "command", item.name.lower()))
            items = [{"label": f"/{skill.name}", "run": lambda name=skill.name: self._menu_skill(name)}
                     for skill in skills[:GESTURE_LIST]]
            return "Skills", items or [{"label": "Nenhuma skill encontrada", "enabled": False}]
        if page == "scale":
            current = min(SCALES, key=lambda value: abs(value - s.mascot_scale))
            return "Tamanho da interface", [
                {"label": f"{round(value * 100)}%", "value": mark(value == current),
                 "run": lambda value=value: self.set_scale(value)} for value in SCALES]
        if page == "look":
            current = self.look
            return "Aparência", [
                {"label": "Modelo", "go": "look_design", "value": looks.DESIGNS[current.design]},
                {"label": "Tema", "go": "look_theme", "value": looks.THEMES[current.theme()][0] if current.theme()
                 else "Personalizado"},
                {"label": "Cor do corpo", "go": "look_color", "value": current.color_name()},
                {"label": "Olhos", "go": "look_eyes", "value": looks.EYES[current.eyes]},
                {"label": "Acessório", "go": "look_accessory", "value": looks.ACCESSORIES[current.accessory]},
            ]
        if page.startswith("look_"):
            current = self.look
            kind = page[5:]
            if kind == "theme":
                options = {key: name for key, (name, *_rest) in looks.THEMES.items()}
                chosen = current.theme()
                title = "Tema"
            else:
                options = {"color": {key: name for key, (name, *_rest) in looks.COLORS.items()},
                           "eyes": looks.EYES, "accessory": looks.ACCESSORIES, "design": looks.DESIGNS}[kind]
                chosen = getattr(current, kind)
                title = {"color": "Cor do corpo", "eyes": "Olhos", "accessory": "Acessório",
                         "design": "Modelo"}[kind]

            def choose(key: str, kind: str = kind) -> None:
                if kind == "theme":
                    self.set_look(self.look.with_theme(key))
                else:
                    self.set_look(dataclasses.replace(self.look, **{kind: key}))

            # a escolha já aparece no mascote: o menu fica aberto para comparar
            return title, [{"label": name, "value": mark(key == chosen), "stay": True,
                            "run": lambda key=key: choose(key)} for key, name in options.items()]
        if page == "mcps":  # ligar e desligar os servidores MCP dos modelos locais com os dedos
            found = self.mcp_page.servers()
            items = [{"label": server.name, "stay": True,
                      "value": mcpservers.short_status(s, server, chat.provider in LOCAL_PROVIDERS),
                      "run": lambda name=server.name: self._tell(self.mcp_page.toggle(name))}
                     for server in found]
            if not found:
                items.append({"label": "Nenhum servidor encontrado", "enabled": False})
            items.append({"label": "Abrir a aba MCPs", "run": self.show_mcps})
            return "MCPs dos modelos locais", items
        if page == "tasks":
            items = [{"label": uia.shorten(task.name, 30), "go": f"task:{task.id}",
                      "value": "Rodando" if task.running else on_off(task.on).replace("ado", "ada") if task.when != "manual" else ""}
                     for task in self.tasks.tasks]
            if not items:
                items.append({"label": "Nenhuma ainda. Peça uma por voz", "enabled": False})
            return "Tarefas", [*items, {"label": "Abrir a página Tarefas", "run": self.show_tasks}]
        if page.startswith("task:"):
            task = self.tasks.store.get(page[5:])
            if task is None:
                return "Tarefa", [{"label": "Ela não existe mais", "enabled": False}]
            items = [{"label": "Parar", "run": self.tasks.stop} if task.running else
                     {"label": "Rodar agora", "run": lambda: self._tell(self.tasks.run_now(task.id))}]
            if task.when != "manual":
                items.append({"label": "Desligar" if task.on else "Ligar", "stay": True,
                              "run": lambda: self._tell(self.task_page.switch(task.id, not task.on))})
            items.append({"label": "Ver os resultados", "run": lambda: self.show_tasks(task.id)})
            return uia.shorten(task.name, 34), items
        if page == "desks":
            if not self._desks:
                return "Telas invisíveis", [{"label": "Nenhuma aberta agora", "enabled": False}]
            items = [{"label": "Assistir", "run": lambda: self.watch_desks(activate=False)}]
            items += [{"label": f"Fechar “{uia.shorten(desk.name, 22)}”", "go": f"desk:{desk.key}"} for desk in self._desks]
            if len(self._desks) > 1:
                items.append({"label": "Fechar todas", "go": "desk:"})
            items.append({"label": "Assistir em tela cheia", "run": lambda: self.watch_desks(activate=False, full=True)})
            return "Telas invisíveis", items
        if page.startswith("desk:"):  # fechar pede mais um gesto: a opção segura vem primeiro
            wanted = [desk for desk in self._desks if page in ("desk:", f"desk:{desk.key}")]
            if not wanted:
                return "Fechar a tela", [{"label": "Ela já fechou", "enabled": False}]
            one = wanted[0] if page != "desk:" else None
            return (f"Fechar “{uia.shorten(one.name, 22)}”?" if one else f"Fechar as {len(wanted)} telas?"), [
                {"label": "Manter aberta" if one else "Manter abertas", "run": lambda: None},
                {"label": "Fechar a tela" if one else "Fechar todas",
                 "run": (lambda: self.close_desk(one)) if one else self.close_desks}]
        if page == "accounts":
            mails = list(accounts.MAILS)
            now = s.accounts_mail if s.accounts_mail in accounts.MAILS else mails[0]
            return "Contas do Piu", [
                {"label": "Abrir e entrar nas contas", "run": self.open_accounts},
                {"label": "Entrar sozinho", "value": on_off(s.accounts_login), "stay": True,
                 "run": lambda: self._set_accounts("accounts_login", not s.accounts_login)},
                {"label": "Preencher códigos", "value": on_off(s.accounts_codes), "stay": True,
                 "run": lambda: self._set_accounts("accounts_codes", not s.accounts_codes)},
                {"label": "E-mail dos códigos", "value": accounts.MAILS[now][0], "stay": True,
                 "run": lambda: self._set_accounts("accounts_mail", mails[(mails.index(now) + 1) % len(mails)])},
            ]
        if page == "quit":
            return "Fechar o mascote e as telas dele?", [{"label": "Manter aberto", "run": lambda: None},
                                                         {"label": "Fechar mesmo assim", "run": self.quit}]
        if page == "camera":
            # a escolha vale na hora: o menu fica aberto para ver a imagem nova na prévia
            return "Câmera dos gestos", [
                {"label": name, "value": mark(index == s.camera_index), "stay": True,
                 "run": lambda index=index: self.set_camera(index)}
                for index, name in enumerate(self.cameras())]
        if page == "update":
            return "Atualização", [
                {"label": "Atualizar sozinho", "value": on_off(s.auto_update), "stay": True,
                 "run": lambda: self._set_auto_update(not s.auto_update)},
                {"label": self._update_label(), "value": f"Versão {__version__}", "run": self._update_action},
            ]
        if page == "settings":
            items = [
                {"label": "Ler as respostas em voz alta", "value": on_off(self.voice_on), "stay": True,
                 "run": lambda: self._set_voice(not self.voice_on)},
                {"label": "Câmera", "go": "camera", "value": short_name(self._camera_name(), 14)},
                {"label": "Mostrar a câmera", "value": on_off(self.engine.show_preview), "stay": True,
                 "run": lambda: self._set_preview(not self.engine.show_preview)},
                {"label": "Tamanho da interface", "go": "scale", "value": f"{round(s.mascot_scale * 100)}%"},
                {"label": "Usar skills", "value": on_off(s.chat_skills), "stay": True,
                 "run": lambda: self._set_chat_option("chat_skills", not s.chat_skills)},
            ]
            if chat.provider == "claude":
                items.append({"label": "MCPs da conta do Claude", "value": on_off(s.chat_user_mcps), "stay": True,
                              "run": lambda: self._set_chat_option("chat_user_mcps", not s.chat_user_mcps)})
            else:
                found = self.mcp_page.servers()
                on = sum(mcpservers.is_enabled(s, server) for server in found)
                items.append({"label": "MCPs dos modelos locais", "go": "mcps", "value": f"{on} de {len(found)}"})
            startup = shortcuts.exists("startup")
            items += [
                {"label": "Abrir com o Windows", "value": on_off(startup), "stay": True,
                 "run": lambda: self._set_autostart(not startup)},
                {"label": "Atualização", "go": "update",
                 "value": "Versão nova" if self._update_ready() else __version__},
                {"label": "Comandos e atalhos", "run": self.show_commands},
                {"label": "Desligar os gestos", "run": self._toggle_gestures},
            ]
            if chat.provider == "claude":
                items.append({"label": "Navegador do Chrome", "value": on_off(s.chat_browser), "stay": True,
                              "run": lambda: self._set_chat_option("chat_browser", not s.chat_browser)})
            items += [
                {"label": "Nome", "value": short_name(self.mascot_name(), 16), "run": self.start_name_dictation},
                {"label": self._wake_label(), "value": on_off(s.wake_word), "stay": True,
                 "run": lambda: self._set_wake(not s.wake_word)},
                {"label": "Aparência", "go": "look", "value": self.look.summary()},
                {"label": "Contas do Piu", "go": "accounts", "value": self._accounts_label()},
                {"label": "Fechar o mascote", "go": "quit"} if self._own_desks()
                else {"label": "Fechar o mascote", "run": self.quit},
            ]
            return "Ajustes", items
        if chat.busy:
            stop = {"label": "Parar a resposta", "run": lambda: (chat.interrupt(), self._tell("Parei a resposta."))}
        elif self._login_needed:  # o login venceu: a primeira opção abre o terminal para entrar
            stop = {"label": "Entrar no Claude", "run": self._open_login}
        elif self._step_limited:  # a IA parou no limite de passos: a primeira opção a põe para seguir
            stop = {"label": "Continuar a tarefa", "run": self._continue_task}
        elif self._retryable():  # a última mensagem falhou: a primeira opção manda de novo
            stop = {"label": "Tentar de novo", "run": self._retry}
        else:
            stop = {"label": "Liberar a IA" if self.state.paused else "Pausar a IA", "run": self._toggle_pause}
        chosen = chat.current_model()
        shown = self.panel.isVisible()
        hidden = [{"label": "Telas invisíveis", "go": "desks", "value": f"{len(self._desks)} aberta"
                   + ("s" if len(self._desks) > 1 else "")}] if self._desks else []
        return "Menu de gestos", [
            stop,
            *hidden,
            {"label": "Nova conversa", "run": self._menu_new_chat},
            {"label": "Modelo e permissões", "go": "ai", "value": chosen.label if chosen is not None else chat.label},
            {"label": "Conversas e tarefas", "go": "chats"},
            {"label": "Skills", "go": "skills"},
            {"label": "Minimizar o painel" if shown else "Abrir o painel", "run": lambda: self._set_panel(not shown)},
            {"label": "Ajustes", "go": "settings"},
            {"label": "Anexar a seleção", "run": self.use_selection},
            {"label": "Modo conversa", "value": on_off(self.talk_on), "run": lambda: self._set_talk(not self.talk_on)},
        ]

    def _menu_new_chat(self) -> None:
        self._set_panel(True)
        self._new_chat()
        self._tell("Conversa nova. Faça o gesto do microfone para falar.")

    def _menu_skill(self, name: str) -> None:
        self._set_panel(True)
        self._show_page(PAGE_CHAT)
        self._use_skill(name)
        self._tell("Faça o gesto do microfone para dizer o pedido.")

    def open_gesture_menu(self, page: str = "root") -> None:
        """Abre o menu de gestos (mão aberta parada). O número de dedos escolhe a opção."""
        if self._overlay is not None or self._capturing:
            return
        if not self.isVisible():
            self.show()
        if page == "root" and self._question() is not None:
            page = "question"  # a IA espera uma resposta: a mão aberta abre as opções dela
        self._menu_path = [[page, 0]]
        self._finger.reset(blocked=4)  # a mão aberta que chamou o menu não escolhe a opção 4
        self._show_menu_page()
        self._hand_frame = -1
        self._hand_timer.start()
        beep("ok")

    def close_gesture_menu(self) -> None:
        menu, self._gmenu = self._gmenu, None
        self._menu_path, self._menu_slots = [], {}
        if menu is not None:
            menu.close()
            menu.deleteLater()
        if self._overlay is None:
            self._hand_timer.stop()

    def _show_menu_page(self) -> None:
        """Mostra a página do topo de ``_menu_path``. Mais de quatro opções viram partes de três, e o 4
        passa para a parte seguinte."""
        page, part = self._menu_path[-1]
        title, items = self._menu_items(page)
        parts = 1
        if len(items) > 4:
            parts = -(-len(items) // 3)
            part %= parts
            self._menu_path[-1][1] = part
            slots = dict(enumerate(items[part * 3:part * 3 + 3], start=1))
            slots[4] = {"label": "Mais opções", "more": True}
        else:
            slots = dict(enumerate(items, start=1))
        self._menu_slots = slots
        if self._gmenu is None or self._gmenu.k != self.k:
            if self._gmenu is not None:
                self._gmenu.close()
                self._gmenu.deleteLater()
            self._gmenu = GestureMenu(self, self.k)
            self._gmenu.picked.connect(self._menu_pick)
        rows = [(number, item["label"], item.get("value", ""), item.get("enabled", True))
                for number, item in sorted(slots.items())]
        self._gmenu.set_page(title, f"{part + 1} de {parts}" if parts > 1 else "", rows,
                             "volta" if len(self._menu_path) > 1 else "fecha")
        area = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        self._gmenu.place(self.frameGeometry(), area)
        self._gmenu.show()
        self._gmenu.raise_()
        self._menu_seen = None  # o tempo sem escolha conta a partir do próximo quadro

    def _menu_pick(self, choice) -> None:
        """Uma escolha do menu: o número de uma opção, ou "back"."""
        if not self._menu_path:
            return
        if choice == "back":
            self._menu_path.pop()
            if self._menu_path:
                self._show_menu_page()
            else:
                self.close_gesture_menu()
            return
        item = self._menu_slots.get(choice)
        if item is None or not item.get("enabled", True):
            beep("warn")
            return
        beep("ok")
        if item.get("more"):
            self._menu_path[-1][1] += 1
            self._show_menu_page()
        elif item.get("go"):
            self._menu_path.append([item["go"], 0])
            self._show_menu_page()
        elif item.get("stay"):
            item["run"]()
            self._show_menu_page()
        else:
            self.close_gesture_menu()
            item["run"]()

    def _menu_step(self, pose: str | None, now: float) -> None:
        """Entrega a pose de um quadro ao menu: os dedos escolhem e o polegar para baixo volta."""
        if self._gmenu is None:
            return
        candidate, progress, chosen = self._finger.update(pose, now)
        if candidate is not None or self._menu_seen is None:
            self._menu_seen = now  # a mão está respondendo: o tempo recomeça
        self._gmenu.highlight(candidate, progress)
        if chosen is not None:
            self._menu_pick(chosen)
        elif now - self._menu_seen > GESTURE_MENU_IDLE:
            self.close_gesture_menu()  # sem resposta em 3 s: o menu fecha e não atrapalha
        else:
            self._gmenu.timer.set_left(1.0 - (now - self._menu_seen) / GESTURE_MENU_IDLE)

    def _set_gesture_menu(self, enabled: bool) -> None:
        self.settings.mascot_gesture_menu = bool(enabled)
        try:
            save_settings({"mascot_gesture_menu": bool(enabled)})
        except (OSError, ValueError) as exc:
            print(f"[mascote] não gravei o config.json: {exc}", file=sys.stderr)
        if not enabled:
            self.close_gesture_menu()

    # --------------------------------------- marcar a tela pelas mãos ----
    def _hand_tick(self) -> None:
        if not self.engine.running:
            self.close_gesture_menu()
            return
        box, scale, pose, frame = self.engine.live()
        if frame == self._hand_frame:  # um passo por quadro da câmera
            return
        self._hand_frame = frame
        if self._overlay is not None and self._marker is not None:
            self._hand_step(box, scale, pose, time.monotonic())
        elif self._gmenu is not None:
            self._menu_step(pose, time.monotonic())

    def _hand_step(self, box, scale: float, pose: str | None, now: float) -> None:
        """Entrega um quadro das mãos à marcação: a moldura escolhe a região e as poses comandam."""
        overlay, marker = self._overlay, self._marker
        if overlay is None or marker is None:
            return
        step = marker.update(box, scale, pose, now)
        if step.fixed:
            if overlay.hand_fix(step.region):
                beep("ok")
        else:
            overlay.hand_region(step.region, step.progress)
        if step.command == "mic":
            target = overlay.dictation_target()
            if target is not None:
                self._dictate_mark(target)
            else:
                overlay.flash("Marque uma região antes de ditar o comentário.")
        elif step.command == "send":
            if not self._mark_dictation:
                overlay.accept()
        elif step.command == "undo":
            if self._mark_dictation:
                self._stop_mark_dictation(False)  # desistiu do comentário que estava ditando
            else:
                overlay.hand_undo()

    def _dictate_mark(self, index: int) -> None:
        """Dita o comentário de uma marcação (gesto do microfone ou botão Ditar comentário)."""
        overlay = self._overlay
        if self.recorder.guarding:
            self.recorder.cancel()  # o microfone só vigiava a voz do mascote: agora é do comentário
        if overlay is None or self.recorder.active or not 0 <= index < len(overlay.marks):
            return  # o gesto só liga o microfone: visto de novo no meio da fala, não a corta
        self.speaker.stop()
        self._talk_until = 0.0
        self._mark_dictation = True
        overlay.set_mic("listening", index)
        beep("ok")
        self.recorder.start()

    def _stop_mark_dictation(self, keep: bool) -> None:
        if self._mark_dictation and self.recorder.active:
            if keep:
                self.recorder.finish()
            else:
                self.recorder.cancel()

    def _on_mark_mic(self, event: tuple) -> None:
        """Avisos do microfone enquanto ele dita o comentário de uma marcação."""
        kind, overlay = event[0], self._overlay
        if kind == "level":
            return
        if kind in ("speech", "transcribing"):
            if overlay is not None:
                overlay.set_mic(kind)
            return
        self._mark_dictation = False  # "text", "empty" ou "error": a gravação acabou
        if overlay is None:
            return
        overlay.set_mic("idle")
        if kind == "text":
            if overlay.add_comment(str(event[1])):
                beep("ok")
        elif kind == "error" or event[1] != "cancelado":
            overlay.flash(str(event[1]))

    def _attach_capture(self, image: QImage, origin: tuple[int, int]) -> None:
        """Anexa ao chat a tela inteira, sem marcações."""
        monitor = self._monitor_index(origin)
        where = f", monitor {monitor}" if monitor else ""
        text = (f"Captura da tela ({image.width()}x{image.height()}{where}), feita agora pelo gesto da moldura. "
                "A imagem está anexada.")
        data, preview = plain_capture(image, self.settings.screenshot_max_edge)
        self.attach("Captura da tela", text, [data], preview)
        self._happy_until = time.monotonic() + 1.5
        self.open_chat(focus=False)
        beep("ok")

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
        self._marker = None
        self._hand_timer.stop()
        if self._mark_dictation:
            self.recorder.cancel()  # o aviso de cancelado ainda chega e desliga ``_mark_dictation``
        self.show()
        held, self._talk_held = self._talk_held, False
        if held and self.talk_on:
            QTimer.singleShot(0, self._resume_talk)  # depois de a marcação ser anexada ou enviada
        if result is None:
            return
        if not result["marks"]:  # joinha sem nenhuma marcação: a tela inteira
            self._attach_capture(result["image"], result["origin"])
            return
        message = build_message(result, self._monitor_index(result["origin"]), self.settings.screenshot_max_edge)
        self.attach(message["label"], message["text"], message["images"], message["preview"])
        self.open_chat()
        if all(mark["comment"] for mark in result["marks"]) and not self.chat.busy:
            self._send()  # tudo comentado: não há mais o que perguntar

    # ----------------------------------------------- gestos do copiloto ----
    def capture_screen(self) -> None:
        """Captura a tela em que o mascote está e anexa ao chat (comando "capture" de uma pose)."""
        if self._overlay is not None or self._capturing:
            return
        target = self.screen() or QGuiApplication.primaryScreen()
        self._capturing = True
        self.hide()  # o mascote não entra na captura
        QTimer.singleShot(160, lambda: self._finish_capture(target))

    def _finish_capture(self, target) -> None:
        try:
            image = target.grabWindow(0).toImage()
        finally:
            self._capturing = False
            self.show()
        if image.isNull():
            self._say("Não consegui capturar a tela.")
            return
        geometry = target.geometry()
        self._attach_capture(image, (geometry.x(), geometry.y()))

    def move_to_screen(self, direction: str) -> None:
        """Leva o mascote para a tela do lado pedido (gesto de passar a mão). Com uma tela só, para o canto."""
        if self._anchor is None or self._frozen is not None:
            return
        screens = sorted(QGuiApplication.screens(), key=lambda item: item.geometry().x())
        current = self.screen() or QGuiApplication.primaryScreen()
        here = current.availableGeometry()
        step = -1 if direction == "left" else 1
        if len(screens) > 1 and current in screens:
            self._jump_to(screens[(screens.index(current) + step) % len(screens)])
            return
        there = here
        x = there.left() + self.width() + 2 if direction == "left" else there.right() - 2
        y = self._anchor.y()
        self._place(there, x, y)

    def _jump_to(self, screen) -> None:
        """Leva o mascote para ``screen`` no mesmo lugar: a distância até o canto de baixo, à direita, é mantida."""
        here = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        there = screen.availableGeometry()
        x = there.right() - max(2, here.right() - self._anchor.x())
        y = there.bottom() - max(4, here.bottom() - self._anchor.y())
        self._place(there, x, y)

    def _place(self, there, x: int, y: int) -> None:
        size = self.size()
        x = max(there.left() + min(size.width(), there.width()), min(x, there.right()))
        y = max(there.top() + min(size.height(), there.height()), min(y, there.bottom()))
        if QPoint(x, y) == self._anchor:
            return
        self.tips.hide()
        self._anchor = QPoint(x, y)
        self._sync_geometry()
        self._position_timer.start()
        self._happy_until = time.monotonic() + 1.0

    @staticmethod
    def _clipboard_files() -> list[str]:
        """Os arquivos e pastas que estão na área de transferência. No Explorador de Arquivos, Ctrl+C
        copia os arquivos selecionados, e não um texto."""
        try:
            mime = QGuiApplication.clipboard().mimeData()
            if mime is None or not mime.hasUrls():
                return []
            return [url.toLocalFile() for url in mime.urls() if url.isLocalFile()]
        except Exception:
            return []

    def use_selection(self) -> None:
        """Copia o que está selecionado no programa em foco e anexa ao chat: um texto, ou os arquivos
        e pastas selecionados no Explorador de Arquivos."""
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
            files = self._clipboard_files()
            if before:
                try:
                    system.clipboard_set(before)  # devolve o que estava na área de transferência
                except Exception:
                    pass
            self.open_chat()
            if files:
                self.attach_files(files)
                return
            if not selected:
                self._hint("Não achei texto nem arquivo selecionado. Selecione e tente de novo.")
                return
            clipped = selected[:12000]
            label = "Texto: " + " ".join(clipped.split())
            self.attach(label, f"Texto selecionado por mim na tela:\n<<<\n{clipped}\n>>>")

        QTimer.singleShot(60, fire)

    def _hint(self, text: str, seconds: float = 6.0) -> None:
        """Aviso curto dentro do compositor, que some sozinho."""
        self.mic_hint.set_full(text, tip=True)
        self.btn_model.hide()  # o aviso ocupa o lugar do nome do modelo enquanto está na tela
        QTimer.singleShot(int(seconds * 1000), lambda: self._clear_hint(text))

    def _clear_hint(self, shown: str) -> None:
        try:
            if self.mic_hint.full() == shown:
                self.mic_hint.set_full("", tip=True)
        except RuntimeError:  # a interface foi remontada nesse meio tempo
            pass

    # ---------------------------------------------------------- aprovações ----
    def _on_permission(self, request_id: int, _tool: str, summary: str) -> None:
        self._approvals.append((request_id, summary))
        if len(self._approvals) == 1:
            self._show_approval()

    def _fill_approval(self) -> None:
        request_id, summary = self._approvals[0]
        task = self.tasks.current if request_id > TaskSession.FIRST else None  # o pedido é de uma tarefa, não do chat
        who = f"A tarefa “{task.name}”" if task is not None else self._speaker_name()
        self.btn_always.setVisible(task is None)
        hint = ""
        if self.engine.running:
            hint = (f"<br><span style='color:{ui.MUTED}; font-size:{self.S(11)}px'>Ou responda com a mão: "
                    "joinha permite, polegar para baixo nega.</span>")
        if self.chat.auto and task is None:  # no modo automático, só chega aqui o que não pôde seguir sozinho
            hint = (f"<br><span style='color:{ui.MUTED}; font-size:{self.S(11)}px'>Modo automático: esta ação é "
                    "difícil de desfazer ou não pôde ser verificada.</span>") + hint
        if task is not None and not task.act:
            hint = (f"<br><span style='color:{ui.MUTED}; font-size:{self.S(11)}px'>Sem resposta em "
                    f"{TaskSession.PATIENCE // 60} minutos, ela deixa como está e conta no resultado.</span>") + hint
        shown = html.escape(summary if len(summary) <= 1200 else summary[:1199] + "…").replace("\n", "<br>")
        self.approval_text.setText(
            f"<span style='color:{ui.MUTED}'>{html.escape(who)} quer:</span><br><b>{shown}</b>{hint}")
        self._show_page(PAGE_CHAT)
        self.approval.show()
        self.approval_text.ensurePolished()
        width = self.view.width() - self.S(24) - self.S(10)  # as margens do cartão e a barra de rolagem
        self.approval_area.setFixedHeight(min(self.S(230), self.approval_text.heightForWidth(width) + self.S(2)))
        self.approval_area.verticalScrollBar().setValue(0)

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
            self._on_tool(f"✕ Negado: {' '.join(summary.split())[:240]}")
        if request_id > TaskSession.FIRST:
            self.tasks.resolve(request_id, allow)
        else:
            self.chat.resolve(request_id, allow, always)

    def _on_permission_closed(self, request_id: int) -> None:
        was_first = bool(self._approvals) and self._approvals[0][0] == request_id
        self._approvals = [item for item in self._approvals if item[0] != request_id]
        if was_first:
            self.engine.cancel_ask()
            self.approval.hide()
            if self._approvals:
                QTimer.singleShot(400, lambda: self._approvals and self._show_approval())

    # ------------------------------------------------- perguntas da IA ----
    def _on_question(self, request_id: int, questions) -> None:
        items = [q for q in questions or [] if isinstance(q, dict) and str(q.get("question") or "").strip()]
        if not items:
            self.chat.answer(request_id, None)
            return
        self._question_said = False
        self._questions.append({"id": request_id, "items": items, "index": 0, "answers": {}, "picked": []})
        if len(self._questions) == 1:
            self._show_question()

    def _question(self) -> dict | None:
        """A pergunta que está na tela, ou None se a IA não espera resposta."""
        if not self._questions:
            return None
        entry = self._questions[0]
        return entry["items"][entry["index"]] if entry["index"] < len(entry["items"]) else None

    def _question_options(self) -> list[tuple[str, str]]:
        """As opções da pergunta na tela: (rótulo, descrição)."""
        found = []
        for option in (self._question() or {}).get("options") or []:
            label = str((option.get("label") if isinstance(option, dict) else option) or "").strip()
            if label:
                found.append((label, str(option.get("description") or "") if isinstance(option, dict) else ""))
        return found

    def _fill_question(self) -> None:
        entry, question = self._questions[0], self._question()
        while self.question_options.count():
            _discard(self.question_options.takeAt(0).widget())
        multi = bool(question.get("multiSelect"))
        total = len(entry["items"])
        count = f" ({entry['index'] + 1} de {total})" if total > 1 else ""
        hint = "Escolha uma ou mais opções" if multi else "Escolha uma opção"
        hint += ", ou escreva ou dite outra resposta."
        if self.engine.running:
            hint += " Com a mão: os dedos escolhem."
        self.question_text.setText(
            f"<span style='color:{ui.MUTED}'>{html.escape(self._speaker_name())} pergunta{count}:</span><br>"
            f"<b>{html.escape(str(question['question']))}</b><br>"
            f"<span style='color:{ui.MUTED}; font-size:{self.S(11)}px'>{hint}</span>")
        for number, (label, description) in enumerate(self._question_options(), start=1):
            marked = label in entry["picked"]
            text = f"{'☑' if marked else '☐'}  {label}" if multi else f"{number}.  {label}"
            self.question_options.addWidget(self._text_button(
                text, "primary" if marked else "ghost", lambda label=label: self._pick_option(label), description))
        if multi:
            self.question_options.addWidget(self._text_button(
                "Confirmar", "primary", self._confirm_question, "Envia as opções marcadas"))
        self.question_options.addWidget(self._text_button(
            "Não responder", "ghost", lambda: self._answer_question(None), "A IA segue sem a sua resposta"))
        self._show_page(PAGE_CHAT)
        self.question.show()

    def _show_question(self) -> None:
        question = self._question()
        if question is None:
            return
        self._question_said = False
        self._fill_question()
        self.show()
        self._set_panel(True)
        self.raise_()
        beep("warn")
        if self.voice_on:
            self._speak(str(question["question"]))
        self._question_said = True  # só agora: antes disso o microfone abriria sem a pergunta ser ouvida
        if self.engine.running and self._overlay is None and not self._capturing:
            self.open_gesture_menu("question")  # os dedos escolhem a opção

    def _pick_option(self, label: str) -> None:
        """Uma opção escolhida, por clique ou pelos dedos. Na múltipla escolha, marca ou desmarca."""
        question = self._question()
        if question is None:
            return
        if not question.get("multiSelect"):
            self._answer_question(label)
            return
        picked = self._questions[0]["picked"]
        if label in picked:
            picked.remove(label)
        else:
            picked.append(label)
        self._fill_question()

    def _confirm_question(self) -> None:
        if self._question() is None:
            return
        picked = self._questions[0]["picked"]
        if not picked:
            self._hint("Marque ao menos uma opção, ou escreva outra resposta.")
            return
        self._answer_question(", ".join(picked))

    def _answer_question(self, answer: str | None) -> None:
        """Registra a resposta e passa para a próxima pergunta; depois da última, entrega tudo à IA.
        ``None`` = o usuário não quis responder."""
        question = self._question()
        if question is None:
            return
        entry = self._questions[0]
        self._question_said = False
        if self.talk_on:
            # Respondida pela voz, por clique ou pelos dedos, a conversa segue: o microfone volta a vigiar,
            # e o que a IA disser em seguida é lido.
            self._listen_after_reply()
        if answer is None:
            entry["index"] = len(entry["items"])  # nada mais a perguntar deste pedido
            self.question.hide()
            self._on_tool("✕ Pergunta sem resposta")
            self.chat.answer(entry["id"], None)
            return
        entry["answers"][str(question["question"])] = answer
        entry["picked"] = []
        entry["index"] += 1
        self._on_tool(f"Você respondeu: {answer}")
        if entry["index"] < len(entry["items"]):
            self._show_question()
            return
        self.question.hide()
        self.chat.answer(entry["id"], dict(entry["answers"]))

    def _on_question_closed(self, request_id: int) -> None:
        was_first = bool(self._questions) and self._questions[0]["id"] == request_id
        self._questions = [entry for entry in self._questions if entry["id"] != request_id]
        if not was_first:
            return
        self._question_said = False
        self.question.hide()
        if self._menu_path and self._menu_path[0][0] == "question":
            self.close_gesture_menu()
        if self._questions:
            QTimer.singleShot(300, lambda: self._questions and self._show_question())

    # ------------------------------------------------------------ microfone ----
    def _set_mic_state(self, state: str) -> None:
        self._mic_state = state
        recording = state in ("listening", "speech")
        resting = ui.LIGHT if self.talk_on else ui.MUTED  # no modo conversa o microfone fica em destaque
        self.btn_mic.set_icon("stop" if recording else "mic", ui.INK if recording else resting,
                              ui.INK if recording else ui.TEXT)
        self.btn_mic.setEnabled(state != "transcribing")
        self.btn_mic.setProperty("recording", "true" if recording else "false")
        _repolish(self.btn_mic)
        self.tips.attach(self.btn_mic, "Enviar agora" if recording else "Falar", _key(self.settings.hotkey_mic))
        self.level.setVisible(recording)
        self._update_placeholder()

    def start_dictation(self) -> None:
        if self.recorder.guarding:
            # Modo conversa, com o mascote ainda respondendo: o gesto pede a palavra. A voz para e o
            # microfone ouve já. A tarefa em andamento não é interrompida.
            self._take_the_floor()
            self.recorder.finish()
            return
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
        if self.talk_on:
            self.recorder.start(silence=self.settings.talk_silence_seconds)
        else:
            self.recorder.start()

    def _on_barge(self, verdict: str) -> None:
        """O usuário falou por cima da voz do mascote. A voz já foi pausada na thread do microfone."""
        if verdict == "confirm":
            # Era mesmo alguém falando. A voz fica em pausa até se saber o que foi dito: se não for
            # fala, ela continua de onde parou e nada se perde.
            self._barged = True
            self._talk_until = 0.0
            self.speaker.pause()
        elif verdict == "pause":
            self._talk_until = 0.0
        elif verdict == "resume":  # era a própria voz do mascote: ela continua
            self._talk_until = time.monotonic() + 3.0

    def _on_mic_event(self, event: tuple) -> None:
        if self._mark_dictation:
            self._on_mark_mic(event)
            return
        if self._name_dictation:
            self._on_name_mic(event)
            return
        kind = event[0]
        if kind == "level":
            self.level.setValue(int(event[1] * 100))
        elif kind == "barge":
            self._on_barge(event[1])
        elif kind == "listening":  # modo conversa: a resposta acabou, ou foi interrompida. Vez do usuário
            self._set_mic_state("speech" if event[1] else "listening")
            self.level.setValue(0)
            if not event[1]:
                beep("ok")
        elif kind == "speech":
            self._set_mic_state("speech")
        elif kind == "transcribing":
            self._set_mic_state("transcribing")
            info = event[1] if len(event) > 1 and isinstance(event[1], dict) else {}
            self._times.start(info.get("silence", 0.0), info.get("audio", 0.0))
        elif kind == "text":
            self._set_mic_state("idle")
            self._times.mark("text")
            barged, self._barged = self._barged, False
            alone = self.talk_on and not self.input.toPlainText().strip() and self._question() is None
            if alone and (barged or self.chat.busy) and talk.stop_order(event[1]):
                # "Para", "pode parar", "chega": quem para é a IA. O microfone segue aberto para o próximo pedido.
                self._times.clear()
                self._take_the_floor()
                if self.chat.busy:
                    self.chat.interrupt()
                self._hint("Parei a resposta.")
                self._listen_after_reply()
                return
            if alone and talk.farewell(event[1]):
                # "Tchau", "era só isso": não vai para a IA. O mascote só para de ouvir. Com uma pergunta
                # dela na tela é diferente: "só isso" é a resposta.
                self._times.clear()
                if barged:
                    self._take_the_floor()
                self._hint("Parei de ouvir. A tarefa continua." if self.chat.busy
                           else "Parei de ouvir. Faça o gesto do microfone quando quiser falar.")
                return
            current = self.input.toPlainText().strip()
            self.input.setPlainText(f"{current} {event[1]}".strip())
            self._spoken = True
            if barged:
                self._take_the_floor()
                if self.chat.busy and self._question() is None:
                    self.chat.interrupt()
            asking = self._question() is not None  # no modo conversa, a fala responde à pergunta da IA
            waits = (barged or self.talk_on) and not asking
            if self.settings.stt_autosend and (not self.chat.busy or (self.talk_on and asking)):
                self._send()
            elif self.settings.stt_autosend and waits:
                self._send_when_free = True  # vai assim que a resposta em curso parar
            else:
                self._times.clear()  # a fala fica no campo: o tempo até a resposta já não é o da voz
        elif kind == "empty":
            self._set_mic_state("idle")
            self._times.clear()
            barged, self._barged = self._barged, False
            if event[1] == "cancelado":
                if barged:
                    self.speaker.resume()  # a gravação que pausou a voz não existe mais
            elif barged:
                # Não era fala (um barulho, a TV): a voz continua de onde parou e o microfone volta a
                # vigiar. Depois de duas vezes na mesma resposta, deixa de interromper até ela acabar.
                self._false_barges += 1
                self.speaker.resume()
                self._talk_until = time.monotonic() + 3.0
                if self.talk_on:
                    self._listen_after_reply(barge=None if self._false_barges < 2 else False)
            elif not (self.talk_on and event[1] == "Não ouvi nada."):
                self._hint(str(event[1]))  # no modo conversa, o silêncio só fecha o microfone
        elif kind == "error":
            self._set_mic_state("idle")
            self._times.clear()
            self._barged = False
            self.speaker.resume()  # a interrupção pode ter pausado a voz: sem microfone, ela continua
            self._problem(errors.Problem("mic", "O microfone não abriu", _sentence(str(event[1])),
                                         [errors.MIC], "asking", str(event[1])))

    # -------------------------------------------------------- ações do painel ----
    def _reply_choices(self) -> tuple[str, str] | None:
        """As duas respostas que a mão pode dar à última resposta da IA, se ela terminou numa pergunta e
        ainda espera o usuário: ("Sim", "Não") na de sim ou não, as duas opções na de escolha ("Envio
        agora ou depois?" dá ("Agora", "Depois")). None se não há o que responder com a mão."""
        messages = self.chat_data["messages"]
        if (self.chat.busy or self._approvals or self._questions or not messages
                or messages[-1].get("role") != "claude"):
            return None
        text = messages[-1].get("text", "")
        if talk.yes_no_question(text):
            return "Sim", "Não"
        options = talk.binary_choice(text)
        return tuple(option[:1].upper() + option[1:] for option in options) if options else None

    def _yes_no_pending(self) -> bool:
        """A última resposta da IA terminou numa pergunta de sim ou não e ainda espera o usuário."""
        return self._reply_choices() == ("Sim", "Não")

    def _offer_yes_no(self) -> None:
        choices = self._reply_choices()
        if not self.engine.running or choices is None:
            return
        if choices == ("Sim", "Não"):
            self._hint("Joinha responde sim; polegar para baixo, não.", 10)
        else:
            self._hint(f"Joinha ou 1 dedo: “{short_name(choices[0], 24)}”. "
                       f"Polegar para baixo ou 2 dedos: “{short_name(choices[1], 24)}”.", 12)

    def _answer_choice(self, second: bool) -> None:
        """Manda no chat, como se tivesse sido escrita, a primeira ou a segunda resposta: "Sim" ou "Não"
        na pergunta de sim ou não, a opção escolhida na de escolha."""
        choices = self._reply_choices()
        if choices is None:
            return
        beep("stop" if second else "ok")
        self._set_panel(True)
        self._show_page(PAGE_CHAT)
        self.input.setPlainText(choices[1] if second else choices[0])
        self._send()

    def _answer_yes_no(self, yes: bool) -> None:
        """Joinha responde "Sim" e polegar para baixo responde "Não" no chat, como se tivessem sido escritos."""
        self._answer_choice(not yes)

    def _save_session(self, **changes) -> None:
        """Grava como o mascote está, para abrir igual da próxima vez."""
        for key, value in changes.items():
            setattr(self.settings, key, value)
        try:
            save_settings(changes)
        except (OSError, ValueError) as exc:
            print(f"[mascote] não gravei o config.json: {exc}", file=sys.stderr)

    def _save_position(self) -> None:
        if self._anchor is not None:
            self._save_session(mascot_position=[self._anchor.x(), self._anchor.y()])

    def _set_preview(self, enabled: bool) -> None:
        self.engine.show_preview = bool(enabled)
        self._save_session(gesture_show_preview=bool(enabled))

    def _toggle_gestures(self) -> None:
        def work() -> None:
            try:
                if self.engine.running:
                    self.engine.stop()
                    self.session_changed.emit({"mascot_gestures_on": False})
                else:
                    self.engine.start(show_preview=self.engine.show_preview)
                    self.session_changed.emit({"mascot_gestures_on": True})
            except GestureError as exc:
                self.notice.emit(f"Gestos: {exc}")

        threading.Thread(target=work, name="gesture-toggle", daemon=True).start()

    def _set_voice(self, enabled: bool) -> None:
        self.voice_on = bool(enabled)
        if not self.voice_on:
            self.speaker.stop()
            self._talk_until = 0.0
            self._sentences = None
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
        elif name == "talk":
            self._set_talk(not self.talk_on)
        elif name == "annotate":
            self.start_annotation()
        elif name == "capture":
            self.capture_screen()
        elif name == "selection":
            self.use_selection()
        elif name == "pause":
            self._toggle_pause()
        elif name == "gestures":
            self._toggle_gestures()

    def summon(self, point: QPoint | None = None) -> None:
        """O usuário abriu o mascote de novo pelo atalho: ele vem para a tela onde o usuário está (a do
        cursor, ou ``point``), passa para a frente e abre o painel. Sem isso, um mascote aberto em outro
        monitor parece não abrir."""
        self.show()
        if self._anchor is not None and self._frozen is None:
            target = QGuiApplication.screenAt(point if point is not None else QCursor.pos())
            if target is not None and target != (self.screen() or QGuiApplication.primaryScreen()):
                self._jump_to(target)
            self._fix_native_place()
        self.raise_()
        self.activateWindow()
        if not self.panel.isVisible():
            self._set_panel(True)
        self._happy_until = time.monotonic() + 1.0

    def _on_ui_request(self, method: str, payload) -> None:
        if method == "summon":
            self.summon()
        elif method == "show":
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
        elif method == "watch":
            self.watch_desks(activate=False)
        elif method == "quit":
            self.quit()

    def _on_frame(self, rgb) -> None:  # chamado pela thread do motor
        if rgb is None:
            self.frame_ready.emit(None)
            return
        h, w = rgb.shape[:2]
        self.frame_ready.emit(QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy())

    def _show_frame(self, image) -> None:
        if self._overlay is not None and self._overlay.hands:
            self._overlay.show_camera(image)  # o painel está escondido: a câmera aparece na marcação
            return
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
            if method == "where":
                return self.where()
            if method in ("show", "summon", "hide", "quit", "watch"):
                self.ui_request.emit(method, args[0] if args else None)
                return True
        if target == "tasks" and method == "run":
            box: dict = {"id": str(args[0]), "done": threading.Event()}
            self.task_call.emit(box)  # quem roda as tarefas vive na thread da janela
            if not box["done"].wait(10):
                raise TimeoutError("o mascote está ocupado")
            return box["said"]
        raise ValueError(f"chamada desconhecida: {target}.{method}")

    def _on_task_call(self, box: dict) -> None:
        try:
            box["said"] = self.tasks.run_now(box["id"])
        finally:
            box["done"].set()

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
            text = ""  # gestos desligados é o normal: o cabeçalho fica só com o título
        self.status.set_full(text, tip=True)
        self.status.setVisible(bool(text))
        self.title.set_full(self.chat_data.get("title") or self.mascot_name(), tip=True)

        foreground = ctypes.windll.user32.GetForegroundWindow()
        if foreground and foreground != int(self.winId()) and not _own_window(foreground):
            self._foreign_hwnd = foreground
        self._locate()

        watching = self.viewer is not None and self.viewer.isVisible()
        if time.monotonic() - self._desks_t > (0.3 if watching else 1.0):
            self._desks_t = time.monotonic()
            self._look_for_desks()

        self.btn_model.setVisible(self._mic_state == "idle" and not self.mic_hint.full())
        self.mascot.set_hand(st["fingers"] if running else None)
        self.mascot.set_light("red" if paused else (st["color"] if running else "gray"))
        now = time.monotonic()
        if paused:
            mood = "paused"
        elif now < self._oops_until:
            mood = "oops"
        elif self._approvals or st["ask_prompt"]:
            mood = "asking"
        elif self.recorder.listening:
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

        if self._gmenu is not None and (self._approvals or st["ask_prompt"] or not running):
            self.close_gesture_menu()  # a pergunta fica com a mão; sem gestos, não há como escolher

        if running:
            for event in self.engine.events_since(self._last_event):
                self._last_event = event["id"]
                if event["type"] == "frame":
                    self.start_annotation(hands=True)
                elif self._overlay is not None or self._capturing:
                    continue  # com a marcação aberta, as mãos comandam a marcação
                elif self._gmenu is not None:
                    continue  # com o menu aberto, a mão escolhe as opções dele
                elif event["type"] == "palm":
                    if self.settings.mascot_gesture_menu and not self._approvals and not st["ask_prompt"]:
                        self.open_gesture_menu()
                elif event["type"] == "swipe":
                    self.move_to_screen(event.get("direction", "right"))
                elif event["type"] == "pose" and not self._approvals and not st["ask_prompt"]:
                    pose = event.get("pose")
                    command = self.settings.mascot_gesture_commands.get(pose)
                    if command == "mic" and self.recorder.listening:
                        # O gesto de novo, com o microfone aberto, encerra a fala e envia. A pose só é avisada
                        # outra vez depois de a mão sair e voltar; a folga evita cortar logo no começo.
                        if now - self._command_t > 1.5:
                            self._command_t = now
                            self.recorder.finish()
                            beep("ok")
                        continue
                    if not command and pose in REPLY_POSES and self._reply_choices() is not None:
                        # Joinha ou 1 dedo: a primeira resposta ("Sim", "agora"); polegar para baixo ou
                        # 2 dedos: a segunda ("Não", "depois").
                        self._answer_choice(REPLY_POSES[pose])
                        continue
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
                f"<a href='{MIC_SETTINGS}' style='color:{ui.LINK}'>Abrir as configurações do microfone</a>",
                rich=True,
            )
        if not stt.model_ready(s.stt_model):
            self._note(f"O modelo de voz ({s.stt_model}) será baixado no primeiro uso. Pode levar alguns minutos.")
        self.transcriber.preload()
        QTimer.singleShot(1500, self.chat.warm_up)
        self.tasks.start()
        # Atalhos criados por versões antigas abriam um terminal junto: são refeitos sem ninguém pedir.
        threading.Thread(target=shortcuts.repair, name="shortcut-repair", daemon=True).start()
        self._fix_registration()
        if s.wake_word:
            self.wake.start()
        self.sync_shortcut_icon()  # a primeira abertura de uma versão nova também troca o ícone antigo
        self._report_update()
        if s.auto_update:  # confere depois de tudo carregado, para não atrasar a abertura
            QTimer.singleShot(6000, lambda: self.check_update("startup"))
            self._update_timer.start()

    def _fix_registration(self) -> None:
        """O registro do servidor MCP feito por uma versão com outro nome de pacote deixa de abrir: é corrigido
        aqui, e o painel avisa em quais programas, que precisam ser reabertos para usar o registro novo."""
        try:
            done = registration.migrate()
        except Exception as exc:  # noqa: BLE001 - um arquivo de outro programa não impede o mascote de abrir
            print(f"[piu] não corrigi o registro do servidor MCP: {exc}", file=sys.stderr)
            return
        places = sorted({label for label, _old, _new in done})
        if places:
            self._note(f"Atualizei o registro do servidor MCP do Piu em: {', '.join(places)}. "
                       "Feche e abra esses programas para eles voltarem a usar as ferramentas do Piu.")
        threading.Thread(target=self._ensure_plugin, name="plugin", daemon=True).start()

    def _ensure_plugin(self) -> None:
        """Quem já usa o Piu no Claude recebe as skills junto, uma vez por versão. Roda fora da thread da janela:
        o Claude Code leva alguns segundos para responder."""
        try:
            said = plugin.ensure(self.settings.log_dir)
        except Exception as exc:  # noqa: BLE001 - sem o plugin, o mascote e as ferramentas seguem iguais
            print(f"[piu] não conferi o plugin do Claude Code: {exc}", file=sys.stderr)
            return
        if said:
            self.notice.emit(said)

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self._poll.stop()
        self._stream_timer.stop()
        self._update_timer.stop()
        self.close_gesture_menu()
        self._hand_timer.stop()
        self._save()
        self._position_timer.stop()
        self._save_position()
        self.tips.hide()
        self.hide()
        if self.viewer is not None:
            self.viewer.hide()
        if self._overlay is not None:
            self._overlay.cancel()
        if self.server is not None:
            self.server.close()
        for step in (self.tasks.close, self.wake.stop, self.recorder.cancel, self.chat.close, self.engine.stop, self.hotkeys.stop,
                     self.speaker.stop, win32_input.release_all):
            try:
                step()
            except Exception as exc:
                print(f"[mascote] ao fechar: {exc}", file=sys.stderr)
        QApplication.instance().quit()

    def closeEvent(self, event) -> None:
        event.ignore()
        if QApplication.instance().isSavingSession():  # o Windows está desligando: não há a quem perguntar
            self.quit()
        else:
            self.ask_quit()


def main() -> None:
    if sys.platform != "win32":
        print("O mascote só funciona no Windows.", file=sys.stderr)
        sys.exit(1)
    if launch.owns_console():  # aberto por um atalho antigo: reabre sem a janela de terminal e sai
        if launch.start(sys.argv[1:], cwd=os.getcwd()) is not None:
            sys.exit(0)
    settings = load_settings()
    _prepare_process(settings.log_dir)
    running = ipc.alive(settings.log_dir, max_age=0)
    if running and ipc.outdated(running):
        # Uma versão anterior ficou aberta durante a atualização: ela fecha e esta abre no lugar dela.
        # Sem isso, o atalho só mostraria o mascote antigo e a versão nova nunca abriria.
        if ipc.close_running(settings.log_dir):
            running = None
    if running:  # já existe um mascote desta versão: ele vem para a tela do usuário e esta sai
        try:
            # Este processo veio do clique do usuário e pode passar o primeiro plano para o mascote aberto.
            ctypes.windll.user32.AllowSetForegroundWindow(int(running.get("pid") or -1))
            ipc.call(settings.log_dir, "ui", "summon")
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
    if shortcuts.MINIMIZED in sys.argv[1:] or not settings.mascot_panel_open:
        window._set_panel(False)  # aberto com o Windows, ou fechado com o painel minimizado: só o mascote
    if settings.mascot_gestures_on:  # os gestos estavam ligados ao fechar
        window._toggle_gestures()
    window.show()
    window.place_initial()
    code = app.exec()
    window.quit()
    sys.exit(code)


if __name__ == "__main__":
    main()
