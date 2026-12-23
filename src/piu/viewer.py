"""A janela em que o usuário assiste às telas invisíveis em que a IA está trabalhando.

Só mostra: nada do que se faz aqui chega às telas, e fechar esta janela não fecha nenhuma. Encerrar uma tela é um
botão à parte, e quem pergunta antes é o mascote (``close_asked`` e ``close_all_asked``).
"""

from __future__ import annotations

import ctypes
import os
import sys
import time

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout, QToolButton, QVBoxLayout, QWidget

from . import ui
from .desks import Seen


def _plain(text: str) -> str:
    return text[:1].upper() + text[1:]


class Picture(QWidget):
    """A imagem da tela, inteira. A borda acende enquanto a IA age nela."""

    clicked = Signal()

    def __init__(self, scale: float) -> None:
        super().__init__()
        self.k = scale
        self.image = QImage()
        self.live = False  # a IA está agindo
        self.over = False  # a tela já fechou: esta é a última imagem

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        spot, radius = QRectF(self.rect()).adjusted(1, 1, -1, -1), 10 * self.k
        shape = QPainterPath()
        shape.addRoundedRect(spot, radius, radius)
        painter.fillPath(shape, QColor(ui.CODE_BG))
        if self.image.isNull():
            painter.setPen(QColor(ui.FAINT))
            painter.setFont(ui.font(round(12 * self.k)))
            painter.drawText(spot, Qt.AlignmentFlag.AlignCenter, "Esperando a primeira imagem")
        else:
            painter.save()
            painter.setClipPath(shape)
            painter.setOpacity(0.45 if self.over else 1.0)
            painter.drawImage(spot, self.image)
            painter.restore()
        color = ui.LIGHT if self.live else ui.LINE_STRONG if self.hasFocus() else ui.BORDER
        painter.setPen(QPen(QColor(color), 2 if self.live or self.hasFocus() else 1))
        painter.drawPath(shape)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
        else:
            super().keyPressEvent(event)


class Tile(QFrame):
    """Uma tela: a imagem e, embaixo, o nome, o que a IA faz nela e o botão que a encerra."""

    def __init__(self, desk: Seen, scale: float, line) -> None:
        super().__init__()
        S = lambda v: round(v * scale)  # noqa: E731
        self.desk = desk
        self._stamp = 0.0
        self._gap = S(8)
        self.setMinimumSize(S(240), S(190))
        self.picture = Picture(scale)
        self.picture.setParent(self)
        self.foot = QWidget(self)
        foot = QHBoxLayout(self.foot)
        foot.setContentsMargins(S(3), 0, 0, 0)
        foot.setSpacing(S(12))
        texts = QVBoxLayout()
        texts.setSpacing(S(1))
        self.name, self.doing = line(), line()
        self.name.setObjectName("title")
        self.doing.setObjectName("popsub")
        texts.addWidget(self.name)
        texts.addWidget(self.doing)
        foot.addLayout(texts, 1)
        self.button = QToolButton()
        self.button.setObjectName("ghost")
        self.button.setText("Fechar tela")
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        foot.addWidget(self.button)
        self.show_desk(desk)

    def fit(self, width: int, height: int) -> QSize:
        """O tamanho da imagem que cabe neste espaço, inteira e sem distorcer, com a legenda embaixo."""
        size = self.picture.image.size() if not self.picture.image.isNull() else QSize(1280, 900)
        room = QSize(max(1, width), max(1, height - self._gap - self.foot.sizeHint().height()))
        return size.scaled(room, Qt.AspectRatioMode.KeepAspectRatio)

    def settle(self) -> None:
        """A imagem e a legenda, da mesma largura, no meio do espaço da tela."""
        size, foot = self.fit(self.width(), self.height()), self.foot.sizeHint().height()
        left, top = (self.width() - size.width()) // 2, (self.height() - size.height() - self._gap - foot) // 2
        self.picture.setGeometry(left, top, size.width(), size.height())
        self.foot.setGeometry(left, top + size.height() + self._gap, size.width(), foot)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.settle()

    def show_desk(self, desk: Seen | None) -> None:
        """O estado de agora. None = a tela fechou: fica a última imagem, apagada."""
        self.picture.live, self.picture.over = bool(desk and desk.working), desk is None
        self.button.setVisible(desk is not None)
        if desk is not None:
            self.desk = desk
        self.name.set_full(self.desk.name)
        self.doing.set_full(_plain(desk.doing) if desk else "A tela já fechou. Esta é a última imagem.")
        self.picture.setAccessibleName(f"Tela {self.desk.name}: {self.doing.full()}")
        self.picture.update()

    def refresh(self) -> None:
        """Lê a imagem de novo, se ela mudou."""
        if not self.desk.image:
            return
        try:
            stamp = os.path.getmtime(self.desk.image)
            if stamp == self._stamp:
                return
            with open(self.desk.image, "rb") as fh:  # lê de uma vez: a tela está trocando este arquivo
                image = QImage.fromData(fh.read())
        except OSError:
            return
        if not image.isNull():
            other_shape = image.size() != self.picture.image.size()
            self._stamp, self.picture.image = stamp, image
            if other_shape:
                self.settle()
            self.picture.update()


class DeskViewer(QWidget):
    """Até quatro telas lado a lado. O clique numa imagem a amplia; outro clique mostra todas de novo."""

    close_asked = Signal(object, object)  # a tela e o botão clicado
    close_all_asked = Signal(object)

    BEAT = 200  # milissegundos entre duas olhadas nas imagens
    SIZES = {1: (900, 740), 2: (1120, 510)}  # o tamanho com que nasce, para as telas que há; mais que isso, (1000, 800)

    def __init__(self, log_dir: str, scale: float, line) -> None:
        """``line`` cria uma linha de texto que se corta com reticências (o ``ElideLabel`` do mascote)."""
        super().__init__(None, Qt.WindowType.Window)
        self.log_dir, self._line = log_dir, line
        self.setWindowTitle("Telas invisíveis")
        self.setObjectName("viewer")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.tiles: dict[str, Tile] = {}
        self.open_count = 0
        self.big = ""  # a tela ampliada
        self._columns = 0
        self._watched = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(self.BEAT)
        self._timer.timeout.connect(self.beat)
        self._placed = False
        self._build(scale)

    def _build(self, scale: float) -> None:
        S = lambda v: round(v * scale)  # noqa: E731
        self.k = scale
        self.setStyleSheet(ui.stylesheet(scale))
        self.setFont(ui.font(S(13)))
        box = self.layout() or QVBoxLayout(self)
        box.setContentsMargins(S(16), S(14), S(16), S(12))
        box.setSpacing(S(12))
        box.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.grid = QGridLayout()
        self.grid.setSpacing(S(16))
        box.addLayout(self.grid, 1)
        self.empty = QLabel("Nenhuma tela invisível aberta.\nQuando a IA abrir uma, ela aparece aqui.")
        self.empty.setObjectName("thinking")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(self.empty, 1)
        foot = QHBoxLayout()
        foot.setSpacing(S(8))
        self.note = self._line()
        self.note.setObjectName("hint")
        self.note.set_full("Só para assistir. Fechar esta janela não para a IA.")
        foot.addWidget(self.note, 1)
        self.btn_every, self.btn_close_all = QToolButton(), QToolButton()
        for button, text in ((self.btn_every, "Ver todas"), (self.btn_close_all, "Fechar todas")):
            button.setObjectName("ghost")
            button.setText(text)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            foot.addWidget(button)
        self.btn_every.clicked.connect(lambda: self.enlarge(""))
        self.btn_close_all.clicked.connect(lambda: self.close_all_asked.emit(self.btn_close_all))
        box.addLayout(foot)

    # ------------------------------------------------------------------ telas ----
    def set_desks(self, found: list[Seen]) -> None:
        """As telas abertas agora. Quando a última fecha, ela fica à vista, apagada, até a janela fechar."""
        if found or not self.tiles:
            for key in [key for key in self.tiles if key not in {desk.key for desk in found}]:
                self._drop(self.tiles.pop(key))
            for desk in found[:4]:
                if desk.key in self.tiles:
                    self.tiles[desk.key].show_desk(desk)
                else:
                    self._add(desk)
        else:
            for tile in self.tiles.values():
                tile.show_desk(None)
        if self.big not in self.tiles:
            self.big = ""
        self.open_count = len(found)
        self._arrange()

    def _add(self, desk: Seen) -> None:
        tile = self.tiles[desk.key] = Tile(desk, self.k, self._line)
        tile.picture.clicked.connect(lambda key=desk.key: self.enlarge("" if self.big else key))
        tile.button.clicked.connect(lambda _on=False, tile=tile: self.close_asked.emit(tile.desk, tile.button))
        tile.refresh()

    def _drop(self, tile: Tile) -> None:
        self.grid.removeWidget(tile)
        tile.hide()
        tile.deleteLater()

    def enlarge(self, key: str) -> None:
        self.big = key if key in self.tiles and len(self.tiles) > 1 else ""
        self._columns = 0
        self._arrange()

    def shown(self) -> list[Tile]:
        return [tile for key, tile in self.tiles.items() if not self.big or key == self.big]

    def _arrange(self) -> None:
        """Distribui as telas nas colunas em que as imagens ficam maiores."""
        shown = self.shown()
        room, gap = self.contentsRect().size(), self.grid.spacing()

        def width(columns: int) -> int:
            rows = -(-len(shown) // columns)
            return min(tile.fit((room.width() - gap * (columns + 1)) // columns,
                                (room.height() - gap * (rows + 2)) // rows).width() for tile in shown)

        columns = max(range(1, len(shown) + 1), key=width) if shown else 1
        order = [id(tile) for tile in shown]
        if (columns, order) != (self._columns, getattr(self, "_order", None)):
            self._columns, self._order = columns, order
            for tile in self.tiles.values():
                self.grid.removeWidget(tile)
                tile.setVisible(tile in shown)
            for index in range(4):  # uma linha ou coluna que ficou vazia não guarda espaço
                self.grid.setRowStretch(index, int(index < -(-len(shown) // columns)))
                self.grid.setColumnStretch(index, int(index < columns))
            for index, tile in enumerate(shown):
                self.grid.addWidget(tile, index // columns, index % columns)
        several = len(self.tiles) > 1
        for tile in self.tiles.values():
            tile.picture.setCursor(Qt.CursorShape.PointingHandCursor if several else Qt.CursorShape.ArrowCursor)
            tile.picture.setFocusPolicy(Qt.FocusPolicy.StrongFocus if several else Qt.FocusPolicy.NoFocus)
            tile.picture.setToolTip(("Ver todas" if self.big else "Ampliar") if several else "")
        self.empty.setVisible(not self.tiles)
        self.btn_every.setVisible(bool(self.big))
        self.btn_close_all.setVisible(self.open_count > 1 and not self.big)

    def beat(self) -> None:
        """Pede imagens novas às telas que estão à vista e mostra as que chegaram."""
        if self.isMinimized():
            return
        ask = time.monotonic() - self._watched > 1.0
        if ask:
            self._watched = time.monotonic()
        for tile in self.shown():
            if ask and not tile.picture.over:
                tile.desk.watch(self.log_dir)
            tile.refresh()

    # ----------------------------------------------------------------- janela ----
    def set_scale(self, scale: float) -> None:
        if abs(scale - self.k) < 0.005:
            return
        desks = [tile.desk for tile in self.tiles.values() if not tile.picture.over]
        for tile in self.tiles.values():
            self._drop(tile)
        self.tiles.clear()
        old = QWidget()  # leva embora os filhos do tamanho antigo
        old.setLayout(self.layout())
        old.deleteLater()
        self._columns = 0
        self._build(scale)
        self.set_desks(desks)

    def open_on(self, area, activate: bool = True) -> None:
        """Mostra a janela. Na primeira vez, no meio do monitor do mascote; depois, onde o usuário a deixou."""
        if not self._placed:
            self._placed = True
            width, height = self.SIZES.get(max(1, len(self.tiles)), (1000, 800))
            size = QSize(min(round(width * self.k), round(area.width() * 0.85)),
                         min(round(height * self.k), round(area.height() * 0.85)))
            self.resize(size)
            self.move(area.center() - QPoint(size.width() // 2, size.height() // 2))
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, not activate)
        if self.isMinimized():
            self.showNormal()
        self.show()
        self._darken()
        if activate:
            self.raise_()
            self.activateWindow()
        else:  # quem pediu foi a IA ou a mão: aparece por cima, sem tirar o teclado de onde o usuário está
            place = ctypes.windll.user32.SetWindowPos
            for level in (-1, -2):  # sempre no topo e, em seguida, normal
                place(ctypes.c_void_p(int(self.winId())), ctypes.c_void_p(level), 0, 0, 0, 0, 0x1 | 0x2 | 0x10)

    def _darken(self) -> None:
        """A barra de título na cor do painel. No Windows 10, só escura."""
        try:
            color = QColor(ui.BG)
            for attribute, value in ((20, 1), (35, color.blue() << 16 | color.green() << 8 | color.red())):
                number = ctypes.c_int(value)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    ctypes.c_void_p(int(self.winId())), attribute, ctypes.byref(number), ctypes.sizeof(number))
        except OSError as exc:
            print(f"[mascote] barra de título: {exc}", file=sys.stderr)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._timer.start()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._timer.stop()

    def closeEvent(self, event) -> None:
        """Some, mas guarda o lugar e o tamanho para a próxima vez. As telas seguem abertas."""
        event.ignore()
        self.hide()
        self.big = ""
        for tile in self.tiles.values():
            self._drop(tile)
        self.tiles.clear()
        self._columns = 0

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.enlarge("") if self.big else self.close()
        else:
            super().keyPressEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.tiles:
            self._arrange()
