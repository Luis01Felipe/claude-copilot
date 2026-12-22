"""Ajustes > Aparência: o mascote ao vivo e as escolhas de modelo, tema, cor, olhos e acessório."""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QFrame, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from . import ui
from .look import ACCESSORIES, COLORS, DESIGNS, EYES, THEMES, Look
from .mascot import MascotWidget, icon_pixmap


class Swatch(QAbstractButton):
    """Uma bolinha com a cor do corpo. A escolhida ganha o anel creme."""

    def __init__(self, key: str, scale: float) -> None:
        super().__init__()
        self.key = key
        self.current = False
        name, body, _dark = COLORS[key]
        self.color = QColor(body)
        self.setToolTip(name)
        self.setAccessibleName(f"Cor {name}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        side = round(26 * scale)
        self.setFixedSize(QSize(side, side))

    def set_current(self, current: bool) -> None:
        self.current = current
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        ring = 2.0 * self.width() / 26
        if self.current or self.underMouse():
            p.setPen(QPen(QColor(ui.ACCENT if self.current else ui.FAINT), ring))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(r.adjusted(ring / 2, ring / 2, -ring / 2, -ring / 2))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self.color)
        inset = ring * 2.2
        p.drawEllipse(r.adjusted(inset, inset, -inset, -inset))

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)


class DesignTile(QAbstractButton):
    """Um modelo do mascote em miniatura, já com a cor, os olhos e o acessório de agora, e o nome embaixo.
    O escolhido ganha o anel creme."""

    def __init__(self, key: str, scale: float) -> None:
        super().__init__()
        self.key = key
        self.k = scale
        self.current = False
        self.picture = QPixmap()
        self.setToolTip(f"Modelo {DESIGNS[key]}")
        self.setAccessibleName(f"Modelo {DESIGNS[key]}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(round(64 * scale))

    def sizeHint(self) -> QSize:
        return QSize(round(56 * self.k), round(64 * self.k))

    def show_look(self, look: Look) -> None:
        """Redesenha a miniatura com ``look`` neste modelo."""
        self.picture = icon_pixmap(round(44 * self.k * max(1.0, self.devicePixelRatioF())), replace(look, design=self.key))
        self.update()

    def set_current(self, current: bool) -> None:
        self.current = current
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        line = 2.0 if self.current else 1.0
        if self.current:
            color = ui.ACCENT
        else:
            color = ui.FAINT if self.underMouse() else ui.BORDER
        p.setPen(QPen(QColor(color), line))
        p.setBrush(QColor(ui.HOVER) if self.underMouse() and not self.current else Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r.adjusted(line / 2, line / 2, -line / 2, -line / 2), 8 * self.k, 8 * self.k)
        side = 44 * self.k
        if not self.picture.isNull():
            p.drawPixmap(QRectF((self.width() - side) / 2, 2 * self.k, side, side), self.picture,
                         QRectF(self.picture.rect()))
        font = QFont(self.font())
        font.setPixelSize(max(9, round(10.5 * self.k)))
        font.setBold(self.current)
        p.setFont(font)
        p.setPen(QColor(ui.TEXT if self.current else ui.MUTED))
        p.drawText(QRectF(0, self.height() - 17 * self.k, self.width(), 15 * self.k), Qt.AlignmentFlag.AlignCenter,
                   DESIGNS[self.key])

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)


class LookPicker(QWidget):
    """O mascote em tamanho de prévia e, abaixo, as escolhas. Cada clique já vale: ``changed`` avisa."""

    changed = Signal(object)

    def __init__(self, look: Look, scale: float, light: str = "gray") -> None:
        super().__init__()
        self.k = scale
        self.look = look
        S = self.S
        column = QVBoxLayout(self)
        column.setContentsMargins(S(6), S(2), S(6), S(4))
        column.setSpacing(S(4))

        stage = QFrame()
        stage.setObjectName("lookstage")
        stage.setStyleSheet(f"#lookstage {{ background: {ui.RAISED}; border-radius: {S(11)}px; }}")
        holder = QHBoxLayout(stage)
        holder.setContentsMargins(0, S(6), 0, S(2))
        self.preview = MascotWidget(scale=scale * 0.82, look=look)
        self.preview.set_light(light)
        self.preview.set_mood("happy")
        self.preview.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        holder.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addWidget(stage)

        self.buttons: dict[str, dict[str, QToolButton]] = {}
        column.addWidget(self._label("Modelo"))
        tiles = QGridLayout()
        tiles.setSpacing(S(4))
        self.tiles: dict[str, DesignTile] = {}
        for index, key in enumerate(DESIGNS):
            tile = DesignTile(key, scale)
            tile.clicked.connect(lambda _checked=False, key=key: self.pick(design=key))
            tiles.addWidget(tile, index // 4, index % 4)
            self.tiles[key] = tile
        for col in range(4):
            tiles.setColumnStretch(col, 1)
        column.addLayout(tiles)
        self._group(column, "Tema", "theme", {key: name for key, (name, *_r) in THEMES.items()}, 3)
        column.addWidget(self._label("Cor"))
        swatches = QHBoxLayout()
        swatches.setSpacing(S(2))
        self.swatches: dict[str, Swatch] = {}
        for key in COLORS:
            swatch = Swatch(key, scale)
            swatch.clicked.connect(lambda _checked=False, key=key: self.pick(color=key))
            swatches.addWidget(swatch)
            self.swatches[key] = swatch
        swatches.addStretch(1)
        column.addLayout(swatches)
        self._group(column, "Olhos", "eyes", EYES, 4)
        self._group(column, "Acessório", "accessory", ACCESSORIES, 3)
        self._refresh()

    def S(self, value: float) -> int:
        return round(value * self.k)

    def _label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("poptext")
        label.setContentsMargins(self.S(2), self.S(6), self.S(2), 0)
        return label

    def _group(self, column: QVBoxLayout, title: str, kind: str, options: dict[str, str], per_row: int) -> None:
        column.addWidget(self._label(title))
        grid = QGridLayout()
        grid.setSpacing(self.S(4))
        self.buttons[kind] = {}
        for index, (key, name) in enumerate(options.items()):
            button = QToolButton()
            button.setObjectName("seg")
            button.setText(name)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.clicked.connect(lambda _checked=False, kind=kind, key=key: self.pick(**{kind: key}))
            grid.addWidget(button, index // per_row, index % per_row)
            self.buttons[kind][key] = button
        for col in range(per_row):
            grid.setColumnStretch(col, 1)
        column.addLayout(grid)

    def pick(self, theme: str | None = None, color: str | None = None, eyes: str | None = None,
             accessory: str | None = None, design: str | None = None) -> None:
        """Uma escolha: um tema troca cor, olhos e acessório; as outras trocam só a sua parte."""
        if theme is not None:
            look = self.look.with_theme(theme)
        else:
            changes = {"color": color, "eyes": eyes, "accessory": accessory, "design": design}
            look = replace(self.look, **{kind: value for kind, value in changes.items() if value is not None})
        if look == self.look:
            return
        self.look = look
        self._refresh()
        self.changed.emit(look)

    def _refresh(self) -> None:
        look = self.look
        chosen = {"theme": look.theme(), "eyes": look.eyes, "accessory": look.accessory}
        for kind, buttons in self.buttons.items():
            for key, button in buttons.items():
                button.setProperty("current", "true" if key == chosen[kind] else "false")
                button.style().unpolish(button)
                button.style().polish(button)
        for key, swatch in self.swatches.items():
            swatch.set_current(key == look.color)
        for key, tile in self.tiles.items():
            tile.show_look(look)
            tile.set_current(key == look.design)
        self.preview.set_look(look)
