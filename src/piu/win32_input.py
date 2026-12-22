"""Injeção de mouse e teclado no Windows via SendInput.

Todas as coordenadas são pixels físicos do desktop virtual (todos os monitores).
O processo precisa estar com DPI awareness ativada (veja ``enable_dpi_awareness``)
para que essas coordenadas coincidam com as das capturas de tela.

Limite do Windows: um processo comum não consegue enviar entrada para janelas
elevadas (administrador), para o prompt do UAC nem para a tela de bloqueio.
"""

from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)

ULONG_PTR = ctypes.c_size_t

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

WHEEL_DELTA = 120

# Marca que acompanha a nossa entrada simulada: é como ``focus.UserWatch`` separa o que o Piu fez do que o
# usuário fez, inclusive quando há mais de um servidor aberto.
MAGIC = 0x50495530

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.VkKeyScanW.argtypes = (wintypes.WCHAR,)
user32.VkKeyScanW.restype = ctypes.c_short
kernel32 = ctypes.WinDLL("kernel32")
kernel32.GetTickCount.restype = wintypes.DWORD

_injected = 0  # relógio do Windows (ms) da última entrada simulada por este processo


def last_injected_tick() -> int:
    return _injected


class InputError(RuntimeError):
    """Falha ao injetar entrada (por exemplo, janela elevada em primeiro plano)."""


def enable_dpi_awareness() -> None:
    """Faz o processo enxergar pixels físicos em todos os monitores."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor
    except (AttributeError, OSError):
        try:
            user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def virtual_screen() -> tuple[int, int, int, int]:
    """Retorna (x, y, largura, altura) do desktop virtual."""
    return (
        user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
        user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
        user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
        user32.GetSystemMetrics(SM_CYVIRTUALSCREEN),
    )


def get_cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def _send(*inputs: INPUT) -> None:
    global _injected
    n = len(inputs)
    arr = (INPUT * n)(*inputs)
    sent = user32.SendInput(n, arr, ctypes.sizeof(INPUT))
    if sent != n:
        raise InputError(
            "O Windows bloqueou a entrada simulada. Isso acontece quando a janela em "
            "primeiro plano roda como administrador, no prompt do UAC ou na tela de bloqueio."
        )
    _injected = int(kernel32.GetTickCount())


def _mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, MAGIC)
    return inp


# ---------------------------------------------------------------- mouse ----

_BUTTON_FLAGS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}

_held_lock = threading.Lock()
_held_buttons: set[str] = set()
_held_keys: list[int] = []


def _move_event(x: float, y: float) -> INPUT:
    vx, vy, vw, vh = virtual_screen()
    x = min(max(int(round(x)), vx), vx + vw - 1)
    y = min(max(int(round(y)), vy), vy + vh - 1)
    nx = int(round((x - vx) * 65535 / max(vw - 1, 1)))
    ny = int(round((y - vy) * 65535 / max(vh - 1, 1)))
    return _mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)


def move_to(x: float, y: float) -> None:
    """Move o cursor para a posição absoluta (pixels físicos do desktop virtual)."""
    _send(_move_event(x, y))


def move_smooth(x: float, y: float, duration: float = 0.3, steps: int | None = None) -> None:
    """Move em linha reta com passos intermediários (necessário para arrastar)."""
    sx, sy = get_cursor_pos()
    if steps is None:
        steps = max(2, min(60, int(duration * 60)))
    pause = duration / steps if steps else 0
    for i in range(1, steps + 1):
        t = i / steps
        t = t * t * (3 - 2 * t)  # suaviza início e fim
        move_to(sx + (x - sx) * t, sy + (y - sy) * t)
        if pause:
            time.sleep(pause)


def button_down(button: str = "left", at: tuple[int, int] | None = None) -> None:
    """``at``: o ponto em que apertar. Vai junto com o clique, numa entrada só: se o usuário estiver mexendo
    no mouse, o movimento dele não entra no meio."""
    flags = _BUTTON_FLAGS[button]
    with _held_lock:
        _send(*([_move_event(*at)] if at else []), _mouse(flags[0]))
        _held_buttons.add(button)


def button_up(button: str = "left") -> None:
    flags = _BUTTON_FLAGS[button]
    with _held_lock:
        _send(_mouse(flags[1]))
        _held_buttons.discard(button)


def click(button: str = "left", clicks: int = 1, interval: float = 0.08, at: tuple[int, int] | None = None) -> None:
    for i in range(clicks):
        button_down(button, at)
        time.sleep(0.02)
        button_up(button)
        if i + 1 < clicks:
            time.sleep(interval)


def wheel(delta: int, horizontal: bool = False) -> None:
    """Gira a roda. ``delta`` em unidades do Windows: 120 = um passo; positivo = para cima/direita."""
    if delta:
        _send(_mouse(MOUSEEVENTF_HWHEEL if horizontal else MOUSEEVENTF_WHEEL, data=int(delta)))


# -------------------------------------------------------------- teclado ----

VK = {
    "ctrl": 0x11, "control": 0x11, "lctrl": 0xA2, "rctrl": 0xA3,
    "shift": 0x10, "lshift": 0xA0, "rshift": 0xA1,
    "alt": 0x12, "lalt": 0xA4, "ralt": 0xA5, "altgr": 0xA5,
    "win": 0x5B, "windows": 0x5B, "super": 0x5B, "meta": 0x5B, "cmd": 0x5B, "rwin": 0x5C,
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09,
    "space": 0x20, "espaco": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
    "insert": 0x2D, "ins": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "capslock": 0x14, "numlock": 0x90, "scrolllock": 0x91,
    "printscreen": 0x2C, "prtsc": 0x2C, "pause": 0x13, "apps": 0x5D, "menu": 0x5D,
    "volumeup": 0xAF, "volumedown": 0xAE, "volumemute": 0xAD,
    "medianext": 0xB0, "mediaprev": 0xB1, "mediastop": 0xB2, "mediaplay": 0xB3,
    "multiply": 0x6A, "add": 0x6B, "subtract": 0x6D, "decimal": 0x6E, "divide": 0x6F,
    "plus": 0xBB, "minus": 0xBD, "comma": 0xBC, "period": 0xBE,
}
VK.update({f"f{i}": 0x6F + i for i in range(1, 25)})
VK.update({f"numpad{i}": 0x60 + i for i in range(10)})

_MODIFIER_VKS = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}
_EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E,
    0x5B, 0x5C, 0x5D, 0x6F, 0x90, 0xA3, 0xA5,
}


def key_to_vk(name: str) -> int:
    """Converte o nome de uma tecla ("ctrl", "f5", "a", "/") em virtual-key code."""
    key = name.strip().lower()
    if not key:
        raise InputError("Nome de tecla vazio.")
    if key in VK:
        return VK[key]
    if len(key) == 1:
        if key.isascii() and key.isalnum():
            return ord(key.upper())
        res = user32.VkKeyScanW(key)
        if res != -1:
            return res & 0xFF
    raise InputError(f"Tecla desconhecida: {name!r}")


def parse_combo(combo: str) -> list[int]:
    """Converte "ctrl+shift+s" na lista de virtual-key codes, na ordem dada."""
    text = combo.strip()
    if not text:
        raise InputError("Combinação de teclas vazia.")
    if text == "+":
        return [VK["plus"]]
    if text.endswith("++"):
        text = text[:-1] + "plus"
    return [key_to_vk(part) for part in text.split("+")]


def _key(vk: int, up: bool) -> INPUT:
    flags = KEYEVENTF_KEYUP if up else 0
    if vk in _EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(vk, user32.MapVirtualKeyW(vk, 0), flags, 0, MAGIC)
    return inp


def key_down(vk: int) -> None:
    with _held_lock:
        _send(_key(vk, False))
        _held_keys.append(vk)


def key_up(vk: int) -> None:
    with _held_lock:
        _send(_key(vk, True))
        if vk in _held_keys:
            _held_keys.remove(vk)


def press_combo(vks: list[int], hold: float = 0.03) -> None:
    """Pressiona as teclas na ordem, segura por ``hold`` segundos e solta na ordem inversa."""
    pressed: list[int] = []
    try:
        for vk in vks:
            key_down(vk)
            pressed.append(vk)
            time.sleep(0.01)
        time.sleep(hold)
    finally:
        for vk in reversed(pressed):
            try:
                key_up(vk)
            except InputError:
                pass


TYPE_CHUNK = 16  # caracteres enviados de uma vez; a pausa entre os blocos deixa o programa acompanhar


def _char_events(ch: str, newline: str) -> list[INPUT]:
    if ch == "\n":
        enter = [_key(0x0D, False), _key(0x0D, True)]
        return [_key(0x10, False), *enter, _key(0x10, True)] if newline == "shift+enter" else enter
    if ch == "\t":
        return [_key(0x09, False), _key(0x09, True)]
    units = ch.encode("utf-16-le")
    events = []
    for i in range(0, len(units), 2):
        code = int.from_bytes(units[i : i + 2], "little")
        for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
            inp = INPUT(type=INPUT_KEYBOARD)
            inp.ki = KEYBDINPUT(0, code, flags, 0, MAGIC)
            events.append(inp)
    return events


def type_text(text: str, delay: float = 0.01, newline: str = "enter", guard=None) -> int:
    """Digita texto Unicode (acentos e emojis incluídos). Retorna o total de caracteres.

    ``newline="shift+enter"`` pula linha sem enviar, como nos chats. ``guard`` é chamado antes de cada bloco:
    é onde se confere que o foco continua no lugar, e uma exceção dele interrompe a digitação.
    """
    chars = [ch for ch in text if ch != "\r"]
    for start in range(0, len(chars), TYPE_CHUNK):
        if guard is not None:
            guard()
        events = [event for ch in chars[start : start + TYPE_CHUNK] for event in _char_events(ch, newline)]
        _send(*events)
        if delay:
            time.sleep(delay)
    return len(chars)


# --------------------------------------------------------------- limpeza ----


def held_buttons() -> set[str]:
    with _held_lock:
        return set(_held_buttons)


def release_all() -> None:
    """Solta todo botão e tecla que este processo ainda esteja segurando."""
    with _held_lock:
        buttons = list(_held_buttons)
        keys = list(reversed(_held_keys))
        _held_buttons.clear()
        _held_keys.clear()
    for button in buttons:
        try:
            _send(_mouse(_BUTTON_FLAGS[button][1]))
        except InputError:
            pass
    for vk in keys:
        try:
            _send(_key(vk, True))
        except InputError:
            pass
