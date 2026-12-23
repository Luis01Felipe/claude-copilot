"""Mouse e teclado próprios da IA: agem direto numa janela, sem mover o cursor nem tomar a frente do usuário.

O Windows tem um cursor só. Aqui ele não é usado: o clique, a tecla e a roda vão como mensagens para a janela
que as receberia, e a imagem vem da própria janela, mesmo coberta por outra. Funciona nos navegadores, nos
programas feitos com Electron e Qt e nos clássicos do Windows. Os programas de interface moderna (WinUI, WPF)
ignoram essas mensagens: neles, só as ações diretas de ``uia`` servem, e ``listens`` diz quando é o caso.
"""

from __future__ import annotations

import contextlib
import ctypes
import time
from ctypes import wintypes

from PIL import Image

from . import win32_input

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32")
kernel32 = ctypes.WinDLL("kernel32")
dwmapi = ctypes.WinDLL("dwmapi")

_HWND, _UINT, _INT = wintypes.HWND, wintypes.UINT, ctypes.c_int
_ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, _HWND, wintypes.LPARAM)


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD), ("hwndActive", _HWND), ("hwndFocus", _HWND),
                ("hwndCapture", _HWND), ("hwndMenuOwner", _HWND), ("hwndMoveSize", _HWND), ("hwndCaret", _HWND),
                ("rcCaret", wintypes.RECT)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


for _name, _args, _result in (
        ("EnumWindows", (_ENUM, wintypes.LPARAM), wintypes.BOOL),
        ("ChildWindowFromPointEx", (_HWND, wintypes.POINT, _UINT), _HWND),
        ("ScreenToClient", (_HWND, ctypes.POINTER(wintypes.POINT)), wintypes.BOOL),
        ("PostMessageW", (_HWND, _UINT, wintypes.WPARAM, wintypes.LPARAM), wintypes.BOOL),
        ("SendMessageTimeoutW", (_HWND, _UINT, wintypes.WPARAM, wintypes.LPARAM, _UINT, _UINT, ctypes.c_void_p),
         ctypes.c_ssize_t),
        ("GetWindowThreadProcessId", (_HWND, ctypes.c_void_p), wintypes.DWORD),
        ("GetGUIThreadInfo", (wintypes.DWORD, ctypes.POINTER(_GUITHREADINFO)), wintypes.BOOL),
        ("AttachThreadInput", (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL), wintypes.BOOL),
        ("GetKeyboardState", (ctypes.c_void_p,), wintypes.BOOL),
        ("SetKeyboardState", (ctypes.c_void_p,), wintypes.BOOL),
        ("GetWindow", (_HWND, _UINT), _HWND), ("GetAncestor", (_HWND, _UINT), _HWND),
        ("GetWindowRect", (_HWND, ctypes.POINTER(wintypes.RECT)), wintypes.BOOL),
        ("GetClassNameW", (_HWND, wintypes.LPWSTR, _INT), _INT), ("GetWindowTextLengthW", (_HWND,), _INT),
        ("IsWindowVisible", (_HWND,), wintypes.BOOL), ("IsIconic", (_HWND,), wintypes.BOOL),
        ("IsHungAppWindow", (_HWND,), wintypes.BOOL), ("PrintWindow", (_HWND, wintypes.HDC, _UINT), wintypes.BOOL),
        ("GetDC", (_HWND,), wintypes.HDC), ("ReleaseDC", (_HWND, wintypes.HDC), _INT),
        ("ShowWindow", (_HWND, _INT), wintypes.BOOL), ("GetForegroundWindow", (), _HWND),
        ("SetWindowPos", (_HWND, _HWND, _INT, _INT, _INT, _INT, _UINT), wintypes.BOOL)):
    getattr(user32, _name).argtypes, getattr(user32, _name).restype = _args, _result
for _name, _args, _result in (
        ("CreateCompatibleDC", (wintypes.HDC,), wintypes.HDC),
        ("CreateCompatibleBitmap", (wintypes.HDC, _INT, _INT), wintypes.HBITMAP),
        ("SelectObject", (wintypes.HDC, wintypes.HGDIOBJ), wintypes.HGDIOBJ),
        ("GetDIBits", (wintypes.HDC, wintypes.HBITMAP, _UINT, _UINT, ctypes.c_void_p, ctypes.c_void_p, _UINT), _INT),
        ("DeleteObject", (wintypes.HGDIOBJ,), wintypes.BOOL), ("DeleteDC", (wintypes.HDC,), wintypes.BOOL)):
    getattr(gdi32, _name).argtypes, getattr(gdi32, _name).restype = _args, _result

WM_KEYDOWN, WM_KEYUP, WM_CHAR, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x102, 0x104, 0x105
WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x200, 0x20A, 0x20E
_BUTTONS = {"left": (0x201, 0x202, 0x203, 0x01), "right": (0x204, 0x205, 0x206, 0x02),
            "middle": (0x207, 0x208, 0x209, 0x10)}  # apertar, soltar, duplo e a marca de "apertado"
_SHIFT, _CTRL, _ALT = 0x10, 0x11, 0x12
_SIDES = {_SHIFT: 0xA0, _CTRL: 0xA2, _ALT: 0xA4}
_GA_ROOT, _GW_OWNER = 2, 4
_SKIP = 0x1 | 0x2 | 0x4  # invisíveis, desativadas e transparentes
# Interfaces que leem o mouse e o teclado por outro caminho e ignoram as mensagens.
_DEAF = ("ApplicationFrame", "Windows.UI.", "WinUIDesktop", "Microsoft.UI.", "HwndWrapper[", "Xaml_")


class HandsError(RuntimeError):
    """A janela não está em condições de receber a ação. Nada foi feito."""


# ------------------------------------------------------------------- janelas ----


def class_of(hwnd: int) -> str:
    name = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, name, 128)
    return name.value


def rect_of(hwnd: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def thread_of(hwnd: int) -> int:
    return int(user32.GetWindowThreadProcessId(hwnd, None)) if hwnd else 0


def root_of(hwnd: int) -> int:
    return int(user32.GetAncestor(hwnd, _GA_ROOT) or hwnd or 0) if hwnd else 0


def listens(hwnd: int) -> bool:
    """Esta janela atende a cliques e teclas enviados como mensagem?"""
    return not class_of(hwnd).startswith(_DEAF)


def is_web(hwnd: int) -> bool:
    """A janela é desenhada por um navegador (ou por um programa feito com um)?"""
    return class_of(hwnd).startswith(("Chrome_", "Mozilla"))


def _shown(hwnd: int) -> bool:
    if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
        return False
    cloaked = wintypes.DWORD()
    dwmapi.DwmGetWindowAttribute(_HWND(hwnd), 14, ctypes.byref(cloaked), 4)
    return not cloaked.value


def _belongs(hwnd: int, root: int) -> bool:
    """É a janela, um diálogo dela ou um menu ou lista que ela abriu?"""
    if hwnd == root:
        return True
    owner = hwnd
    for _ in range(8):
        owner = int(user32.GetWindow(owner, _GW_OWNER) or 0)
        if owner == root:
            return True
        if not owner:
            break
    return thread_of(hwnd) == thread_of(root) and not user32.GetWindowTextLengthW(hwnd)


def layers(root: int) -> list[int]:
    """A janela e o que ela pôs por cima (diálogos, menus, listas), de cima para baixo."""
    found: list[int] = []

    @_ENUM
    def each(hwnd, _):
        if _shown(hwnd) and _belongs(hwnd, root):
            _x, _y, w, h = rect_of(hwnd)
            if w > 1 and h > 1:
                found.append(int(hwnd))
        return True

    user32.EnumWindows(each, 0)
    return found if root in found else [*found, root]


def _client(hwnd: int, x: int, y: int) -> wintypes.POINT:
    point = wintypes.POINT(int(x), int(y))
    user32.ScreenToClient(hwnd, ctypes.byref(point))
    return point


def child_at(root: int, x: int, y: int) -> int:
    """A janela filha que receberia o clique neste ponto, mesmo que outro programa esteja por cima."""
    top = root
    for hwnd in layers(root):
        left, upper, w, h = rect_of(hwnd)
        if left <= x < left + w and upper <= y < upper + h:
            top = hwnd
            break
    for _ in range(12):
        child = int(user32.ChildWindowFromPointEx(top, _client(top, x, y), _SKIP) or 0)
        if not child or child == top:
            break
        top = child
    return top


def focus_of(root: int) -> int:
    """A janela filha com o foco do teclado dentro de ``root``. 0 quando o foco do programa está em outra."""
    info = _GUITHREADINFO(cbSize=ctypes.sizeof(_GUITHREADINFO))
    if user32.GetGUIThreadInfo(thread_of(root), ctypes.byref(info)) and info.hwndFocus:
        if root_of(int(info.hwndFocus)) in layers(root):
            return int(info.hwndFocus)
    return 0


def unfold(hwnd: int) -> None:
    """Abre uma janela minimizada atrás das outras, sem lhe dar o foco."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
        user32.SetWindowPos(hwnd, 1, 0, 0, 0, 0, 0x1 | 0x2 | 0x10)  # HWND_BOTTOM; sem mover, redimensionar nem ativar
        time.sleep(0.25)


def drain(hwnd: int, waiting: int = 4, ms: int = 2000) -> bool:
    """Espera o programa ler as ``waiting`` mensagens que estão na fila dele. False se ele parou de responder.

    Uma mensagem enviada com resposta passa na frente das que estão na fila, e o programa lê uma da fila entre duas
    respostas: por isso uma volta por mensagem.
    """
    for turn in range(waiting + 2):
        if not user32.SendMessageTimeoutW(hwnd, 0, 0, 0, 0x2, ms, ctypes.byref(ctypes.c_size_t())):
            return False
        if turn < 6:
            time.sleep(0.003)
    return True


def _post(hwnd: int, message: int, wparam: int, lparam: int) -> None:
    if not user32.PostMessageW(hwnd, message, wparam, ctypes.c_ssize_t(lparam).value):
        code = ctypes.get_last_error()
        raise HandsError("O Windows não deixou agir nesta janela" + (
            ": ela roda como administrador." if code == 5 else " (ela pode ter sido fechada)."))


def _spot(hwnd: int, x: int, y: int) -> int:
    point = _client(hwnd, x, y)
    return (point.y & 0xFFFF) << 16 | (point.x & 0xFFFF)


# --------------------------------------------------------------------- mouse ----


def click(root: int, x: int, y: int, button: str = "left", clicks: int = 1, modifiers: list[int] | None = None,
          again: bool = False) -> int:
    """Clica num ponto da tela, na janela ``root``. Devolve a janela filha que recebeu o clique. ``again``: este é o
    segundo clique de um duplo, e o primeiro já foi."""
    target = child_at(root, x, y)
    down, up, double, mark = _BUTTONS[button]
    held = modifiers or []
    keys = (0x8 if _CTRL in held else 0) | (0x4 if _SHIFT in held else 0)
    where = _spot(target, x, y)
    with holding(target, held):
        _post(target, WM_MOUSEMOVE, keys, where)
        time.sleep(0.015)
        for i in range(clicks):
            _post(target, double if (i + again) % 2 else down, mark | keys, where)
            time.sleep(0.02)
            _post(target, up, keys, where)
            time.sleep(0.03)
        if held:
            drain(target)
    return target


def move(root: int, x: int, y: int) -> int:
    target = child_at(root, x, y)
    _post(target, WM_MOUSEMOVE, 0, _spot(target, x, y))
    return target


def drag(root: int, start: tuple[int, int], end: tuple[int, int], button: str = "left", duration: float = 0.4) -> int:
    target = child_at(root, *start)
    down, up, _double, mark = _BUTTONS[button]
    _post(target, WM_MOUSEMOVE, 0, _spot(target, *start))
    _post(target, down, mark, _spot(target, *start))
    try:
        turns = max(6, int(duration * 40))
        for i in range(1, turns + 1):
            t = i / turns
            _post(target, WM_MOUSEMOVE, mark, _spot(target, round(start[0] + (end[0] - start[0]) * t),
                                                    round(start[1] + (end[1] - start[1]) * t)))
            time.sleep(duration / turns)
    finally:
        _post(target, up, 0, _spot(target, *end))
    return target


def wheel(root: int, x: int, y: int, turns: int, horizontal: bool = False) -> int:
    """Gira a roda ``turns`` passos: positivo = para cima ou para a direita."""
    target = child_at(root, x, y)
    delta = win32_input.WHEEL_DELTA if turns > 0 else -win32_input.WHEEL_DELTA
    where = (int(y) & 0xFFFF) << 16 | (int(x) & 0xFFFF)  # a roda usa coordenadas da tela
    for _ in range(abs(turns)):
        _post(target, WM_MOUSEHWHEEL if horizontal else WM_MOUSEWHEEL, (delta & 0xFFFF) << 16, where)
        time.sleep(0.015)
    return target


# ------------------------------------------------------------------- teclado ----


def _scan(vk: int) -> int:
    return win32_input.user32.MapVirtualKeyW(vk, 0) << 16 | (0x1000000 if vk in win32_input._EXTENDED_VKS else 0)


@contextlib.contextmanager
def holding(hwnd: int, held: list[int]):
    """As teclas ``held`` apertadas, só para o programa desta janela."""
    if not held:
        yield
        return
    me, other = int(kernel32.GetCurrentThreadId()), thread_of(hwnd)
    if not user32.AttachThreadInput(me, other, True):
        raise HandsError("O Windows não deixou usar atalhos nesta janela.")
    before = (ctypes.c_ubyte * 256)()
    try:
        user32.GetKeyboardState(before)
        state = (ctypes.c_ubyte * 256)(*before)
        for vk in held:
            state[vk] = state[_SIDES.get(vk, vk)] = 0x80
        user32.SetKeyboardState(state)
        yield
    finally:
        user32.SetKeyboardState(before)
        user32.AttachThreadInput(me, other, False)


def press(hwnd: int, vks: list[int], hold: float = 0.0) -> None:
    """Uma tecla ou um atalho, na janela ``hwnd``."""
    held = [vk for vk in vks if vk in _SIDES]
    rest = [vk for vk in vks if vk not in _SIDES]
    if any(vk in win32_input._MODIFIER_VKS for vk in rest):
        raise HandsError("Atalhos com a tecla Windows valem para a tela do usuário inteira.")
    alt = _ALT in held and _CTRL not in held
    down, up, context = (WM_SYSKEYDOWN, WM_SYSKEYUP, 0x20000000) if alt else (WM_KEYDOWN, WM_KEYUP, 0)
    with holding(hwnd, held):
        for vk in held:
            _post(hwnd, down, vk, 1 | _scan(vk) | context)
        for vk in rest:
            _post(hwnd, down, vk, 1 | _scan(vk) | context)
            if hold:
                time.sleep(hold)
            _post(hwnd, up, vk, 0xC0000001 | _scan(vk) | context)
        if held:
            drain(hwnd, len(held) + 2 * len(rest))  # o programa precisa ler o atalho antes de as teclas serem soltas
            time.sleep(0.03)
        for vk in reversed(held):
            _post(hwnd, up, vk, 0xC0000001 | _scan(vk))
        # Ao ler uma tecla, o programa procura na fila a letra que ela produz. Uma letra que chegasse agora seria
        # tomada por ela e sumiria.
        drain(hwnd, 2 * len(vks))


def write(hwnd: int, text: str, newline: str = "enter") -> int:
    """Escreve no campo que tem o foco dentro da janela ``hwnd``. Devolve quantos caracteres enviou."""
    chars = [ch for ch in text if ch != "\r"]
    for i, ch in enumerate(chars):
        if ch == "\n":
            drain(hwnd, 64)
            press(hwnd, [_SHIFT, 0x0D] if newline == "shift+enter" else [0x0D])
        elif ch == "\t":
            press(hwnd, [0x09])
        else:
            units = ch.encode("utf-16-le")
            for at in range(0, len(units), 2):
                _post(hwnd, WM_CHAR, int.from_bytes(units[at:at + 2], "little"), 1)
        if i % 64 == 63 and not drain(hwnd, 64):
            raise HandsError("O programa parou de responder no meio da digitação. Confira o que entrou no campo.")
    drain(hwnd, min(64, len(chars)))
    return len(chars)


# -------------------------------------------------------------------- imagem ----


def _print(hwnd: int, w: int, h: int) -> Image.Image | None:
    """O desenho de uma janela, pedido a ela mesma: não importa o que está por cima."""
    if user32.IsHungAppWindow(hwnd):
        return None
    screen_dc = user32.GetDC(None)
    memory = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, w, h)
    before = gdi32.SelectObject(memory, bitmap)
    try:
        if not user32.PrintWindow(hwnd, memory, 2):  # PW_RENDERFULLCONTENT: inclui o que a placa de vídeo desenha
            return None
        header = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), w, -h, 1, 32)
        pixels = ctypes.create_string_buffer(w * h * 4)
        gdi32.SelectObject(memory, before)
        gdi32.GetDIBits(memory, bitmap, 0, h, pixels, ctypes.byref(header), 0)
        return Image.frombytes("RGB", (w, h), pixels.raw, "raw", "BGRX")
    finally:
        gdi32.SelectObject(memory, before)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory)
        user32.ReleaseDC(None, screen_dc)


def picture(root: int) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """A imagem da janela com o que ela abriu por cima, e o retângulo da tela que a imagem cobre."""
    stack = [(h, rect_of(h)) for h in layers(root)]
    left = min(r[0] for _h, r in stack)
    top = min(r[1] for _h, r in stack)
    right = max(r[0] + r[2] for _h, r in stack)
    bottom = max(r[1] + r[3] for _h, r in stack)
    if right - left > 8000 or bottom - top > 8000:  # uma janela escondida longe da tela
        stack = [(root, rect_of(root))]
        left, top = stack[0][1][:2]
        right, bottom = left + stack[0][1][2], top + stack[0][1][3]
    image = Image.new("RGB", (max(1, right - left), max(1, bottom - top)), (32, 32, 32))
    drawn = 0
    for hwnd, (x, y, w, h) in reversed(stack):
        part = _print(hwnd, w, h) if w > 0 and h > 0 else None
        if part is not None:
            image.paste(part, (x - left, y - top))
            drawn += 1
    if not drawn:
        raise HandsError("O programa não entregou a imagem da janela.")
    return image, (left, top, right - left, bottom - top)
