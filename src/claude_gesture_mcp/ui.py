"""Tema do mascote: cores, folha de estilo com escala e ícones desenhados em código."""

from __future__ import annotations

import re

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPainterPath, QPen, QPixmap

BG = "#1F1E1D"  # painel
SURFACE = "#262624"  # menus e cartões
RAISED = "#30302E"  # compositor, balão do usuário
HOVER = "#3A3936"  # botão sob o mouse, sobre o painel
HOVER_RAISED = "#484642"  # botão sob o mouse, dentro do compositor
PRESSED = "#55524D"
BORDER = "#3D3B37"
TEXT = "#ECE9E2"
MUTED = "#A6A39A"
FAINT = "#77746C"
ACCENT = "#D97757"
ACCENT_HOVER = "#E58B6C"
DANGER = "#D9534F"
DANGER_HOVER = "#E66A66"
OK = "#5FD38D"

_TEMPLATE = f"""
#panel {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 18px; }}
#title {{ color: {TEXT}; font-weight: 600; font-size: 13px; }}
#status {{ color: {FAINT}; font-size: 11px; }}
#note {{ color: {MUTED}; font-size: 11px; }}
#thinking {{ color: {MUTED}; font-size: 12px; }}
#hello {{ color: {TEXT}; font-size: 19px; font-weight: 600; }}
#pagetitle {{ color: {TEXT}; font-size: 15px; font-weight: 600; }}
#hint {{ color: {FAINT}; font-size: 11px; }}
#section {{ color: {FAINT}; font-size: 11px; }}

QToolButton {{ color: {MUTED}; background: transparent; border: none; border-radius: 8px; padding: 5px; }}
QToolButton:hover {{ background: {HOVER}; color: {TEXT}; }}
QToolButton:pressed {{ background: {PRESSED}; }}
QToolButton:disabled {{ color: {FAINT}; }}
QToolButton[active="true"] {{ background: {RAISED}; }}
QToolButton[active="true"]:hover {{ background: {HOVER}; }}
QToolButton::menu-indicator {{ image: none; }}
#plus, #mic {{ border-radius: 15px; }}
#plus {{ border: 1px solid {BORDER}; }}
#plus:hover {{ background: {HOVER_RAISED}; border-color: {FAINT}; }}
#plus[active="true"] {{ background: {HOVER_RAISED}; border-color: {FAINT}; }}
#mic:hover {{ background: {HOVER_RAISED}; }}
#plus:pressed, #mic:pressed {{ background: {PRESSED}; }}
#modelchip {{ color: {MUTED}; border-radius: 9px; padding: 5px 6px 5px 9px; font-size: 12px; }}
#modelchip:hover, #modelchip[active="true"] {{ background: {HOVER_RAISED}; color: {TEXT}; }}
#modelchip[auto="true"] {{ color: {ACCENT_HOVER}; }}
#mic[recording="true"] {{ background: {DANGER}; }}
#mic[recording="true"]:hover {{ background: {DANGER_HOVER}; }}
#send {{ background: {ACCENT}; border-radius: 15px; padding: 6px; }}
#send:hover {{ background: {ACCENT_HOVER}; }}
#send:pressed {{ background: {ACCENT}; }}
#send:disabled {{ background: {BORDER}; }}
#suggest {{ color: {TEXT}; background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 12px;
            padding: 7px 12px; font-size: 12px; text-align: left; }}
#suggest:hover {{ background: {HOVER}; border-color: {FAINT}; }}
#suggest:pressed {{ background: {PRESSED}; }}
#newchat {{ color: {TEXT}; background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 11px;
            padding: 8px 12px; font-size: 12px; font-weight: 600; text-align: left; }}
#newchat:hover {{ background: {HOVER}; border-color: {ACCENT}; }}
#newchat:pressed {{ background: {PRESSED}; }}
#navbtn {{ color: {MUTED}; padding: 4px 10px 4px 5px; font-size: 12px; }}
#navbtn:hover {{ background: {HOVER}; color: {TEXT}; }}
#primary {{ background: {ACCENT}; color: #1B1815; font-weight: 600; padding: 6px 14px; border-radius: 9px;
            font-size: 12px; }}
#primary:hover {{ background: {ACCENT_HOVER}; color: #1B1815; }}
#ghost {{ color: {TEXT}; border: 1px solid {BORDER}; padding: 5px 12px; border-radius: 9px; font-size: 12px; }}
#ghost:hover {{ background: {HOVER}; border-color: {FAINT}; }}
#attach {{ color: {TEXT}; background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 9px;
           padding: 3px 8px; font-size: 11px; }}
#attach:hover {{ border-color: {DANGER}; background: {HOVER}; }}
#tools {{ color: {MUTED}; background: transparent; border: none; font-size: 11px; text-align: left;
          padding: 3px 6px; border-radius: 7px; }}
#tools:hover {{ background: {HOVER}; color: {TEXT}; }}
#toolsbody {{ color: {FAINT}; font-size: 11px; padding-left: 10px; }}

#chatview, #chatbody, #listbody {{ background: transparent; }}
#user {{ background: {RAISED}; border-radius: 14px; }}
#user QLabel {{ color: {TEXT}; }}
#claudetext {{ color: {TEXT}; }}
#composer {{ background: {RAISED}; border: 1px solid {BORDER}; border-radius: 16px; }}
#composer[focused="true"] {{ border-color: {FAINT}; }}
QPlainTextEdit {{ background: transparent; color: {TEXT}; border: none; padding: 0px; font-size: 13px;
                  selection-background-color: {ACCENT}; }}
#approval {{ background: #2B231D; border: 1px solid {ACCENT}; border-radius: 14px; }}
#approval QLabel {{ color: {TEXT}; font-size: 12px; }}

#chatitem {{ background: transparent; border: 1px solid transparent; border-radius: 10px; }}
#chatitem:hover {{ background: {HOVER}; }}
#chatitem[current="true"] {{ background: {RAISED}; border-color: {BORDER}; }}
#chatitem[current="true"]:hover {{ background: {HOVER}; }}
#itemtitle {{ color: {TEXT}; font-size: 12px; }}
#itemdate {{ color: {FAINT}; font-size: 10px; }}
#itemnow {{ color: {ACCENT_HOVER}; font-size: 10px; font-weight: 600; }}
#delete {{ color: {FAINT}; padding: 5px; font-size: 11px; }}
#delete:hover {{ background: {PRESSED}; color: {TEXT}; }}
#delete[armed="true"] {{ background: {DANGER}; color: #FFFFFF; padding: 4px 9px; font-weight: 600; }}
#delete[armed="true"]:hover {{ background: {DANGER_HOVER}; }}

#popover {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 13px; }}
#poprow {{ background: transparent; border-radius: 8px; }}
#poprow:hover, #poprow[current="true"] {{ background: {HOVER}; }}
#poprow[off="true"]:hover {{ background: transparent; }}
#slashrow {{ background: transparent; border-radius: 8px; }}
#slashrow[current="true"] {{ background: {HOVER}; }}
#poptext {{ color: {TEXT}; font-size: 12px; }}
#poptext[off="true"] {{ color: {FAINT}; }}
#popsub {{ color: {MUTED}; font-size: 11px; }}
#popvalue {{ color: {MUTED}; font-size: 12px; }}
#pophead {{ color: {TEXT}; font-size: 12px; font-weight: 600; }}
#poptitle {{ color: {FAINT}; font-size: 11px; }}
#popsep {{ background: {BORDER}; }}
#gmbadge {{ background: {ACCENT}; color: #1B1815; border-radius: 11px; font-size: 12px; font-weight: 700; }}
#gmbadge[off="true"] {{ background: {HOVER}; color: {FAINT}; }}
#gmnote {{ color: {FAINT}; font-size: 11px; }}
#gmnote[current="true"] {{ color: {ACCENT_HOVER}; }}
#poplist, #poplistbody {{ background: transparent; border: none; }}
#popfield {{ background: {RAISED}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 8px;
             padding: 5px 8px; font-size: 12px; selection-background-color: {ACCENT}; }}
#popfield:focus {{ border-color: {FAINT}; }}
#keycap {{ color: {MUTED}; background: {RAISED}; border: 1px solid {BORDER}; border-radius: 4px;
           padding: 1px 5px; font-size: 10px; }}
#seg {{ color: {MUTED}; border: 1px solid {BORDER}; border-radius: 7px; padding: 3px 4px; font-size: 11px; }}
#seg:hover {{ background: {HOVER}; color: {TEXT}; border-color: {FAINT}; }}
#seg[current="true"] {{ background: {ACCENT}; color: #1B1815; border-color: {ACCENT}; font-weight: 600; }}
#tip {{ background: #141413; border: 1px solid {BORDER}; border-radius: 8px; }}
#tiptext {{ color: {TEXT}; font-size: 11px; }}

QTextBrowser {{ background: transparent; color: {TEXT}; border: none; font-size: 12px;
                selection-background-color: {ACCENT}; }}
#balloon {{ background: {BG}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 13px;
            padding: 8px 11px; font-size: 12px; }}
#camera {{ background: #000000; border-radius: 12px; }}
QProgressBar {{ background: {BORDER}; border: none; border-radius: 2px; max-height: 4px; }}
QProgressBar::chunk {{ background: {OK}; border-radius: 2px; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px 0; }}
QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: 4px; min-height: 24px; }}
QScrollBar::handle:vertical:hover {{ background: {FAINT}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QToolTip {{ background: #141413; color: {TEXT}; border: 1px solid {BORDER}; padding: 5px 8px; font-size: 11px; }}
"""

ICONS = ("menu", "plus", "minimize", "close", "sliders", "newchat", "mic", "send", "stop", "mark", "text", "trash",
         "help", "back", "hand", "cursor", "camera", "volume", "pause", "chat", "power", "spark", "check", "plug",
         "refresh", "forward", "down", "file")


def stylesheet(scale: float) -> str:
    """A folha de estilo com todos os tamanhos em px multiplicados pela escala."""
    return re.sub(r"(\d+)px", lambda m: f"{max(1, round(int(m.group(1)) * scale))}px", _TEMPLATE)


def _stroke(p: QPainter, color: QColor, width: float = 1.7) -> None:
    p.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)


def _lines(p: QPainter, *segments) -> None:
    for x1, y1, x2, y2 in segments:
        p.drawLine(QPointF(x1, y1), QPointF(x2, y2))


def _draw(p: QPainter, name: str, c: QColor) -> None:
    _stroke(p, c)
    if name == "menu":
        _lines(p, (5, 7.5, 19, 7.5), (5, 12, 19, 12), (5, 16.5, 19, 16.5))
    elif name == "plus":
        _lines(p, (12, 5.5, 12, 18.5), (5.5, 12, 18.5, 12))
    elif name == "minimize":
        _lines(p, (6.5, 12, 17.5, 12))
    elif name == "close":
        _lines(p, (7, 7, 17, 17), (17, 7, 7, 17))
    elif name == "sliders":
        _lines(p, (4.5, 7, 19.5, 7), (4.5, 12, 19.5, 12), (4.5, 17, 19.5, 17))
        p.setBrush(c)
        for x, y in ((9, 7), (15.5, 12), (8, 17)):
            p.drawEllipse(QPointF(x, y), 2.1, 2.1)
    elif name == "newchat":
        path = QPainterPath()
        path.moveTo(11.5, 5.5)
        path.lineTo(7, 5.5)
        path.quadTo(5, 5.5, 5, 7.5)
        path.lineTo(5, 17)
        path.quadTo(5, 19, 7, 19)
        path.lineTo(16.5, 19)
        path.quadTo(18.5, 19, 18.5, 17)
        path.lineTo(18.5, 12.5)
        p.drawPath(path)
        _lines(p, (11, 13, 19, 5), (11, 13, 10.4, 15.6), (10.4, 15.6, 13, 15))
    elif name == "mic":
        p.drawRoundedRect(QRectF(9, 3.5, 6, 10.5), 3, 3)
        p.drawArc(QRectF(6, 4.5, 12, 12.5), 180 * 16, 180 * 16)
        _lines(p, (12, 17, 12, 20), (9, 20, 15, 20))
    elif name == "send":
        _stroke(p, c, 2.1)
        _lines(p, (12, 18.5, 12, 5.5), (6.5, 11, 12, 5.5), (17.5, 11, 12, 5.5))
    elif name == "stop":
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(7.5, 7.5, 9, 9), 2, 2)
    elif name == "mark":
        _lines(p, (4.5, 9, 4.5, 5), (4.5, 5, 8.5, 5), (15.5, 5, 19.5, 5), (19.5, 5, 19.5, 9),
               (19.5, 15, 19.5, 19), (19.5, 19, 15.5, 19), (8.5, 19, 4.5, 19), (4.5, 19, 4.5, 15),
               (12, 9.5, 12, 14.5), (9.5, 12, 14.5, 12))
    elif name == "text":
        _lines(p, (6, 6.5, 18, 6.5), (12, 6.5, 12, 18), (9.5, 18, 14.5, 18))
    elif name == "file":  # folha com o canto dobrado
        _lines(p, (7, 4.5, 13.5, 4.5), (13.5, 4.5, 17.5, 8.5), (17.5, 8.5, 17.5, 19.5), (17.5, 19.5, 7, 19.5),
               (7, 19.5, 7, 4.5), (13.5, 4.5, 13.5, 8.5), (13.5, 8.5, 17.5, 8.5))
    elif name == "trash":
        _lines(p, (5, 7.5, 19, 7.5), (10, 4.5, 14, 4.5), (7, 7.5, 8, 19), (8, 19, 16, 19), (16, 19, 17, 7.5),
               (10.5, 10.5, 10.5, 16), (13.5, 10.5, 13.5, 16))
    elif name == "help":
        p.drawEllipse(QPointF(12, 12), 7.5, 7.5)
        path = QPainterPath()
        path.moveTo(9.6, 10)
        path.cubicTo(9.6, 6.6, 14.6, 6.8, 14.4, 10)
        path.cubicTo(14.3, 11.8, 12, 11.8, 12, 13.6)
        p.drawPath(path)
        p.setBrush(c)
        p.drawEllipse(QPointF(12, 16.4), 0.6, 0.6)
    elif name == "back":
        _lines(p, (14.5, 6, 8.5, 12), (8.5, 12, 14.5, 18))
    elif name == "hand":
        path = QPainterPath()
        path.moveTo(7.5, 11.5)
        path.lineTo(7.5, 15)
        path.cubicTo(7.5, 20.5, 16.5, 20.5, 16.5, 15)
        path.lineTo(16.5, 11.5)
        p.drawPath(path)
        _lines(p, (7.5, 11.5, 7.5, 7.5), (10.5, 11, 10.5, 4.5), (13.5, 11, 13.5, 4.5), (16.5, 11.5, 16.5, 7))
    elif name == "cursor":
        path = QPainterPath()
        path.moveTo(6.5, 4.5)
        path.lineTo(6.5, 18)
        path.lineTo(10.2, 14.6)
        path.lineTo(12.8, 20)
        path.lineTo(15, 19)
        path.lineTo(12.5, 13.8)
        path.lineTo(17.5, 13.5)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "camera":
        p.drawRoundedRect(QRectF(4, 7.5, 16, 11.5), 2.5, 2.5)
        _lines(p, (9, 7.5, 10.3, 5), (10.3, 5, 13.7, 5), (13.7, 5, 15, 7.5))
        p.drawEllipse(QPointF(12, 13.2), 3.1, 3.1)
    elif name == "volume":
        path = QPainterPath()
        path.moveTo(4.5, 10)
        path.lineTo(8, 10)
        path.lineTo(12, 6)
        path.lineTo(12, 18)
        path.lineTo(8, 14)
        path.lineTo(4.5, 14)
        path.closeSubpath()
        p.drawPath(path)
        p.drawArc(QRectF(10.5, 8, 6, 8), -55 * 16, 110 * 16)
        p.drawArc(QRectF(10, 5, 10, 14), -50 * 16, 100 * 16)
    elif name == "pause":
        _stroke(p, c, 2.4)
        _lines(p, (9, 6.5, 9, 17.5), (15, 6.5, 15, 17.5))
    elif name == "chat":
        path = QPainterPath()
        path.moveTo(7, 5.5)
        path.lineTo(17, 5.5)
        path.quadTo(19.5, 5.5, 19.5, 8)
        path.lineTo(19.5, 13.5)
        path.quadTo(19.5, 16, 17, 16)
        path.lineTo(11, 16)
        path.lineTo(7.5, 19.5)
        path.lineTo(7.5, 16)
        path.lineTo(7, 16)
        path.quadTo(4.5, 16, 4.5, 13.5)
        path.lineTo(4.5, 8)
        path.quadTo(4.5, 5.5, 7, 5.5)
        p.drawPath(path)
    elif name == "power":
        p.drawArc(QRectF(5.5, 6.5, 13, 13), 125 * 16, 290 * 16)
        _lines(p, (12, 4, 12, 11.5))
    elif name == "spark":  # skills: estrela de quatro pontas
        path = QPainterPath()
        path.moveTo(12, 4)
        path.cubicTo(12.6, 9.2, 14.8, 11.4, 20, 12)
        path.cubicTo(14.8, 12.6, 12.6, 14.8, 12, 20)
        path.cubicTo(11.4, 14.8, 9.2, 12.6, 4, 12)
        path.cubicTo(9.2, 11.4, 11.4, 9.2, 12, 4)
        p.drawPath(path)
    elif name == "check":
        _stroke(p, c, 2.0)
        _lines(p, (6, 12.5, 10.3, 16.8), (10.3, 16.8, 18, 7.5))
    elif name == "plug":  # servidores MCP
        _lines(p, (9, 4.5, 9, 9), (15, 4.5, 15, 9), (12, 16.5, 12, 20))
        path = QPainterPath()
        path.moveTo(6.5, 9)
        path.lineTo(17.5, 9)
        path.lineTo(17.5, 11)
        path.cubicTo(17.5, 18.3, 6.5, 18.3, 6.5, 11)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "refresh":
        p.drawArc(QRectF(5.5, 5.5, 13, 13), 40 * 16, 280 * 16)
        _lines(p, (17.6, 4.6, 17.6, 8.6), (17.6, 8.6, 13.6, 8.6))
    elif name == "forward":  # esta linha abre outra lista
        _lines(p, (9.5, 6, 15.5, 12), (15.5, 12, 9.5, 18))
    elif name == "down":  # este botão abre um menu
        _stroke(p, c, 2.0)
        _lines(p, (6.5, 9.5, 12, 15), (12, 15, 17.5, 9.5))


def pixmap(name: str, color: str = MUTED, size: int = 18) -> QPixmap:
    """Ícone de traço desenhado numa grade de 24x24."""
    screen = QGuiApplication.primaryScreen()
    ratio = max(2.0, screen.devicePixelRatio() if screen else 1.0)
    result = QPixmap(int(size * ratio), int(size * ratio))
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size * ratio / 24, size * ratio / 24)
    _draw(painter, name, QColor(color))
    painter.end()
    result.setDevicePixelRatio(ratio)
    return result


def icon(name: str, color: str = MUTED, size: int = 18) -> QIcon:
    return QIcon(pixmap(name, color, size))
