"""Teste do motor de gestos com mãos sintéticas: câmera e detector simulados.

Verifica o laço completo (quadro -> detector -> lógica -> eventos): a moldura com as duas mãos e o
passar a mão viram eventos para o mascote, as poses seguradas chegam ao Claude, a pergunta por gesto
funciona, e nada disso mexe no mouse do Windows.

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

from claude_gesture_mcp import gesture_logic, gestures, win32_input  # noqa: E402
from claude_gesture_mcp.config import Settings  # noqa: E402
from claude_gesture_mcp.gestures import GestureEngine  # noqa: E402
from claude_gesture_mcp.safety import ControlState  # noqa: E402
from test_logic import FIST, OPEN, frame_hands, hand  # noqa: E402

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))
    print(f"{'ok   ' if ok else 'FALHA'} {name}" + (f"  [{detail}]" if detail and not ok else ""))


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
    import mediapipe as mp

    script = Script()
    mp.tasks.vision.HandLandmarker.create_from_options = staticmethod(lambda _opts: script)

    settings = Settings(gesture_show_preview=False)
    state = ControlState(priority_seconds=1.0, log_dir=tempfile.mkdtemp(prefix="cgm-test-"))
    camera = FakeCamera()
    engine = GestureEngine(settings, camera, state)
    previews: list = []
    engine.frame_sink = previews.append

    def wait_frames(n: int) -> None:
        target = script.frames + n
        deadline = time.monotonic() + 10
        while script.frames < target and time.monotonic() < deadline:
            time.sleep(0.01)

    def events(kind: str, since: int = 0) -> list[dict]:
        return [e for e in engine.events_since(since) if e["type"] == kind]

    def last_id() -> int:
        seen = engine.events_since(0)
        return seen[-1]["id"] if seen else 0

    def swipe(x0: float, x1: float, shape=OPEN, frames: int = 9) -> None:
        """Passa a mão de x0 a x1 (posição no quadro da câmera) em ``frames`` quadros."""
        for i in range(frames + 1):
            script.hands = [hand(shape, dx=x0 + (x1 - x0) * i / frames - 0.5)]
            wait_frames(1)
        wait_frames(3)
        script.hands = []
        wait_frames(3)

    try:
        engine.start(show_preview=True)
        check("motor inicia com câmera e detector simulados", engine.running and camera.users == 1)

        # ------------------------------------------------------------ poses
        script.hands = [hand(OPEN)]
        wait_frames(20)
        st = engine.snapshot_state()
        check("estado mostra a mão aberta", st["pose"] == "open_palm" and st["hands"] == 1, str(st))
        check("pose segurada vira evento para o Claude",
              [e["pose"] for e in events("pose")] == ["open_palm"], str(events("pose")))
        check("estado não fala mais em controle do mouse", "control_enabled" not in st and "alt_mode" not in st)
        check("o preview recebe os quadros da câmera", len(previews) > 3, str(len(previews)))

        # ---------------------------------------------------------- moldura
        script.hands = []
        wait_frames(4)
        # Num PC mais lento, a mão aberta de antes chega a abrir o menu de gestos, e o aviso dele fica
        # 1,5 s na linha de estado. A moldura só é conferida depois que ele some.
        for _ in range(60):
            if "Menu de gestos" not in engine.snapshot_state()["status"]:
                break
            wait_frames(2)
        mark = last_id()
        script.hands = frame_hands()
        wait_frames(8)
        st = engine.snapshot_state()
        check("moldura em formação aparece no estado", st["framing"] and "segure" in st["status"], str(st))
        check("moldura não dispara antes de ser segurada", not events("frame", mark))
        wait_frames(40)
        check("moldura segurada dispara uma captura, uma vez só", len(events("frame", mark)) == 1,
              str(events("frame", mark)))
        box, scale, pose, frame = engine.live()
        check("o quadro ao vivo traz a moldura e o tamanho das mãos, para a marcação da tela",
              box is not None and len(box) == 4 and scale > 0 and frame > 0, str((box, scale, pose, frame)))
        wait_frames(3)
        check("o número do quadro ao vivo avança a cada quadro", engine.live()[3] > frame)
        script.hands = []
        wait_frames(25)
        script.hands = frame_hands()
        wait_frames(30)
        check("refazer a moldura captura de novo", len(events("frame", mark)) == 2, str(events("frame", mark)))
        script.hands = []
        wait_frames(40)
        check("sem moldura, o quadro ao vivo não traz região", engine.live()[0] is None and engine.live()[1] == 0.0,
              str(engine.live()))

        # ------------------------------------------------ mão aberta parada
        mark = last_id()
        script.hands = [hand(OPEN)]
        wait_frames(10)
        check("mão aberta ainda não segurada não chama o menu de gestos", not events("palm", mark))
        wait_frames(45)
        check("mão aberta parada chama o menu de gestos, uma vez só", len(events("palm", mark)) == 1,
              str(events("palm", mark)))
        script.hands = []
        wait_frames(20)

        # ----------------------------------------------------- passar a mão
        mark = last_id()
        swipe(0.2, 0.8)
        got = [e["direction"] for e in events("swipe", mark)]
        check("mão passando para a esquerda do usuário vira evento", got == ["left"], str(got))
        wait_frames(45)  # espera entre uma passada e outra
        mark = last_id()
        swipe(0.8, 0.2)
        got = [e["direction"] for e in events("swipe", mark)]
        check("mão passando para a direita do usuário vira evento", got == ["right"], str(got))
        wait_frames(45)
        mark = last_id()
        swipe(0.2, 0.8, shape=FIST)
        check("mão fechada passando não conta", not events("swipe", mark), str(events("swipe", mark)))

        # ------------------------------------------------- pergunta por gesto
        mark = last_id()
        answer: dict = {}
        t = threading.Thread(target=lambda: answer.setdefault("pose", engine.ask({"open_palm", "fist"}, 6.0)))
        t.start()
        time.sleep(0.2)
        script.hands = frame_hands()
        wait_frames(30)
        check("durante a pergunta a moldura não captura a tela", not events("frame", mark), str(events("frame", mark)))
        script.hands = [hand(OPEN)]
        t.join(8)
        check("pergunta por gesto devolve a pose segurada", answer.get("pose") == "open_palm", str(answer))
        check("durante a pergunta a mão aberta responde, não chama o menu", not events("palm", mark),
              str(events("palm", mark)))

        # ------------------------------------------------------- sem mouse
        check("os gestos não seguram botão nenhum", not win32_input.held_buttons(), str(win32_input.held_buttons()))
        check("o motor e a lógica dos gestos nem carregam o módulo de mouse e teclado",
              not hasattr(gestures, "win32_input") and not hasattr(gesture_logic, "win32_input")
              and not hasattr(gestures, "screen"))

        engine.stop()
        check("parar o motor libera a câmera", not engine.running and camera.users == 0,
              f"usuários da câmera: {camera.users}")
    finally:
        engine.stop()

    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} verificações passaram")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
