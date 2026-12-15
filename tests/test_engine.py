"""Teste do motor de gestos com mão sintética: câmera e detector simulados, mouse real.

Verifica o laço completo (lógica -> SendInput) contra uma janela de teste própria:
o cursor segue o indicador, o gesto de clique aciona um botão de verdade, o punho
segura o botão do mouse e o Claude tem prioridade sobre os gestos.

ATENÇÃO: move o mouse por ~8 s. Não toque no mouse durante o teste.

Rodar:  .venv\\Scripts\\python.exe tests\\test_engine.py
"""

from __future__ import annotations

import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import numpy as np  # noqa: E402

from claude_gesture_mcp import screen, win32_input  # noqa: E402
from claude_gesture_mcp.config import Settings  # noqa: E402
from claude_gesture_mcp.gestures import GestureEngine  # noqa: E402
from claude_gesture_mcp.safety import ControlState  # noqa: E402
from smoke_mcp import TestWindow, check, results  # noqa: E402
from test_logic import FIST, LEFT_CLICK, OPEN, hand  # noqa: E402


class FakeCamera:
    """Entrega quadros pretos a 30 fps."""

    def __init__(self) -> None:
        self.users = 0
        self._id = 0
        self._frame = np.zeros((480, 640, 3), dtype=np.uint8)

    @property
    def active(self) -> bool:
        return self.users > 0

    def acquire(self) -> None:
        self.users += 1

    def release(self) -> None:
        self.users -= 1

    def read(self, newer_than: int = 0, timeout: float = 2.0):
        time.sleep(1 / 30)
        self._id += 1
        return self._frame, self._id


class Script:
    """O que o detector falso "vê" em cada quadro."""

    def __init__(self) -> None:
        self.hands: list = []
        self.frames = 0

    def detect_for_video(self, _image, _ts):
        self.frames += 1
        return type("Result", (), {"hand_landmarks": self.hands})()

    def close(self) -> None:
        pass


def main() -> None:
    win32_input.enable_dpi_awareness()
    import mediapipe as mp

    script = Script()
    mp.tasks.vision.HandLandmarker.create_from_options = staticmethod(lambda _opts: script)

    settings = Settings(gesture_show_preview=False)
    state = ControlState(priority_seconds=1.0, log_dir=tempfile.mkdtemp(prefix="cgm-test-"))
    camera = FakeCamera()
    engine = GestureEngine(settings, camera, state)
    rect = screen.monitor_rect(None)
    margin = settings.gesture_frame_margin

    def pose_at(px: float, py: float, overrides=OPEN) -> list:
        """Mão com o indicador apontando para o pixel (px, py) do monitor primário."""
        nx = (px - rect["left"]) / (rect["width"] - 1)
        ny = (py - rect["top"]) / (rect["height"] - 1)
        cam_x = 1 - (margin + nx * (1 - 2 * margin))
        cam_y = margin + ny * (1 - 2 * margin)
        return [hand(overrides, dx=cam_x - 0.43, dy=cam_y - 0.38)]

    def wait_frames(n: int) -> None:
        target = script.frames + n
        deadline = time.monotonic() + 10
        while script.frames < target and time.monotonic() < deadline:
            time.sleep(0.01)

    start = win32_input.get_cursor_pos()
    win = TestWindow()
    try:
        time.sleep(0.4)
        bx, by = win.geom["btn"]
        ex, ey = win.geom["entry"]

        engine.start(show_preview=False, control=True)
        check("motor inicia com câmera e detector simulados", engine.running and camera.users == 1)

        script.hands = pose_at(bx, by)
        wait_frames(45)
        cx, cy = win32_input.get_cursor_pos()
        check("cursor segue o indicador até o alvo", abs(cx - bx) <= 3 and abs(cy - by) <= 3,
              f"cursor ({cx}, {cy}), alvo ({bx}, {by})")

        script.hands = pose_at(bx, by, LEFT_CLICK)
        wait_frames(4)
        script.hands = pose_at(bx, by)
        wait_frames(6)
        check("gesto médio + polegar clica no botão real", win.clicked == 1, f"cliques recebidos: {win.clicked}")
        types = [e["type"] for e in engine.events_since(0)]
        check("evento de clique registrado para o Claude", "click" in types, str(types[-6:]))

        script.hands = pose_at(bx, by, FIST)
        wait_frames(5)
        check("punho fechado segura o botão esquerdo", win32_input.held_buttons() == {"left"},
              str(win32_input.held_buttons()))
        cx2, cy2 = win32_input.get_cursor_pos()
        check("cursor não salta ao fechar a mão", abs(cx2 - cx) <= 3 and abs(cy2 - cy) <= 3,
              f"antes ({cx}, {cy}), depois ({cx2}, {cy2})")
        script.hands = pose_at(bx, by)
        wait_frames(5)
        check("abrir a mão solta o botão", not win32_input.held_buttons() and win.clicked == 2,
              f"botões presos: {win32_input.held_buttons()}, cliques: {win.clicked}")

        # Prioridade do Claude: enquanto ele age, a mão não move o cursor.
        with state.acting("teste"):
            win32_input.move_to(ex, ey)
            script.hands = pose_at(bx, by)
            wait_frames(12)
            cx3, cy3 = win32_input.get_cursor_pos()
            check("Claude agindo: os gestos não disputam o mouse", (cx3, cy3) == (ex, ey),
                  f"cursor ({cx3}, {cy3}), deixado pelo Claude em ({ex}, {ey})")
        wait_frames(8)
        check("logo após a ação do Claude os gestos ainda esperam", win32_input.get_cursor_pos() == (ex, ey))
        time.sleep(1.1)
        wait_frames(45)
        cx4, cy4 = win32_input.get_cursor_pos()
        check("passada a prioridade, a mão retoma o cursor", abs(cx4 - bx) <= 3 and abs(cy4 - by) <= 3,
              f"cursor ({cx4}, {cy4})")

        # Pausa pelo atalho global: punho fechado não pode segurar nada.
        state.set_paused(True)
        script.hands = pose_at(bx, by, FIST)
        wait_frames(8)
        check("controle pausado: punho não segura botão", not win32_input.held_buttons())
        state.set_paused(False)
        script.hands = pose_at(bx, by)
        wait_frames(5)

        # Pergunta por gesto: o motor confirma a pose segurada.
        answer: dict = {}
        t = threading.Thread(target=lambda: answer.setdefault("pose", engine.ask({"open_palm", "fist"}, 6.0)))
        t.start()
        time.sleep(0.2)
        script.hands = pose_at(bx, by, OPEN)
        t.join(8)
        check("pergunta por gesto devolve a pose segurada", answer.get("pose") == "open_palm", str(answer))

        # Mão some com o punho fechado: nada pode ficar preso.
        script.hands = pose_at(bx, by, FIST)
        wait_frames(5)
        held = win32_input.held_buttons()
        script.hands = []
        wait_frames(4)
        check("mão sai do quadro: botão é solto", held == {"left"} and not win32_input.held_buttons(),
              f"durante: {held}, depois: {win32_input.held_buttons()}")

        script.hands = pose_at(bx, by, FIST)
        wait_frames(5)
        engine.stop()
        check("parar o motor solta o botão e libera a câmera",
              not engine.running and not win32_input.held_buttons() and camera.users == 0,
              f"botões: {win32_input.held_buttons()}, usuários da câmera: {camera.users}")
    finally:
        engine.stop()
        win32_input.release_all()
        win.close()
        win32_input.move_to(*start)

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} verificações passaram")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
