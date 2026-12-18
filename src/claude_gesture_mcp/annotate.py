"""Marcar a tela: o usuário marca retângulos sobre uma captura congelada e comenta cada um.

Funciona como um modo de comentários: cada marcação ganha um número e um texto. O resultado
vai para o Claude como imagem (captura com as marcações + recorte de cada região) e texto.

Dá para marcar com o mouse (arrastando) ou só com as mãos: a moldura das duas mãos escolhe a
região e o comentário é ditado. A cobertura não lê a câmera nem o microfone: quem a abre entrega
a região enquadrada (``hand_region``, ``hand_fix``) e o texto ditado (``set_mic``, ``add_comment``).
"""

from __future__ import annotations

from PySide6.QtCore import QBuffer, QIODevice, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QToolButton, QWidget

from . import ui

ACCENT = QColor(ui.LIGHT)  # a luz do peito do mascote: se destaca sobre qualquer tela
MAX_MARKS = 8
CAMERA_WIDTH = 240  # largura da câmera mostrada no canto, na marcação pelas mãos

BAR_STYLE = f"""
#bar {{ background: {ui.BG}; border: 1px solid {ui.BORDER}; border-radius: 12px; }}
QLabel {{ color: {ui.TEXT}; font-size: 12px; }}
QToolButton {{ color: {ui.TEXT}; background: transparent; border: 1px solid {ui.LINE_STRONG}; border-radius: 7px;
              padding: 4px 10px; font-size: 12px; }}
QToolButton:hover {{ background: {ui.HOVER}; }}
#send {{ background: {ui.ACCENT}; border-color: {ui.ACCENT}; color: {ui.INK}; font-weight: 600; }}
#send:hover {{ background: {ui.ACCENT_HOVER}; }}
QLineEdit {{ background: {ui.BG}; color: {ui.TEXT}; border: 2px solid {ui.LIGHT}; border-radius: 9px;
            padding: 6px 9px; font-size: 13px; selection-background-color: {ui.LIGHT_DIM}; }}
"""


class AnnotationOverlay(QWidget):
    """Cobre um monitor. Emite ``finished`` com as marcações, ou None se o usuário cancelar.

    Com ``hands`` a marcação também é comandada pelas mãos, e enviar sem nenhuma marcação manda a
    tela inteira. ``mic_gesture`` é o nome do gesto que dita o comentário, para a dica da barra.
    """

    finished = Signal(object)
    dictate = Signal(int)  # pede para ditar o comentário da marcação com este índice
    dictation_stop = Signal(bool)  # pede para parar de ouvir; True aproveita o que já foi dito

    def __init__(self, screen, hands: bool = False, mic_gesture: str = "") -> None:
        super().__init__()
        self.hands = hands
        self.mic_gesture = mic_gesture
        self._hand_rect: QRect | None = None  # região que as mãos enquadram agora
        self._hand_progress = 0.0
        self._mic_state = "idle"  # "listening", "speech" ou "transcribing" enquanto dita
        self._mic_mark: dict | None = None  # a marcação que recebe o comentário ditado
        self._notice = ""  # aviso passageiro na barra
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.setStyleSheet(BAR_STYLE)
        self.screen_geometry = screen.geometry()
        self.shot = screen.grabWindow(0)  # captura antes de a cobertura aparecer
        self.setGeometry(self.screen_geometry)
        self.marks: list[dict] = []  # {"rect": QRect (coordenadas da janela), "comment": str}
        self._origin: QPoint | None = None
        self._drag: QRect | None = None
        self._editing: int | None = None
        self._done = False

        self.bar = QFrame(self)
        self.bar.setObjectName("bar")
        self.bar.setCursor(Qt.CursorShape.ArrowCursor)
        row = QHBoxLayout(self.bar)
        row.setContentsMargins(12, 7, 8, 7)
        row.setSpacing(7)
        self.hint = QLabel()
        row.addWidget(self.hint)
        self.btn_mic = self._button("Ditar comentário", self._toggle_dictation)
        self.btn_mic.setToolTip("Dita o comentário da marcação em edição, ou da última")
        row.addWidget(self.btn_mic)
        self.btn_undo = self._button("Desfazer", self.undo)
        self.btn_send = self._button("Enviar ao Claude  (Ctrl+Enter)", self.accept)
        self.btn_send.setObjectName("send")
        row.addWidget(self.btn_undo)
        row.addWidget(self.btn_send)
        row.addWidget(self._button("Cancelar  (Esc)", self.cancel))

        self.editor = QLineEdit(self)
        self.editor.setPlaceholderText("Comentário para o Claude…  Enter confirma")
        self.editor.setFixedWidth(340)
        self.editor.returnPressed.connect(self._commit)
        self.editor.hide()

        self.camera = QLabel(self)  # o usuário vê as próprias mãos enquanto marca
        self.camera.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.camera.hide()
        self._layout_bar()

    def _button(self, text: str, slot) -> QToolButton:
        button = QToolButton()
        button.setText(text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(slot)
        return button

    def _hint_text(self) -> str:
        if self._mic_state != "idle":
            number = self._mic_number()
            which = f" da marcação {number}" if number else ""
            verb = "Transcrevendo" if self._mic_state == "transcribing" else "Ouvindo"
            return f"{verb} o comentário{which}…"
        if self._notice:
            return self._notice
        if not self.hands:
            return "Arraste para marcar uma região (ou clique num ponto) e escreva ou dite o comentário."
        if self._hand_rect is not None:
            return "Mova ou afaste as mãos para ajustar. Segure parada para fixar."
        if not self.marks:
            return "Faça a moldura com as mãos e segure parada para marcar. Joinha envia a tela inteira."
        gesture = self.mic_gesture[:1].upper() + self.mic_gesture[1:]
        dictate = f"{gesture} dita o comentário, joinha" if gesture else "Joinha"
        return f"Marcação {len(self.marks)} feita. {dictate} envia, polegar para baixo desfaz."

    def _mic_number(self) -> int:
        """Número da marcação que está recebendo o comentário ditado (0 se ela não existe mais)."""
        for number, mark in enumerate(self.marks, start=1):
            if mark is self._mic_mark:
                return number
        return 0

    def _layout_bar(self) -> None:
        listening = self._mic_state != "idle"
        self.hint.setText(self._hint_text())
        self.btn_mic.setText("Parar de ouvir" if listening else "Ditar comentário")
        self.btn_mic.setEnabled(bool(self.marks))
        self.btn_undo.setEnabled(bool(self.marks))
        self.btn_send.setEnabled((bool(self.marks) or self.hands) and not listening)
        self.bar.adjustSize()
        self.bar.move((self.width() - self.bar.width()) // 2, 18)

    def resizeEvent(self, _event) -> None:
        self._layout_bar()

    # ------------------------------------------------------------ marcação ----
    def add_mark(self, rect: QRect, comment: str = "") -> None:
        """Acrescenta uma marcação pronta (usado também pelos testes)."""
        if len(self.marks) < MAX_MARKS:
            self.marks.append({"rect": rect.normalized(), "comment": comment})
            self._layout_bar()
            self.update()

    def _commit(self) -> None:
        if self._editing is not None and self._editing < len(self.marks):
            self.marks[self._editing]["comment"] = self.editor.text().strip()
        self._editing = None
        self.editor.hide()
        self.editor.clear()
        self.setFocus()
        self.update()

    def _edit(self, index: int) -> None:
        self._editing = index
        rect = self.marks[index]["rect"]
        x = max(8, min(rect.left(), self.width() - self.editor.width() - 8))
        y = rect.bottom() + 8
        if y + 40 > self.height():
            y = max(8, rect.top() - 44)
        self.editor.setText(self.marks[index]["comment"])
        self.editor.move(x, y)
        self.editor.show()
        self.editor.raise_()
        self.editor.setFocus()

    def undo(self) -> None:
        if self.editor.isVisible():
            self._editing = None
            self.editor.hide()
        if self.marks:
            self._drop(len(self.marks) - 1)
        self._layout_bar()
        self.setFocus()
        self.update()

    def _drop(self, index: int) -> None:
        mark = self.marks.pop(index)
        if mark is self._mic_mark and self._mic_state != "idle":
            self.dictation_stop.emit(False)  # o comentário era desta marcação: não há mais onde pôr

    # ----------------------------------------------------- pelas mãos ----
    def _region_rect(self, region: tuple[float, float, float, float]) -> QRect:
        x, y, w, h = region
        rect = QRect(round(x * self.width()), round(y * self.height()),
                     max(8, round(w * self.width())), max(8, round(h * self.height())))
        return rect.intersected(self.rect())

    def hand_region(self, region: tuple[float, float, float, float] | None, progress: float = 0.0) -> None:
        """A região que as mãos enquadram agora, em frações da tela, e quanto falta para ela fixar.
        None quando não há moldura."""
        rect = self._region_rect(region) if region is not None and len(self.marks) < MAX_MARKS else None
        appeared = (rect is None) != (self._hand_rect is None)
        if rect == self._hand_rect and progress == self._hand_progress:
            return
        self._hand_rect, self._hand_progress = rect, progress
        if appeared:
            self._layout_bar()
        self.update()

    def hand_fix(self, region: tuple[float, float, float, float]) -> bool:
        """A moldura parou: a região vira uma marcação. False se o limite de marcações já foi atingido."""
        self._hand_rect, self._hand_progress = None, 0.0
        if len(self.marks) >= MAX_MARKS:
            self.flash(f"O limite é de {MAX_MARKS} marcações. Joinha envia.")
            return False
        if self.editor.isVisible():
            self._commit()
        self.add_mark(self._region_rect(region))
        return True

    def hand_undo(self) -> None:
        """Polegar para baixo: desfaz a última marcação. Sem nenhuma, fecha a marcação."""
        if self.marks:
            self.undo()
        else:
            self.cancel()

    def show_camera(self, image: QImage | None) -> None:
        """Mostra a imagem da câmera no canto de baixo. None esconde."""
        if image is None or image.isNull() or not self.hands:
            self.camera.hide()
            return
        pixmap = QPixmap.fromImage(image.scaledToWidth(CAMERA_WIDTH, Qt.TransformationMode.SmoothTransformation))
        self.camera.setPixmap(pixmap)
        self.camera.resize(pixmap.size())
        self.camera.move(self.width() - pixmap.width() - 18, self.height() - pixmap.height() - 18)
        self.camera.show()

    def flash(self, text: str, seconds: float = 4.0) -> None:
        """Mostra um aviso na barra por alguns segundos."""
        self._notice = text
        self._layout_bar()
        QTimer.singleShot(int(seconds * 1000), lambda: self._clear_notice(text))

    def _clear_notice(self, text: str) -> None:
        if self._notice == text and not self._done:
            self._notice = ""
            self._layout_bar()

    # ---------------------------------------------- comentário ditado ----
    def dictation_target(self) -> int | None:
        """A marcação que recebe o comentário ditado: a que está em edição, ou a última."""
        if self._editing is not None and self._editing < len(self.marks):
            return self._editing
        return len(self.marks) - 1 if self.marks else None

    def _toggle_dictation(self) -> None:
        if self._mic_state != "idle":
            self.dictation_stop.emit(True)
            return
        target = self.dictation_target()
        if target is not None:
            self.dictate.emit(target)

    def set_mic(self, state: str, index: int | None = None) -> None:
        """Estado do microfone: "listening", "speech", "transcribing" ou "idle". ``index`` escolhe a
        marcação que recebe o comentário, ao começar a ouvir."""
        if index is not None and 0 <= index < len(self.marks):
            if self.editor.isVisible():
                self._commit()  # o que já foi digitado fica; o ditado entra depois
            self._mic_mark = self.marks[index]
        self._mic_state = state
        if state == "idle":
            self.setFocus()
        else:
            self._notice = ""  # um aviso antigo (não ouvi nada) não vale para o ditado novo
        self._layout_bar()
        self.update()

    def add_comment(self, text: str) -> bool:
        """Junta o texto ditado ao comentário da marcação escolhida em ``set_mic``."""
        mark, self._mic_mark = self._mic_mark, None
        if not self._mic_number_of(mark) or not text.strip():
            return False
        mark["comment"] = f"{mark['comment']} {text.strip()}".strip()
        self._layout_bar()
        self.update()
        return True

    def _mic_number_of(self, mark: dict | None) -> int:
        return next((n for n, item in enumerate(self.marks, start=1) if item is mark), 0)

    def mousePressEvent(self, event) -> None:
        pos = event.position().toPoint()
        if event.button() == Qt.MouseButton.RightButton:
            for index in range(len(self.marks) - 1, -1, -1):
                if self.marks[index]["rect"].contains(pos):
                    self._commit()
                    self._drop(index)
                    self._layout_bar()
                    self.update()
                    return
            return
        if event.button() != Qt.MouseButton.LeftButton or self.bar.geometry().contains(pos):
            return
        if self.editor.isVisible():
            self._commit()
        if len(self.marks) >= MAX_MARKS:
            return
        self._origin = pos
        self._drag = QRect(pos, QSize(1, 1))

    def mouseMoveEvent(self, event) -> None:
        if self._origin is not None:
            self._drag = QRect(self._origin, event.position().toPoint()).normalized()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._origin is None:
            return
        rect = QRect(self._origin, event.position().toPoint()).normalized()
        self._origin, self._drag = None, None
        if rect.width() < 8 or rect.height() < 8:  # clique: marca um ponto
            rect = QRect(rect.center() - QPoint(22, 22), QSize(44, 44))
        self.add_mark(rect.intersected(self.rect()))
        self._edit(len(self.marks) - 1)

    def keyPressEvent(self, event) -> None:
        enter = event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        if enter and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.accept()
        elif event.key() == Qt.Key.Key_Escape:
            if self.editor.isVisible():
                self.undo()
            else:
                self.cancel()
        elif enter and (self.marks or self.hands) and not self.editor.isVisible():
            self.accept()
        else:
            super().keyPressEvent(event)

    # ------------------------------------------------------------- desenho ----
    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.drawPixmap(self.rect(), self.shot)
        p.fillRect(self.rect(), QColor(10, 8, 6, 120))
        ratio = self.shot.width() / max(1, self.width())
        rects = [mark["rect"] for mark in self.marks] + [r for r in (self._drag, self._hand_rect) if r]
        for rect in rects:  # a região marcada aparece sem o escurecimento
            source = QRect(int(rect.x() * ratio), int(rect.y() * ratio),
                           int(rect.width() * ratio), int(rect.height() * ratio))
            p.drawPixmap(rect, self.shot, source)
        draw_marks(p, [(mark["rect"], self._shown_comment(mark)) for mark in self.marks], 1.0)
        for rect in (self._drag, self._hand_rect):
            if rect:
                p.setPen(QPen(ACCENT, 2, Qt.PenStyle.DashLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(rect)
        if self._hand_rect and self._hand_progress > 0:  # a barra enche enquanto a moldura fica parada
            rect = self._hand_rect
            top = rect.bottom() + 5 if rect.bottom() + 12 < self.height() else rect.top() - 10
            p.fillRect(QRect(rect.left(), top, rect.width(), 5), QColor(33, 30, 27, 200))
            p.fillRect(QRect(rect.left(), top, int(rect.width() * self._hand_progress), 5), ACCENT)
        p.end()

    def _shown_comment(self, mark: dict) -> str:
        if mark is not self._mic_mark or self._mic_state == "idle":
            return mark["comment"]
        status = "Transcrevendo…" if self._mic_state == "transcribing" else "Ouvindo…"
        return f"{mark['comment']}  {status}".strip()

    # -------------------------------------------------------------- saída ----
    def accept(self) -> None:
        if self._mic_state != "idle":
            return  # o comentário ainda está sendo ditado
        if self.editor.isVisible():
            self._commit()
        if not self.marks and not self.hands:
            return
        ratio = self.shot.width() / max(1, self.width())
        image = self.shot.toImage().convertToFormat(QImage.Format.Format_RGB888)
        marks = []
        for mark in self.marks:
            r = mark["rect"]
            marks.append({
                "rect": (int(r.x() * ratio), int(r.y() * ratio), int(r.width() * ratio), int(r.height() * ratio)),
                "comment": mark["comment"],
            })
        g = self.screen_geometry
        self._finish({"image": image, "marks": marks, "origin": (g.x(), g.y()),
                      "size": (image.width(), image.height())})

    def cancel(self) -> None:
        self._finish(None)

    def _finish(self, result) -> None:
        if self._done:
            return
        self._done = True
        self.finished.emit(result)
        self.close()

    def closeEvent(self, event) -> None:
        if not self._done:
            self._done = True
            self.finished.emit(None)
        event.accept()


def draw_marks(p: QPainter, marks: list[tuple[QRect, str]], scale: float) -> None:
    """Desenha os retângulos numerados (e o comentário, se couber) com o pintor dado."""
    font = QFont("Segoe UI")
    font.setBold(True)
    font.setPixelSize(max(12, int(13 * scale)))
    p.setFont(font)
    badge = max(22, int(24 * scale))
    for number, (rect, comment) in enumerate(marks, start=1):
        p.setPen(QPen(ACCENT, max(2, int(2.5 * scale))))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, 4, 4)
        tag = QRect(rect.left() - 2, max(0, rect.top() - badge - 2), badge, badge)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ACCENT)
        p.drawEllipse(tag)
        p.setPen(QColor(ui.INK))
        p.drawText(tag, Qt.AlignmentFlag.AlignCenter, str(number))
        if comment:
            text = comment if len(comment) <= 60 else comment[:59] + "…"
            width = p.fontMetrics().horizontalAdvance(text) + 14
            label = QRect(tag.right() + 5, tag.top(), width, badge)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(33, 30, 27, 235))
            p.drawRoundedRect(label, 6, 6)
            p.setPen(QColor(ui.TEXT))
            p.drawText(label, Qt.AlignmentFlag.AlignCenter, text)


def _encode(image: QImage, fmt: str = "JPG", quality: int = 85) -> bytes:
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, fmt, quality)
    return bytes(buffer.data())


def _fit(image: QImage, max_edge: int) -> QImage:
    if max(image.width(), image.height()) <= max_edge:
        return image
    return image.scaled(max_edge, max_edge, Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)


def plain_capture(image: QImage, max_edge: int) -> tuple[bytes, QImage]:
    """Uma captura sem marcações: (JPEG para a IA, miniatura para o anexo)."""
    return _encode(_fit(image, max_edge)), _fit(image, 640)


def build_message(result: dict, monitor: int | None, max_edge: int) -> dict:
    """Transforma as marcações em texto + imagens para o Claude.

    Devolve {"text", "images" (bytes JPEG), "preview" (QImage pequena), "label"}.
    """
    image: QImage = result["image"]
    width, height = result["size"]
    marks = result["marks"]
    annotated = image.copy()
    painter = QPainter(annotated)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    scale = max(1.0, max(width, height) / 1500)
    draw_marks(painter, [(QRect(*mark["rect"]), "") for mark in marks], scale)
    painter.end()

    images = [_encode(_fit(annotated, max_edge))]
    shot_scale = min(1.0, max_edge / max(width, height))  # mesma redução da ferramenta screenshot
    where = f"screenshot(monitor={monitor})" if monitor else "screenshot"
    lines = [
        f"Marquei {len(marks)} região(ões) na tela ({width}x{height}"
        + (f", monitor {monitor}" if monitor else "") + ").",
        "Imagens anexadas: primeiro a captura com as marcações numeradas, depois um recorte de cada região, na ordem.",
    ]
    for number, mark in enumerate(marks, start=1):
        x, y, w, h = mark["rect"]
        pad = 16
        crop = image.copy(QRect(x - pad, y - pad, w + 2 * pad, h + 2 * pad).intersected(image.rect()))
        images.append(_encode(_fit(crop, max_edge), quality=90))
        x1, y1 = round(x * shot_scale), round(y * shot_scale)
        x2, y2 = round((x + w) * shot_scale), round((y + h) * shot_scale)
        comment = mark["comment"] or "(sem comentário: use esta região como contexto do meu pedido)"
        lines.append(f"{number}. {comment} [região ({x1}, {y1}) a ({x2}, {y2}) na imagem de {where}]")
    label = f"{len(marks)} marcação" if len(marks) == 1 else f"{len(marks)} marcações"
    return {"text": "\n".join(lines), "images": images, "preview": _fit(annotated, 640), "label": label}
