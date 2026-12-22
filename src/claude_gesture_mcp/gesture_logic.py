"""Lógica dos gestos do copiloto.

Este módulo é puro: recebe os 21 pontos de cada mão (MediaPipe) e devolve o que o usuário pediu.
Não acessa câmera nem tela, então pode ser testado com pontos sintéticos ou gravados.

Os gestos comandam só o mascote, nunca o mouse nem o teclado do Windows:

* **Moldura** — as duas mãos em L (polegar e indicador abertos), como quem enquadra uma foto.
  Segurada por meio segundo, abre a marcação da tela. Com a marcação aberta, a moldura vira um
  retângulo na tela (``frame_region``) e parar as mãos fixa a marcação (``HandMarker``).
* **Passar a mão** — a mão aberta atravessa a câmera para um lado. Leva o mascote para a tela
  desse lado.
* **Mão aberta parada** — a mão aberta, sem se mexer por quase um segundo, chama o menu de gestos.
  Com o menu aberto, o número de dedos escolhe a opção (``FingerMenu``).
* **Poses seguradas** — indicador + mínimo, mínimo, joinha e as outras de ``POSES``. O motor avisa
  quando uma delas fica parada; o mascote decide o que cada uma faz.

As medidas de mão (0,45 da escala para o punho, 0,8 para o polegar aberto, 1,1 para um dedo
estendido) vêm do rastreador original e não devem mudar sem retestar com mãos de verdade.
"""

from __future__ import annotations

import collections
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

# Moldura: abertura mínima entre polegar e indicador, distância mínima entre as mãos e tempo segurando.
FRAME_MIN_ANGLE = 50.0
FRAME_MIN_GAP = 0.15
FRAME_HOLD_SECONDS = 0.5
# Passar a mão: quanto do quadro a mão precisa atravessar, em quanto tempo, e a pausa até o próximo.
SWIPE_DISTANCE = 0.30
SWIPE_WINDOW_SECONDS = 0.5
SWIPE_COOLDOWN_SECONDS = 1.2
# Marcar a tela com as mãos. As medidas da moldura são em "mãos" (largura ou altura da moldura dividida
# pelo tamanho da mão), para não depender da distância até a câmera. Cada tabela liga a medida a uma
# fração da tela: a moldura mais fechada que as mãos conseguem fazer (1 mão de largura, 2,2 de altura,
# medido na gravação de tests/data/gesto_moldura.json) marca uma região pequena; afastar as mãos
# aumenta a região até a tela inteira.
REGION_WIDTH = ((0.8, 0.05), (1.0, 0.09), (4.0, 1.0))
REGION_HEIGHT = ((1.3, 0.06), (2.2, 0.14), (4.6, 1.0))
# Onde o centro da moldura precisa chegar, no quadro da câmera, para alcançar as bordas da tela.
REGION_CENTER_X = (0.25, 0.75)
REGION_CENTER_Y = (0.30, 0.78)
MARK_HOLD_SECONDS = 1.0  # tempo com a moldura parada para fixar a marcação
MARK_TOLERANCE = 0.03  # quanto a região pode tremer, em fração da tela, e ainda contar como parada
MARK_SMOOTHING = 0.4  # peso do quadro novo na suavização da região
POSE_HOLD_SECONDS = 0.7  # tempo segurando uma pose para ela virar comando
POSE_GRACE_SECONDS = 0.15  # falha do detector no meio de uma pose segurada que ainda é perdoada
POSE_RELEASE_SECONDS = 0.25  # tempo sem a pose para o mesmo comando poder valer de novo
# Mão aberta parada: quanto tempo, e quanto ela pode tremer (em fração do quadro) sem deixar de contar.
PALM_HOLD_SECONDS = 1.2  # mais curto que isso, a mão que só gesticula na frente da câmera abria o menu
PALM_TOLERANCE = 0.06
# Menu de gestos: o número de dedos escolhe a opção. Quatro dedos e mão aberta valem o mesmo, porque
# a câmera confunde o polegar. Polegar para baixo volta.
MENU_POSES = {"pointing": 1, "victory": 2, "three": 3, "four": 4, "open_palm": 4, "thumbs_down": "back"}
POSE_SETTLE_SECONDS = 0.6  # pausa depois da moldura, enquanto as mãos mudam de posição

COLORS = {
    "cyan": (0, 255, 255),
    "magenta": (255, 0, 255),
    "green": (0, 255, 0),
    "yellow": (255, 255, 0),
    "orange": (255, 165, 0),
    "gray": (150, 150, 150),
}


def dist3(a: Any, b: Any) -> float:
    return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2)


@dataclass
class HandFeatures:
    lm: Sequence[Any]
    is_fist: bool
    hand_size_2d: float
    fingers: dict[str, bool]  # dedo estendido?
    pose: str

    @property
    def palm_center(self) -> Any:
        return self.lm[MIDDLE_MCP]

    @property
    def wrist(self) -> tuple[float, float]:
        return self.lm[WRIST].x, self.lm[WRIST].y

    @property
    def fingers_up(self) -> int:
        return sum(self.fingers.values())

    @property
    def is_open(self) -> bool:
        """Os quatro dedos estendidos (o polegar tanto faz)."""
        return all(self.fingers[name] for name in ("index", "middle", "ring", "pinky"))


def _classify_pose(lm: Sequence[Any], fingers: dict[str, bool], is_fist: bool) -> str:
    """Nome da pose da mão, mostrado ao usuário e usado nos comandos por pose."""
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


def analyze_hand(lm: Sequence[Any]) -> HandFeatures:
    """Quais dedos estão estendidos, se a mão está fechada e que pose ela faz."""
    wrist = lm[WRIST]
    scale = dist3(wrist, lm[MIDDLE_MCP])
    thresh = scale * 0.45
    is_fist = dist3(lm[INDEX_TIP], lm[THUMB_TIP]) < thresh and dist3(lm[MIDDLE_TIP], lm[THUMB_TIP]) < thresh

    def extended(tip: int, pip: int) -> bool:
        return dist3(lm[tip], wrist) > dist3(lm[pip], wrist) * 1.1

    fingers = {
        "thumb": dist3(lm[THUMB_TIP], lm[MIDDLE_MCP]) > scale * 0.8,
        "index": extended(INDEX_TIP, INDEX_PIP),
        "middle": extended(MIDDLE_TIP, MIDDLE_PIP),
        "ring": extended(RING_TIP, RING_PIP),
        "pinky": extended(PINKY_TIP, PINKY_PIP),
    }
    return HandFeatures(
        lm=lm,
        is_fist=is_fist,
        hand_size_2d=math.hypot(wrist.x - lm[MIDDLE_MCP].x, wrist.y - lm[MIDDLE_MCP].y),
        fingers=fingers,
        pose=_classify_pose(lm, fingers, is_fist),
    )


def dominant_hand(hands: Sequence[Sequence[Any]]) -> int:
    """Índice da maior mão do quadro (distância pulso -> base do dedo médio)."""
    best, best_size = 0, -1.0
    for i, lm in enumerate(hands):
        size = math.hypot(lm[WRIST].x - lm[MIDDLE_MCP].x, lm[WRIST].y - lm[MIDDLE_MCP].y)
        if size > best_size:
            best, best_size = i, size
    return best


# ------------------------------------------------------------------ moldura ----

def is_frame_hand(hand: HandFeatures) -> bool:
    """Mão em L: polegar e indicador abertos em ângulo, médio e anelar recolhidos."""
    fingers = hand.fingers
    if not (fingers["thumb"] and fingers["index"]) or fingers["middle"] or fingers["ring"]:
        return False
    lm = hand.lm
    thumb = (lm[THUMB_TIP].x - lm[THUMB_MCP].x, lm[THUMB_TIP].y - lm[THUMB_MCP].y)
    index = (lm[INDEX_TIP].x - lm[INDEX_MCP].x, lm[INDEX_TIP].y - lm[INDEX_MCP].y)
    norm = math.hypot(*thumb) * math.hypot(*index)
    if norm < 1e-9:
        return False
    cosine = max(-1.0, min(1.0, (thumb[0] * index[0] + thumb[1] * index[1]) / norm))
    return math.degrees(math.acos(cosine)) >= FRAME_MIN_ANGLE


def frame_box(hands: Sequence[HandFeatures]) -> tuple[float, float, float, float] | None:
    """A moldura formada por duas mãos em L: (x1, y1, x2, y2) no quadro da câmera, ou None."""
    shaped = [hand for hand in hands if is_frame_hand(hand)]
    if len(shaped) < 2:
        return None
    a, b = shaped[0], shaped[1]
    if abs(a.palm_center.x - b.palm_center.x) < FRAME_MIN_GAP:  # uma mão na frente da outra não enquadra nada
        return None
    points = [hand.lm[tip] for hand in (a, b) for tip in (THUMB_TIP, INDEX_TIP)]
    xs, ys = [p.x for p in points], [p.y for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def frame_scale(hands: Sequence[HandFeatures]) -> float:
    """Tamanho médio das duas mãos da moldura no quadro da câmera. 0 se não há moldura."""
    shaped = [hand for hand in hands if is_frame_hand(hand)][:2]
    return sum(hand.hand_size_2d for hand in shaped) / 2 if len(shaped) == 2 else 0.0


def _interpolate(table: Sequence[tuple[float, float]], value: float) -> float:
    """Liga os pontos da tabela por retas. Fora dela, vale o primeiro ou o último ponto."""
    if value <= table[0][0]:
        return table[0][1]
    for (x1, y1), (x2, y2) in zip(table, table[1:]):
        if value <= x2:
            return y1 + (y2 - y1) * (value - x1) / (x2 - x1)
    return table[-1][1]


def frame_region(box: tuple[float, float, float, float], scale: float) -> tuple[float, float, float, float]:
    """A região da tela que a moldura enquadra: (x, y, largura, altura), em frações da tela.

    A moldura funciona como um visor: onde ela está no quadro da câmera diz onde a região fica na tela,
    e o quanto as mãos estão afastadas diz o tamanho. A câmera não é espelhada, então a moldura à
    direita do usuário (à esquerda na imagem) marca o lado direito da tela.
    """
    x1, y1, x2, y2 = box
    size = max(scale, 1e-6)
    width = _interpolate(REGION_WIDTH, (x2 - x1) / size)
    height = _interpolate(REGION_HEIGHT, (y2 - y1) / size)

    def place(value: float, low: float, high: float) -> float:
        return max(0.0, min(1.0, (value - low) / (high - low)))

    cx = 1.0 - place((x1 + x2) / 2, *REGION_CENTER_X)
    cy = place((y1 + y2) / 2, *REGION_CENTER_Y)
    x = max(0.0, min(1.0 - width, cx - width / 2))  # a região inteira cabe na tela
    y = max(0.0, min(1.0 - height, cy - height / 2))
    return x, y, width, height


class Hold:
    """Dispara uma vez quando algo fica ativo por ``seconds``. Só arma de novo depois de uma pausa.

    ``grace`` perdoa quadros perdidos no meio (o detector de mãos falha de vez em quando) e ``rearm``
    é a pausa que separa um gesto do próximo, para uma moldura parada não disparar em série.
    """

    def __init__(self, seconds: float = FRAME_HOLD_SECONDS, grace: float = 0.2, rearm: float = 0.6) -> None:
        self.seconds, self.grace, self.rearm = seconds, grace, rearm
        self._start: float | None = None
        self._last: float | None = None
        self._fired = False

    @property
    def fired(self) -> bool:
        return self._fired

    def progress(self, now: float) -> float:
        """De 0 a 1: quanto falta segurar."""
        if self._start is None:
            return 0.0
        return 1.0 if self._fired else min(1.0, (now - self._start) / self.seconds)

    def update(self, active: bool, now: float) -> bool:
        if active:
            self._last = now
            if self._start is None:
                self._start = now
            if not self._fired and now - self._start >= self.seconds:
                self._fired = True
                return True
            return False
        gap = now - self._last if self._last is not None else math.inf
        if self._fired:
            if gap > self.rearm:
                self._fired, self._start = False, None
        elif gap > self.grace:
            self._start = None
        return False


# ------------------------------------------------------------ passar a mão ----

class SwipeDetector:
    """Reconhece a mão aberta atravessando o quadro para um lado.

    Devolve "left" ou "right", do ponto de vista do usuário. A câmera não é espelhada: a mão que vai
    para a direita do usuário anda para a esquerda na imagem.
    """

    def __init__(self, distance: float = SWIPE_DISTANCE, window: float = SWIPE_WINDOW_SECONDS,
                 cooldown: float = SWIPE_COOLDOWN_SECONDS) -> None:
        self.distance, self.window, self.cooldown = distance, window, cooldown
        self._trail: collections.deque = collections.deque()
        self._ready_at = 0.0

    def reset(self) -> None:
        self._trail.clear()

    def update(self, hand: HandFeatures | None, now: float) -> str | None:
        if hand is None or not hand.is_open:
            if self._trail and now - self._trail[-1][0] > 0.2:  # a mão sumiu ou fechou de vez
                self._trail.clear()
            return None
        center = hand.palm_center
        trail = self._trail
        if trail:
            step, travelled = center.x - trail[-1][1], trail[-1][1] - trail[0][1]
            if step * travelled < 0 and abs(step) > 0.015:  # voltou (mais que um tremor): recomeça daqui
                trail.clear()
        trail.append((now, center.x, center.y))
        while trail and now - trail[0][0] > self.window:
            trail.popleft()
        dx = center.x - trail[0][1]
        dy = center.y - trail[0][2]
        if now < self._ready_at or abs(dx) < self.distance or abs(dy) > 0.6 * abs(dx):
            return None
        trail.clear()
        self._ready_at = now + self.cooldown
        return "left" if dx > 0 else "right"


# ------------------------------------------------------- mão aberta parada ----

class PalmHold:
    """Dispara uma vez quando a mão aberta fica parada por ``seconds``. Só arma de novo depois de a
    mão fechar ou sair do quadro: a mão que continua levantada não dispara em série."""

    def __init__(self, seconds: float = PALM_HOLD_SECONDS, tolerance: float = PALM_TOLERANCE) -> None:
        self.seconds, self.tolerance = seconds, tolerance
        self._origin: tuple[float, float] | None = None
        self._start = 0.0
        self._last = -math.inf
        self._spent = False

    def spend(self) -> None:
        """Gasta a mão que está à vista (acabou de fazer outro gesto): ela não chama o menu."""
        self._spent = True

    def progress(self, now: float) -> float:
        if self._origin is None or self._spent:
            return 0.0
        return min(1.0, (now - self._start) / self.seconds)

    def update(self, hand: HandFeatures | None, now: float) -> bool:
        if hand is None or not hand.is_open:
            if now - self._last > 0.3:  # fechou ou sumiu de vez: a próxima mão aberta conta do zero
                self._origin, self._spent = None, False
            return False
        self._last = now
        center = (hand.palm_center.x, hand.palm_center.y)
        if self._origin is None or math.dist(center, self._origin) > self.tolerance:
            self._origin, self._start = center, now  # mexeu: a contagem recomeça
        if self._spent or now - self._start < self.seconds:
            return False
        self._spent = True
        return True


# ------------------------------------------------------------------- quadro ----

@dataclass
class StepResult:
    """Saída de um quadro. ``events``: ("frame",), ("swipe", "left" | "right") ou ("palm",)."""

    status: str = "Aguardando mãos..."
    color: str = "gray"
    hand: HandFeatures | None = None
    events: list[tuple] = field(default_factory=list)
    box: tuple[float, float, float, float] | None = None  # moldura em formação, para o preview
    scale: float = 0.0  # tamanho das mãos da moldura, para medir a moldura em "mãos"
    progress: float = 0.0  # quanto da moldura já foi segurado, de 0 a 1


SIDE_PT = {"left": "esquerda", "right": "direita"}


class GestureLogic:
    """Junta a moldura e o passar a mão. Um ``step`` por quadro da câmera."""

    def __init__(self) -> None:
        self.frame = Hold()
        self.swipe = SwipeDetector()
        self.palm = PalmHold()
        self._flash: tuple[str, str, float] | None = None  # aviso do último gesto: texto, cor, até quando

    def reset(self) -> None:
        self.frame = Hold()
        self.swipe.reset()
        self.palm = PalmHold()
        self._flash = None

    def step(self, hands: Sequence[Sequence[Any]], now: float) -> StepResult:
        res = StepResult()
        features = [analyze_hand(lm) for lm in hands]
        if features:
            res.hand = features[dominant_hand(hands)]
            res.status, res.color = "Mão à vista", "cyan"

        res.box = frame_box(features)
        res.scale = frame_scale(features) if res.box is not None else 0.0
        if self.frame.update(res.box is not None, now):
            res.events.append(("frame",))
            self._flash = ("Marcação da tela aberta", "green", now + 1.5)
        res.progress = self.frame.progress(now) if res.box is not None else 0.0

        # Com duas mãos à vista o usuário está montando a moldura, não passando a mão.
        side = self.swipe.update(res.hand if len(features) == 1 else None, now)
        if len(features) != 1:
            self.swipe.reset()
        if side:
            res.events.append(("swipe", side))
            self.palm.spend()  # a mão que acabou de passar não chama o menu ao parar
            self._flash = (f"Mascote para a {SIDE_PT[side]}", "magenta", now + 1.5)

        if self.palm.update(res.hand if len(features) == 1 else None, now):
            res.events.append(("palm",))
            self._flash = ("Menu de gestos aberto", "green", now + 1.5)

        if self._flash is not None and now < self._flash[2]:
            res.status, res.color = self._flash[0], self._flash[1]
        elif res.box is not None and not self.frame.fired:
            res.status, res.color = "Moldura: segure para marcar a tela", "yellow"
        elif self.palm.progress(now) > 0.35:
            res.status, res.color = "Mão aberta: segure para abrir o menu", "yellow"
        return res


class PoseCommands:
    """Transforma poses seguradas em comandos. ``commands`` liga cada pose ao seu comando.

    * A pose precisa ficar ``hold`` segundos. Uma falha curta do detector no meio (``grace``) é perdoada.
    * Cada comando vale uma vez. Para valer de novo, a mão precisa largar a pose por ``release`` segundos.
    """

    def __init__(self, commands: dict, hold: float = POSE_HOLD_SECONDS, grace: float = POSE_GRACE_SECONDS,
                 release: float = POSE_RELEASE_SECONDS) -> None:
        self.commands = dict(commands)
        self.hold, self.grace, self.release = hold, grace, release
        self.reset()

    def reset(self, blocked: Any = None) -> None:
        """Recomeça. ``blocked``: um comando cuja pose já está à vista e, por isso, ainda não vale."""
        self._current: Any = None  # o comando que a mão pede agora
        self._since = 0.0
        self._seen = -math.inf  # última vez em que a pose do comando atual foi vista
        self._blocked = blocked
        self._free_since: float | None = None  # desde quando a mão largou o comando bloqueado

    def update(self, pose: str | None, now: float) -> tuple[Any, float, Any]:
        """Um quadro. Devolve (comando pedido agora, quanto já foi segurado de 0 a 1, comando que valeu)."""
        command = self.commands.get(pose) if pose else None
        if self._blocked is not None:
            if command == self._blocked:
                self._free_since = None
            else:
                if self._free_since is None:
                    self._free_since = now
                if now - self._free_since >= self.release:
                    self._blocked = None
        if command is None:
            if self._current is not None and now - self._seen > self.grace:
                self._current = None
        else:
            if command != self._current:
                self._current, self._since = command, now
            self._seen = now
        if self._current is None or self._current == self._blocked:
            return None, 0.0, None
        progress = min(1.0, (now - self._since) / self.hold)
        if command is None or progress < 1.0:
            return self._current, progress, None
        self._blocked, self._free_since = self._current, None
        return self._current, 1.0, self._current


class FingerMenu(PoseCommands):
    """As escolhas de um menu de gestos: 1 a 4 dedos escolhem a opção e polegar para baixo ("back") volta."""

    def __init__(self, hold: float = POSE_HOLD_SECONDS) -> None:
        super().__init__(MENU_POSES, hold=hold)


@dataclass
class MarkStep:
    """Saída de um quadro da marcação pelas mãos."""

    region: tuple[float, float, float, float] | None = None  # região enquadrada agora, em frações da tela
    progress: float = 0.0  # quanto do tempo parado já passou, de 0 a 1
    fixed: bool = False  # a região acabou de ser fixada: vira uma marcação
    command: str | None = None  # "mic", "send" ou "undo": uma pose segurada pediu isso


class HandMarker:
    """Marca regiões da tela só com as mãos. Um ``update`` por quadro da câmera.

    * Com a moldura à vista, a região a acompanha. Parada por ``hold`` segundos, ela é fixada. Para
      marcar outra, a moldura precisa ser desfeita e montada de novo.
    * Sem moldura, uma pose segurada vira comando: a pose do microfone dita o comentário, joinha
      envia e polegar para baixo desfaz. Cada pose vale uma vez; para repetir, solte e faça de novo.
    """

    COMMANDS = {"thumbs_up": "send", "thumbs_down": "undo"}

    def __init__(self, mic_poses: Sequence[str] = ("rock",), hold: float = MARK_HOLD_SECONDS,
                 tolerance: float = MARK_TOLERANCE) -> None:
        self._poses = PoseCommands({**{pose: "mic" for pose in mic_poses}, **self.COMMANDS})
        self.hold, self.tolerance = hold, tolerance
        self.reset()

    def reset(self, not_before: float = 0.0) -> None:
        """Recomeça. ``not_before``: instante a partir do qual o tempo parado passa a contar, para a
        moldura que abriu a marcação não virar, sem querer, a primeira região."""
        self._not_before = not_before
        self._region: tuple[float, float, float, float] | None = None  # suavizada
        self._anchor: tuple[float, float, float, float] | None = None  # onde a região parou
        self._still_since = 0.0
        self._last_box = -math.inf
        self._fixed = False  # já fixou com esta moldura: espera ela ser desfeita
        self._poses.reset()

    def update(self, box: tuple[float, float, float, float] | None, scale: float, pose: str | None,
               now: float) -> MarkStep:
        step = MarkStep()
        if box is not None and scale > 0:
            self._last_box = now
            self._poses.reset()
            if self._fixed:
                return step  # a marcação já foi feita: esta moldura não marca de novo
            target = frame_region(box, scale)
            if self._region is None:
                self._region = target
            else:
                self._region = tuple(old + (new - old) * MARK_SMOOTHING for old, new in zip(self._region, target))
            if self._anchor is None or max(abs(a - b) for a, b in zip(self._anchor, self._region)) > self.tolerance:
                self._anchor = self._region  # mexeu: a contagem recomeça
                self._still_since = max(now, self._not_before)
            step.region = self._region
            step.progress = max(0.0, min(1.0, (now - self._still_since) / self.hold))
            if step.progress >= 1.0:
                step.fixed, self._fixed = True, True
                step.region = self._anchor  # o ponto em que parou, sem o tremor do fim
            return step

        gap = now - self._last_box
        if gap > 0.25:  # a moldura foi desfeita (um quadro perdido no meio não conta)
            self._region = self._anchor = None
            self._fixed = False
        if gap < POSE_SETTLE_SECONDS:  # as mãos ainda estão se desfazendo da moldura
            self._poses.reset()
            return step
        step.command = self._poses.update(pose, now)[2]
        return step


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
