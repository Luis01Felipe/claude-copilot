"""Uma janela de chat de mentira, num processo próprio, para os testes de mouse e teclado.

    python tests/janela_teste.py "Conversa Alfa" 40 60

Escreve o estado em JSON na saída a cada mudança e obedece a comandos em JSON na entrada:
``{"move": [x, y]}``, ``{"size": [l, a]}``, ``{"page": "Outra"}``, ``{"clear": true}`` e ``{"close": true}``. Com um caminho no quarto
argumento, o estado vai para esse arquivo e a entrada não é lida (para quem a abre sem conversar com ela).
"""

from __future__ import annotations

import json
import sys
import threading

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget


class Commands(QObject):
    got = Signal(dict)


class Window(QWidget):
    def __init__(self, title: str, x: int, y: int) -> None:
        super().__init__()
        self.setWindowTitle(title)
        self.sent: list[str] = []
        self.saved: list[list[str]] = []
        self.wheel = 0
        box = QVBoxLayout(self)
        self.name, self.city = QLineEdit(), QLineEdit()
        self.name.setAccessibleName("Nome")
        self.city.setAccessibleName("Cidade")
        self.save = QPushButton("Salvar")
        self.status = QLabel("Pronto")
        self.message = QPlainTextEdit()
        self.message.setAccessibleName("Mensagem")
        self.message.installEventFilter(self)
        self.send = QPushButton("Enviar")
        for widget in (self.name, self.city, self.save, self.status, self.message, self.send):
            box.addWidget(widget)
        self.save.clicked.connect(self._save)
        self.send.clicked.connect(self._send)
        for field in (self.name, self.city):
            field.textChanged.connect(self.report)
        self.message.textChanged.connect(self.report)
        self.setGeometry(x, y, 380, 360)

    def eventFilter(self, _watched, event) -> bool:
        if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self._send()  # como nos chats: Enter envia, Shift+Enter pula linha
                return True
        return False

    def wheelEvent(self, event) -> None:
        self.wheel += event.angleDelta().y()
        self.report()

    def _save(self) -> None:
        self.saved.append([self.name.text(), self.city.text()])
        self.status.setText("Salvando")
        QTimer.singleShot(400, lambda: (self.status.setText("Salvo com sucesso"), self.report()))
        self.report()

    def _send(self) -> None:
        self.sent.append(self.message.toPlainText())
        self.message.clear()
        self.report()

    def report(self) -> None:
        def middle(widget) -> list[int]:
            ratio = self.devicePixelRatioF()
            point = widget.mapToGlobal(widget.rect().center())
            return [round(point.x() * ratio), round(point.y() * ratio)]

        state = json.dumps({
            "name": self.name.text(), "city": self.city.text(), "message": self.message.toPlainText(),
            "sent": self.sent, "saved": self.saved, "status": self.status.text(), "wheel": self.wheel,
            "at": {"name": middle(self.name), "city": middle(self.city), "message": middle(self.message),
                   "save": middle(self.save), "send": middle(self.send)},
            "hwnd": int(self.winId()), "ready": self.isVisible(),
        })
        if len(sys.argv) > 4:
            with open(sys.argv[4], "w", encoding="utf-8") as fh:
                fh.write(state)
        else:
            print(state, flush=True)

    def obey(self, command: dict) -> None:
        if "move" in command:
            self.move(*command["move"])
        if "size" in command:
            self.resize(*command["size"])
            self.raise_()
        if "page" in command:
            self.setWindowTitle(command["page"])
        if command.get("clear"):
            self.sent.clear()
            self.saved.clear()
            for field in (self.name, self.city, self.message):
                field.clear()
            self.status.setText("Pronto")
        if command.get("close"):
            QApplication.quit()
            return
        QTimer.singleShot(60, self.report)


def main() -> None:
    app = QApplication(sys.argv[:1])
    window = Window(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
    commands = Commands()
    commands.got.connect(window.obey)

    def listen() -> None:
        for line in sys.stdin:
            commands.got.emit(json.loads(line))
        commands.got.emit({"close": True})

    window.show()
    QTimer.singleShot(200, window.report)
    if len(sys.argv) <= 4:
        threading.Thread(target=listen, daemon=True).start()
    app.exec()


if __name__ == "__main__":
    main()
