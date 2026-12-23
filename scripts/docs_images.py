"""Gera as imagens da documentação (docs/img) com o mascote de verdade e conversa, mão e câmera simuladas.

    .venv\\Scripts\\python.exe scripts\\docs_images.py [PASTA]

Roda numa área de trabalho oculta do Windows: nada aparece na tela. Usa um config.json e uma pasta de
dados temporários, e os atalhos ficam numa pasta temporária. Sem PASTA, grava em docs/img.
"""

from __future__ import annotations

import dataclasses
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

INNER = "--na-area-oculta"


def outside(target: Path) -> int:
    import hidden_desktop

    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PIU_FAKE_SCREEN="1")
    command = [sys.executable, str(Path(__file__).resolve()), str(target), INNER]
    if not hidden_desktop.available():
        print("A área de trabalho oculta não está disponível; nada foi gerado.", file=sys.stderr)
        return 1
    code, output = hidden_desktop.run(command, env, 300)
    print(output.strip())
    return code


def inside(target: Path) -> int:
    import time

    import test_mascot as tm  # o chat simulado e a pasta temporária dos testes do mascote
    import mediapipe as mp
    from PySide6.QtWidgets import QApplication

    from piu import shortcuts
    from piu.chat import describe
    from piu.companion import Companion
    from piu.config import Settings
    from test_engine import FakeCamera, Script
    from test_logic import OPEN, hand

    target.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv[:1])

    def pump(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)

    def save(name: str, widget=None) -> None:
        pump(0.3)
        window.balloon.hide()
        path = target / f"{name}.png"
        (widget or window).grab().save(str(path))
        print(f"gravada: {path.name}")

    script = Script()
    mp.tasks.vision.HandLandmarker.create_from_options = staticmethod(lambda _options: script)
    shortcuts.folder = lambda place: Path(tm.TMP) / "atalhos" / place
    shortcuts.pinned_folder = lambda: Path(tm.TMP) / "fixados"
    from dataclasses import replace

    from piu.providers import Catalog

    claude = tm.FakeChat.CATALOGS["claude"]  # o padrão de hoje no Claude Code: Opus 5.6
    tm.FakeChat.CATALOGS["claude"] = Catalog(
        [replace(model, label="Padrão (Opus 5.6)", short="Opus 5.6") if model.is_default else model
         for model in claude.models], claude.skills, claude.account)
    chat = tm.FakeChat()
    window = Companion(Settings(log_dir=tm.TMP, tts_volume=0), chat=chat)
    window._icon_timer.stop()
    window.camera = window.engine.camera = FakeCamera()
    window.start_dictation = lambda: None
    window.place_initial()
    window._set_panel(True)
    pump(0.6)

    save("inicio")
    lineup(target / "piu.png", pump)

    window.input.setPlainText("Quais programas estão usando mais memória?")
    window._send()
    chat.tool_used.emit(describe("PowerShell", {"command": "Get-Process | Sort-Object WS -Descending | "
                                                           "Select-Object -First 3 Name, WS"}))
    chat.finish("Os três que mais usam memória agora:\n\n- **Navegador**: 2,1 GB\n- **Editor de código**: 1,4 GB\n"
                "- **Docker**: 1,1 GB\n\nO navegador está com 48 abas abertas. Quer que eu feche as que estão "
                "paradas?")
    window.input.setPlainText("Sim, feche as que não uso há mais de um dia")
    pump(0.2)
    window.balloon.hide()  # com o painel aberto, a resposta já está na conversa
    save("chat")

    window._send()
    chat.permission_requested.emit(8, "press_keys", describe("mcp__piu__press_keys", {"keys": "ctrl+w"}))
    save("aprovacao")
    window._decide(True)
    chat.finish("Fechei 12 abas paradas há mais de um dia. O navegador caiu para 1,3 GB.")
    pump(0.2)

    script.hands = [hand(OPEN)]
    window.engine.start(show_preview=True)
    pump(0.8)  # antes de 1,2 s: a mão aberta parada abriria o menu de gestos
    save("gestos")
    window.engine.stop()
    pump(0.3)

    window._new_chat()
    pump(0.2)
    window.input.setPlainText("Que horas são em Lisboa?")
    window._send()
    chat.finish("São 14h20 em Lisboa.")
    window.btn_list.click()
    save("conversas")
    window.btn_list.click()

    save_tasks(tm.TMP)
    window.show_tasks()
    save("tarefas")
    window.show_tasks()

    window._set_panel(False)
    pump(0.4)
    save("minimizado")
    window.quit()
    pump(0.3)
    return 0


def save_tasks(log_dir: str) -> None:
    """Tarefas inventadas, com o resultado da última vez."""
    from datetime import datetime, timedelta

    from piu.tasks import Store, Task

    store, now = Store(log_dir), datetime.now()
    today = now.replace(hour=8, minute=0, second=0, microsecond=0) - timedelta(days=now.hour < 9)
    for task, ago, text in (
            (Task("Notícias da manhã", "Resuma as três notícias de tecnologia do dia.", when="weekdays", at="08:00"), 0,
             "Três notícias de hoje, com os links."),
            (Task("Mensagens da Ana", "Leia a mensagem e rascunhe uma resposta.", when="message", app="WhatsApp", word="Ana"), 40,
             "A Ana confirmou o jantar de sábado. Rascunho pronto."),
            (Task("Preço do fone", "Veja o preço do fone na loja.", when="change", app="Loja de som", word="R$"), 95,
             "O fone caiu de R$ 299,00 para R$ 249,00."),
            (Task("Arrumar os downloads", "Separe os downloads por tipo.", when="weekly", day=4, at="17:30"), 60 * 24 * 3,
             "42 arquivos separados em cinco pastas.")):
        saved = store.save(task)
        at = (today - timedelta(minutes=ago)).timestamp()
        store.change(lambda found, key=saved.id, run={"at": at, "state": "ok", "why": "", "text": text}: [
            t if t.id != key else dataclasses.replace(t, runs=[run]) for t in found])


def lineup(path: Path, pump) -> None:
    """Os modelos do Piu lado a lado, com o nome de cada um, num cartão escuro."""
    from PySide6.QtCore import QPoint, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QImage, QPainter, QRegion
    from PySide6.QtWidgets import QWidget

    from piu import ui
    from piu.look import DESIGNS, Look
    from piu.mascot import MascotWidget

    ratio, cell, label = 2, 170, 34
    width, height = cell * len(DESIGNS) + 40, 200 + label + 40
    image = QImage(width * ratio, height * ratio, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(ui.BG))
    p.drawRoundedRect(QRectF(0, 0, width, height), 22, 22)
    font = QFont("Segoe UI")
    font.setPixelSize(17)
    font.setWeight(QFont.Weight.DemiBold)
    p.setFont(font)
    for index, key in enumerate(DESIGNS):
        mascot = MascotWidget(scale=1.35, look=Look(design=key))
        mascot._timer.stop()
        mascot.set_mood("happy" if index % 3 == 1 else "idle")
        mascot.set_light("cyan")
        pump(0.05)
        left = 20 + index * cell + (cell - mascot.width()) / 2
        top = 24 + (200 - mascot.height())
        p.save()
        p.translate(left, top)
        mascot.render(p, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
        p.restore()
        p.setPen(QColor(ui.TEXT if key == "piu" else ui.MUTED))
        p.drawText(QRectF(20 + index * cell, 24 + 200 + 6, cell, label), Qt.AlignmentFlag.AlignCenter, DESIGNS[key])
        p.setPen(Qt.PenStyle.NoPen)
    p.end()
    image.save(str(path))
    print(f"gravada: {path.name}")


def main() -> int:
    args = [arg for arg in sys.argv[1:] if arg != INNER]
    target = Path(args[0]) if args else ROOT / "docs" / "img"
    return inside(target) if INNER in sys.argv else outside(target)


if __name__ == "__main__":
    sys.exit(main())
