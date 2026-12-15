"""Testes sem efeitos colaterais: lógica de gestos, teclas e conversão de coordenadas.

Rodar:  .venv\\Scripts\\python.exe tests\\test_logic.py
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from claude_gesture_mcp import screen, win32_input  # noqa: E402
from claude_gesture_mcp.gesture_logic import (  # noqa: E402
    CLICK_COOLDOWN_FRAMES,
    GestureLogic,
    PoseHold,
    analyze_hand,
    dominant_hand,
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
LEFT_CLICK = {12: (0.33, 0.61), 11: (0.38, 0.60), 10: (0.45, 0.58)}
RIGHT_CLICK = {16: (0.33, 0.61), 15: (0.40, 0.61), 14: (0.48, 0.60)}
FIST = {
    4: (0.44, 0.63), 3: (0.42, 0.67),
    8: (0.46, 0.66), 7: (0.44, 0.62), 6: (0.44, 0.58),
    12: (0.50, 0.67), 11: (0.49, 0.62), 10: (0.50, 0.57),
    16: (0.54, 0.67), 15: (0.55, 0.62), 14: (0.55, 0.58),
    20: (0.58, 0.68), 19: (0.60, 0.64), 18: (0.60, 0.61),
}
PINCH = {8: (0.33, 0.59), 7: (0.37, 0.56), 6: (0.41, 0.55)}
THUMB_OUT = {
    4: (0.28, 0.62), 3: (0.33, 0.66),
    8: (0.46, 0.70), 7: (0.44, 0.64), 6: (0.44, 0.59),
    12: (0.50, 0.70), 11: (0.49, 0.64), 10: (0.50, 0.58),
    16: (0.54, 0.70), 15: (0.55, 0.64), 14: (0.55, 0.59),
    20: (0.58, 0.71), 19: (0.60, 0.66), 18: (0.60, 0.62),
}
POINTING = {k: v for k, v in FIST.items() if k not in (8, 7, 6)}
VICTORY = {k: v for k, v in FIST.items() if k not in (8, 7, 6, 12, 11, 10)}


def thumbs(up: bool) -> list[P]:
    """Punho de lado com o polegar para cima (ou para baixo)."""
    s = -1 if up else 1
    pts = {i: (0.45, 0.66) for i in range(21)}
    pts.update({0: (0.50, 0.70), 5: (0.40, 0.62), 9: (0.40, 0.67), 13: (0.40, 0.72), 17: (0.41, 0.76),
                6: (0.37, 0.64), 10: (0.37, 0.68), 14: (0.37, 0.72), 18: (0.38, 0.76),
                1: (0.48, 0.66), 2: (0.47, 0.66 + s * 0.06), 3: (0.47, 0.66 + s * 0.14),
                4: (0.47, 0.66 + s * 0.21)})
    return [P(*pts[i]) for i in range(21)]


def kinds(actions: list[tuple]) -> list[str]:
    return [a[0] for a in actions]


def settle(logic: GestureLogic, overrides=OPEN, frames: int = 40, **kw):
    res = None
    for _ in range(frames):
        res = logic.step([hand(overrides, **kw)])
    return res


# ---------------------------------------------------------------- gestos ----


def test_open_hand_only_moves():
    logic = GestureLogic(frame_margin=0.0)
    logic.set_screen(1920, 1080)
    res = settle(logic)
    assert kinds(res.actions) == ["move"], res.actions
    # indicador em x=0.43 -> espelhado 0.57
    assert abs(res.actions[0][1] - 0.57 * 1919) < 2 and abs(res.actions[0][2] - 0.38 * 1079) < 2
    assert res.hand.pose == "open_palm" and res.hand.fingers_up == 5
    assert res.status == "Movendo cursor"


def test_frame_margin_reaches_corners():
    logic = GestureLogic(frame_margin=0.12)
    logic.set_screen(1920, 1080)
    res = settle(logic, dx=0.40, dy=-0.30)  # indicador em x=0.83 (espelhado 0.17), y=0.08
    assert res.actions[-1][1] < 150 and res.actions[-1][2] < 1, res.actions[-1]


def test_left_click_fires_once_then_repeats_after_cooldown():
    logic = GestureLogic()
    settle(logic)
    x, y = logic.prev_x, logic.prev_y
    res = logic.step([hand(LEFT_CLICK)])
    clicks = [a for a in res.actions if a[0] == "click"]
    assert clicks == [("click", "left", x, y)], res.actions
    assert (logic.prev_x, logic.prev_y) == (x, y), "o cursor deve ficar travado no quadro do clique"
    total = 0
    for _ in range(CLICK_COOLDOWN_FRAMES - 1):
        total += sum(1 for a in logic.step([hand(LEFT_CLICK)]).actions if a[0] == "click")
    assert total == 0
    res = logic.step([hand(LEFT_CLICK)])
    assert any(a[0] == "click" for a in res.actions), "o clique repete depois da espera, como no original"


def test_right_click():
    logic = GestureLogic()
    settle(logic)
    res = logic.step([hand(RIGHT_CLICK)])
    assert [a[1] for a in res.actions if a[0] == "click"] == ["right"]


def test_click_needs_stable_wrist():
    logic = GestureLogic()
    settle(logic)
    res = logic.step([hand(LEFT_CLICK, dx=0.05)])  # pulso andou 0.05 neste quadro
    assert not any(a[0] == "click" for a in res.actions)


def test_fist_drags_without_jump_and_releases():
    logic = GestureLogic()
    settle(logic)
    x, y = logic.prev_x, logic.prev_y
    res = logic.step([hand(FIST)])
    assert ("down", "left") in res.actions
    assert abs(logic.prev_x - x) < 0.01 and abs(logic.prev_y - y) < 0.01, "o cursor não pode saltar ao fechar a mão"
    res = settle(logic, FIST, dx=-0.10)  # mão 10% para a esquerda = cursor para a direita (espelho)
    assert "down" not in kinds(res.actions)
    expected = 0.10 / (1 - 2 * logic.frame_margin) * 1919
    assert abs((logic.prev_x - x) - expected) < 3, (logic.prev_x - x, expected)
    res = logic.step([hand(OPEN, dx=-0.10)])
    assert ("up", "left") in res.actions


# Punho "frouxo": dedos fechados, mas o polegar longe demais do indicador para contar como punho.
LOOSE_FIST = {**FIST, 4: (0.36, 0.66)}
# Mão fechando com o polegar encostado na ponta do médio (parece clique, mas é punho).
FIST_TOUCHING = {**FIST, 4: (0.49, 0.66)}


def test_fist_flicker_does_not_drop_the_drag():
    logic = GestureLogic(fist_release_frames=5)
    settle(logic)
    assert ("down", "left") in logic.step([hand(FIST)]).actions
    assert analyze_hand(hand(LOOSE_FIST)).is_fist is False
    seen = []
    for i in range(40):  # punho "piscando": 3 quadros ruins a cada 4
        seen += kinds(logic.step([hand(FIST if i % 4 == 0 else LOOSE_FIST)]).actions)
    assert "up" not in seen and "down" not in seen, seen
    logic.step([hand(FIST)])  # zera a contagem de quadros sem punho
    for _ in range(5):
        seen += kinds(logic.step([hand(LOOSE_FIST)]).actions)
    assert "up" not in seen, "ainda dentro da tolerância"
    assert ("up", "left") in logic.step([hand(LOOSE_FIST)]).actions, "passou da tolerância: solta"


def test_open_hand_releases_drag_immediately():
    logic = GestureLogic(fist_release_frames=30)
    settle(logic)
    logic.step([hand(FIST)])
    assert ("up", "left") in logic.step([hand(OPEN)]).actions


def test_closing_fist_is_not_a_click():
    feats = analyze_hand(hand(FIST_TOUCHING))
    assert feats.is_fist and feats.is_click_left, "pose de teste: punho com o polegar na ponta do médio"
    logic = GestureLogic()
    settle(logic)
    seen = []
    for _ in range(40):
        seen += kinds(logic.step([hand(FIST_TOUCHING)]).actions)
    assert "click" not in seen and seen.count("down") == 1 and "up" not in seen, seen


def test_click_ratio_makes_click_easier():
    near = {12: (0.36, 0.64), 11: (0.40, 0.62), 10: (0.45, 0.58)}  # médio perto, sem encostar
    ratio = analyze_hand(hand(near)).middle_ratio
    assert 0.4 < ratio < 0.8, ratio
    strict, easy = GestureLogic(click_ratio=0.4), GestureLogic(click_ratio=0.8)
    settle(strict), settle(easy)
    assert not any(a[0] == "click" for a in strict.step([hand(near)]).actions)
    assert any(a[0] == "click" for a in easy.step([hand(near)]).actions)


def test_pinch_freezes_cursor():
    logic = GestureLogic(pinch_freeze=True)
    settle(logic)
    x, y = logic.prev_x, logic.prev_y
    settle(logic, PINCH, frames=20)
    assert abs(logic.prev_x - x) < 0.01 and abs(logic.prev_y - y) < 0.01, (logic.prev_x - x, logic.prev_y - y)
    free = GestureLogic(pinch_freeze=False)
    settle(free)
    settle(free, PINCH, frames=20)
    assert abs(free.prev_x - x) > 50, "sem o congelamento o cursor segue o indicador, como no original"


def test_macro_toggles_fist_button():
    logic = GestureLogic()
    settle(logic)
    settle(logic, THUMB_OUT, frames=3)
    assert logic.alt_mode is True
    settle(logic, THUMB_OUT, frames=20)
    assert logic.alt_mode is True, "não pode ficar alternando dentro da espera"
    settle(logic, OPEN, frames=45)
    res = logic.step([hand(FIST)])
    assert ("down", "middle") in res.actions


def test_pinch_depth_scrolls():
    logic = GestureLogic()
    settle(logic, PINCH, frames=5)
    wheel = 0
    for i in range(1, 8):
        res = logic.step([hand(PINCH, scale=1 + 0.05 * i)])  # mão se aproximando
        wheel += sum(a[1] for a in res.actions if a[0] == "wheel")
    assert wheel > 0, wheel
    wheel = 0
    for i in range(7, 0, -1):
        res = logic.step([hand(PINCH, scale=1 + 0.05 * (i - 1))])
        wheel += sum(a[1] for a in res.actions if a[0] == "wheel")
    assert wheel < 0, wheel


def test_no_hands_releases_button():
    logic = GestureLogic()
    settle(logic)
    logic.step([hand(FIST)])
    res = logic.step([])
    assert res.actions == [("up", "left")] and res.hand is None


def test_dominant_hand_is_the_largest():
    small = hand(OPEN, scale=0.5, dx=0.3)
    big = hand(FIST)
    assert dominant_hand([small, big]) == 1
    logic = GestureLogic()
    settle(logic)
    res = logic.step([small, big])
    assert ("down", "left") in res.actions, "quem comanda é a mão mais próxima da câmera"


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
