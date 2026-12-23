"""Tema do mascote: cores, folha de estilo com escala e ícones desenhados em código."""

from __future__ import annotations

import re

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QLabel

# Identidade própria, tirada do mascote: o painel é ardósia fria, que contrasta com o corpo colorido dele
# em vez de imitá-lo. O creme é o rosto do mascote (a ação principal); a "luz" é a luz do peito, que
# marca o que está vivo (links, foco, microfone ouvindo). As cores do corpo ficam só no mascote.
BG = "#1C2127"  # painel
SURFACE = "#232930"  # menus e cartões
RAISED = "#2A3139"  # compositor, balão do usuário
HOVER = "#333B44"  # botão sob o mouse, sobre o painel
HOVER_RAISED = "#3B444E"  # botão sob o mouse, dentro do compositor
PRESSED = "#46505B"
BORDER = "#353D46"
LINE_STRONG = "#4E5864"  # a linha que separa o cabeçalho dos dados
TEXT = "#ECEFF1"
MUTED = "#AAB4BD"
FAINT = "#93A0AB"  # o mais apagado que ainda se lê: contraste acima de 4,5 até sobre o compositor
INK = "#1E2329"  # traço e texto sobre o creme
ACCENT = "#F4EADF"  # creme: enviar, permitir, a opção escolhida
ACCENT_HOVER = "#FFF6EC"
LIGHT = "#57CFDC"  # a luz do peito
LIGHT_DIM = "#2B5A63"  # seleção de texto
DANGER = "#EF6B63"
DANGER_HOVER = "#F58A83"
OK = "#7CCB9B"
LINK = LIGHT
LINK_LINE = "#2F6F78"
CODE_BG = "#161A1F"  # bloco de código: mais fundo que o painel
CODE_INLINE = "#2E363F"
CODE_TEXT = "#DCE2E6"
CODE_COLORS = {"comment": "#93A0AB", "string": "#A8D3A0", "number": "#E7C08A", "word": "#7FD3DE",
               "removed": "#F08C85"}

# Todas vêm com o Windows 10 e 11 (a Segoe UI Variable, só com o 11: a segunda da lista cobre o 10).
SANS = ["Segoe UI Variable Text", "Segoe UI"]
DISPLAY = ["Bahnschrift SemiBold", "Segoe UI Semibold"]  # a voz do mascote: nome, cumprimento e títulos
MONO = ["Cascadia Mono", "Consolas"]
_DISPLAY = '"Bahnschrift SemiBold", "Segoe UI Semibold"'

_TEMPLATE = f"""
#panel {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 18px; }}
#title {{ color: {TEXT}; font-family: {_DISPLAY}; font-size: 14px; }}
#status {{ color: {FAINT}; font-size: 11px; }}
#note {{ color: {MUTED}; font-size: 11px; }}
#thinking {{ color: {MUTED}; font-size: 12px; }}
#hello {{ color: {TEXT}; font-family: {_DISPLAY}; font-size: 25px; }}
#pagetitle {{ color: {TEXT}; font-family: {_DISPLAY}; font-size: 16px; }}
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
#modelchip[auto="true"] {{ color: {LIGHT}; }}
#mic[recording="true"] {{ background: {DANGER}; }}
#mic[recording="true"]:hover {{ background: {DANGER_HOVER}; }}
#send {{ background: {ACCENT}; border-radius: 15px; padding: 6px; }}
#send:hover {{ background: {ACCENT_HOVER}; }}
#send:pressed {{ background: {ACCENT}; }}
#send:disabled {{ background: {BORDER}; }}
#suggest {{ color: {TEXT}; background: transparent; border: none; border-radius: 10px;
            padding: 8px 10px; font-size: 13px; text-align: left; }}
#suggest:hover {{ background: {HOVER}; }}
#suggest:pressed {{ background: {PRESSED}; }}
#newchat {{ color: {TEXT}; background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 11px;
            padding: 8px 12px; font-size: 12px; font-weight: 600; text-align: left; }}
#newchat:hover {{ background: {HOVER}; border-color: {LINE_STRONG}; }}
#newchat:pressed {{ background: {PRESSED}; }}
#navbtn {{ color: {MUTED}; padding: 4px 10px 4px 5px; font-size: 12px; }}
#navbtn:hover {{ background: {HOVER}; color: {TEXT}; }}
#primary {{ background: {ACCENT}; color: {INK}; font-weight: 600; padding: 6px 14px; border-radius: 9px;
            font-size: 12px; }}
#primary:hover {{ background: {ACCENT_HOVER}; color: {INK}; }}
#ghost {{ color: {TEXT}; border: 1px solid {BORDER}; padding: 5px 12px; border-radius: 9px; font-size: 12px; }}
#ghost:hover {{ background: {HOVER}; border-color: {FAINT}; }}
#attach {{ color: {TEXT}; background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 9px;
           padding: 3px 8px; font-size: 11px; }}
#attach:hover {{ border-color: {DANGER}; background: {HOVER}; }}
#tools {{ color: {MUTED}; background: transparent; border: none; font-size: 11px; text-align: left;
          padding: 3px 6px; border-radius: 7px; }}
#tools:hover {{ background: {HOVER}; color: {TEXT}; }}
#toolsbody {{ color: {FAINT}; font-size: 11px; padding: 2px 0 2px 10px; margin-left: 11px;
              border-left: 1px solid {BORDER}; }}

#chatview, #chatbody, #listbody {{ background: transparent; }}
#user {{ background: {RAISED}; border-radius: 14px; }}
#user QLabel {{ color: {TEXT}; }}
#prose {{ font-size: 13px; }}
#quote {{ background: transparent; border: none; border-left: 2px solid {LINE_STRONG}; }}
#codecard {{ background: {CODE_BG}; border: 1px solid {BORDER}; border-radius: 10px; }}
#codelang {{ color: {FAINT}; font-size: 11px; }}
#codetext {{ font-size: 12px; }}
#problem {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 14px; }}
#problemtitle {{ color: {TEXT}; font-family: {_DISPLAY}; font-size: 14px; }}
#problembody {{ color: {MUTED}; font-size: 12px; }}
#problemdetail {{ color: {FAINT}; background: {CODE_BG}; border-radius: 8px; padding: 7px 9px; font-size: 11px;
                  font-family: "Cascadia Mono", "Consolas"; }}
#textlink {{ color: {FAINT}; padding: 5px 4px; font-size: 12px; }}
#textlink:hover {{ color: {TEXT}; background: transparent; }}
#copy {{ color: {FAINT}; padding: 3px 7px 3px 5px; border-radius: 7px; font-size: 11px; }}
#copy:hover {{ background: {HOVER}; color: {TEXT}; }}
#copy:pressed {{ background: {PRESSED}; }}
#composer {{ background: {RAISED}; border: 1px solid {BORDER}; border-radius: 16px; }}
#composer[focused="true"] {{ border-color: {LINE_STRONG}; }}
QPlainTextEdit {{ background: transparent; color: {TEXT}; border: none; padding: 0px; font-size: 13px;
                  selection-background-color: {LIGHT_DIM}; }}
#approval {{ background: {SURFACE}; border: 1px solid {LINE_STRONG}; border-radius: 14px; }}
#approval QLabel {{ color: {TEXT}; font-size: 12px; }}
#deskbar {{ background: transparent; border-radius: 9px; }}
#deskbar:hover, #deskbar[active="true"] {{ background: {HOVER}; }}
#desktext {{ color: {MUTED}; font-size: 11px; }}

#chatitem {{ background: transparent; border: 1px solid transparent; border-radius: 10px; }}
#chatitem:hover {{ background: {HOVER}; }}
#chatitem[current="true"] {{ background: {RAISED}; border-color: {BORDER}; }}
#chatitem[current="true"]:hover {{ background: {HOVER}; }}
#itemtitle {{ color: {TEXT}; font-size: 12px; }}
#itemdate {{ color: {FAINT}; font-size: 10px; }}
#itemnow {{ color: {LIGHT}; font-size: 10px; font-weight: 600; }}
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
#gmbadge {{ background: {ACCENT}; color: {INK}; border-radius: 11px; font-size: 12px; font-weight: 700; }}
#gmbadge[off="true"] {{ background: {HOVER}; color: {FAINT}; }}
#gmnote {{ color: {FAINT}; font-size: 11px; }}
#gmnote[current="true"] {{ color: {LIGHT}; }}
#poplist, #poplistbody {{ background: transparent; border: none; }}
#popfield {{ background: {RAISED}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 8px;
             padding: 5px 8px; font-size: 12px; selection-background-color: {LIGHT_DIM}; }}
#popfield:focus {{ border-color: {LIGHT}; }}
#keycap {{ color: {MUTED}; background: {RAISED}; border: 1px solid {BORDER}; border-radius: 4px;
           padding: 1px 5px; font-size: 10px; }}
#seg {{ color: {MUTED}; border: 1px solid {BORDER}; border-radius: 7px; padding: 3px 4px; font-size: 11px; }}
#seg:hover {{ background: {HOVER}; color: {TEXT}; border-color: {FAINT}; }}
#seg[current="true"] {{ background: {ACCENT}; color: {INK}; border-color: {ACCENT}; font-weight: 600; }}
#tip {{ background: #12161A; border: 1px solid {BORDER}; border-radius: 8px; }}
#tiptext {{ color: {TEXT}; font-size: 11px; }}

QTextBrowser {{ background: transparent; color: {TEXT}; border: none; font-size: 12px;
                selection-background-color: {LIGHT_DIM}; }}
#balloon {{ background: {BG}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 13px;
            padding: 8px 11px; font-size: 12px; }}
#camera {{ background: #000000; border-radius: 12px; }}
QProgressBar {{ background: {BORDER}; border: none; border-radius: 2px; max-height: 4px; }}
QProgressBar::chunk {{ background: {LIGHT}; border-radius: 2px; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px 1px; }}
QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: 3px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: {FAINT}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ background: transparent; height: 7px; margin: 1px 0; }}
QScrollBar::handle:horizontal {{ background: {BORDER}; border-radius: 2px; min-width: 28px; }}
QScrollBar::handle:horizontal:hover {{ background: {FAINT}; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}
QToolTip {{ background: #12161A; color: {TEXT}; border: 1px solid {BORDER}; padding: 5px 8px; font-size: 11px; }}
"""

ICONS = ("menu", "plus", "minimize", "close", "sliders", "newchat", "mic", "send", "stop", "mark", "text", "trash",
         "help", "back", "hand", "cursor", "camera", "volume", "pause", "chat", "power", "spark", "check", "plug",
         "refresh", "forward", "down", "file", "copy", "name", "globe", "palette", "hidden")


def stylesheet(scale: float) -> str:
    """A folha de estilo com todos os tamanhos em px multiplicados pela escala."""
    return re.sub(r"(\d+)px", lambda m: f"{max(1, round(int(m.group(1)) * scale))}px", _TEMPLATE)


def font(pixels: int, bold: bool = False) -> QFont:
    result = QFont()
    result.setFamilies(SANS)
    result.setPixelSize(pixels)
    result.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return result


def fit(label: QLabel, width: int) -> None:
    """Largura fixa e a altura que o texto pede nessa largura: nada se sobrepõe nem muda de lugar."""
    label.ensurePolished()
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    # heightForWidth nunca devolve menos que a altura mínima em vigor: sem zerá-la, cada chamada
    # somaria a folga à altura anterior e o texto andaria de lugar enquanto a resposta é escrita.
    label.setMinimumHeight(0)
    label.setFixedWidth(width)
    label.setFixedHeight(max(14, label.heightForWidth(width) + 2))
    # O tamanho já está decidido. Sem isto, o layout refaz a conta da altura de cada texto toda vez que
    # o painel muda de tamanho, e uma conversa longa deixa o arrasto do canto lento.
    policy = label.sizePolicy()
    policy.setHeightForWidth(False)
    label.setSizePolicy(policy)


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
    elif name == "copy":  # duas folhas sobrepostas
        p.drawRoundedRect(QRectF(9, 9, 10.5, 10.5), 2.4, 2.4)
        path = QPainterPath()
        path.moveTo(6.5, 14.8)
        path.quadTo(4.5, 14.8, 4.5, 12.8)
        path.lineTo(4.5, 6.5)
        path.quadTo(4.5, 4.5, 6.5, 4.5)
        path.lineTo(12.8, 4.5)
        path.quadTo(14.8, 4.5, 14.8, 6.5)
        p.drawPath(path)
    elif name == "name":  # crachá com o nome
        p.drawRoundedRect(QRectF(4, 7.5, 16, 12), 2.5, 2.5)
        _lines(p, (12, 4.5, 12, 7.5), (7.5, 12, 16.5, 12), (9.5, 15.7, 14.5, 15.7))
    elif name == "palette":  # paleta de pintor com três tintas
        path = QPainterPath()
        path.moveTo(12, 4.5)
        path.cubicTo(6.5, 4.5, 4, 8.5, 4.5, 12.5)
        path.cubicTo(5, 17, 9, 19.5, 12.5, 19.5)
        path.cubicTo(14.5, 19.5, 14.6, 17.6, 13.6, 16.5)
        path.cubicTo(12.6, 15.3, 13.6, 13.8, 15.2, 13.8)
        path.lineTo(17, 13.8)
        path.cubicTo(18.8, 13.8, 19.6, 12.6, 19.5, 11)
        path.cubicTo(19.2, 7.2, 16, 4.5, 12, 4.5)
        p.drawPath(path)
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        for x, y in ((8.6, 11.5), (11, 8), (15, 8.6)):
            p.drawEllipse(QPointF(x, y), 1.4, 1.4)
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
    elif name == "globe":  # navegador
        p.drawEllipse(QRectF(4, 4, 16, 16))
        p.drawEllipse(QRectF(8.5, 4, 7, 16))
        _lines(p, (4.5, 12, 19.5, 12))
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
    elif name == "hidden":  # uma tela que existe, mas não aparece: o contorno é tracejado
        pen = QPen(c, 1.7, Qt.PenStyle.CustomDashLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        pen.setDashPattern([1.6, 2.1])
        p.setPen(pen)
        p.drawRoundedRect(QRectF(3.8, 5, 16.4, 11.2), 2.2, 2.2)
        _stroke(p, c)
        _lines(p, (9, 19.4, 15, 19.4))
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


def thumbnail(path: str, width: int, height: int, radius: int) -> QPixmap | None:
    """O alto de uma imagem, na largura pedida e com os cantos arredondados. None se ela não abre."""
    source = QPixmap(path)
    if source.isNull():
        return None
    screen = QGuiApplication.primaryScreen()
    ratio = max(2.0, screen.devicePixelRatio() if screen else 1.0)
    source = source.scaledToWidth(round(width * ratio), Qt.TransformationMode.SmoothTransformation)
    result = QPixmap(source.width(), min(source.height(), round(height * ratio)))
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path_ = QPainterPath()
    path_.addRoundedRect(QRectF(result.rect()), radius * ratio, radius * ratio)
    painter.setClipPath(path_)
    painter.drawPixmap(0, 0, source)
    painter.end()
    result.setDevicePixelRatio(ratio)
    return result


def icon(name: str, color: str = MUTED, size: int = 18) -> QIcon:
    return QIcon(pixmap(name, color, size))
