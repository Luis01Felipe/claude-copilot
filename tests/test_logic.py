"""Testes sem efeitos colaterais: gestos do copiloto, teclas e conversão de coordenadas.

Rodar:  .venv\\Scripts\\python.exe tests\\test_logic.py
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from claude_gesture_mcp import screen, win32_input  # noqa: E402
from claude_gesture_mcp.gesture_logic import (  # noqa: E402
    FRAME_HOLD_SECONDS,
    SWIPE_COOLDOWN_SECONDS,
    CopilotLogic,
    FingerMenu,
    HandMarker,
    PoseCommands,
    PoseHold,
    SwipeDetector,
    analyze_hand,
    dominant_hand,
    frame_box,
    frame_region,
    frame_scale,
    is_frame_hand,
)


@dataclass
class P:
    x: float
    y: float
    z: float = 0.0


def hand(overrides: dict[int, tuple[float, float]] | None = None, dx: float = 0.0, dy: float = 0.0,
         scale: float = 1.0) -> list[P]:
    """Mão aberta, dedos para cima, pulso em (0.5, 0.8). ``overrides`` troca pontos específicos."""
    base = {
        0: (0.50, 0.80),
        1: (0.44, 0.76), 2: (0.39, 0.70), 3: (0.35, 0.65), 4: (0.32, 0.60),
        5: (0.45, 0.61), 6: (0.44, 0.50), 7: (0.435, 0.44), 8: (0.43, 0.38),
        9: (0.50, 0.60), 10: (0.50, 0.48), 11: (0.50, 0.41), 12: (0.50, 0.35),
        13: (0.55, 0.61), 14: (0.56, 0.50), 15: (0.563, 0.44), 16: (0.565, 0.39),
        17: (0.60, 0.64), 18: (0.615, 0.56), 19: (0.62, 0.51), 20: (0.625, 0.47),
    }
    base.update(overrides or {})
    wx, wy = base[0]
    return [P(wx + (base[i][0] - wx) * scale + dx, wy + (base[i][1] - wy) * scale + dy) for i in range(21)]


OPEN = {}
FIST = {
    4: (0.44, 0.63), 3: (0.42, 0.67),
    8: (0.46, 0.66), 7: (0.44, 0.62), 6: (0.44, 0.58),
    12: (0.50, 0.67), 11: (0.49, 0.62), 10: (0.50, 0.57),
    16: (0.54, 0.67), 15: (0.55, 0.62), 14: (0.55, 0.58),
    20: (0.58, 0.68), 19: (0.60, 0.64), 18: (0.60, 0.61),
}
THUMB_OUT = {
    4: (0.28, 0.62), 3: (0.33, 0.66),
    8: (0.46, 0.70), 7: (0.44, 0.64), 6: (0.44, 0.59),
    12: (0.50, 0.70), 11: (0.49, 0.64), 10: (0.50, 0.58),
    16: (0.54, 0.70), 15: (0.55, 0.64), 14: (0.55, 0.59),
    20: (0.58, 0.71), 19: (0.60, 0.66), 18: (0.60, 0.62),
}
POINTING = {k: v for k, v in FIST.items() if k not in (8, 7, 6)}
VICTORY = {k: v for k, v in FIST.items() if k not in (8, 7, 6, 12, 11, 10)}
# Mão em L: indicador para cima, polegar aberto para o lado, os outros dedos recolhidos.
L_SHAPE = {**{k: v for k, v in FIST.items() if k not in (8, 7, 6, 4, 3)}, 4: (0.27, 0.69), 3: (0.33, 0.70)}
DATA = Path(__file__).resolve().parent / "data"
FPS = 30


def thumbs(up: bool) -> list[P]:
    """Punho de lado com o polegar para cima (ou para baixo)."""
    s = -1 if up else 1
    pts = {i: (0.45, 0.66) for i in range(21)}
    pts.update({0: (0.50, 0.70), 5: (0.40, 0.62), 9: (0.40, 0.67), 13: (0.40, 0.72), 17: (0.41, 0.76),
                6: (0.37, 0.64), 10: (0.37, 0.68), 14: (0.37, 0.72), 18: (0.38, 0.76),
                1: (0.48, 0.66), 2: (0.47, 0.66 + s * 0.06), 3: (0.47, 0.66 + s * 0.14),
                4: (0.47, 0.66 + s * 0.21)})
    return [P(*pts[i]) for i in range(21)]


def mirrored(points: list[P]) -> list[P]:
    """A outra mão: a mesma forma, espelhada."""
    return [P(1 - p.x, p.y, p.z) for p in points]


def frame_hands(gap: float = 0.25) -> list[list[P]]:
    """Duas mãos em L, uma de cada lado do quadro, afastadas por ``gap`` do centro."""
    return [hand(L_SHAPE, dx=-gap, scale=0.7), mirrored(hand(L_SHAPE, dx=-gap, scale=0.7))]


def run(logic: CopilotLogic, hands_at, seconds: float, start: float = 0.0) -> tuple[list[tuple], float]:
    """Roda a lógica a 30 quadros por segundo. ``hands_at(t)`` devolve as mãos do instante t."""
    events: list[tuple] = []
    frames = round(seconds * FPS)
    for i in range(frames):
        events += logic.step(hands_at(i / FPS), start + i / FPS).events
    return events, start + frames / FPS


def recorded(name: str) -> list[tuple[float, list[list[P]]]]:
    """Pontos das mãos gravados de um vídeo de verdade: [(instante, mãos)]."""
    rows = json.loads((DATA / name).read_text(encoding="utf-8"))
    return [(t, [[P(*flat[i:i + 3]) for i in range(0, 63, 3)] for flat in hands]) for t, hands in rows]


# --------------------------------------------------------------- moldura ----


def test_frame_hand_is_the_L_shape():
    assert is_frame_hand(analyze_hand(hand(L_SHAPE)))
    assert is_frame_hand(analyze_hand(mirrored(hand(L_SHAPE))))
    for name, shape in (("aberta", OPEN), ("fechada", FIST), ("apontando, polegar recolhido", POINTING),
                        ("dois dedos", VICTORY)):
        assert not is_frame_hand(analyze_hand(hand(shape))), f"mão {name} não é moldura"


def test_frame_needs_two_hands_apart():
    one = [analyze_hand(hand(L_SHAPE))]
    assert frame_box(one) is None, "uma mão só não enquadra nada"
    stacked = [analyze_hand(hand(L_SHAPE)), analyze_hand(hand(L_SHAPE, dx=0.05))]
    assert frame_box(stacked) is None, "uma mão na frente da outra não é moldura"
    mixed = [analyze_hand(lm) for lm in (frame_hands()[0], hand(OPEN, dx=0.3))]
    assert frame_box(mixed) is None, "as duas mãos precisam estar em L"
    box = frame_box([analyze_hand(lm) for lm in frame_hands()])
    assert box is not None and box[0] < 0.4 < 0.6 < box[2], box


def test_frame_fires_once_after_the_hold():
    logic = CopilotLogic()
    events, t = run(logic, lambda _t: frame_hands(), FRAME_HOLD_SECONDS - 0.1)
    assert events == [], "antes de segurar o tempo todo não captura"
    events, t = run(logic, lambda _t: frame_hands(), 0.3, start=t)
    assert events == [("frame",)], events
    events, t = run(logic, lambda _t: frame_hands(), 3.0, start=t)
    assert events == [], "moldura parada não captura em série"
    events, t = run(logic, lambda _t: [], 1.0, start=t)
    events, t = run(logic, lambda _t: frame_hands(), 1.0, start=t)
    assert events == [("frame",)], "depois de desfazer e refazer a moldura, captura de novo"


def test_frame_survives_lost_frames():
    logic = CopilotLogic()
    # O detector perde a mão por um ou dois quadros de vez em quando: a contagem não recomeça.
    events, _ = run(logic, lambda t: [] if round(t * FPS) % 5 == 0 else frame_hands(), 1.0)
    assert events == [("frame",)], events


def test_frame_status_guides_the_user():
    logic = CopilotLogic()
    res = logic.step(frame_hands(), 0.0)
    assert "segure" in res.status and res.box is not None and res.progress == 0.0
    res = logic.step(frame_hands(), 0.25)
    assert 0.4 < res.progress < 0.6, res.progress
    res = logic.step(frame_hands(), 0.6)
    assert res.events == [("frame",)] and res.status == "Marcação da tela aberta" and res.progress == 1.0
    assert res.scale > 0, "o tamanho das mãos da moldura vai junto, para medir a moldura em mãos"


# ------------------------------------------------ marcar a tela pelas mãos ----

BOX = (0.40, 0.30, 0.60, 0.74)  # moldura fechada no meio do quadro: 1 mão de largura, 2,2 de altura
SIZE = 0.2  # tamanho das mãos dessa moldura


def mark_run(marker: HandMarker, box, pose, seconds: float, start: float = 0.0):
    """Roda a marcação a 30 quadros por segundo. ``box`` pode ser fixa ou uma função do instante."""
    steps = []
    for i in range(round(seconds * FPS)):
        t = start + i / FPS
        current = box(t) if callable(box) else box
        steps.append(marker.update(current, SIZE if current else 0.0, pose, t))
    return steps, start + seconds


def commands(steps) -> list[str]:
    return [step.command for step in steps if step.command]


def test_frame_region_follows_the_hands_mirrored():
    # A câmera não é espelhada: a moldura à esquerda na imagem está à direita do usuário.
    left_in_image = frame_region((0.20, 0.30, 0.42, 0.74), SIZE)
    right_in_image = frame_region((0.58, 0.30, 0.80, 0.74), SIZE)
    assert left_in_image[0] > right_in_image[0] + 0.3, (left_in_image, right_in_image)
    high = frame_region((0.40, 0.10, 0.62, 0.54), SIZE)
    low = frame_region((0.40, 0.45, 0.62, 0.89), SIZE)
    assert high[1] < low[1] - 0.3, (high, low)


def test_frame_region_grows_when_the_hands_move_apart():
    tight = frame_region(BOX, SIZE)
    wide = frame_region((0.30, 0.20, 0.70, 0.84), SIZE)
    full = frame_region((0.08, 0.02, 0.92, 0.98), SIZE)
    assert tight[2] < 0.12 and tight[3] < 0.18, "a moldura fechada marca uma região pequena"
    assert tight[2] < wide[2] < full[2] and tight[3] < wide[3] < full[3]
    assert full == (0.0, 0.0, 1.0, 1.0), "as mãos bem afastadas marcam a tela inteira"


def test_frame_region_does_not_depend_on_the_distance_to_the_camera():
    near = frame_region((0.30, 0.20, 0.70, 0.80), 0.2)
    far = frame_region((0.40, 0.35, 0.60, 0.65), 0.1)  # a mesma moldura, vista do dobro da distância
    assert all(abs(a - b) < 1e-9 for a, b in zip(near, far)), (near, far)


def test_frame_region_stays_inside_the_screen():
    for box in ((0.0, 0.0, 0.3, 0.5), (0.7, 0.5, 1.0, 1.0), (0.1, 0.1, 0.9, 0.9), (0.45, 0.0, 0.55, 0.1)):
        x, y, w, h = frame_region(box, 0.15)
        assert x >= 0 and y >= 0 and x + w <= 1 + 1e-9 and y + h <= 1 + 1e-9 and w > 0 and h > 0, (box, x, y, w, h)


def test_frame_scale_is_the_size_of_the_two_framing_hands():
    hands = [analyze_hand(lm) for lm in frame_hands()]
    assert abs(frame_scale(hands) - hands[0].hand_size_2d) < 1e-9
    assert frame_scale([analyze_hand(hand(OPEN))]) == 0.0


def test_marker_fixes_the_region_when_the_frame_stops():
    marker = HandMarker()
    steps, t = mark_run(marker, BOX, None, 0.9)
    assert not any(step.fixed for step in steps) and steps[-1].region is not None
    assert 0.5 < steps[-1].progress < 1.0, steps[-1].progress
    steps, t = mark_run(marker, BOX, None, 0.3, t)
    fixed = [step for step in steps if step.fixed]
    assert len(fixed) == 1
    assert all(abs(a - b) < 1e-6 for a, b in zip(fixed[0].region, frame_region(BOX, SIZE)))
    steps, t = mark_run(marker, BOX, None, 2.0, t)
    assert not any(step.fixed or step.region for step in steps), "a mesma moldura não marca de novo"
    steps, t = mark_run(marker, None, None, 0.5, t)
    steps, t = mark_run(marker, BOX, None, 1.3, t)
    assert sum(step.fixed for step in steps) == 1, "desfeita e refeita, a moldura marca outra região"


def test_marker_waits_while_the_frame_moves():
    marker = HandMarker()
    steps, _ = mark_run(marker, lambda t: (0.20 + 0.1 * t, 0.30, 0.40 + 0.1 * t, 0.74), None, 3.0)
    assert not any(step.fixed for step in steps)
    assert max(step.progress for step in steps) < 0.5, "moldura em movimento não acumula tempo parado"
    assert steps[0].region[0] > steps[-1].region[0] + 0.3, "a região acompanha as mãos"


def test_marker_forgives_a_lost_frame():
    marker = HandMarker()
    steps, t = mark_run(marker, BOX, None, 0.6)
    steps, t = mark_run(marker, None, None, 0.1, t)  # o detector de mãos falha de vez em quando
    steps, t = mark_run(marker, BOX, None, 0.5, t)
    assert sum(step.fixed for step in steps) == 1


def test_marker_ignores_the_frame_that_opened_it():
    marker = HandMarker()
    marker.reset(not_before=0.8)
    steps, t = mark_run(marker, BOX, None, 1.5)
    assert not any(step.fixed for step in steps) and steps[10].progress == 0.0
    steps, t = mark_run(marker, BOX, None, 0.5, t)
    assert sum(step.fixed for step in steps) == 1


def test_marker_poses_are_commands_once_each():
    marker = HandMarker(mic_poses=("rock",))
    steps, t = mark_run(marker, None, "rock", 0.5)
    assert not commands(steps), "a pose precisa ser segurada"
    steps, t = mark_run(marker, None, "rock", 2.0, t)
    assert commands(steps) == ["mic"], "pose parada vale uma vez só"
    for pose, command in (("thumbs_up", "send"), ("thumbs_down", "undo"), ("rock", "mic")):
        steps, t = mark_run(marker, None, None, 0.2, t)
        steps, t = mark_run(marker, None, pose, 1.0, t)
        assert commands(steps) == [command], (pose, commands(steps))
    steps, t = mark_run(marker, None, "open_palm", 2.0, t)
    assert not commands(steps), "pose sem comando não faz nada"


def test_marker_uses_the_configured_microphone_pose():
    marker = HandMarker(mic_poses=("victory",))
    steps, t = mark_run(marker, None, "rock", 1.5)
    assert not commands(steps)
    steps, t = mark_run(marker, None, "victory", 1.5, t)
    assert commands(steps) == ["mic"]


def test_marker_needs_a_pause_between_the_frame_and_a_pose():
    marker = HandMarker()
    steps, t = mark_run(marker, BOX, "pointing", 0.3)
    # As mãos se desfazem da moldura: por um instante uma delas pode parecer um joinha.
    steps, t = mark_run(marker, None, "thumbs_up", 0.5, t)
    assert not commands(steps)
    steps, t = mark_run(marker, None, "thumbs_up", 1.0, t)
    assert commands(steps) == ["send"]


def test_marker_ignores_poses_while_the_frame_is_up():
    marker = HandMarker()
    steps, _ = mark_run(marker, lambda t: (0.20 + 0.1 * t, 0.30, 0.40 + 0.1 * t, 0.74), "thumbs_up", 3.0)
    assert not commands(steps)


# ------------------------------------------------------- menu de gestos ----


def pose_run(commands: PoseCommands, pose, seconds: float, start: float = 0.0):
    """Entrega uma pose (fixa ou função do instante) a 30 quadros por segundo."""
    steps = []
    for i in range(round(seconds * FPS)):
        t = start + i / FPS
        steps.append(commands.update(pose(i / FPS) if callable(pose) else pose, t))
    return steps, start + seconds


def fired(steps) -> list:
    return [step[2] for step in steps if step[2] is not None]


def test_open_palm_held_still_calls_the_menu_once():
    logic = CopilotLogic()
    events, t = run(logic, lambda t: [hand(OPEN)], 1.0)
    assert events == [], "a mão aberta precisa ficar parada mais de um segundo: gesticular não abre o menu"
    res = logic.step([hand(OPEN)], t)
    assert "abrir o menu" in res.status, res.status
    events, t = run(logic, lambda t: [hand(OPEN)], 2.5, t)
    assert events == [("palm",)], "a mão que continua levantada não chama o menu de novo"
    events, t = run(logic, lambda t: [], 0.6, t)
    events, t = run(logic, lambda t: [hand(OPEN)], 1.6, t)
    assert events == [("palm",)], "baixou e levantou de novo: chama outra vez"


def test_moving_open_palm_does_not_call_the_menu():
    events, _ = run(CopilotLogic(), lambda t: [hand(OPEN, dx=-0.3 + 0.2 * t)], 3.0)
    assert events == [], events


def test_only_one_open_hand_calls_the_menu():
    for name, hands in (("punho", [hand(FIST)]), ("apontando", [hand(POINTING)]),
                        ("duas mãos abertas", [hand(OPEN, dx=-0.2), mirrored(hand(OPEN, dx=-0.2))])):
        events, _ = run(CopilotLogic(), lambda t, hands=hands: hands, 2.0)
        assert ("palm",) not in events, name


def test_hand_that_swiped_does_not_call_the_menu_when_it_stops():
    events, _ = run(CopilotLogic(), moving(0.2, 0.8, 0.35), 2.5)  # passa e fica parada, aberta
    assert events == [("swipe", "left")], events


def test_recorded_gestures_do_not_call_the_menu():
    assert ("palm",) not in replay("gesto_moldura.json")
    assert ("palm",) not in replay("gesto_passar_a_mao.json"), "a mão levantada depois da passada não conta"


def test_finger_menu_counts_the_fingers():
    menu = FingerMenu()
    t = 0.0
    for pose, choice in (("pointing", 1), ("victory", 2), ("three", 3), ("four", 4), ("thumbs_down", "back"),
                         ("open_palm", 4)):
        steps, t = pose_run(menu, pose, 1.0, t)
        assert fired(steps) == [choice], (pose, fired(steps))
        steps, t = pose_run(menu, None, 0.4, t)
    for pose in ("rock", "fist", "thumbs_up", "other"):
        steps, t = pose_run(menu, pose, 1.5, t)
        assert not fired(steps) and steps[-1][0] is None, pose


def test_finger_menu_shows_what_the_hand_is_asking_for():
    menu = FingerMenu()
    steps, _ = pose_run(menu, "victory", 0.35)
    candidate, progress, chosen = steps[-1]
    assert candidate == 2 and 0.3 < progress < 0.7 and chosen is None, steps[-1]


def test_finger_menu_ignores_the_palm_that_opened_it():
    menu = FingerMenu()
    menu.reset(blocked=4)
    steps, t = pose_run(menu, "open_palm", 2.0)
    assert not fired(steps) and steps[-1][0] is None
    steps, t = pose_run(menu, "pointing", 1.0, t)  # da mão aberta direto para um dedo
    assert fired(steps) == [1]
    steps, t = pose_run(menu, None, 0.4, t)
    steps, t = pose_run(menu, "four", 1.0, t)
    assert fired(steps) == [4], "depois de largada, a mão aberta volta a valer"


def test_finger_menu_takes_each_choice_once_until_released():
    menu = FingerMenu()
    steps, t = pose_run(menu, "pointing", 3.0)
    assert fired(steps) == [1]
    steps, t = pose_run(menu, None, 0.1, t)  # uma falha curta do detector não é largar a pose
    steps, t = pose_run(menu, "pointing", 1.5, t)
    assert not fired(steps)
    steps, t = pose_run(menu, None, 0.4, t)
    steps, t = pose_run(menu, "pointing", 1.0, t)
    assert fired(steps) == [1]


def test_finger_menu_forgives_a_flicker_but_not_a_pause():
    steps, _ = pose_run(FingerMenu(), lambda t: None if 0.30 <= t < 0.40 else "three", 0.8)
    assert fired(steps) == [3]
    steps, _ = pose_run(FingerMenu(), lambda t: None if 0.30 <= t < 0.60 else "three", 0.9)
    assert not fired(steps), "depois de uma pausa a contagem recomeça"


def test_changing_fingers_restarts_the_count():
    menu = FingerMenu()
    steps, t = pose_run(menu, "victory", 0.5)
    steps, t = pose_run(menu, "three", 0.5, t)
    assert not fired(steps) and steps[-1][0] == 3
    steps, t = pose_run(menu, "three", 0.4, t)
    assert fired(steps) == [3]


def test_recorded_frame_moves_the_region_like_the_hands():
    marker = HandMarker()
    regions = []
    for t, hands in recorded("gesto_moldura.json"):
        features = [analyze_hand(lm) for lm in hands]
        step = marker.update(frame_box(features), frame_scale(features), None, t)
        if step.region:
            regions.append(step.region)
    assert len(regions) >= 15, len(regions)
    centers = [x + w / 2 for x, _y, w, _h in regions]
    # Na gravação as mãos vão para a esquerda do usuário e voltam para a direita.
    assert min(centers) < 0.42 and centers[-1] > 0.60, centers
    assert all(0.03 < w < 0.30 and 0.05 < h < 0.30 for _x, _y, w, h in regions), regions


# ---------------------------------------------------------- passar a mão ----


def moving(x0: float, x1: float, seconds: float, shape=OPEN, y_shift: float = 0.0):
    """Mão que vai de x0 a x1 (posição no quadro da câmera) em ``seconds``."""
    def at(t: float) -> list[list[P]]:
        k = min(1.0, t / seconds)
        return [hand(shape, dx=x0 + (x1 - x0) * k - 0.5, dy=y_shift * k)]
    return at


def test_swipe_direction_is_the_users_side():
    # A câmera não é espelhada: a mão que anda para a direita na imagem foi para a esquerda do usuário.
    events, t = run(CopilotLogic(), moving(0.2, 0.8, 0.35), 0.6)
    assert events == [("swipe", "left")], events
    events, _ = run(CopilotLogic(), moving(0.8, 0.2, 0.35), 0.6)
    assert events == [("swipe", "right")], events


def test_swipe_ignores_what_is_not_a_swipe():
    assert run(CopilotLogic(), moving(0.2, 0.8, 2.5), 3.0)[0] == [], "mão devagar não é passar a mão"
    assert run(CopilotLogic(), moving(0.5, 0.56, 0.3, y_shift=-0.4), 0.6)[0] == [], "levantar a mão não conta"
    assert run(CopilotLogic(), moving(0.2, 0.8, 0.35, shape=FIST), 0.6)[0] == [], "mão fechada não conta"
    assert run(CopilotLogic(), moving(0.2, 0.35, 0.2), 0.6)[0] == [], "movimento curto não conta"

    def two(t: float) -> list[list[P]]:
        return moving(0.2, 0.8, 0.35)(t) + [hand(OPEN, dx=0.3, dy=0.1, scale=0.6)]
    assert run(CopilotLogic(), two, 0.6)[0] == [], "com duas mãos à vista não é passar a mão"


def test_swipe_waits_before_the_next():
    logic = CopilotLogic()
    events, t = run(logic, moving(0.2, 0.8, 0.3), 0.5)
    assert events == [("swipe", "left")]
    events, t = run(logic, moving(0.8, 0.2, 0.3), 0.5, start=t)
    assert events == [], "a volta da mão logo em seguida não manda o mascote de volta"
    events, t = run(logic, lambda _t: [], SWIPE_COOLDOWN_SECONDS, start=t)
    events, t = run(logic, moving(0.8, 0.2, 0.3), 0.5, start=t)
    assert events == [("swipe", "right")], events


def test_swipe_detector_follows_only_an_open_hand():
    detector = SwipeDetector()
    closed = analyze_hand(hand(FIST))
    assert all(detector.update(closed, i / FPS) is None for i in range(30))


# --------------------------------------------------- gravações de verdade ----


def replay(name: str) -> list[tuple]:
    logic = CopilotLogic()
    events: list[tuple] = []
    for t, hands in recorded(name):
        events += logic.step(hands, t).events
    return events


def test_recorded_frame_gesture_captures_once():
    assert replay("gesto_moldura.json") == [("frame",)]


def test_recorded_swipe_moves_once_and_raising_the_hand_does_nothing():
    # A gravação tem uma passada de mão para a esquerda e, depois, a mão aberta sendo levantada.
    assert replay("gesto_passar_a_mao.json") == [("swipe", "left")]


# ------------------------------------------------------------------ poses ----


def test_dominant_hand_is_the_largest():
    small = hand(OPEN, scale=0.5, dx=0.3)
    big = hand(FIST)
    assert dominant_hand([small, big]) == 1
    res = CopilotLogic().step([small, big], 0.0)
    assert res.hand.pose == "fist", "a pose mostrada é a da mão mais próxima da câmera"


def test_poses():
    assert analyze_hand(hand(OPEN)).pose == "open_palm"
    assert analyze_hand(hand(FIST)).pose == "fist"
    assert analyze_hand(hand(POINTING)).pose == "pointing"
    assert analyze_hand(hand(VICTORY)).pose == "victory"
    assert analyze_hand(hand(THUMB_OUT)).pose in ("thumb_side", "thumbs_up")
    up, down = analyze_hand(thumbs(True)), analyze_hand(thumbs(False))
    assert up.pose == "thumbs_up", (up.pose, up.fingers)
    assert down.pose == "thumbs_down", (down.pose, down.fingers)


def test_pose_hold():
    hold = PoseHold(frames=5, grace_frames=3)
    out = [hold.update("thumbs_up", {"thumbs_up"}) for _ in range(7)]
    assert out[:7] == [None] * 7, out
    assert hold.update("thumbs_up", {"thumbs_up"}) == "thumbs_up"
    hold = PoseHold(frames=5, grace_frames=0)
    seq = ["thumbs_up"] * 4 + ["other"] + ["thumbs_up"] * 4
    assert all(hold.update(p, {"thumbs_up"}) is None for p in seq), "uma interrupção zera a contagem"


# ------------------------------------------------------- teclas e tela ----


def test_parse_combo():
    assert win32_input.parse_combo("ctrl+shift+s") == [0x11, 0x10, 0x53]
    assert win32_input.parse_combo("Win+R") == [0x5B, 0x52]
    assert win32_input.parse_combo("ctrl++") == [0x11, 0xBB]
    assert win32_input.parse_combo("f5") == [0x74]
    assert win32_input.parse_combo("alt+f4") == [0x12, 0x73]
    try:
        win32_input.parse_combo("ctrl+naoexiste")
    except win32_input.InputError:
        pass
    else:
        raise AssertionError("tecla desconhecida deveria falhar")


def test_coordinate_roundtrip():
    frame = screen.Frame(monitor=2, left=-1920, top=0, phys_w=3840, phys_h=2160, img_w=1568, img_h=882)
    screen._frame = frame
    try:
        assert screen.to_physical(0, 0, 1568) == (-1920 + 1, 1)
        px, py = screen.to_physical(784, 441, 1568)
        assert abs(px - (-1920 + 1920)) <= 3 and abs(py - 1080) <= 3
        assert screen.to_image(px, py, frame) in ((784, 441), (785, 441), (784, 442), (785, 442))
        assert screen.to_image(5000, 10, frame) is None
        try:
            screen.to_physical(3000, 10, 1568)
        except screen.ScreenError:
            pass
        else:
            raise AssertionError("coordenada fora da imagem deveria falhar")
    finally:
        screen._frame = None


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok    {name}")
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"FALHA {name}: {type(exc).__name__}: {exc}")
    print(f"\n{'TODOS PASSARAM' if not failed else f'{failed} FALHA(S)'}")
    sys.exit(1 if failed else 0)
