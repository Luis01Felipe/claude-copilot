"""O mascote: um bichinho original, desenhado em código, que imita a mão do usuário.

Humores: idle, thinking, talking, listening, asking, paused, happy, oops (algo deu errado).
"""

from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QWidget

FINGERS = ("thumb", "index", "middle", "ring", "pinky")

BODY = QColor("#DE8262")
BODY_DARK = QColor("#B9603F")
BODY_OFF = QColor("#9A9FA6")
BODY_OFF_DARK = QColor("#70757C")
FACE = QColor("#FFF6EC")
INK = QColor("#2B2118")
CHEEK = QColor(240, 140, 130, 110)
LIGHTS = {
    "cyan": "#35D6E6", "yellow": "#F5D547", "magenta": "#E667D8", "orange": "#F59E42",
    "purple": "#A78BFA", "gray": "#8C9198", "green": "#5FD38D", "red": "#EF5B5B",
}


class MascotWidget(QWidget):
    clicked = Signal()
    drag_started = Signal()
    menu_requested = Signal(object)

    def __init__(self, parent=None, scale: float = 1.0) -> None:
        super().__init__(parent)
        self.scale = scale
        self.setFixedSize(QSize(round(132 * scale), round(138 * scale)))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mood = "idle"
        self.light = "gray"
        self._targets: list[float] | None = None  # None = sem mão para mostrar
        self._lengths = [0.0] * 5
        self._hand_alpha = 0.0
        self._t0 = time.monotonic()
        self._press = None
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)

    # ------------------------------------------------------------ estado ----
    def set_mood(self, mood: str) -> None:
        self.mood = mood

    def set_light(self, color: str) -> None:
        self.light = color

    def set_hand(self, fingers: dict | None) -> None:
        self._targets = None if fingers is None else [1.0 if fingers.get(name) else 0.0 for name in FINGERS]

    def _tick(self) -> None:
        if not self.isVisible():
            return
        if self._targets is None:
            self._hand_alpha = max(0.0, self._hand_alpha - 0.12)
        else:
            self._hand_alpha = min(1.0, self._hand_alpha + 0.2)
            for i, target in enumerate(self._targets):
                self._lengths[i] += (target - self._lengths[i]) * 0.4
        self.update()

    # ------------------------------------------------------------- mouse ----
    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.globalPosition()
        elif event.button() == Qt.MouseButton.RightButton:
            self.menu_requested.emit(event.globalPosition().toPoint())

    def mouseMoveEvent(self, event) -> None:
        if self._press is not None and (event.globalPosition() - self._press).manhattanLength() > 5:
            self._press = None
            self.drag_started.emit()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._press is not None:
            self._press = None
            self.clicked.emit()

    # ----------------------------------------------------------- desenho ----
    def paintEvent(self, _event) -> None:
        t = time.monotonic() - self._t0
        mood = self.mood
        off = mood == "paused"
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(self.scale, self.scale)
        bob = math.sin(t * (4.0 if mood == "thinking" else 2.0)) * (1.2 if off else 2.6)

        # sombra no chão
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 55))
        squash = 1.0 - bob * 0.02
        p.drawEllipse(QPointF(58, 130), 30 * squash, 5)

        p.translate(0, bob)
        body, dark = (BODY_OFF, BODY_OFF_DARK) if off else (BODY, BODY_DARK)

        if mood == "listening":  # anéis de "estou ouvindo"
            for k in range(2):
                phase = (t * 0.9 + k * 0.5) % 1.0
                ring = QColor(LIGHTS["green"])
                ring.setAlphaF(0.55 * (1 - phase))
                p.setPen(QPen(ring, 2.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(58, 72), 44 + phase * 14, 50 + phase * 14)
            p.setPen(Qt.PenStyle.NoPen)

        # pés
        p.setBrush(dark)
        p.drawEllipse(QPointF(43, 118), 12, 7)
        p.drawEllipse(QPointF(73, 118), 12, 7)

        # orelhas
        for cx, lean in ((34, -1), (82, 1)):
            ear = QPainterPath()
            ear.moveTo(cx - 11, 40)
            ear.quadTo(cx + lean * 6, 6, cx + 11, 38)
            ear.closeSubpath()
            p.setBrush(dark)
            p.drawPath(ear)

        # corpo
        grad = QLinearGradient(0, 24, 0, 118)
        grad.setColorAt(0, body.lighter(112))
        grad.setColorAt(1, body.darker(108))
        p.setBrush(QBrush(grad))
        p.drawRoundedRect(QRectF(16, 26, 84, 92), 36, 36)

        # braço esquerdo
        p.setBrush(body.darker(104))
        p.drawEllipse(QPointF(15, 84 + math.sin(t * 2.0 + 1) * 1.5), 7, 10)

        # rosto
        p.setBrush(FACE)
        p.drawRoundedRect(QRectF(27, 40, 62, 46), 22, 22)

        draw_eyes(p, t, mood)
        draw_mouth(p, t, mood)

        # luz do peito: estado dos gestos
        light = QColor(LIGHTS.get(self.light, LIGHTS["gray"]))
        glow = QColor(light)
        glow.setAlpha(70)
        p.setBrush(glow)
        p.drawEllipse(QPointF(58, 100), 8, 8)
        p.setBrush(light)
        p.drawEllipse(QPointF(58, 100), 4.5, 4.5)

        if mood == "thinking":
            for k in range(3):
                a = t * 3.2 + k * 0.7
                dot = QColor(INK)
                dot.setAlpha(90 + int(110 * (0.5 + 0.5 * math.sin(a))))
                p.setBrush(dot)
                p.drawEllipse(QPointF(100 + k * 9, 18 - math.sin(a) * 3), 3, 3)
        elif mood == "asking":
            p.setBrush(QColor(LIGHTS["orange"]))
            p.drawEllipse(QPointF(108, 20), 12, 12)
            p.setPen(QPen(QColor("white"), 1))
            font = p.font()
            font.setBold(True)
            font.setPixelSize(17)
            p.setFont(font)
            p.drawText(QRectF(96, 8, 24, 24), Qt.AlignmentFlag.AlignCenter, "?")
            p.setPen(Qt.PenStyle.NoPen)
        elif off:
            font = p.font()
            font.setBold(True)
            for k, size in enumerate((11, 14, 18)):
                font.setPixelSize(size)
                p.setFont(font)
                ink = QColor(INK)
                ink.setAlpha(110 + 50 * k)
                p.setPen(ink)
                p.drawText(QPointF(94 + k * 9, 30 - k * 9 + math.sin(t * 1.5 + k) * 1.5), "z")
            p.setPen(Qt.PenStyle.NoPen)

        self._draw_hand(p, t, body)
        p.end()

    def _draw_hand(self, p: QPainter, t: float, body: QColor) -> None:
        if self._hand_alpha <= 0.01:  # sem mão detectada: bracinho direito em repouso
            p.setBrush(body.darker(104))
            p.drawEllipse(QPointF(101, 84 + math.sin(t * 2.0) * 1.5), 7, 10)
            return
        p.save()
        p.setOpacity(self._hand_alpha)
        p.translate(112, 78 + math.sin(t * 2.4) * 1.5)
        outline = QPen(BODY_DARK, 1.6)
        p.setPen(outline)
        p.setBrush(FACE)
        # quatro dedos para cima
        for i, x in enumerate((-9.0, -3.0, 3.0, 9.0), start=1):
            reach = 5.0 + self._lengths[i] * (17.0 if i in (2, 3) else 14.0)
            p.drawRoundedRect(QRectF(x - 2.6, -6 - reach, 5.2, reach + 4), 2.6, 2.6)
        # polegar para o lado
        p.save()
        p.rotate(-62)
        reach = 4.0 + self._lengths[0] * 12.0
        p.drawRoundedRect(QRectF(-3.0, -8 - reach, 6.0, reach + 4), 3.0, 3.0)
        p.restore()
        # palma por cima da base dos dedos
        p.drawRoundedRect(QRectF(-13, -9, 26, 22), 9, 9)
        p.restore()


def draw_eyes(p: QPainter, t: float, mood: str) -> None:
    ink = QPen(INK, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    for cx in (45, 71):
        if mood == "oops":  # olhos fechados com força, como quem fez besteira
            p.setPen(ink)
            p.setBrush(Qt.BrushStyle.NoBrush)
            tip = 5 if cx < 58 else -5  # ">" no olho esquerdo, "<" no direito
            p.drawLine(QPointF(cx - tip, 57.5), QPointF(cx + tip, 62))
            p.drawLine(QPointF(cx + tip, 62), QPointF(cx - tip, 66.5))
            p.setPen(Qt.PenStyle.NoPen)
            continue
        if mood == "paused":
            p.setPen(ink)
            p.drawLine(QPointF(cx - 5, 62), QPointF(cx + 5, 62))
            p.setPen(Qt.PenStyle.NoPen)
            continue
        if mood == "happy":
            arc = QPainterPath()
            arc.moveTo(cx - 6, 64)
            arc.quadTo(cx, 54, cx + 6, 64)
            p.setPen(ink)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(arc)
            p.setPen(Qt.PenStyle.NoPen)
            continue
        blink = 1.0
        cycle = (t + 0.3) % 4.2
        if cycle < 0.16:
            blink = abs(cycle - 0.08) / 0.08
        dx, dy, r = 0.0, 0.0, 6.2
        if mood == "thinking":
            dx, dy = 2.0 * math.cos(t * 1.6), -2.5
        elif mood == "listening":
            r = 7.0
        elif mood == "asking":
            dy = -1.0
        p.setBrush(INK)
        p.drawEllipse(QPointF(cx + dx, 62 + dy), r, max(0.8, r * blink))
        if blink > 0.5:
            p.setBrush(QColor("white"))
            p.drawEllipse(QPointF(cx + dx + 2, 59.5 + dy), 2, 2)
    p.setBrush(CHEEK)
    p.drawEllipse(QPointF(36, 72), 5, 3.2)
    p.drawEllipse(QPointF(80, 72), 5, 3.2)

def draw_mouth(p: QPainter, t: float, mood: str) -> None:
    if mood == "oops":  # boca torta
        p.setPen(QPen(INK, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        mouth = QPainterPath()
        mouth.moveTo(51, 77)
        mouth.cubicTo(54, 73, 57, 79, 60, 75)
        mouth.quadTo(62.5, 73, 65, 76)
        p.drawPath(mouth)
        p.setPen(Qt.PenStyle.NoPen)
        return
    if mood == "talking":
        p.setBrush(INK)
        p.drawEllipse(QPointF(58, 75), 4.5, 1.5 + 3.2 * abs(math.sin(t * 9)))
        return
    if mood in ("listening", "asking"):
        p.setBrush(INK)
        p.drawEllipse(QPointF(58, 75), 2.6, 2.6)
        return
    pen = QPen(INK, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    mouth = QPainterPath()
    if mood == "paused":
        mouth.moveTo(54, 76)
        mouth.lineTo(62, 76)
    else:
        depth = 6 if mood == "happy" else 4
        mouth.moveTo(52, 73)
        mouth.quadTo(58, 73 + depth * 1.6, 64, 73)
    p.drawPath(mouth)
    p.setPen(Qt.PenStyle.NoPen)


def face_pixmap(mood: str, size: int) -> QPixmap:
    """Só a cabeça do mascote, para os avisos do painel: o rosto diz o tom do aviso."""
    screen = QGuiApplication.primaryScreen()
    ratio = max(2.0, screen.devicePixelRatio() if screen else 1.0)
    result = QPixmap(round(size * ratio), round(size * ratio))
    result.fill(Qt.GlobalColor.transparent)
    p = QPainter(result)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size * ratio / 92, size * ratio / 92)
    p.translate(-12, -6)
    p.setPen(Qt.PenStyle.NoPen)
    for cx, lean in ((34, -1), (82, 1)):
        ear = QPainterPath()
        ear.moveTo(cx - 11, 40)
        ear.quadTo(cx + lean * 6, 6, cx + 11, 38)
        ear.closeSubpath()
        p.setBrush(BODY_DARK)
        p.drawPath(ear)
    grad = QLinearGradient(0, 24, 0, 98)
    grad.setColorAt(0, BODY.lighter(112))
    grad.setColorAt(1, BODY.darker(104))
    p.setBrush(QBrush(grad))
    p.drawRoundedRect(QRectF(16, 26, 84, 70), 33, 33)
    p.setBrush(FACE)
    p.drawRoundedRect(QRectF(27, 40, 62, 46), 22, 22)
    draw_eyes(p, 0.0, mood)
    draw_mouth(p, 0.0, mood)
    p.end()
    result.setDevicePixelRatio(ratio)
    return result
