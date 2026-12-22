"""O mascote: um bichinho original, desenhado em código, que imita a mão do usuário.

Humores: idle, thinking, talking, listening, asking, paused, happy, oops (algo deu errado).
A aparência (modelo, cor do corpo, olhos e acessório) vem de ``look.Look``; ``draw_body`` desenha cada modelo.
"""

from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
                           QRegion)
from PySide6.QtWidgets import QWidget

from . import look as look_module
from .look import Look

FINGERS = ("thumb", "index", "middle", "ring", "pinky")

BODY_OFF = QColor("#9A9FA6")
BODY_OFF_DARK = QColor("#70757C")
FACE = QColor(look_module.FACE)
INK = QColor("#2B2118")
CHEEK = QColor(240, 140, 130, 110)
ACCESSORY_INK = QColor("#2E3640")  # acessórios: ardósia escura, que lê bem sobre qualquer cor de corpo
LIGHTS = {
    "cyan": "#35D6E6", "yellow": "#F5D547", "magenta": "#E667D8", "orange": "#F59E42",
    "purple": "#A78BFA", "gray": "#8C9198", "green": "#5FD38D", "red": "#EF5B5B",
}

_current = Look()


def set_look(look: Look) -> None:
    """A aparência usada por quem desenha o mascote sem um widget (rostos dos avisos, ícone)."""
    global _current
    _current = look


def current_look() -> Look:
    return _current


def body_colors(look: Look) -> tuple[QColor, QColor]:
    body, dark = look.body_hex()
    return QColor(body), QColor(dark)


BEAK = QColor("#F4B23E")  # bico e pés: amarelo-alaranjado, igual em todas as cores de corpo
BEAK_DARK = QColor("#D48A1C")
FEET = QColor("#EBA233")
BEAK_OFF = QColor("#C9C3B8")
BEAK_OFF_DARK = QColor("#A39D92")


def body_path() -> QPainterPath:
    """O corpo em ovo: cabeça e corpo numa peça só, mais largo embaixo, como um pinguim de pelúcia."""
    path = QPainterPath()
    path.moveTo(58, 22)
    path.cubicTo(86, 22, 101, 50, 101, 80)
    path.cubicTo(101, 106, 84, 119, 58, 119)
    path.cubicTo(32, 119, 15, 106, 15, 80)
    path.cubicTo(15, 50, 30, 22, 58, 22)
    return path


def mask_path() -> QPainterPath:
    """A frente creme: duas bochechas em volta dos olhos que descem e viram a barriga."""
    path = QPainterPath()
    path.moveTo(58, 41)
    path.cubicTo(53, 34, 41, 32, 34, 37)
    path.cubicTo(25, 44, 24, 60, 29, 70)
    path.cubicTo(25, 82, 25, 99, 32, 107)
    path.cubicTo(41, 115, 75, 115, 84, 107)
    path.cubicTo(91, 99, 91, 82, 87, 70)
    path.cubicTo(92, 60, 91, 44, 82, 37)
    path.cubicTo(75, 32, 63, 34, 58, 41)
    return path


# Os desenhos de um lado só são feitos para a esquerda da tela e espelhados: side 1 é a esquerda da
# tela e RIGHT (-1), a direita, onde a mão aparece.
RIGHT = -1


def _mirror(side: int):
    return lambda v: 58 - side * (58 - v)  # side 1 deixa como está; -1 espelha para a direita da tela


# A orelha esquerda: ponto de partida e quatro curvas (pontos de controle e ponto final).
EAR_SHAPES = {
    # longa: desce rente ao corpo até perto dos pés
    "longa": ((45, 25), ((27, 22, 7, 40, 3, 70), (0, 96, 3, 115, 11, 117),
                         (19, 119, 21, 104, 21, 86), (21, 62, 29, 42, 48, 31))),
    # curta: uma abinha caída que vai só até a altura das bochechas
    "curta": ((46, 25), ((33, 21, 19, 29, 14, 42), (10, 52, 12, 61, 18, 60),
                         (23, 59, 25, 50, 30, 42), (35, 35, 42, 31, 49, 30))),
}


def ear_path(side: int, shape: str = "longa") -> QPainterPath:
    """Uma orelha caída, que nasce no alto da cabeça e desce pelo lado (side 1 esquerda, -1 direita)."""
    x = _mirror(side)
    (sx, sy), curves = EAR_SHAPES[shape]
    path = QPainterPath()
    path.moveTo(x(sx), sy)
    for c1x, c1y, c2x, c2y, ex, ey in curves:
        path.cubicTo(x(c1x), c1y, x(c2x), c2y, x(ex), ey)
    path.closeSubpath()
    return path


def draw_ears(p: QPainter, t: float, dark: QColor, shape: str = "longa") -> None:
    """As orelhas caídas balançam de leve, cada uma num ritmo, presas no alto da cabeça."""
    for side, phase in ((-1, 0.0), (1, 1.3)):
        pivot = QPointF(_mirror(side)(44), 28)
        p.save()
        p.translate(pivot)
        p.rotate(side * math.sin(t * 2.0 + phase) * 2.5)
        p.translate(-pivot)
        p.setBrush(dark)
        p.drawPath(ear_path(side, shape))
        p.restore()


def arm_path(side: int) -> QPainterPath:
    """Um bracinho curto, caído sobre a barriga, com a ponta arredondada."""
    x = _mirror(side)
    path = QPainterPath()
    path.moveTo(x(30), 77)
    path.cubicTo(x(25), 80, x(23), 90, x(25), 98)
    path.cubicTo(x(26.5), 103, x(32.5), 102, x(33.5), 96)
    path.cubicTo(x(35), 89, x(35), 81, x(30), 77)
    path.closeSubpath()
    return path


def draw_arms(p: QPainter, t: float, body: QColor, dark: QColor, right: bool = True) -> None:
    """Os bracinhos, na cor do corpo e com contorno, por cima da barriga creme. Balançam de leve;
    o direito dá lugar à mão quando ela aparece."""
    for side, phase in ((-1, 0.5), (1, 1.9)):
        if side == RIGHT and not right:
            continue
        x = _mirror(side)
        pivot = QPointF(x(30), 79)
        p.save()
        p.translate(pivot)
        p.rotate(side * math.sin(t * 2.0 + phase) * 4.0)
        p.translate(-pivot)
        grad = QLinearGradient(0, 77, 0, 103)
        grad.setColorAt(0, body.lighter(104))
        grad.setColorAt(1, body.darker(106))
        p.setPen(QPen(dark, 1.2))
        p.setBrush(QBrush(grad))
        p.drawPath(arm_path(side))
        p.restore()
    p.setPen(Qt.PenStyle.NoPen)


def _lock(p: QPainter, base: QPointF, angle: float, length: float, width: float) -> None:
    """Uma mecha de cabelo, larga na base e de ponta redonda, inclinada ``angle`` graus."""
    p.save()
    p.translate(base)
    p.rotate(angle)
    lock = QPainterPath()
    lock.moveTo(-width, 0)
    lock.cubicTo(-width, -length * 0.5, -width * 0.3, -length * 0.92, 0, -length)
    lock.cubicTo(width * 0.3, -length * 0.92, width, -length * 0.5, width, 0)
    lock.closeSubpath()
    p.drawPath(lock)
    p.restore()


def draw_hair_back(p: QPainter, t: float, accessory: str) -> None:
    """As mechas do alto da cabeça, que ficam atrás dela: arrepiadas, mas de ponta redonda. O boné cobre."""
    if accessory == "bone":
        return
    sway = math.sin(t * 2.0) * 1.5
    p.setBrush(ACCESSORY_INK)
    # (inclinação em graus, comprimento): um leque, das laterais para o alto
    for angle, length in ((-66, 17), (-44, 20), (-22, 22), (0, 23), (20, 22), (42, 20), (64, 16)):
        base = QPointF(58 + math.sin(math.radians(angle)) * 13, 31 - math.cos(math.radians(angle)) * 3)
        _lock(p, base, angle + sway, length, 5.0)


def draw_hair_front(p: QPainter, t: float) -> None:
    """O topo do cabelo, com a franja em mechas de ponta redonda caindo sobre a testa."""
    sway = math.sin(t * 2.0) * 0.6
    hair = QPainterPath()
    hair.moveTo(33, 33)
    hair.cubicTo(35, 17, 81, 17, 83, 33)
    # a franja, da direita para a esquerda: (ponta x, ponta y, vão x, vão y)
    previous = QPointF(83, 33)
    for tip_x, tip_y, gap_x, gap_y in ((78, 38, 74, 33), (69, 40, 65, 34), (60, 39, 56, 34),
                                       (51, 40, 46, 33), (42, 38, 38, 33), (34, 36, 33, 33)):
        tip = QPointF(tip_x + sway, tip_y)
        hair.cubicTo(previous.x(), previous.y() + 3, tip.x() + 1.1, tip.y() - 0.6, tip.x(), tip.y())
        hair.cubicTo(tip.x() - 1.1, tip.y() - 0.6, gap_x + 0.5, gap_y + 2, gap_x, gap_y)
        previous = QPointF(gap_x, gap_y)
    hair.closeSubpath()
    p.setBrush(ACCESSORY_INK)
    p.drawPath(hair)


def draw_feet(p: QPainter, off: bool = False) -> None:
    p.setBrush(BEAK_OFF_DARK if off else FEET)
    p.drawEllipse(QPointF(42, 119), 12, 6.5)
    p.drawEllipse(QPointF(74, 119), 12, 6.5)


def draw_face(p: QPainter, look: Look, off: bool = False) -> None:
    """A frente creme (rosto e barriga), com contorno se o corpo não der contraste."""
    edge = "" if off else look.face_edge()
    if edge:
        p.setPen(QPen(QColor(edge), 1.6))
    p.setBrush(FACE)
    p.drawPath(mask_path())
    p.setPen(Qt.PenStyle.NoPen)


# ---------------------------------------------------------------- modelos ----
# O Piu é o modelo padrão. Os outros são os desenhos das versões anteriores, que o usuário pode
# escolher em Ajustes > Aparência > Modelo. Todos usam os mesmos olhos, acessórios e luz do peito.
FLAME = (QColor("#FFD35A"), QColor("#F5923A"), QColor("#E8642E"))  # a cauda de chama: ponta, meio e base
FLAME_OFF = (QColor("#D8D3CB"), QColor("#B9B3A9"), QColor("#9E988E"))
SMILE_DESIGNS = ("pelucia", "original")  # os de boquinha; os outros têm bico


def _fill_body(p: QPainter, body: QColor, path: QPainterPath, top: float, bottom: float) -> None:
    grad = QLinearGradient(0, top, 0, bottom)
    grad.setColorAt(0, body.lighter(112))
    grad.setColorAt(1, body.darker(108))
    p.setBrush(QBrush(grad))
    p.drawPath(path)


def draw_plate(p: QPainter, look: Look, off: bool = False) -> None:
    """A placa creme do rosto dos modelos Original e Pelúcia, com contorno se o corpo não der contraste."""
    edge = "" if off else look.face_edge()
    if edge:
        p.setPen(QPen(QColor(edge), 1.6))
    p.setBrush(FACE)
    p.drawRoundedRect(QRectF(27, 40, 62, 46), 22, 22)
    p.setPen(Qt.PenStyle.NoPen)


def draw_dark_feet(p: QPainter, dark: QColor) -> None:
    p.setBrush(dark)
    p.drawEllipse(QPointF(43, 118), 12, 7)
    p.drawEllipse(QPointF(73, 118), 12, 7)


# (base x, meia largura, ponta x, ponta y) de cada ponta do topete espetado
SPIKES = {
    "topete": ((49, 5.0, 40, 13), (55, 5.5, 52, 5), (61, 5.5, 66, 6), (67, 5.0, 76, 15)),
    "crista": ((51, 4.0, 46, 11), (56, 4.5, 55, 3), (61, 4.5, 64, 5), (65, 4.0, 72, 13)),  # um moicano
}


def draw_spikes(p: QPainter, t: float, kind: str = "topete") -> None:
    """O topete de pontas escuras e espetadas que saem do alto da cabeça e balançam junto."""
    sway = math.sin(t * 2.0) * 1.2
    p.setBrush(ACCESSORY_INK)
    for base_x, half, tip_x, tip_y in SPIKES[kind]:
        tip = QPointF(tip_x + sway, tip_y)
        spike = QPainterPath()
        spike.moveTo(base_x - half, 28)
        spike.quadTo((base_x - half + tip.x()) / 2 - 1, (28 + tip_y) / 2, tip.x(), tip.y())
        spike.quadTo((base_x + half + tip.x()) / 2 + 1, (28 + tip_y) / 2 + 1, base_x + half, 28)
        spike.closeSubpath()
        p.drawPath(spike)


def draw_curl(p: QPainter, t: float, dark: QColor) -> None:
    """Um cachinho só, no alto da cabeça, que balança junto."""
    sway = math.sin(t * 2.0) * 1.2
    curl = QPainterPath()
    curl.moveTo(56, 25)
    curl.cubicTo(53 + sway, 15, 60 + sway, 8, 66 + sway, 11)
    curl.cubicTo(70 + sway, 14, 67 + sway, 19, 63 + sway, 17)
    p.save()
    p.setPen(QPen(dark, 4.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(curl)
    p.restore()


def flipper_path(side: int) -> QPainterPath:
    """Uma nadadeira curtinha, que sai do lado do corpo."""
    x = _mirror(side)
    path = QPainterPath()
    path.moveTo(x(22), 70)
    path.cubicTo(x(11), 74, x(4), 90, x(7), 99)
    path.cubicTo(x(10), 105, x(18), 99, x(23), 88)
    path.closeSubpath()
    return path


def draw_flippers(p: QPainter, t: float, dark: QColor, right: bool = True) -> None:
    """As nadadeiras do pinguim abanam de leve; a direita dá lugar à mão quando ela aparece."""
    for side, phase in ((-1, 0.0), (1, 1.4)):
        if side == RIGHT and not right:
            continue
        pivot = QPointF(_mirror(side)(22), 72)
        p.save()
        p.translate(pivot)
        p.rotate(side * math.sin(t * 2.2 + phase) * 5.0)
        p.translate(-pivot)
        p.setBrush(dark)
        p.drawPath(flipper_path(side))
        p.restore()


def wing_path(side: int) -> QPainterPath:
    """Uma asinha dobrada junto ao corpo, com três pontas de pena embaixo."""
    x = _mirror(side)
    path = QPainterPath()
    path.moveTo(x(23), 52)
    path.cubicTo(x(12), 55, x(4), 68, x(3), 84)
    path.quadTo(x(2), 94, x(5), 101)  # primeira pena, a de fora
    path.quadTo(x(8), 96, x(10), 94)
    path.quadTo(x(11), 101, x(14), 105)  # segunda pena
    path.quadTo(x(16), 99, x(18), 96)
    path.quadTo(x(20), 101, x(23), 102)  # terceira pena, a de dentro
    path.cubicTo(x(26), 90, x(27), 64, x(23), 52)
    path.closeSubpath()
    return path


def draw_wings(p: QPainter, t: float, dark: QColor, right: bool = True) -> None:
    """As asinhas abanam de leve, cada uma num ritmo, com dois traços de pena."""
    for side, phase in ((-1, 0.0), (1, 1.4)):
        if side == RIGHT and not right:
            continue
        x = _mirror(side)
        pivot = QPointF(x(22), 56)
        p.save()
        p.translate(pivot)
        p.rotate(side * math.sin(t * 2.2 + phase) * 4.0)
        p.translate(-pivot)
        p.setBrush(dark)
        p.drawPath(wing_path(side))
        p.setPen(QPen(dark.darker(118), 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for top, bottom in (((14, 70), (9, 92)), ((20, 66), (16, 94))):
            feather = QPainterPath()
            feather.moveTo(x(top[0]), top[1])
            feather.quadTo(x((top[0] + bottom[0]) / 2 - 1), (top[1] + bottom[1]) / 2, x(bottom[0]), bottom[1])
            p.drawPath(feather)
        p.setPen(Qt.PenStyle.NoPen)
        p.restore()


def draw_plumes(p: QPainter, t: float, dark: QColor) -> None:
    """Duas penas longas que sobem do alto da cabeça e caem para os lados nas pontas."""
    for side, phase in ((-1, 0.0), (1, 1.1)):
        x = _mirror(side)
        sway = math.sin(t * 2.0 + phase) * 1.4
        plume = QPainterPath()
        plume.moveTo(x(43), 29)
        plume.cubicTo(x(39), 15, x(31), 7 + sway, x(22), 11 + sway)  # borda de fora, até a ponta
        plume.quadTo(x(17), 14 + sway, x(15), 20 + sway)  # a ponta, caída
        plume.cubicTo(x(21), 15 + sway, x(29), 12 + sway, x(36), 16)  # borda de dentro, de volta
        plume.cubicTo(x(42), 19, x(46), 23, x(50), 28)
        plume.closeSubpath()
        p.setBrush(dark)
        p.drawPath(plume)


def draw_tail(p: QPainter, t: float, off: bool = False) -> None:
    """A cauda de chama, atrás do corpo, embaixo à direita, que tremula."""
    tip, middle, base = FLAME_OFF if off else FLAME
    for k, (angle, reach, width) in enumerate(((-28, 24, 7.0), (-8, 28, 8.0), (14, 21, 6.5))):
        flicker = math.sin(t * 6.0 + k * 1.7) * 2.0
        p.save()
        p.translate(88, 108)
        p.rotate(angle + flicker)
        grad = QLinearGradient(0, 0, reach + 4, 0)
        grad.setColorAt(0, base)
        grad.setColorAt(0.55, middle)
        grad.setColorAt(1, tip)
        p.setBrush(QBrush(grad))
        tongue = QPainterPath()
        tongue.moveTo(0, -width)
        tongue.cubicTo(reach * 0.5, -width * 1.1, reach * 0.8, -width * 0.4, reach + 4, -width * 0.9)
        tongue.cubicTo(reach * 0.8, width * 0.2, reach * 0.5, width, 0, width)
        tongue.closeSubpath()
        p.drawPath(tongue)
        p.restore()


def pear_path() -> QPainterPath:
    """O corpo em pera da Pelúcia: cabeça redonda em cima, mais largo embaixo."""
    path = QPainterPath()
    path.moveTo(58, 23)
    path.cubicTo(84, 23, 95, 40, 95, 60)
    path.cubicTo(95, 80, 104, 100, 99, 112)
    path.cubicTo(94, 121, 22, 121, 17, 112)
    path.cubicTo(12, 100, 21, 80, 21, 60)
    path.cubicTo(21, 40, 32, 23, 58, 23)
    return path


def draw_floppy_ears(p: QPainter, t: float, dark: QColor) -> None:
    """As orelhinhas caídas da Pelúcia, que saem de trás da cabeça e fazem as vezes de braços."""
    for side, phase in ((-1, 0.0), (1, 1.3)):
        x = _mirror(side)
        ear = QPainterPath()
        ear.moveTo(x(34), 33)
        ear.cubicTo(x(17), 30, x(5), 50, x(6), 70)
        ear.cubicTo(x(6.5), 80, x(15), 83, x(19), 75)
        ear.cubicTo(x(23), 64, x(25), 50, x(36), 42)
        ear.closeSubpath()
        p.save()
        p.translate(x(32), 36)
        p.rotate(side * math.sin(t * 2.0 + phase) * 3.0)
        p.translate(-x(32), -36)
        p.setBrush(dark)
        p.drawPath(ear)
        p.restore()


def draw_leaves(p: QPainter, t: float) -> None:
    """O topete da Pelúcia: três mechas que saem do alto da cabeça e balançam junto."""
    sway = math.sin(t * 2.0) * 1.6
    p.setBrush(ACCESSORY_INK)
    for base_x, tip_x, tip_y, width in ((53, 44 + sway, 9, 5.0), (58, 59 + sway, 4, 6.0), (63, 71 + sway, 10, 5.0)):
        leaf = QPainterPath()
        leaf.moveTo(base_x - width, 28)
        leaf.quadTo(base_x - width * 0.4, (28 + tip_y) / 2, tip_x, tip_y)
        leaf.quadTo(base_x + width * 0.9, (28 + tip_y) / 2 + 2, base_x + width, 28)
        leaf.closeSubpath()
        p.drawPath(leaf)


def draw_belly(p: QPainter, body: QColor) -> None:
    """A barriga mais clara da Pelúcia, onde fica a luz do peito."""
    belly = QColor(body)
    face = QColor(FACE)
    belly.setRgbF(belly.redF() * 0.45 + face.redF() * 0.55, belly.greenF() * 0.45 + face.greenF() * 0.55,
                  belly.blueF() * 0.45 + face.blueF() * 0.55)
    p.setBrush(belly)
    p.drawEllipse(QPointF(58, 104), 25, 13.5)


def draw_pointy_ears(p: QPainter, dark: QColor) -> None:
    """As orelhas pontudas do Original."""
    for cx, lean in ((34, -1), (82, 1)):
        ear = QPainterPath()
        ear.moveTo(cx - 11, 40)
        ear.quadTo(cx + lean * 6, 6, cx + 11, 38)
        ear.closeSubpath()
        p.setBrush(dark)
        p.drawPath(ear)


def draw_body(p: QPainter, t: float, look: Look, body: QColor, dark: QColor, off: bool = False,
              right: bool = True, arms: bool = True) -> None:
    """Tudo o que muda de um modelo para outro: pés, corpo, orelhas, cabelo, braços e a frente creme.

    ``right`` falso esconde o braço direito, que dá lugar à mão; ``arms`` falso esconde os dois, como
    no rosto dos avisos, que só mostra a cabeça.
    """
    design = look.design
    capped = look.accessory == "bone"  # o boné cobre o que sai do alto da cabeça
    if design == "original":
        draw_dark_feet(p, dark)
        draw_pointy_ears(p, dark)
        grad = QLinearGradient(0, 24, 0, 118)
        grad.setColorAt(0, body.lighter(112))
        grad.setColorAt(1, body.darker(108))
        p.setBrush(QBrush(grad))
        p.drawRoundedRect(QRectF(16, 26, 84, 92), 36, 36)
        if arms:
            p.setBrush(body.darker(104))
            p.drawEllipse(QPointF(15, 84 + math.sin(t * 2.0 + 1) * 1.5), 7, 10)
            if right:
                p.drawEllipse(QPointF(101, 84 + math.sin(t * 2.0) * 1.5), 7, 10)
        draw_plate(p, look, off)
        return
    if design == "pelucia":
        draw_dark_feet(p, dark)
        if not capped:
            draw_leaves(p, t)
        draw_floppy_ears(p, t, dark)
        _fill_body(p, body, pear_path(), 23, 118)
        draw_belly(p, body)
        draw_plate(p, look, off)
        return
    if design == "asas":
        if arms:
            draw_tail(p, t, off)
        draw_feet(p, off)
        draw_plumes(p, t, dark)
        if not capped:
            draw_spikes(p, t, "crista")
    else:
        draw_feet(p, off)
        if design == "piu":
            draw_hair_back(p, t, look.accessory)
        elif design in ("orelhudo", "orelhinha") and not capped:
            draw_spikes(p, t, "topete")
        elif design in ("cacho", "pinguim") and not capped:
            draw_curl(p, t, dark)
        if design == "pinguim" and arms:
            draw_flippers(p, t, dark, right)
    _fill_body(p, body, body_path(), 22, 119)
    if design == "asas" and arms:
        draw_wings(p, t, dark, right)
    if design in ("piu", "orelhudo", "cacho"):
        draw_ears(p, t, dark, "longa")
    elif design == "orelhinha":
        draw_ears(p, t, dark, "curta")
    draw_face(p, look, off)
    if design in ("piu", "cacho") and arms:
        draw_arms(p, t, body, dark, right)
    if design == "piu":
        draw_hair_front(p, t)


class MascotWidget(QWidget):
    clicked = Signal()
    drag_started = Signal()
    menu_requested = Signal(object)

    def __init__(self, parent=None, scale: float = 1.0, look: Look | None = None) -> None:
        super().__init__(parent)
        self.scale = scale
        self.look = look or _current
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

    def set_look(self, look: Look) -> None:
        self.look = look
        self.update()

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
        body, dark = (BODY_OFF, BODY_OFF_DARK) if off else body_colors(self.look)

        if mood == "listening":  # anéis de "estou ouvindo"
            for k in range(2):
                phase = (t * 0.9 + k * 0.5) % 1.0
                ring = QColor(LIGHTS["green"])
                ring.setAlphaF(0.55 * (1 - phase))
                p.setPen(QPen(ring, 2.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(58, 72), 44 + phase * 14, 50 + phase * 14)
            p.setPen(Qt.PenStyle.NoPen)

        # o corpo do modelo escolhido; o braço direito dá lugar à mão quando ela aparece
        draw_body(p, t, self.look, body, dark, off, right=self._hand_alpha < 0.5)
        draw_eyes(p, t, mood, self.look.eyes)
        draw_mouth(p, t, mood, off, self.look.design)
        draw_accessory(p, self.look.accessory)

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

        self._draw_hand(p, t, body, dark)
        p.end()

    def _draw_hand(self, p: QPainter, t: float, body: QColor, dark: QColor) -> None:
        if self._hand_alpha <= 0.01:  # sem mão detectada: só as orelhas, como asas em repouso
            return
        p.save()
        p.setOpacity(self._hand_alpha)
        p.translate(112, 78 + math.sin(t * 2.4) * 1.5)
        outline = QPen(dark, 1.6)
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


# Olhos abertos de cada estilo: raio na horizontal e na vertical, deslocamento vertical e brilhos
# (dx, dy, raio) em relação ao centro do olho.
EYE_SHAPES = {
    "redondos": (6.2, 6.2, 0.0, ((2.0, -2.5, 2.0),)),
    "grandes": (7.4, 8.0, 0.0, ((2.4, -3.2, 2.6), (-2.3, 3.0, 1.1))),
    "ovais": (4.4, 7.4, 0.0, ((1.4, -3.4, 1.6),)),
    "pontinhos": (3.4, 3.4, 1.0, ()),
}


def draw_eyes(p: QPainter, t: float, mood: str, style: str = "redondos") -> None:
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
        rx, ry, lift, shines = EYE_SHAPES.get(style, EYE_SHAPES["redondos"])
        dx, dy, grow = 0.0, lift, 1.0
        if mood == "thinking":
            dx, dy = 2.0 * math.cos(t * 1.6), lift - 2.5
        elif mood == "listening":
            grow = 1.13  # olhos mais abertos: está prestando atenção
        elif mood == "asking":
            dy = lift - 1.0
        rx, ry = rx * grow, ry * grow
        p.setBrush(INK)
        p.drawEllipse(QPointF(cx + dx, 62 + dy), rx, max(0.8, ry * blink))
        if blink > 0.5:
            p.setBrush(QColor("white"))
            for sx, sy, sr in shines:
                p.drawEllipse(QPointF(cx + dx + sx, 62 + dy + sy), sr, sr)
    p.setBrush(CHEEK)
    p.drawEllipse(QPointF(36, 72), 5, 3.2)
    p.drawEllipse(QPointF(80, 72), 5, 3.2)

def draw_smile(p: QPainter, t: float, mood: str) -> None:
    """A boquinha dos modelos Original e Pelúcia."""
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
    p.setPen(QPen(INK, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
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


def draw_mouth(p: QPainter, t: float, mood: str, off: bool = False, design: str = "piu") -> None:
    """O biquinho. Ele abre para falar e ouvir, entorta quando algo dá errado e sorri quando está feliz.
    Os modelos de boquinha (Original e Pelúcia) usam ``draw_smile``."""
    if design in SMILE_DESIGNS:
        draw_smile(p, t, mood)
        return
    color, edge = (BEAK_OFF, BEAK_OFF_DARK) if off else (BEAK, BEAK_DARK)
    opening = 0.0
    if mood == "talking":
        opening = 1.2 + 3.4 * abs(math.sin(t * 9))
    elif mood in ("listening", "asking"):
        opening = 2.4
    p.save()
    if mood == "oops":  # bico torto, de quem fez besteira
        p.translate(58, 72)
        p.rotate(-14)
        p.translate(-58, -72)
    if opening:
        p.setBrush(INK)
        p.drawEllipse(QPointF(58, 73.6 + opening / 2), 4.2, opening / 2 + 0.6)
    lower = QPainterPath()  # a parte de baixo desce quando o bico abre
    lower.moveTo(53.5, 73.2 + opening)
    lower.quadTo(58, 72.2 + opening, 62.5, 73.2 + opening)
    lower.quadTo(61, 77 + opening, 58, 77.4 + opening)
    lower.quadTo(55, 77 + opening, 53.5, 73.2 + opening)
    p.setBrush(edge)
    p.drawPath(lower)
    upper = QPainterPath()
    upper.moveTo(50.5, 70.2)
    upper.quadTo(58, 65.8, 65.5, 70.2)
    upper.quadTo(62, 76, 58, 79.5)
    upper.quadTo(54, 76, 50.5, 70.2)
    p.setBrush(color)
    p.drawPath(upper)
    p.setBrush(QColor(255, 255, 255, 120))  # brilho no bico
    p.drawEllipse(QPointF(55.6, 70.2), 1.8, 1.0)
    p.restore()
    p.setPen(Qt.PenStyle.NoPen)


def draw_accessory(p: QPainter, accessory: str) -> None:
    """Óculos, boné, fone ou gravata-borboleta, por cima do corpo e do rosto."""
    if not accessory:
        return
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    ink = ACCESSORY_INK
    if accessory == "oculos":
        p.setPen(QPen(INK, 2.2))
        p.setBrush(QColor(255, 255, 255, 50))
        for cx in (45, 71):
            p.drawEllipse(QPointF(cx, 62), 9.6, 9.0)
        p.drawLine(QPointF(54.6, 60.5), QPointF(61.4, 60.5))
        p.drawLine(QPointF(35.4, 60), QPointF(28, 58))
        p.drawLine(QPointF(80.6, 60), QPointF(88, 58))
    elif accessory == "bone":
        dome = QPainterPath()
        dome.moveTo(38, 33)
        dome.cubicTo(38, 13, 78, 13, 78, 33)
        dome.closeSubpath()
        p.setBrush(ink)
        p.drawPath(dome)
        p.setBrush(ink.lighter(135))
        p.drawRoundedRect(QRectF(62, 29.5, 30, 5.5), 2.7, 2.7)
        p.setBrush(FACE)
        p.drawEllipse(QPointF(58, 16.2), 2.2, 2.2)
    elif accessory == "fone":
        band = QPainterPath()
        band.moveTo(15, 60)
        band.cubicTo(12, 4, 104, 4, 101, 60)
        p.setPen(QPen(ink, 4.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(band)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ink)
        p.drawRoundedRect(QRectF(7, 54, 13, 24), 6, 6)
        p.drawRoundedRect(QRectF(96, 54, 13, 24), 6, 6)
        p.setBrush(ink.lighter(160))
        p.drawRoundedRect(QRectF(9.5, 58, 5, 16), 2.5, 2.5)
        p.drawRoundedRect(QRectF(101.5, 58, 5, 16), 2.5, 2.5)
    elif accessory == "gravata":
        p.setBrush(ink)
        for side in (-1, 1):
            wing = QPainterPath()
            wing.moveTo(58 + side, 92)
            wing.lineTo(58 + side * 12, 86.5)
            wing.quadTo(58 + side * 14, 92, 58 + side * 12, 97.5)
            wing.closeSubpath()
            p.drawPath(wing)
        p.setBrush(ink.lighter(145))
        p.drawRoundedRect(QRectF(54.5, 89, 7, 6), 2, 2)
    p.restore()


def face_pixmap(mood: str, size: int, look: Look | None = None) -> QPixmap:
    """Só a cabeça do mascote, para os avisos do painel: o rosto diz o tom do aviso."""
    look = look or _current
    body, dark = body_colors(look)
    screen = QGuiApplication.primaryScreen()
    ratio = max(2.0, screen.devicePixelRatio() if screen else 1.0)
    result = QPixmap(round(size * ratio), round(size * ratio))
    result.fill(Qt.GlobalColor.transparent)
    p = QPainter(result)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    span, left, top = 110, 3, 0  # as orelhas e o cabelo saem para os lados: o quadro abre para eles caberem
    p.scale(size * ratio / span, size * ratio / span)
    p.translate(-left, -top)
    p.setPen(Qt.PenStyle.NoPen)
    p.save()
    p.setClipRect(QRectF(-20, -20, 160, 114))  # só a cabeça: corpo e orelhas param logo abaixo do bico
    draw_body(p, 0.0, look, body, dark, arms=False)
    p.restore()
    draw_eyes(p, 0.0, mood, look.eyes)
    draw_mouth(p, 0.0, mood, design=look.design)
    if look.accessory != "gravata":  # a gravata fica no peito, que o rosto dos avisos não mostra
        draw_accessory(p, look.accessory)
    p.end()
    result.setDevicePixelRatio(ratio)
    return result


def icon_pixmap(size: int, look: Look | None = None) -> QPixmap:
    """O mascote inteiro, parado, num quadrado transparente: o ícone da janela e da barra de tarefas."""
    widget = MascotWidget(scale=size / 132, look=look or _current)
    widget._timer.stop()
    widget._t0 = time.monotonic() - 1.2  # um instante com os olhos abertos
    picture = QPixmap(size, size)
    picture.fill(Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    painter.translate(0, -size * 0.03)
    widget.render(painter, QPointF(0, 0).toPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
    painter.end()
    widget.deleteLater()
    return picture
