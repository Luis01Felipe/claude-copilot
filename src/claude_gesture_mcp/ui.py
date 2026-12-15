"""Tema do mascote: cores, folha de estilo com escala e ícones desenhados em código."""

from __future__ import annotations

import re

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPainterPath, QPen, QPixmap

BG = "#1F1E1D"  # painel
SURFACE = "#262624"  # área da conversa
RAISED = "#30302E"  # compositor, balão do usuário
BORDER = "#3D3B37"
TEXT = "#ECE9E2"
MUTED = "#A6A39A"
FAINT = "#77746C"
ACCENT = "#D97757"
ACCENT_HOVER = "#E58B6C"
DANGER = "#D9534F"
OK = "#5FD38D"

_TEMPLATE = f"""
#panel {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 18px; }}
#title {{ color: {TEXT}; font-weight: 600; font-size: 13px; }}
#status {{ color: {FAINT}; font-size: 11px; }}
#note {{ color: {MUTED}; font-size: 11px; }}
#thinking {{ color: {MUTED}; font-size: 12px; }}
#hello {{ color: {TEXT}; font-size: 19px; font-weight: 600; }}
#hint {{ color: {FAINT}; font-size: 11px; }}
#section {{ color: {MUTED}; font-size: 11px; font-weight: 600; }}

QToolButton {{ color: {MUTED}; background: transparent; border: none; border-radius: 8px; padding: 5px; }}
QToolButton:hover {{ background: {RAISED}; color: {TEXT}; }}
QToolButton:disabled {{ color: {FAINT}; }}
QToolButton::menu-indicator {{ image: none; }}
#send {{ background: {ACCENT}; border-radius: 15px; padding: 6px; }}
#send:hover {{ background: {ACCENT_HOVER}; }}
#send:disabled {{ background: {BORDER}; }}
#mic[recording="true"] {{ background: {DANGER}; }}
#suggest {{ color: {TEXT}; background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 12px;
            padding: 7px 12px; font-size: 12px; text-align: left; }}
#suggest:hover {{ background: {RAISED}; border-color: {FAINT}; }}
#primary {{ background: {ACCENT}; color: #1B1815; font-weight: 600; padding: 6px 14px; border-radius: 9px;
            font-size: 12px; }}
#primary:hover {{ background: {ACCENT_HOVER}; color: #1B1815; }}
#ghost {{ color: {TEXT}; border: 1px solid {BORDER}; padding: 5px 12px; border-radius: 9px; font-size: 12px; }}
#ghost:hover {{ background: {RAISED}; }}
#attach {{ color: {TEXT}; background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 9px;
           padding: 3px 8px; font-size: 11px; }}
#attach:hover {{ border-color: {DANGER}; }}
#tools {{ color: {MUTED}; background: transparent; border: none; font-size: 11px; text-align: left;
          padding: 3px 6px; border-radius: 7px; }}
#tools:hover {{ background: {SURFACE}; color: {TEXT}; }}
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
#chatitem {{ background: transparent; border-radius: 10px; }}
#chatitem:hover {{ background: {SURFACE}; }}
#chatitem[current="true"] {{ background: {RAISED}; }}
#itemtitle {{ color: {TEXT}; font-size: 12px; }}
#itemdate {{ color: {FAINT}; font-size: 10px; }}
QTextBrowser {{ background: transparent; color: {TEXT}; border: none; font-size: 12px;
                selection-background-color: {ACCENT}; }}
#balloon {{ background: {BG}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 13px;
            padding: 8px 11px; font-size: 12px; }}
#camera {{ background: #000000; border-radius: 12px; }}
#grip {{ background: transparent; }}
QProgressBar {{ background: {BORDER}; border: none; border-radius: 2px; max-height: 4px; }}
QProgressBar::chunk {{ background: {OK}; border-radius: 2px; }}
QMenu {{ background: {SURFACE}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 10px; padding: 5px;
         font-size: 12px; }}
QMenu::item {{ padding: 6px 22px 6px 12px; border-radius: 6px; }}
QMenu::item:selected {{ background: {RAISED}; }}
QMenu::item:disabled {{ color: {FAINT}; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 8px; }}
QMenu::indicator {{ width: 12px; height: 12px; margin-left: 6px; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px 0; }}
QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: 4px; min-height: 24px; }}
QScrollBar::handle:vertical:hover {{ background: {FAINT}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QToolTip {{ background: {SURFACE}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px 6px; font-size: 11px; }}
"""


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
    elif name == "grip":
        _stroke(p, c, 1.4)
        _lines(p, (5, 13, 13, 5), (5, 8.5, 8.5, 5))


def icon(name: str, color: str = MUTED, size: int = 18) -> QIcon:
    """Ícone de traço desenhado numa grade de 24x24."""
    screen = QGuiApplication.primaryScreen()
    ratio = max(2.0, screen.devicePixelRatio() if screen else 1.0)
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size * ratio / 24, size * ratio / 24)
    _draw(painter, name, QColor(color))
    painter.end()
    pixmap.setDevicePixelRatio(ratio)
    return QIcon(pixmap)
