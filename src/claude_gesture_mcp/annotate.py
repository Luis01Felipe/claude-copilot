"""Marcar a tela: o usuário arrasta retângulos sobre uma captura congelada e comenta cada um.

Funciona como um modo de comentários: cada marcação ganha um número e um texto. O resultado
vai para o Claude como imagem (captura com as marcações + recorte de cada região) e texto.
"""

from __future__ import annotations

from PySide6.QtCore import QBuffer, QIODevice, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QToolButton, QWidget

ACCENT = QColor("#D97757")
MAX_MARKS = 8

BAR_STYLE = """
#bar { background: #211E1B; border: 1px solid #3A352F; border-radius: 12px; }
QLabel { color: #EDE7DF; font-size: 12px; }
QToolButton { color: #D8D0C6; background: transparent; border: 1px solid #453F38; border-radius: 7px;
              padding: 4px 10px; font-size: 12px; }
QToolButton:hover { background: #38322C; }
#send { background: #D97757; border-color: #D97757; color: #1B1815; font-weight: 600; }
#send:hover { background: #E58B6C; }
QLineEdit { background: #211E1B; color: #F3EEE7; border: 2px solid #D97757; border-radius: 9px;
            padding: 6px 9px; font-size: 13px; }
"""


class AnnotationOverlay(QWidget):
    """Cobre um monitor. Emite ``finished`` com as marcações, ou None se o usuário cancelar."""

    finished = Signal(object)

    def __init__(self, screen) -> None:
        super().__init__()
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
        self.hint = QLabel("Arraste para marcar uma região (ou clique num ponto) e escreva o comentário.")
        row.addWidget(self.hint)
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
        self._layout_bar()

    def _button(self, text: str, slot) -> QToolButton:
        button = QToolButton()
        button.setText(text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(slot)
        return button

    def _layout_bar(self) -> None:
        self.btn_undo.setEnabled(bool(self.marks))
        self.btn_send.setEnabled(bool(self.marks))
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
            self.marks.pop()
        self._layout_bar()
        self.setFocus()
        self.update()

    def mousePressEvent(self, event) -> None:
        pos = event.position().toPoint()
        if event.button() == Qt.MouseButton.RightButton:
            for index in range(len(self.marks) - 1, -1, -1):
                if self.marks[index]["rect"].contains(pos):
                    self._commit()
                    del self.marks[index]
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
        elif enter and self.marks and not self.editor.isVisible():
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
        rects = [mark["rect"] for mark in self.marks] + ([self._drag] if self._drag else [])
        for rect in rects:  # a região marcada aparece sem o escurecimento
            source = QRect(int(rect.x() * ratio), int(rect.y() * ratio),
                           int(rect.width() * ratio), int(rect.height() * ratio))
            p.drawPixmap(rect, self.shot, source)
        draw_marks(p, [(mark["rect"], mark["comment"]) for mark in self.marks], 1.0)
        if self._drag:
            p.setPen(QPen(ACCENT, 2, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(self._drag)
        p.end()

    # -------------------------------------------------------------- saída ----
    def accept(self) -> None:
        if self.editor.isVisible():
            self._commit()
        if not self.marks:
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
        p.setPen(QColor("#1B1815"))
        p.drawText(tag, Qt.AlignmentFlag.AlignCenter, str(number))
        if comment:
            text = comment if len(comment) <= 60 else comment[:59] + "…"
            width = p.fontMetrics().horizontalAdvance(text) + 14
            label = QRect(tag.right() + 5, tag.top(), width, badge)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(33, 30, 27, 235))
            p.drawRoundedRect(label, 6, 6)
            p.setPen(QColor("#F3EEE7"))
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
