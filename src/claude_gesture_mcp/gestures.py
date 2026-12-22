"""Motor de gestos: câmera -> MediaPipe -> lógica -> eventos.

Roda numa thread própria. Não mexe no mouse nem no teclado: só avisa o que o usuário fez com as
mãos (moldura, passar a mão, pose segurada). Quem decide o que fazer com cada gesto é o mascote.
Também guarda a pose atual para o Claude consultar e responde perguntas por gesto (``ask``).
"""

from __future__ import annotations

import collections
import ctypes
import sys
import threading
import time
from ctypes import wintypes

from .camera import Camera, CameraError
from .config import Settings
from .gesture_logic import (
    COLORS,
    GestureLogic,
    HandFeatures,
    PoseHold,
    StepResult,
    analyze_hand,
    dominant_hand,
)
from .safety import ControlState

PREVIEW_TITLE = "Claude Gesture"

POSE_PT = {
    "thumbs_up": "joinha (polegar para cima)",
    "thumbs_down": "polegar para baixo",
    "thumb_side": "polegar para o lado",
    "open_palm": "mão aberta",
    "fist": "punho fechado",
    "pointing": "apontando (indicador)",
    "victory": "dois dedos (V)",
    "three": "três dedos",
    "four": "quatro dedos",
    "rock": "indicador + mínimo",
    "pinky": "mínimo",
    "other": "outra",
}


class GestureError(RuntimeError):
    pass


class GestureEngine:
    def __init__(self, settings: Settings, camera: Camera, state: ControlState) -> None:
        self.settings = settings
        self.camera = camera
        self.state = state
        self.logic = GestureLogic()

        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._started = threading.Event()
        self._error: str | None = None
        self._lifecycle = threading.Lock()

        self.show_preview = settings.gesture_show_preview
        self.fps = 0.0

        self._cond = threading.Condition()
        self._events: collections.deque = collections.deque(maxlen=200)
        self._event_seq = 0
        self._hand: HandFeatures | None = None
        self._hands_count = 0
        self._status = "Parado"
        self._ask: dict | None = None
        self._box: tuple | None = None  # moldura em formação e quanto dela já foi segurado
        self._progress = 0.0
        self._scale = 0.0  # tamanho das mãos da moldura
        self._frames = 0  # quadros analisados, para quem lê ``live`` saber se há um novo
        self._preview_open = False
        self._color = "gray"
        # Dentro do mascote: recebe o quadro do preview (RGB, espelhado) ou None quando ele fecha.
        self.frame_sink = None
        self._sink_t = 0.0

    def grab_frame(self):
        """Um quadro da câmera (BGR, sem espelhar), com o motor ligado ou não."""
        if self.running:
            frame, _ = self.camera.read(timeout=2.0)
            if frame is None:
                raise CameraError("A câmera não enviou imagem.")
            return frame.copy()
        return self.camera.snapshot()

    def cancel_ask(self) -> None:
        """Encerra a pergunta por gesto em andamento, sem resposta."""
        request = self._ask
        if request is not None:
            request["done"].set()

    # ------------------------------------------------------------ ciclo ----
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, show_preview: bool | None = None, timeout: float = 25.0) -> None:
        with self._lifecycle:
            if show_preview is not None:
                self.show_preview = show_preview
            if self.running:
                return
            self._stop.clear()
            self._started.clear()
            self._error = None
            self.logic = GestureLogic()
            self._thread = threading.Thread(target=self._run, name="gestures", daemon=True)
            self._thread.start()
            self._started.wait(timeout)
            if self._error:
                raise GestureError(self._error)
            if not self._started.is_set():
                raise GestureError("O motor de gestos demorou demais para iniciar.")

    def stop(self) -> None:
        with self._lifecycle:
            thread = self._thread
            if not thread:
                return
            self._stop.set()
            thread.join(timeout=5)
            self._thread = None

    def toggle(self) -> bool:
        """Liga/desliga o motor (atalho global). Retorna True se ficou ligado."""
        if self.running:
            self.stop()
            return False
        # Religar pelo atalho traz o preview de volta, mesmo que tenha sido fechado no X.
        self.start(show_preview=self.settings.gesture_show_preview)
        return True

    # ---------------------------------------------------------- eventos ----
    def _emit(self, kind: str, **detail) -> None:
        with self._cond:
            self._event_seq += 1
            self._events.append({"id": self._event_seq, "t": time.time(), "type": kind, **detail})
            self._cond.notify_all()

    def events_since(self, last_id: int = 0) -> list[dict]:
        with self._cond:
            return [e for e in self._events if e["id"] > last_id]

    @property
    def last_event_id(self) -> int:
        return self._event_seq

    def wait_event(self, last_id: int, timeout: float, kinds: set[str] | None = None) -> list[dict]:
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                found = [e for e in self._events if e["id"] > last_id and (not kinds or e["type"] in kinds)]
                if found:
                    return found
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self.running:
                    return []
                self._cond.wait(min(remaining, 0.5))

    def ask(self, accepted: set[str], timeout: float, prompt: str = "") -> str | None:
        """Espera o usuário segurar uma das poses aceitas. Enquanto isso, os outros gestos não valem."""
        if not self.running:
            raise GestureError("O motor de gestos não está ligado.")
        request = {"accepted": accepted, "hold": PoseHold(), "answer": None, "done": threading.Event(),
                   "prompt": prompt}
        with self._cond:
            if self._ask is not None:
                raise GestureError("Já existe uma pergunta por gesto em andamento.")
            self._ask = request
        try:
            deadline = time.monotonic() + timeout
            while not request["done"].wait(0.2):
                if time.monotonic() >= deadline or not self.running:
                    break
            return request["answer"]
        finally:
            with self._cond:
                self._ask = None

    def live(self) -> tuple:
        """O último quadro, para quem acompanha as mãos ao vivo (a marcação da tela):
        (moldura no quadro da câmera ou None, tamanho das mãos da moldura, pose da mão, número do quadro)."""
        hand = self._hand
        return self._box, self._scale, hand.pose if hand else None, self._frames

    def snapshot_state(self) -> dict:
        hand = self._hand
        return {
            "running": self.running,
            "preview": self.show_preview and self._preview_open,
            "show_preview": self.show_preview,
            "color": self._color,
            "ask_prompt": (self._ask or {}).get("prompt") or None,
            "fps": round(self.fps, 1),
            "status": self._status,
            "framing": self._box is not None,
            "hands": self._hands_count,
            "pose": hand.pose if hand else None,
            "fingers_up": hand.fingers_up if hand else None,
            "fingers": dict(hand.fingers) if hand else None,
            "error": self._error,
        }

    # ------------------------------------------------------------ thread ----
    def _run(self) -> None:
        acquired = False
        landmarker = None
        try:
            import cv2
            import mediapipe as mp

            try:
                with open(self.settings.model_path, "rb") as fh:
                    model = fh.read()
            except OSError as exc:
                raise GestureError(f"Modelo de mãos não encontrado: {exc}") from exc
            vision = mp.tasks.vision
            landmarker = vision.HandLandmarker.create_from_options(
                vision.HandLandmarkerOptions(
                    base_options=mp.tasks.BaseOptions(model_asset_buffer=model),
                    running_mode=vision.RunningMode.VIDEO,
                    num_hands=2,
                    min_hand_detection_confidence=self.settings.gesture_confidence,
                    min_hand_presence_confidence=self.settings.gesture_confidence,
                )
            )
            self.camera.acquire()
            acquired = True
        except Exception as exc:
            self._error = str(exc) if isinstance(exc, (GestureError, CameraError)) else f"{type(exc).__name__}: {exc}"
            self._status = "Erro"
            self._started.set()
            if landmarker is not None:
                landmarker.close()
            return

        self._status = "Aguardando mãos..."
        self._emit("engine", state="started")
        self._started.set()

        frame_id = 0
        last_ts = 0
        t0 = time.monotonic()
        fps_t, fps_n = t0, 0
        last_pose: str | None = None
        pose_frames = 0

        try:
            while not self._stop.is_set():
                frame, frame_id = self.camera.read(newer_than=frame_id, timeout=1.0)
                if frame is None:
                    continue

                now = time.monotonic()
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                ts = max(int((now - t0) * 1000), last_ts + 1)
                last_ts = ts
                result = landmarker.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ts)
                hands = result.hand_landmarks or []

                ask = self._ask
                if ask is not None:
                    # Numa pergunta só a resposta interessa: moldura e passar a mão ficam de fora.
                    res = StepResult()
                    if hands:
                        res.hand = analyze_hand(hands[dominant_hand(hands)])
                        res.status, res.color = "Mão à vista", "cyan"
                    self.logic.reset()
                else:
                    res = self.logic.step(hands, now)
                self._hand = res.hand
                self._hands_count = len(hands)
                self._box, self._progress, self._scale = res.box, res.progress, res.scale
                self._frames += 1
                for event in res.events:
                    if event[0] == "frame":
                        self._emit("frame")
                    elif event[0] == "swipe":
                        self._emit("swipe", direction=event[1])
                    elif event[0] == "palm":
                        self._emit("palm")

                # Pose estável -> evento para o Claude
                pose = res.hand.pose if res.hand else None
                if pose == last_pose:
                    pose_frames += 1
                    if pose_frames == 12 and pose:
                        self._emit("pose", pose=pose, fingers_up=res.hand.fingers_up)
                else:
                    last_pose, pose_frames = pose, 1

                status, color = res.status, res.color
                if ask is not None:
                    answer = ask["hold"].update(pose, ask["accepted"])
                    status, color = "Claude perguntou: responda com um gesto", "orange"
                    if answer and not ask["done"].is_set():
                        ask["answer"] = answer
                        ask["done"].set()
                self._status = status
                self._color = color

                fps_n += 1
                if now - fps_t >= 1.0:
                    self.fps = fps_n / (now - fps_t)
                    fps_t, fps_n = now, 0

                self._draw(cv2, frame, res, status, color, ask)
        except CameraError as exc:
            self._error = str(exc)
        except Exception as exc:
            self._error = f"{type(exc).__name__}: {exc}"
            print(f"[claude-gesture] motor de gestos parou: {self._error}", file=sys.stderr)
        finally:
            try:
                landmarker.close()
            except Exception:
                pass
            if acquired:
                self.camera.release()
            self._close_preview(cv2)
            self._hand = None
            self._hands_count = 0
            self._box, self._progress, self._scale = None, 0.0, 0.0
            self._status = "Erro" if self._error else "Parado"
            self._color = "gray"
            self._emit("engine", state="stopped", error=self._error)

    # ----------------------------------------------------------- preview ----
    def _draw(self, cv2, frame, res: StepResult, status: str, color: str, ask: dict | None) -> None:
        import numpy as np
        from PIL import Image, ImageDraw

        hand = res.hand
        view = frame.copy()
        h, w = view.shape[:2]
        if hand is not None:
            for p in hand.lm:
                cv2.circle(view, (int(p.x * w), int(p.y * h)), 4, (255, 255, 0), -1)  # ciano em BGR
        if res.box is not None:  # a moldura: amarela enquanto arma, verde quando dispara
            x1, y1, x2, y2 = res.box
            done = res.progress >= 1.0
            cv2.rectangle(view, (int(x1 * w), int(y1 * h)), (int(x2 * w), int(y2 * h)),
                          (0, 255, 0) if done else (0, 255, 255), 4 if done else 2)
        view = cv2.flip(view, 1)

        if not self.show_preview:
            if self._preview_open:
                self._close_preview(cv2)
            return

        pw = max(200, int(self.settings.gesture_preview_width * _dpi_scale()))
        ph = int(pw * h / w)
        small = cv2.resize(view, (pw, ph), interpolation=cv2.INTER_AREA)
        sink = self.frame_sink
        if sink is not None:  # o mascote desenha o estado; aqui vai só a imagem, a ~15 fps
            self._preview_open = True
            now = time.monotonic()
            if now - self._sink_t >= 0.066:
                self._sink_t = now
                sink(np.ascontiguousarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB)))
            return
        img = Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB))
        draw = ImageDraw.Draw(img, "RGBA")
        font = _font(max(12, pw // 26))
        rgb = COLORS.get(color, COLORS["cyan"])
        lines = [status]
        if ask is not None and ask.get("prompt"):
            lines.append(ask["prompt"][:60])
        claude = self.state.last_action_text()
        if claude and ask is None:
            lines.append(f"Claude: {claude}"[:60])
        line_h = font.size + 6
        draw.rectangle((0, 0, pw, line_h * len(lines) + 6), fill=(0, 0, 0, 170))
        for i, line in enumerate(lines):
            draw.text((26 if i == 0 else 8, 4 + i * line_h), line, font=font, fill=rgb if i == 0 else (255, 255, 255))
        draw.ellipse((7, 7, 19, 19), fill=rgb)
        if hand is not None:
            label = POSE_PT.get(hand.pose, hand.pose)
            draw.rectangle((0, ph - line_h - 4, pw, ph), fill=(0, 0, 0, 150))
            draw.text((8, ph - line_h - 1), f"{label} | dedos: {hand.fingers_up}", font=font, fill=(255, 255, 255))
        out = cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)

        try:
            if not self._preview_open:
                cv2.namedWindow(PREVIEW_TITLE, cv2.WINDOW_AUTOSIZE)
                cv2.imshow(PREVIEW_TITLE, out)
                cv2.waitKey(1)
                _style_preview(pw, ph)
                self._preview_open = True
            elif cv2.getWindowProperty(PREVIEW_TITLE, cv2.WND_PROP_VISIBLE) < 1:
                # O usuário fechou a janela: respeita e segue sem preview.
                self.show_preview = False
                self._preview_open = False
                return
            else:
                cv2.imshow(PREVIEW_TITLE, out)
            cv2.waitKey(1)
        except cv2.error:
            self.show_preview = False
            self._preview_open = False

    def _close_preview(self, cv2) -> None:
        if self._preview_open and self.frame_sink is not None:
            self._preview_open = False
            self.frame_sink(None)
            return
        if self._preview_open:
            try:
                cv2.destroyWindow(PREVIEW_TITLE)
                cv2.waitKey(1)
            except Exception:
                pass
            self._preview_open = False


# -------------------------------------------------------------- helpers ----

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
_user32.FindWindowW.restype = wintypes.HWND
_user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
_user32.GetWindowLongW.restype = wintypes.LONG
_user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
_user32.SetWindowPos.argtypes = (
    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
)
_user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
_user32.SystemParametersInfoW.argtypes = (wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT)

_fonts: dict[int, object] = {}


def _font(size: int):
    from PIL import ImageFont

    if size not in _fonts:
        try:
            _fonts[size] = ImageFont.truetype("segoeui.ttf", size)
        except OSError:
            _fonts[size] = ImageFont.load_default(size)
    return _fonts[size]


def _dpi_scale() -> float:
    try:
        return max(1.0, _user32.GetDpiForSystem() / 96.0)
    except (AttributeError, OSError):
        return 1.0


def _style_preview(width: int, height: int) -> None:
    """Deixa o preview sempre visível, fora da barra de tarefas e sem roubar o foco."""
    hwnd = _user32.FindWindowW(None, PREVIEW_TITLE)
    if not hwnd:
        return
    GWL_EXSTYLE = -20
    WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x8, 0x80, 0x08000000
    style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
    work = wintypes.RECT()
    _user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0)  # área útil do monitor primário
    win = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(win))
    w, h = win.right - win.left, win.bottom - win.top
    x = work.right - w - 16
    y = work.bottom - h - 16
    HWND_TOPMOST = wintypes.HWND(-1)
    SWP_NOSIZE, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x1, 0x10, 0x20
    _user32.SetWindowPos(hwnd, HWND_TOPMOST, x, y, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED)
