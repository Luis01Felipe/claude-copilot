"""O foco do teclado: onde a IA estava digitando, se o usuário mudou de lugar e como voltar.

A IA clica num campo e leva alguns segundos para decidir o que escrever. Nesse meio-tempo o usuário pode
clicar em outra janela para responder a alguém. Sem este módulo, o texto (e o Enter) iriam para lá.

* ``Anchor``: o lugar em que a última ação deixou o foco. É a janela, o campo e o ponto clicado.
* ``UserWatch``: sabe se o usuário clicou ou teclou depois disso.
* ``Focus.claim``: antes de digitar, confere o lugar e volta para ele se for preciso. Sem conseguir voltar,
  recusa: não digitar é sempre melhor que digitar na conversa errada.
* ``Focus.give_back``: depois de digitar, devolve ao usuário a janela em que ele estava.

O que o programa faz sozinho (abrir uma caixa de diálogo, levar o cursor para o campo seguinte) não é tratado
como desvio: enquanto o usuário não toca no computador, a âncora acompanha o foco.
"""

from __future__ import annotations

import ctypes
import os
import re
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, replace

import psutil

from . import system, uia, win32_input

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

GA_ROOT, GW_OWNER = 2, 4
user32.GetAncestor.argtypes, user32.GetAncestor.restype = (wintypes.HWND, wintypes.UINT), wintypes.HWND
user32.GetWindow.argtypes, user32.GetWindow.restype = (wintypes.HWND, wintypes.UINT), wintypes.HWND
user32.WindowFromPoint.argtypes, user32.WindowFromPoint.restype = (wintypes.POINT,), wintypes.HWND
user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)


class FocusError(RuntimeError):
    """O lugar em que a IA ia digitar não está mais disponível."""


# ------------------------------------------------------------ o usuário mexeu? ----


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


class _RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT), ("dwFlags", wintypes.DWORD),
                ("hwndTarget", wintypes.HWND)]


class _RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wintypes.DWORD), ("dwSize", wintypes.DWORD), ("hDevice", wintypes.HANDLE),
                ("wParam", wintypes.WPARAM)]


class _RAWMOUSE(ctypes.Structure):
    _fields_ = [("usFlags", wintypes.USHORT), ("_pad", wintypes.USHORT), ("usButtonFlags", wintypes.USHORT),
                ("usButtonData", wintypes.USHORT), ("ulRawButtons", wintypes.ULONG), ("lLastX", wintypes.LONG),
                ("lLastY", wintypes.LONG), ("ulExtraInformation", wintypes.ULONG)]


class _RAWINPUT(ctypes.Structure):
    _fields_ = [("header", _RAWINPUTHEADER), ("mouse", _RAWMOUSE)]


_LRESULT = ctypes.c_ssize_t
_WNDPROC = ctypes.WINFUNCTYPE(_LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class _WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", _WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR)]


user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.DefWindowProcW.restype = _LRESULT
user32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                   wintypes.HINSTANCE, wintypes.LPVOID)
user32.CreateWindowExW.restype = wintypes.HWND
user32.GetRawInputData.argtypes = (wintypes.HANDLE, wintypes.UINT, wintypes.LPVOID, ctypes.POINTER(wintypes.UINT),
                                   wintypes.UINT)
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.GetTickCount.restype = wintypes.DWORD

user32.SetTimer.argtypes = (wintypes.HWND, ctypes.c_size_t, wintypes.UINT, wintypes.LPVOID)
_WINEVENTPROC = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG, wintypes.LONG,
                                   wintypes.DWORD, wintypes.DWORD)
user32.SetWinEventHook.argtypes = (wintypes.UINT, wintypes.UINT, wintypes.HMODULE, _WINEVENTPROC, wintypes.DWORD,
                                   wintypes.DWORD, wintypes.UINT)
user32.SetWinEventHook.restype = wintypes.HANDLE

_WM_INPUT, _WM_TIMER, _RIDEV_INPUTSINK, _RID_INPUT = 0x00FF, 0x0113, 0x00000100, 0x10000003
_HWND_MESSAGE = wintypes.HWND(-3)


def seconds_idle() -> float:
    """Há quantos segundos ninguém mexe no mouse nem no teclado."""
    return ((kernel32.GetTickCount() - last_input_tick()) & 0xFFFFFFFF) / 1000


def last_input_tick() -> int:
    """O instante (relógio do Windows, em ms) da última entrada de teclado ou mouse, de quem quer que seja."""
    info = _LASTINPUTINFO(ctypes.sizeof(_LASTINPUTINFO), 0)
    user32.GetLastInputInfo(ctypes.byref(info))
    return int(info.dwTime)


class UserWatch:
    """Diz há quanto tempo o usuário clicou, teclou ou moveu o mouse.

    O mouse vem pela entrada bruta do Windows, e os cliques do próprio Piu são reconhecidos pela marca que
    levam. Do teclado não se lê tecla nenhuma: o Windows informa só o instante da última entrada, e o que não
    foi do mouse nem deste processo é do teclado. Esse instante é conferido a cada décimo de segundo e a cada
    troca de janela, para um Alt+Tab não passar despercebido.
    """

    SLACK = 40  # ms de folga entre o relógio do Windows e o nosso

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._mouse_ticks: list[int] = []  # instantes recentes de qualquer entrada do mouse
        self.last_click = 0.0  # relógio time.monotonic()
        self.last_key = 0.0
        self.last_move = 0.0
        self.ok = False

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="usuario", daemon=True)
            self._thread.start()
            self._ready.wait(1.0)

    def _run(self) -> None:
        try:
            self._listen()
        except Exception as exc:
            print(f"[piu] não acompanho o mouse do usuário: {type(exc).__name__}: {exc}", file=sys.stderr)
        finally:
            self.ok = False
            self._ready.set()

    def _listen(self) -> None:
        @_WNDPROC
        def proc(hwnd, message, wparam, lparam):
            if message == _WM_INPUT:
                self._on_input(lparam)
            elif message == _WM_TIMER:
                self.poll()
            return user32.DefWindowProcW(hwnd, message, wparam, lparam)

        instance = kernel32.GetModuleHandleW(None)
        name = f"PiuUsuario{os.getpid()}"
        cls = _WNDCLASS(0, proc, 0, 0, instance, None, None, None, None, name)
        if not user32.RegisterClassW(ctypes.byref(cls)):
            raise OSError("RegisterClass")
        hwnd = user32.CreateWindowExW(0, name, name, 0, 0, 0, 0, 0, _HWND_MESSAGE, None, instance, None)
        if not hwnd:
            raise OSError("CreateWindowEx")
        device = _RAWINPUTDEVICE(0x01, 0x02, _RIDEV_INPUTSINK, hwnd)  # 1/2 = mouse
        if not user32.RegisterRawInputDevices(ctypes.byref(device), 1, ctypes.sizeof(device)):
            raise OSError("RegisterRawInputDevices")
        user32.SetTimer(hwnd, 1, 100, None)

        @_WINEVENTPROC
        def changed(_hook, _event, _hwnd, _object, _child, _thread, _time):
            self.poll()

        # Troca de janela (0x0003) e de campo (0x8005), avisadas pelo Windows na hora em que acontecem.
        user32.SetWinEventHook(0x0003, 0x0003, None, changed, 0, 0, 0)
        user32.SetWinEventHook(0x8005, 0x8005, None, changed, 0, 0, 0)
        self.ok = True
        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.DispatchMessageW(ctypes.byref(msg))

    def _on_input(self, handle: int) -> None:
        data = _RAWINPUT()
        size = wintypes.UINT(ctypes.sizeof(data))
        got = user32.GetRawInputData(wintypes.HANDLE(handle), _RID_INPUT, ctypes.byref(data), ctypes.byref(size),
                                     ctypes.sizeof(_RAWINPUTHEADER))
        if got in (0, 0xFFFFFFFF):
            return
        tick = int(kernel32.GetTickCount())
        self._mouse_ticks = [t for t in self._mouse_ticks[-30:] if tick - t < 5000] + [tick]
        if data.mouse.ulExtraInformation == win32_input.MAGIC:
            return  # clique ou movimento do próprio Piu
        now = time.monotonic()
        if data.mouse.usButtonFlags & 0x0155:  # algum botão desceu (bits de "down")
            self.last_click = now
        else:
            self.last_move = now

    def poll(self) -> None:
        """Atualiza ``last_key``: uma entrada que não veio do mouse nem deste processo veio do teclado."""
        tick = last_input_tick()
        if self.ok and any(abs(tick - t) <= self.SLACK for t in self._mouse_ticks):
            return
        if win32_input.last_injected_tick() and tick <= win32_input.last_injected_tick() + self.SLACK:
            return
        age = max(0, (int(kernel32.GetTickCount()) - tick) & 0xFFFFFFFF) / 1000
        when = time.monotonic() - age
        if when > self.last_key + 0.02:
            self.last_key = when

    def touched_since(self, when: float) -> bool:
        """O usuário clicou ou teclou depois deste instante? Só mover o mouse não muda o foco e não conta."""
        self.poll()
        return self.last_click > when or self.last_key > when

    def idle(self) -> float:
        """Segundos desde o último clique ou tecla do usuário."""
        self.poll()
        latest = max(self.last_click, self.last_key)
        return time.monotonic() - latest if latest else 1e9


# --------------------------------------------------------------------- âncora ----


@dataclass(frozen=True)
class Anchor:
    hwnd: int  # janela de nível superior
    title: str
    point: tuple[int, int] | None = None  # ponto clicado, relativo ao canto da janela
    element: uia.Element | None = None  # o campo que ficou com o foco
    pid: int = 0  # o programa da janela: depois que ela fecha, o Windows já não diz

    def describe(self) -> str:
        where = f"a janela “{uia.shorten(self.title, 60)}”" if self.title else "a janela"
        return f"o {self.element.describe()} d{where}" if self.element and self.element.editable else where


def root_of(hwnd: int) -> int:
    return int(user32.GetAncestor(hwnd, GA_ROOT) or hwnd or 0) if hwnd else 0


def window_at(x: int, y: int) -> int:
    """A janela de nível superior que está num ponto da tela."""
    return root_of(user32.WindowFromPoint(wintypes.POINT(int(x), int(y))) or 0)


def _origin(hwnd: int) -> tuple[int, int]:
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top


def owned_by(hwnd: int, owner: int) -> bool:
    """``hwnd`` é uma caixa de diálogo (ou menu) aberta pela janela ``owner``?"""
    for _ in range(8):
        hwnd = int(user32.GetWindow(hwnd, GW_OWNER) or 0)
        if not hwnd:
            return False
        if hwnd == owner:
            return True
    return False


def _transient(hwnd: int) -> bool:
    """Menus, listas e dicas do Windows: aparecem por cima e somem sozinhos."""
    name = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(hwnd, name, 64)
    return name.value in ("#32768", "ComboLBox", "DropDown", "Xaml_WindowedPopupClass")


def same_title(a: str, b: str) -> bool:
    """Os dois títulos são da mesma página? Contadores ("(3) Conversas") e o * de não salvo mudam sozinhos."""
    def plain(text: str) -> str:
        return re.sub(r"[\W\d_]+", " ", re.sub(r"[(\[]\d+\+?[)\]]", " ", uia.fold(text))).strip()

    return a == b or plain(a) == plain(b)


def _same(a: uia.Element | None, b: uia.Element | None) -> bool:
    if a is None or b is None or not a.runtime_id:
        return False
    return a.runtime_id == b.runtime_id


def _alike(a: uia.Element, b: uia.Element) -> bool:
    """Outro objeto, mas o mesmo campo: a página se redesenhou e o elemento ganhou outra identidade."""
    if (a.kind, a.automation_id, a.name) != (b.kind, b.automation_id, b.name):
        return False
    # Nome e identificador se repetem (vários "Comentar" numa página, programas que dão o mesmo a todos os
    # campos): vale o que está no mesmo lugar. Um campo que cresce com o texto mantém o topo ou a base.
    (ax, ay, _aw, ah), (bx, by, _bw, bh) = a.rect, b.rect
    return abs(ax - bx) < 40 and min(abs(ay - by), abs(ay + ah - by - bh)) < 40


def _host_pids() -> set[int]:
    """O programa que abriu este servidor (o app do Claude, um terminal) e os pais dele."""
    global _hosts
    if _hosts is None:
        try:
            _hosts = {p.pid for p in psutil.Process().parents() if p.name().lower() != "explorer.exe"}
        except psutil.Error:
            _hosts = set()
    return _hosts


_hosts: set[int] | None = None


class Focus:
    """Lembra onde a IA está trabalhando e garante que ela digita lá."""

    FOLLOW = 90.0  # segundos em que a âncora acompanha o foco depois de uma ação
    OPENING = 20.0  # até aqui, um programa novo na frente é efeito da ação; depois, apareceu por conta própria
    EXPIRES = 15 * 60.0  # depois disso, "onde eu estava" já não diz nada: a IA precisa dizer o destino
    QUIET = 0.6  # pausa do usuário para tomar o foco sem embaralhar o que ele digita
    PATIENCE = 8.0  # quanto esperar por essa pausa

    def __init__(self, mascot_pid=lambda: 0) -> None:
        self.watch = UserWatch()
        self.mascot_pid = mascot_pid
        self.anchor: Anchor | None = None
        self.acted = 0.0  # fim da última ação da IA
        self._lock = threading.RLock()
        self._round = 0
        self._borrowed: tuple[int, tuple[int, int]] | None = None  # janela e cursor do usuário a devolver
        self._away = False  # o foco foi devolvido ao usuário: a próxima digitação precisa voltar

    # ------------------------------------------------------------- acompanhar
    def _current(self, need_element: bool = True) -> tuple[int, uia.Element | None]:
        hwnd = root_of(system.foreground_window())
        element = None
        if need_element and hwnd:
            try:
                element = uia.focused()
            except uia.UiaError:
                pass
            if element is not None and element.pid and element.pid != system._pid(hwnd) and element.hwnd \
                    and root_of(element.hwnd) != hwnd:
                element = None  # o foco mudou de janela entre uma pergunta e outra
        return hwnd, element

    def _ours(self, hwnd: int) -> bool:
        """É a janela do mascote? Ela nunca vira âncora: o foco cai nela a cada mensagem do usuário."""
        pid = self.mascot_pid()
        return bool(pid and hwnd) and system._pid(hwnd) == pid

    def forget(self) -> None:
        with self._lock:
            self.anchor = None
            self._round += 1

    def adopt(self, anchor: Anchor) -> None:
        """A IA trabalhou em segundo plano neste lugar: digitar agora precisa ir para lá, e não para a janela
        que o usuário tem na frente."""
        self.watch.start()
        with self._lock:
            self.anchor = anchor
            self.acted = time.monotonic()
            self._round += 1
            self._away = True

    def settle(self, point: tuple[int, int] | None = None, hwnd: int = 0) -> None:
        """Uma ação terminou: o lugar em que o foco ficar agora é a âncora.

        ``point`` é o ponto clicado, em pixels da tela. O foco leva um instante para chegar ao campo, então
        uma thread acompanha: enquanto o usuário não mexe, a âncora segue o foco.
        """
        self.watch.start()
        with self._lock:
            self.acted = time.monotonic()
            self._away = False
            self._round += 1
            turn = self._round
            target = hwnd or root_of(system.foreground_window())
            if not target or self._ours(target):
                if not self.anchor:
                    return
                target = self.anchor.hwnd
            relative = None
            if point is not None:
                left, top = _origin(target)
                relative = (point[0] - left, point[1] - top)
            same = self.anchor is not None and self.anchor.hwnd == target
            self.anchor = Anchor(target, system._title(target), relative or (self.anchor.point if same else None),
                                 self.anchor.element if same and point is None else None, system._pid(target))
        threading.Thread(target=self._follow, args=(turn, self.acted), name="ancora", daemon=True).start()

    def _follow(self, turn: int, since: float) -> None:
        pause = 0.05
        while time.monotonic() - since < self.FOLLOW:
            time.sleep(pause)
            pause = min(0.5, pause * 1.4)
            if turn != self._round or self.watch.touched_since(since):
                return
            hwnd, element = self._current()
            # Entre a pergunta e a resposta o usuário pode ter clicado: nesse caso a leitura não vale.
            if self.watch.touched_since(since):
                return
            with self._lock:
                if turn != self._round:
                    return
                self._adopt(hwnd, element)

    def _adopt(self, hwnd: int, element: uia.Element | None) -> None:
        if not hwnd or self._ours(hwnd) or self.anchor is None:
            return
        if hwnd != self.anchor.hwnd:
            if _transient(hwnd) or not self._led_to(self.anchor, hwnd):
                return
            self.anchor = Anchor(hwnd, system._title(hwnd), None, element, system._pid(hwnd))
        else:
            self.anchor = replace(self.anchor, title=system._title(hwnd), element=element or self.anchor.element)

    def _led_to(self, anchor: Anchor, hwnd: int) -> bool:
        """A ação da IA levou a esta janela? Outra janela do mesmo programa, sim. A de outro programa, só se
        a anterior continua aberta (senão foi o Windows que passou o foco adiante) e se não demorou."""
        if anchor.pid and system._pid(hwnd) == anchor.pid:
            return True
        return bool(user32.IsWindow(anchor.hwnd) and user32.IsWindowVisible(anchor.hwnd)
                    and not user32.IsIconic(anchor.hwnd)) and time.monotonic() - self.acted < self.OPENING

    # ----------------------------------------------------------------- voltar
    def claim(self, here: bool = False) -> str:
        """Garante que o teclado está no lugar certo antes de digitar. Devolve um aviso se precisou voltar.

        ``here``: digitar onde o foco estiver agora, porque o usuário acabou de pôr o cursor lá.
        """
        self.watch.start()
        anchor = self.anchor
        hwnd, _none = self._current(need_element=False)
        if here or anchor is None:
            self._refuse_own_chat(hwnd, here)
            return ""
        if not user32.IsWindow(anchor.hwnd):
            self.forget()
            raise FocusError(f"{anchor.describe().capitalize()} em que você estava foi fechada. Escolha outro destino "
                             "com `into`, um clique ou `window_focus`.")
        touched = self._away or self.watch.touched_since(self.acted)
        if touched and time.monotonic() - self.acted > self.EXPIRES:
            self.forget()
            raise FocusError("Faz tempo que você não mexe nessa janela e o usuário já usou o computador depois disso. "
                             "Diga o destino com `into`, clique no campo ou use `window_focus`.")
        if hwnd == anchor.hwnd or owned_by(hwnd, anchor.hwnd) or _transient(hwnd):
            if not touched or hwnd != anchor.hwnd:
                return ""  # foi o próprio programa que moveu o foco, ou nada mudou
            if anchor.element is None and anchor.point is None:
                return ""  # a IA só trouxe a janela para a frente, e ela continua na frente
            if anchor.element is not None:
                _hwnd, element = self._current()
                if _same(anchor.element, element) or (
                        element is not None and _alike(anchor.element, element)
                        and same_title(system._title(hwnd), anchor.title)):
                    return ""
        elif not touched and not self._ours(hwnd) and self._led_to(anchor, hwnd):
            # Outra janela veio para a frente sem o usuário mexer: foi a ação anterior que a abriu.
            self._refuse_own_chat(hwnd, False)
            with self._lock:
                self.anchor = Anchor(hwnd, system._title(hwnd), pid=system._pid(hwnd))
            return ""
        self._return_to(anchor, hwnd)
        who = "O usuário tinha ido para outro lugar" if touched else "Outra janela tinha tomado a frente"
        return f"{who}; voltei para {anchor.describe()} antes de digitar."

    def _refuse_own_chat(self, hwnd: int, here: bool) -> None:
        if self._ours(hwnd):
            raise FocusError("O foco está na janela do mascote (o próprio painel de chat): o texto cairia nele. Diga o "
                             "destino com `into`, clique no campo ou use `window_focus`, e tente de novo.")
        if not here and hwnd and system._pid(hwnd) in _host_pids():
            raise FocusError("O foco está na janela desta conversa: o texto cairia no seu próprio chat. Diga o destino "
                             "com `into`, clique no campo ou use `window_focus`, e tente de novo.")

    def _wait_quiet(self) -> None:
        """Espera o usuário fazer uma pausa: tomar o foco no meio de uma palavra mistura os dois textos."""
        limit = time.monotonic() + self.PATIENCE
        while self.watch.idle() < self.QUIET:
            if time.monotonic() > limit:
                raise FocusError("O usuário está digitando em outra janela sem parar. Não digitei nada, para não "
                                 "misturar os textos. Espere alguns segundos e tente de novo.")
            time.sleep(0.05)

    def _return_to(self, anchor: Anchor, current: int) -> None:
        self._wait_quiet()
        typed_there = self.watch.last_key > self.acted
        if current != anchor.hwnd and (typed_there or not self._ours(current)):
            self.borrow(current)
        if not system.focus_window(anchor.hwnd):
            raise FocusError(f"O Windows não deixou voltar para {anchor.describe()}. Não digitei nada.")
        if anchor.element is None and anchor.point is None:
            return  # a âncora era só a janela
        moved = not same_title(system._title(anchor.hwnd), anchor.title)
        if moved:
            self._back_to_tab(anchor)
            moved = not same_title(system._title(anchor.hwnd), anchor.title)
        # Com outro título, é outra página ou outro documento: um campo só parecido não serve.
        if anchor.element is not None and self._refocus(anchor, strict=moved):
            return
        if anchor.point is not None and not moved and self._click_again(anchor):
            return
        raise FocusError(f"Voltei à janela, mas não achei mais {anchor.describe()}: a página ou a aba mudou. Não digitei "
                         "nada. Olhe a tela e escolha o destino de novo.")

    def borrow(self, hwnd: int) -> None:
        """Anota a janela e o cursor do usuário, para devolver no fim da ação."""
        if hwnd and not self._borrowed:
            self._borrowed = (hwnd, win32_input.get_cursor_pos())

    def moved_since(self, when: float) -> bool:
        """A tela pode estar diferente do que a IA viu neste instante, por causa do usuário?"""
        return self._away or self.watch.touched_since(when)

    def _refocus(self, anchor: Anchor, strict: bool) -> bool:
        element = anchor.element
        fresh = uia.refresh(element)
        if fresh is None or not fresh.runtime_id:
            return False
        if not uia.set_focus(element):
            return False
        for _ in range(10):
            _hwnd, now = self._current()
            if _same(element, now) or (not strict and now is not None and _alike(element, now)):
                return True
            time.sleep(0.03)
        return False

    def _click_again(self, anchor: Anchor) -> bool:
        """Clica no mesmo ponto da janela, se o que está lá ainda é o mesmo campo."""
        left, top = _origin(anchor.hwnd)
        x, y = left + anchor.point[0], top + anchor.point[1]
        if window_at(x, y) != anchor.hwnd:
            return False
        if anchor.element is not None:
            try:
                there = uia.at_point(x, y)
            except uia.UiaError:
                there = None
            if there is None or not (_same(anchor.element, there) or _alike(anchor.element, there)):
                return False
        win32_input.move_to(x, y)
        time.sleep(0.03)
        win32_input.click(at=(x, y))
        time.sleep(0.08)
        return root_of(system.foreground_window()) == anchor.hwnd

    def _back_to_tab(self, anchor: Anchor) -> None:
        """O usuário trocou de aba na mesma janela: seleciona a aba cujo nome era o título da janela."""
        if not anchor.title:
            return
        try:
            tabs = uia.elements(anchor.hwnd, {50019}, visible_only=False)
        except uia.UiaError:
            return
        wanted = uia.fold(anchor.title)
        fits = [t for t in tabs if len(uia.fold(t.name)) > 3 and wanted.startswith(uia.fold(t.name)[:60])]
        if len(fits) != 1:
            return
        if uia.activate(fits[0]):
            limit = time.monotonic() + 1.5
            while time.monotonic() < limit and not same_title(system._title(anchor.hwnd), anchor.title):
                time.sleep(0.05)

    # --------------------------------------------------------------- devolver
    def give_back(self) -> str:
        """Devolve ao usuário a janela e o cursor que ele estava usando, se foram tomados."""
        with self._lock:
            borrowed, self._borrowed = self._borrowed, None
        if not borrowed:
            return ""
        hwnd, cursor = borrowed
        if not user32.IsWindow(hwnd) or self.watch.touched_since(self.acted):
            return ""  # ele já foi para onde queria
        with self._lock:
            self._round += 1  # a âncora fica no campo da IA, e não segue o foco devolvido
            self._away = True
        system.focus_window(hwnd)
        win32_input.move_to(*cursor)
        return "Devolvi ao usuário a janela em que ele estava."
