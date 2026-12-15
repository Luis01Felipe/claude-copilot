"""Lógica de gestos, portada de ``gesture-controls/src/hand-tracking/hand-tracker-3d.js``.

Este módulo é puro: recebe os 21 pontos da mão (MediaPipe) e devolve ações.
Não acessa câmera, mouse nem tela, então pode ser testado com pontos sintéticos.

Os limiares de reconhecimento (0.45 da escala da mão, 0.4 do limiar para clique,
0.8 para o polegar, 0.008 de estabilidade do pulso, esperas de 40 e 25 quadros,
0.002 de profundidade) são os do original e não devem ser alterados sem retestar.

Adaptações para controlar o Windows em vez de um visualizador 3D:

* A mão que comanda é sempre a maior do quadro (a mais próxima da câmera). O
  original desenhava a mão dominante, mas lia os gestos de ``hands[0]``.
* O punho fechado segura um botão real do mouse. Para o cursor não saltar do
  indicador para o centro da palma no momento em que o botão desce, o arrasto
  guarda o deslocamento entre os dois pontos.
* O "ímã" de botões dependia do DOM e não existe aqui.
* A pinça gera rolagem da roda do mouse com ganho configurável.
* ``frame_margin`` ignora a borda do quadro da câmera para os cantos da tela
  ficarem alcançáveis.
* O arrasto só solta depois de alguns quadros seguidos sem punho (ou quando a mão
  abre de vez). Com a mão fechada o MediaPipe estima pontas de dedo escondidas, e o
  punho "piscava" várias vezes por segundo, largando o que estava sendo arrastado.
* Punho fechado nunca conta como clique, e não há clique durante um arrasto.
* Durante a pinça o cursor fica parado, para a rolagem não trocar de alvo.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Sequence

# Índices do MediaPipe Hands
WRIST = 0
THUMB_CMC, THUMB_MCP, THUMB_IP, THUMB_TIP = 1, 2, 3, 4
INDEX_MCP, INDEX_PIP, INDEX_TIP = 5, 6, 8
MIDDLE_MCP, MIDDLE_PIP, MIDDLE_TIP = 9, 10, 12
RING_MCP, RING_PIP, RING_TIP = 13, 14, 16
PINKY_MCP, PINKY_PIP, PINKY_TIP = 17, 18, 20

MACRO_COOLDOWN_FRAMES = 40
CLICK_COOLDOWN_FRAMES = 25
WRIST_STABLE_DELTA = 0.008
DEPTH_DEADZONE = 0.002

COLORS = {
    "cyan": (0, 255, 255),
    "pink": (255, 0, 255),
    "lime": (0, 255, 0),
    "magenta": (255, 0, 200),
    "yellow": (255, 255, 0),
    "red": (255, 40, 40),
    "orange": (255, 165, 0),
    "gray": (150, 150, 150),
}


def dist3(a: Any, b: Any) -> float:
    return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2)


@dataclass
class HandFeatures:
    lm: Sequence[Any]
    is_pinching: bool
    is_fist: bool
    is_thumb_out_macro: bool
    hand_size_2d: float
    is_click_left: bool
    is_click_right: bool
    fingers: dict[str, bool]  # dedo estendido?
    pose: str
    # Distância polegar -> ponta do dedo dividida pelo limiar (0.45 da escala da mão).
    # Pinça/punho quando < 1.0; clique quando < click_ratio (0.4 no original).
    index_ratio: float = 9.0
    middle_ratio: float = 9.0
    ring_ratio: float = 9.0

    @property
    def index_tip(self) -> Any:
        return self.lm[INDEX_TIP]

    @property
    def palm_center(self) -> Any:
        return self.lm[MIDDLE_MCP]

    @property
    def wrist(self) -> tuple[float, float]:
        return self.lm[WRIST].x, self.lm[WRIST].y

    @property
    def fingers_up(self) -> int:
        return sum(self.fingers.values())


def _classify_pose(lm: Sequence[Any], fingers: dict[str, bool], is_fist: bool) -> str:
    """Nome da pose mostrada ao Claude. Não participa do controle do mouse."""
    idx, mid, ring, pinky, thumb = (
        fingers["index"], fingers["middle"], fingers["ring"], fingers["pinky"], fingers["thumb"],
    )
    four = (idx, mid, ring, pinky)
    if not any(four):
        if thumb:
            vx = lm[THUMB_TIP].x - lm[THUMB_MCP].x
            vy = lm[THUMB_TIP].y - lm[THUMB_MCP].y
            norm = math.hypot(vx, vy) or 1e-6
            if vy / norm < -0.6:
                return "thumbs_up"
            if vy / norm > 0.6:
                return "thumbs_down"
            return "thumb_side"
        return "fist"
    if all(four):
        return "open_palm" if thumb else "four"
    if four == (True, False, False, False):
        return "pointing"
    if four == (True, True, False, False):
        return "victory"
    if four == (True, True, True, False):
        return "three"
    if four == (True, False, False, True):
        return "rock"
    if four == (False, False, False, True):
        return "pinky"
    return "fist" if is_fist else "other"


def analyze_hand(lm: Sequence[Any], click_ratio: float = 0.4) -> HandFeatures:
    """Extrai os gestos de uma mão. Mesmas contas do ``predict()`` original."""
    wrist = lm[WRIST]
    d8 = dist3(lm[INDEX_TIP], lm[THUMB_TIP])
    d12 = dist3(lm[MIDDLE_TIP], lm[THUMB_TIP])
    d16 = dist3(lm[RING_TIP], lm[THUMB_TIP])
    scale = dist3(wrist, lm[MIDDLE_MCP])
    thresh = scale * 0.45
    hand_size_2d = math.hypot(wrist.x - lm[MIDDLE_MCP].x, wrist.y - lm[MIDDLE_MCP].y)

    # Dedo fechado: a ponta está mais perto do pulso do que a base do dedo.
    index_curled = dist3(lm[INDEX_TIP], wrist) < dist3(lm[INDEX_MCP], wrist)
    middle_curled = dist3(lm[MIDDLE_TIP], wrist) < dist3(lm[MIDDLE_MCP], wrist)
    ring_curled = dist3(lm[RING_TIP], wrist) < dist3(lm[RING_MCP], wrist)
    thumb_extended = dist3(lm[THUMB_TIP], lm[MIDDLE_MCP]) > scale * 0.8
    is_thumb_out_macro = index_curled and middle_curled and ring_curled and thumb_extended and d8 > thresh

    is_pinching = d8 < thresh
    is_fist = d8 < thresh and d12 < thresh

    def extended(tip: int, pip: int) -> bool:
        return dist3(lm[tip], wrist) > dist3(lm[pip], wrist) * 1.1

    fingers = {
        "thumb": thumb_extended,
        "index": extended(INDEX_TIP, INDEX_PIP),
        "middle": extended(MIDDLE_TIP, MIDDLE_PIP),
        "ring": extended(RING_TIP, RING_PIP),
        "pinky": extended(PINKY_TIP, PINKY_PIP),
    }
    return HandFeatures(
        lm=lm,
        is_pinching=is_pinching,
        is_fist=is_fist,
        is_thumb_out_macro=is_thumb_out_macro,
        hand_size_2d=hand_size_2d,
        is_click_left=d12 < thresh * click_ratio,
        is_click_right=d16 < thresh * click_ratio,
        fingers=fingers,
        pose=_classify_pose(lm, fingers, is_fist),
        index_ratio=d8 / thresh if thresh else 9.0,
        middle_ratio=d12 / thresh if thresh else 9.0,
        ring_ratio=d16 / thresh if thresh else 9.0,
    )


def dominant_hand(hands: Sequence[Sequence[Any]]) -> int:
    """Índice da maior mão do quadro (distância pulso -> base do dedo médio)."""
    best, best_size = 0, -1.0
    for i, lm in enumerate(hands):
        size = math.hypot(lm[WRIST].x - lm[MIDDLE_MCP].x, lm[WRIST].y - lm[MIDDLE_MCP].y)
        if size > best_size:
            best, best_size = i, size
    return best


@dataclass
class StepResult:
    """Saída de um quadro. ``actions`` usa coordenadas relativas ao monitor controlado."""

    status: str = "Aguardando mãos..."
    color: str = "gray"
    hand: HandFeatures | None = None
    # ("move", x, y) | ("click", botão, x, y) | ("down", botão) | ("up", botão)
    # | ("wheel", delta) | ("mode", alternativo: bool)
    actions: list[tuple] = field(default_factory=list)


class GestureLogic:
    def __init__(
        self,
        smoothing: float = 4.0,
        frame_margin: float = 0.12,
        fist_button: str = "left",
        fist_alt_button: str = "middle",
        wheel_gain: float = 8000.0,
        click_ratio: float = 0.4,
        wrist_stable_delta: float = WRIST_STABLE_DELTA,
        click_cooldown_frames: int = CLICK_COOLDOWN_FRAMES,
        fist_release_frames: int = 5,
        depth_deadzone: float = DEPTH_DEADZONE,
        pinch_freeze: bool = True,
    ) -> None:
        self.smoothing = max(1.0, smoothing)
        self.frame_margin = min(max(frame_margin, 0.0), 0.4)
        self.fist_button = fist_button
        self.fist_alt_button = fist_alt_button
        self.wheel_gain = wheel_gain
        self.click_ratio = click_ratio
        self.wrist_stable_delta = wrist_stable_delta
        self.click_cooldown_frames = click_cooldown_frames
        self.fist_release_frames = max(0, fist_release_frames)
        self.depth_deadzone = depth_deadzone
        self.pinch_freeze = pinch_freeze
        self.last_wrist_delta = 1.0
        self._fist_miss = 0
        self._pinch_pos: tuple[float, float] | None = None

        self.width = 1920
        self.height = 1080
        self.prev_x = self.width / 2
        self.prev_y = self.height / 2
        self.active_button: str | None = None
        self.drag_offset: tuple[float, float] | None = None
        self.prev_hand_depth = 0.0
        self.prev_wrist: tuple[float, float] | None = None
        self.click_lock = False
        self.click_lock_pos: tuple[float, float] | None = None
        self.click_cooldown = 0
        self.macro_cooldown = 0
        self.alt_mode = False  # "isRotationMode" no original
        self._wheel_acc = 0.0

    def set_screen(self, width: int, height: int) -> None:
        if (width, height) != (self.width, self.height):
            self.width, self.height = width, height
            self.prev_x = min(self.prev_x, width - 1)
            self.prev_y = min(self.prev_y, height - 1)

    def sync_cursor(self, x: float, y: float) -> None:
        """Informa onde o cursor real está, para a suavização partir dali."""
        self.prev_x = min(max(x, 0), self.width - 1)
        self.prev_y = min(max(y, 0), self.height - 1)

    def _map(self, point: Any) -> tuple[float, float]:
        m = self.frame_margin
        span = 1 - 2 * m
        nx = min(max(((1 - point.x) - m) / span, 0.0), 1.0)  # câmera espelhada
        ny = min(max((point.y - m) / span, 0.0), 1.0)
        return nx * (self.width - 1), ny * (self.height - 1)

    def _set_button(self, button: str | None, actions: list[tuple]) -> None:
        if button == self.active_button:
            return
        if self.active_button:
            actions.append(("up", self.active_button))
        if button:
            actions.append(("down", button))
        self.active_button = button

    def release(self) -> list[tuple]:
        """Solta o que estiver preso (mão sumiu, controle suspenso, Claude assumiu)."""
        actions: list[tuple] = []
        self._set_button(None, actions)
        self.drag_offset = None
        self.prev_hand_depth = 0.0
        self.click_lock = False
        self.click_lock_pos = None
        self._wheel_acc = 0.0
        self._fist_miss = 0
        self._pinch_pos = None
        return actions

    def step(self, hands: Sequence[Sequence[Any]]) -> StepResult:
        res = StepResult()
        if not hands:
            res.actions = self.release()
            return res

        h = analyze_hand(hands[dominant_hand(hands)], self.click_ratio)
        res.hand = h
        status = "Movendo cursor"
        color = "cyan"

        if self.macro_cooldown > 0:
            self.macro_cooldown -= 1
        if self.click_cooldown > 0:
            self.click_cooldown -= 1

        if self.prev_wrist is None:
            wrist_delta = 1.0
        else:
            wrist_delta = math.hypot(h.wrist[0] - self.prev_wrist[0], h.wrist[1] - self.prev_wrist[1])
        self.prev_wrist = h.wrist
        self.last_wrist_delta = wrist_delta
        wrist_stable = wrist_delta < self.wrist_stable_delta

        # Punho com tolerância: durante um arrasto, alguns quadros sem punho não soltam o botão.
        clearly_open = h.fingers["index"] and h.fingers["middle"] and h.fingers["ring"]
        fist = h.is_fist
        if fist:
            self._fist_miss = 0
        elif self.active_button and not clearly_open and self._fist_miss < self.fist_release_frames:
            self._fist_miss += 1
            fist = True

        target_x, target_y = self._map(h.index_tip)

        # --- 1. Macro (polegar para o lado, mão fechada): alterna o modo do punho ---
        if h.is_thumb_out_macro and self.macro_cooldown == 0 and wrist_stable:
            self.alt_mode = not self.alt_mode
            self.macro_cooldown = MACRO_COOLDOWN_FRAMES
            res.actions.append(("mode", self.alt_mode))
        if self.alt_mode:
            status = f"Modo alternativo: punho = botão {_BUTTON_PT[self.fist_alt_button]}"
            color = "pink"

        # --- 2. Clique (prioridade máxima) ---
        is_click_intent = (
            wrist_stable
            and (h.is_click_left or h.is_click_right)
            and self.click_cooldown == 0
            and not h.is_thumb_out_macro
            and not fist  # mão fechando ou arrastando não é clique
        )
        if not is_click_intent:
            self.click_lock = False
            self.click_lock_pos = None

        if is_click_intent:
            is_right = h.is_click_right
            status = "Clique direito (anelar + polegar)" if is_right else "Clique esquerdo (médio + polegar)"
            color = "magenta" if is_right else "lime"
            self._set_button(None, res.actions)
            if not self.click_lock:
                self.click_lock = True
                self.click_lock_pos = (self.prev_x, self.prev_y)
                res.actions.append(("click", "right" if is_right else "left", self.prev_x, self.prev_y))
                self.click_cooldown = self.click_cooldown_frames
            target_x, target_y = self.click_lock_pos
            self.drag_offset = None
            self._pinch_pos = None

        # --- 3. Punho fechado: segura um botão e arrasta ---
        elif fist:
            self._pinch_pos = None
            palm_x, palm_y = self._map(h.palm_center)
            if self.drag_offset is None:
                self.drag_offset = (self.prev_x - palm_x, self.prev_y - palm_y)
            target_x = min(max(palm_x + self.drag_offset[0], 0), self.width - 1)
            target_y = min(max(palm_y + self.drag_offset[1], 0), self.height - 1)
            button = self.fist_alt_button if self.alt_mode else self.fist_button
            status = f"Arrastando (botão {_BUTTON_PT[button]})"
            color = "yellow" if self.alt_mode else "red"
            self._set_button(button, res.actions)
            self.prev_hand_depth = 0.0

        else:
            self.drag_offset = None
            self._set_button(None, res.actions)
            # --- 4. Pinça + aproximar/afastar a mão: roda do mouse ---
            if h.is_pinching and not h.is_thumb_out_macro:
                status = "Rolagem (aproxime ou afaste a mão)"
                color = "orange"
                if self.pinch_freeze:
                    if self._pinch_pos is None:
                        self._pinch_pos = (self.prev_x, self.prev_y)
                    target_x, target_y = self._pinch_pos
                if self.prev_hand_depth > 0:
                    delta = h.hand_size_2d - self.prev_hand_depth
                    if abs(delta) > self.depth_deadzone:
                        self._wheel_acc += delta * self.wheel_gain
                        status = "Rolagem: para cima / zoom in" if delta > 0 else "Rolagem: para baixo / zoom out"
                        if abs(self._wheel_acc) >= 30:
                            amount = int(self._wheel_acc)
                            self._wheel_acc -= amount
                            res.actions.append(("wheel", amount))
                self.prev_hand_depth = h.hand_size_2d
            # --- 5. Neutro: só move o cursor ---
            else:
                self.prev_hand_depth = 0.0
                self._wheel_acc = 0.0
                self._pinch_pos = None

        # Suavização do cursor (mesma fórmula do original)
        self.prev_x += (target_x - self.prev_x) / self.smoothing
        self.prev_y += (target_y - self.prev_y) / self.smoothing
        res.actions.append(("move", self.prev_x, self.prev_y))
        res.status = status
        res.color = color
        return res


_BUTTON_PT = {"left": "esquerdo", "middle": "do meio", "right": "direito"}


class PoseHold:
    """Confirma uma pose quando ela fica estável por alguns quadros (usado nas perguntas)."""

    def __init__(self, frames: int = 15, grace_frames: int = 12) -> None:
        self.frames = frames
        self.grace = grace_frames
        self._pose: str | None = None
        self._count = 0
        self._seen = 0

    def update(self, pose: str | None, accepted: set[str]) -> str | None:
        self._seen += 1
        if self._seen <= self.grace or pose is None or pose not in accepted:
            self._pose, self._count = None, 0
            return None
        if pose == self._pose:
            self._count += 1
        else:
            self._pose, self._count = pose, 1
        return pose if self._count >= self.frames else None
