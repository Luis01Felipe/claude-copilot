"""Ajustes > Aparência: o mascote ao vivo e as escolhas de tema, cor, olhos e acessório."""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QFrame, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from . import ui
from .look import ACCESSORIES, COLORS, EYES, THEMES, Look
from .mascot import MascotWidget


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
             accessory: str | None = None) -> None:
        """Uma escolha: um tema troca tudo; as outras trocam só a sua parte."""
        if theme is not None:
            look = Look.theme_look(theme)
        else:
            current = self.look
            look = Look(current.color if color is None else color, current.eyes if eyes is None else eyes,
                        current.accessory if accessory is None else accessory)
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
        self.preview.set_look(look)
