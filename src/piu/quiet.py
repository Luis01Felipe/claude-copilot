"""O trabalho em segundo plano: as mesmas ações de ``control``, sem o mouse nem o teclado do usuário.

Serve em dois lugares:

* **Nas janelas do usuário**, sem trazê-las para a frente: ele segue digitando em outra.
* **Numa tela invisível** (``desks``), em que só a IA trabalha.

Cada ação tenta primeiro o caminho direto da interface (``uia``: apertar o botão, trocar o texto do campo) e
depois as mensagens de ``hands``. Quando nenhum dos dois serve, a ação é recusada com ``NeedsFront`` **antes**
de fazer qualquer coisa: quem chamou decide se vale tomar o mouse do usuário.
"""

from __future__ import annotations

import io
import time
from typing import Callable, Optional

from . import finder, hands, screen, steps as steps_mod, system, uia, win32_input
from .control import _GLOBAL_KEYS, BUTTON_PT, Control, ControlError, landed
from .focus import Anchor, UserWatch, seconds_idle

# Copiar e colar passam pela área de transferência, que é uma só: a do usuário.
_CLIPBOARD = {"ctrl+c", "ctrl+x", "ctrl+v", "ctrl+insert", "shift+insert", "shift+delete"}


class NeedsFront(ControlError):
    """Só dá para fazer com o mouse ou o teclado do usuário. Nada foi feito ainda."""


def beheaded(typed: str, before: str | None, after: str | None) -> bool:
    """As primeiras letras se perderam? Só diz que sim quando o resto do campo está exatamente como devia."""
    return after is not None and before is not None and any(
        after == before + typed[lost:] for lost in range(1, min(4, len(typed))))


class _Bench:
    """Onde a IA está trabalhando. O foco do usuário não entra na conta: nada passa pela janela da frente."""

    def __init__(self, mascot_pid: Callable[[], int]) -> None:
        self.watch = UserWatch()
        self.mascot_pid = mascot_pid
        self.anchor: Anchor | None = None

    def _ours(self, hwnd: int) -> bool:
        pid = self.mascot_pid()
        return bool(pid and hwnd) and system._pid(hwnd) == pid

    def settle(self, point=None, hwnd: int = 0, element: uia.Element | None = None) -> None:
        if hwnd:
            self.anchor = Anchor(hwnd, system._title(hwnd), point, element, system._pid(hwnd))


class Quiet(Control):
    """``front``: o controle normal, para o que só o mouse do usuário resolve. None = nunca usar (tela invisível)."""

    IMAGE_EDGE = 1100  # a imagem é de uma janela só: menor que a da tela, e com menos tokens
    AWAY = 45.0  # segundos parado, com a janela na frente, para ela não contar mais como em uso

    def __init__(self, acting: Callable, max_edge: Callable[[], int], home: Callable[[], Optional[int]],
                 mascot_pid: Callable[[], int], stops: tuple = (), front: Control | None = None,
                 hidden: bool = False) -> None:
        super().__init__(acting, max_edge, home, mascot_pid, stops)
        self.focus = _Bench(mascot_pid)
        self.front = front
        self.hidden = hidden
        self.strict = False  # nesta sequência, não usar o mouse do usuário nem quando nada mais serve
        self.used_front = False
        self._hand = 0  # a janela filha que recebeu o último clique: é nela que se digita
        self._known: set[int] = set()
        self.touched: tuple[int, int, float] | None = None  # onde e quando foi a última ação, para quem assiste
        self._shot: tuple[screen.Frame, int] | None = None  # a última imagem de janela e de quem ela é
        self._shot_rect = (0, 0, 0, 0)

    # --------------------------------------------------------------- janelas
    def target(self, window: str = "") -> dict:
        """A janela pedida; senão, a que a última ação abriu, a da última ação ou a de cima."""
        if window:
            return self.match(window)[0]
        windows = self.windows()
        anchor = self.focus.anchor
        fresh = [w for w in windows if w["hwnd"] not in self._known and not w["minimized"]
                 and (self.hidden or (anchor and w["pid"] == anchor.pid))]
        known, self._known = self._known, {w["hwnd"] for w in windows}
        if known and fresh:
            self._hand = 0
            self.focus.settle(hwnd=fresh[0]["hwnd"])
            return fresh[0]
        if anchor:
            for w in windows:
                if w["hwnd"] == anchor.hwnd:
                    return w
            self.focus.anchor, self._hand = None, 0
            for w in windows:  # o diálogo fechou: volta para outra janela do mesmo programa
                if w["pid"] == anchor.pid and not w["minimized"]:
                    return w
        if self.hidden:
            if windows:
                return windows[0]
            raise ControlError("Não há nada aberto nesta tela invisível. Comece com o passo `open`.")
        return super().target("")

    @staticmethod
    def _ripen(element: uia.Element, root: int) -> None:
        """Um aviso do navegador ignora, calado, os cliques do primeiro meio segundo, para ninguém aceitá-lo sem ler."""
        if element.kind == "button" and hands.is_web(root) and uia.class_of(element) == "MdTextButton":
            time.sleep(0.6)

    def bring(self, window: dict) -> None:
        """Aqui a janela não vem para a frente: só deixa de estar minimizada."""
        hands.unfold(window["hwnd"])

    def _courtesy(self) -> None:
        pass

    def go(self, query: str) -> str:
        with self.acting("window_focus", f"trabalhar em {query[:40]}", window=query):
            ranked = [] if str(query).strip().isdigit() else finder.rank_windows(self.windows(), query,
                                                                                 self._home_rect())
            found = None
            if ranked and ranked[0][0] < self.FIRM or (not ranked and not str(query).strip().isdigit()):
                found = self.tab_of(query)
            if found:
                window, tab = found
                if self._user_is_in(window["hwnd"]) and not self.shows(window["title"], tab.name):
                    raise ControlError(
                        f"A aba “{uia.shorten(tab.name, 60)}” está na janela que o usuário está usando agora: trocá-la tiraria "
                        "a página dele da frente. Se as contas do Piu estiverem ligadas, trabalhe com where=\"contas\". "
                        "Senão, pergunte se pode trocar e, com o sim, use where=\"frente\".")
                self.bring(window)
                if not self._switch(window, tab, uia.press, lambda: self._tap(window["hwnd"], tab)):
                    raise NeedsFront("a aba não aceita ser aberta sem o mouse.")
            else:
                window = self.match(query)[0]
                self.bring(window)
            self._hand = 0
            self.focus.settle(hwnd=window["hwnd"])
        what = f"aba “{uia.shorten(tab.name, 70)}”" if found else f"janela “{uia.shorten(window['title'], 70)}”"
        return f"Trabalhando na {what}, sem trazê-la para a frente."

    @staticmethod
    def _tap(root: int, element: uia.Element) -> None:
        element = uia.refresh(element) or element
        if element.visible and hands.listens(hands.child_at(root, *element.center)):
            hands.click(root, *element.center)

    def _user_is_in(self, hwnd: int) -> bool:
        """O usuário está com esta janela na frente e mexeu no computador há pouco?"""
        if self.hidden or hands.root_of(system.foreground_window()) != hwnd:
            return False
        return seconds_idle() < self.AWAY

    def open(self, target: str, arguments: str = "", working_dir: str = "", new: bool = False,
             wait: float = 8.0) -> str:
        if self.front is None:
            raise ControlError("Aqui não dá para abrir programas.")
        site = None if new or arguments or finder.is_direct(target) else self._app(target)
        if site and site.target.startswith("https://") and self._is_open(site.name):
            return self.go(site.name)  # já está numa aba dele: não precisa vir para a frente
        if not self.strict:
            said = self.front.open(target, arguments, working_dir, new, wait)
            if self.front.focus.anchor:
                self.focus.settle(hwnd=self.front.focus.anchor.hwnd)
            return said
        with self.acting("app_launch", f"abrir {target[:40]}", target=target, arguments=arguments):
            what = target.strip().strip('"')
            if not finder.is_direct(what):
                app = self._app(what)
                found = None if arguments or new else self._window_of(app)
                if found:
                    self.focus.settle(hwnd=found["hwnd"])
                    return f"{app.name} já estava aberto. Trabalhando em “{uia.shorten(found['title'], 70)}”."
                what = app.target
            theirs = system.foreground_window()
            before = {w["hwnd"]: w["title"] for w in system.list_windows()}
            system.launch(what, arguments, working_dir, show=4)
            window = self._new_window(before, wait)
            if theirs and system.foreground_window() != theirs:
                system.focus_window(theirs)  # o programa tomou a frente: devolve ao usuário
            if window is None:
                return f"Aberto: {target}. Nenhuma janela nova apareceu em {wait:.0f} s."
            self.focus.settle(hwnd=window["hwnd"])
            return f"Aberto: {target}. Janela “{uia.shorten(window['title'], 80)}”."

    # ----------------------------------------------------------------- pontos
    def _frame(self) -> screen.Frame | None:
        if self.hidden:
            return self._shot[0] if self._shot else None
        return screen.current_frame(self.max_edge())

    def _point(self, x: float, y: float, frame: screen.Frame | None) -> tuple[int, int, int]:
        """O ponto da última imagem na tela, e a janela a que ele pertence."""
        if frame is None:
            raise ControlError("Ainda não há imagem desta tela. Termine a sequência com `screenshot` e escolha o ponto "
                               "na próxima, ou chame o elemento pelo nome.")
        px, py = screen.to_physical(x, y, self.max_edge(), frame=frame)
        if self._shot and self._shot[0] == frame:
            hwnd = self._shot[1]
            left, top, w, h = hands.rect_of(hwnd)
            if not w:
                raise ControlError("A janela da última imagem foi fechada. Tire outra captura.")
            seen_left, seen_top, seen_w, seen_h = self._shot_rect
            if (w, h) != (seen_w, seen_h):
                raise ControlError("A janela mudou de tamanho depois da imagem. Não cliquei. Tire outra captura.")
            return px + left - seen_left, py + top - seen_top, hwnd
        seen = self.front._seen if self.front else None
        if seen and seen[0] == frame:
            for w in seen[2]:
                left, top, width, height = w["rect"]
                if left <= px < left + width and top <= py < top + height:
                    now = next((n for n in self.windows() if n["hwnd"] == w["hwnd"]), None)
                    if now is None or now["rect"] != w["rect"] or now["title"] != w["title"]:
                        raise ControlError(f"“{uia.shorten(w['title'], 60)}” mudou depois da captura. Não cliquei. "
                                           "Tire outra.")
                    return px, py, w["hwnd"]
        raise NeedsFront("o ponto não está em nenhuma janela conhecida.")

    def _reveal(self, element: uia.Element, place: dict) -> uia.Element:
        if not element.visible:
            uia.scroll_into_view(element)
            time.sleep(0.15)
            element = uia.refresh(element) or element
        if not element.visible:
            raise ControlError(f"{element.describe().capitalize()} está fora da vista. Role a janela até ele.")
        return element

    def _reach(self, root: int, x: int, y: int, what: str) -> None:
        """Um clique por mensagem chega a este ponto? Senão, recusa antes de tentar."""
        if not hands.listens(hands.child_at(root, x, y)):
            raise NeedsFront(f"este programa só aceita {what} pelo mouse de verdade.")

    def _same_program_as_user(self, hwnd: int) -> bool:
        """Um atalho aqui valeria também para o que o usuário está digitando agora?"""
        return not self.hidden and hands.thread_of(hwnd) == hands.thread_of(system.foreground_window())

    # ----------------------------------------------------------------- mouse
    def click(self, on: str = "", x: float | None = None, y: float | None = None, window: str = "",
              button: str = "left", clicks: int = 1, modifiers: str = "", timeout: float = 6.0,
              frame: screen.Frame | None = None) -> str:
        kind = {1: "Clique", 2: "Duplo clique", 3: "Triplo clique"}[clicks]
        mods = win32_input.parse_combo(modifiers) if modifiers else []
        with self.acting("mouse_click", f"clique em {on[:40] or 'um ponto'}", on=on or None, x=x, y=y, window=window,
                         button=button, clicks=clicks):
            element = None
            if on:
                element, place = self.locate(on, window, timeout)
                root = place["hwnd"]
                self.bring(place)
                self._ripen(element, root)
                self.touched = (*element.center, time.monotonic())
                if button == "left" and clicks == 1 and not mods and not element.editable:
                    done = uia.press(element)
                    if done is not False:
                        self.focus.settle(hwnd=root)
                        late = " O programa ainda está atendendo: veja o resultado antes de repetir." if done is None else ""
                        return f"{kind} em {element.describe()}.{late}"
                element = self._reveal(element, place)
                px, py = element.center
            else:
                px, py, root = self._point(x, y, frame)
            if mods and self._same_program_as_user(root):
                raise NeedsFront("um clique com tecla segurada atrapalharia o que o usuário digita nesse programa.")
            self._reach(root, px, py, "o clique")
            self.touched = (px, py, time.monotonic())
            self._hand = hands.click(root, px, py, button, clicks, mods)
            if element is None:
                element = self._field_at(root, px, py)
            self.focus.settle((px, py), root, element if element is not None and element.editable else None)
        where = element.describe() if on else f"({x:.0f}, {y:.0f})"
        return f"{kind} {BUTTON_PT[button]} em {where}."

    def _field_at(self, root: int, x: int, y: int) -> uia.Element | None:
        """O campo de texto neste ponto, para conferir depois o que foi digitado."""
        try:
            inside = [e for e in uia.elements(root, uia._TEXT_ENTRY, timeout=2.0) if e.editable
                      and e.rect[0] <= x < e.rect[0] + e.rect[2] and e.rect[1] <= y < e.rect[1] + e.rect[3]]
        except uia.UiaError:
            return None
        return min(inside, key=lambda e: e.rect[2] * e.rect[3], default=None)

    def move(self, on: str = "", x: float | None = None, y: float | None = None, window: str = "",
             timeout: float = 6.0, frame: screen.Frame | None = None) -> str:
        with self.acting("mouse_move", f"passar sobre {on[:40] or 'um ponto'}", x=x, y=y, on=on or None):
            if on:
                element, place = self.locate(on, window, timeout)
                (px, py), root, where = self._reveal(element, place).center, place["hwnd"], element.describe()
            else:
                px, py, root = self._point(x, y, frame)
                where = f"({x:.0f}, {y:.0f})"
            self._reach(root, px, py, "o mouse por cima")
            hands.move(root, px, py)
        return f"Cursor próprio em {where}."

    def drag(self, x: float, y: float, to_x: float, to_y: float, button: str = "left", duration: float = 0.5,
             frame: screen.Frame | None = None) -> str:
        with self.acting("mouse_drag", "arrastar", from_x=x, from_y=y, to_x=to_x, to_y=to_y, button=button):
            px, py, root = self._point(x, y, frame)
            ex, ey, _root = self._point(to_x, to_y, frame)
            self._reach(root, px, py, "arrastar")
            self._hand = hands.drag(root, (px, py), (ex, ey), button, duration)
            self.focus.settle((px, py), root)
        return f"Arrastado de ({x:.0f}, {y:.0f}) até ({to_x:.0f}, {to_y:.0f})."

    def scroll(self, direction: str, amount: int = 5, x: float | None = None, y: float | None = None, on: str = "",
               window: str = "", timeout: float = 6.0, frame: screen.Frame | None = None) -> str:
        with self.acting("mouse_scroll", f"rolar {direction} x{amount}", direction=direction, amount=amount):
            element = None
            if on:
                element, place = self.locate(on, window, timeout)
                (px, py), root = element.center, place["hwnd"]
            elif x is not None:
                px, py, root = self._point(x, y, frame)
            else:
                place = self.target(window)
                self.bring(place)
                left, top, width, height = hands.rect_of(place["hwnd"])
                px, py, root = left + width // 2, top + height // 2, place["hwnd"]
            if hands.listens(hands.child_at(root, px, py)):
                hands.wheel(root, px, py, amount if direction in ("up", "right") else -amount,
                            direction in ("left", "right"))
            else:
                around = [element] if element else [e for e in uia.elements(root) if e.rect[0] <= px < e.rect[0] + e.rect[2]
                                                    and e.rect[1] <= py < e.rect[1] + e.rect[3]]
                inner = min(around, key=lambda e: e.rect[2] * e.rect[3], default=None)
                if inner is None or not uia.scroll(inner, direction, amount / 5):
                    raise NeedsFront("este programa só rola com a roda do mouse de verdade.")
            self.focus.settle(hwnd=root)
        return f"Rolagem {direction}, {amount} passo(s)."

    # --------------------------------------------------------------- teclado
    def _keyboard(self, root: int) -> int:
        """A janela filha em que as teclas devem cair."""
        focused = hands.focus_of(root)
        if focused:
            return focused
        if self._hand and hands.root_of(self._hand) in hands.layers(root):
            return self._hand
        return root

    def _combo(self, hwnd: int, vks: list[int]) -> None:
        if len(vks) > 1 and self._same_program_as_user(hwnd):
            raise NeedsFront("o usuário está digitando neste mesmo programa, e o atalho valeria para ele também.")
        hands.press(hwnd, vks)

    def type(self, text: str, into: str = "", window: str = "", clear: bool = False, enter: bool = False,
             paste: bool = False, here: bool = False, timeout: float = 6.0) -> str:
        if here:
            raise NeedsFront("`here` é o cursor do usuário.")
        with self.acting("type_text", f"digitar {len(text)} caractere(s)", chars=len(text), press_enter=enter,
                         into=into or None):
            if into:
                element, place = self.locate(into, window, timeout, field=True)
            else:
                place = self.target(window)
                element = self.focus.anchor.element if self.focus.anchor and \
                    self.focus.anchor.hwnd == place["hwnd"] else None
                if element is None and not self._hand and not hands.focus_of(place["hwnd"]):
                    raise ControlError("Diga o campo com `into`, ou clique nele antes.")
            if element is not None and element.password:
                raise ControlError("É um campo de senha: quem digita é o usuário, na tela dele.")
            root = place["hwnd"]
            self.bring(place)
            if element is not None:
                self.touched = (*element.center, time.monotonic())
            before = uia.text_of(element, timeout=1.0) if element else None
            whole = self._write_whole(element, root, text, before, clear, enter)
            newline = "shift+enter" if enter and "\n" in text else "enter"
            if not whole:
                keyboard = self._enter_field(element, place, bool(into), before, clear)
                if newline != "enter" and self._same_program_as_user(keyboard):
                    raise NeedsFront("pular linha sem enviar usa o Shift, que valeria para o usuário também.")
                hands.write(keyboard, text, newline)
            if text and element is not None:
                def again() -> None:
                    self._enter_field(element, place, True, None, True)
                    hands.write(self._keyboard(root), ("" if clear else before or "") + text, newline)

                self._arrived(text, element, "" if clear else before, None if whole or element.kind != "edit" else again)
            if enter:
                hands.press(self._keyboard(root), [win32_input.VK["enter"]])
            self.focus.settle(self.focus.anchor.point if self.focus.anchor else None, root, element)
        where = f" em {element.describe()}" if element is not None else ""
        return f"{len(text)} caractere(s) digitados{where}{' + Enter' if enter else ''}."

    def _write_whole(self, element: uia.Element | None, root: int, text: str, before: str | None, clear: bool,
                     enter: bool) -> bool:
        """Nos programas comuns, troca o texto do campo de uma vez. Páginas da web esperam ver as teclas."""
        if element is None or element.kind != "edit":
            return False
        px, py = element.center
        spot = hands.child_at(root, px, py)
        deaf = not hands.listens(spot)
        if hands.is_web(spot):
            return False
        if deaf and enter:
            raise NeedsFront("este programa só aceita o Enter pelo teclado de verdade.")
        if not clear and (before is None or len(before) > 5000):
            if deaf:
                raise NeedsFront("este campo só aceita texto pelo teclado de verdade.")
            return False
        if uia.set_value(element, text if clear else (before or "") + text):
            # O texto entrou sem o campo ter o foco: sem este clique, o Enter ou a próxima tecla iria para outro lugar.
            self._hand = spot if deaf else hands.click(root, px, py)
            hands.drain(self._hand)
            return True
        if deaf:
            raise NeedsFront("este campo só aceita texto pelo teclado de verdade.")
        return False

    def _enter_field(self, element: uia.Element | None, place: dict, aimed: bool, before: str | None,
                     clear: bool) -> int:
        """Põe o cursor de texto no campo, no fim do que já há nele. Devolve quem recebe as teclas."""
        root = place["hwnd"]
        if element is not None and aimed:
            element = self._reveal(element, place)
            px, py = element.center
            self._reach(root, px, py, "texto")
            self._hand = hands.click(root, px, py)
            hands.drain(self._hand)
            self._settle_in(element)
            keyboard = self._keyboard(root)
            if before and not clear:  # o clique caiu no meio do texto
                tall = element.rect[3] > 60
                if not (tall and self._same_program_as_user(keyboard)):
                    hands.press(keyboard, [win32_input.VK["ctrl"], win32_input.VK["end"]] if tall
                                else [win32_input.VK["end"]])
        keyboard = self._keyboard(root)
        if not hands.listens(keyboard):
            raise NeedsFront("este programa só aceita texto pelo teclado de verdade.")
        if clear and before != "":
            emptied = False
            if element is not None and element.kind == "edit":
                try:
                    until = time.monotonic() + 0.5
                    emptied = uia.set_value(element, "")
                    while emptied and uia.text_of(element, timeout=1.0):
                        if time.monotonic() > until:
                            emptied = False
                        time.sleep(0.02)
                except uia.UiaError:
                    pass
            if not emptied:
                self._combo(keyboard, win32_input.parse_combo("ctrl+a"))
                hands.press(keyboard, [win32_input.VK["delete"]])
                hands.drain(keyboard)
        return keyboard

    @staticmethod
    def _settle_in(element: uia.Element) -> None:
        """Espera o campo receber o foco: o navegador trata o clique depois das teclas que chegam junto com ele."""
        until = time.monotonic() + 0.6
        while time.monotonic() < until:
            now = uia.refresh(element, timeout=0.6)
            if now is None or now.focused:
                break
            time.sleep(0.02)
        time.sleep(0.03)

    def _arrived(self, text: str, element: uia.Element, before: str | None, again: Callable[[], None] | None) -> None:
        """O texto está no campo? Um Enter ou um próximo passo depende disso. ``again`` o digita de novo, inteiro."""
        until = time.monotonic() + 1.2
        while True:
            after = uia.text_of(uia.refresh(element) or element, timeout=1.0)
            if again and beheaded(text, before, after):
                if time.monotonic() > until:
                    again()
                    until, again = time.monotonic() + 1.2, None
            elif after == "" and before is not None and time.monotonic() < until:
                pass  # o navegador ainda não contou o que mudou no campo
            elif landed(text, before, after) is not False:
                return
            if time.monotonic() > until:
                break
            time.sleep(0.06)
        # Nada entrou: tentar de novo pelo teclado do usuário não duplica texto.
        raise NeedsFront("o campo não aceitou o texto em segundo plano.")

    def keys(self, keys: str, repeat: int = 1, hold: float = 0.0, here: bool = False, window: str = "") -> str:
        parts = keys.split()
        if not parts:
            raise ControlError("Informe ao menos uma tecla.")
        if here or any(part.lower().startswith(_GLOBAL_KEYS) for part in parts):
            raise NeedsFront("esse atalho vale para a tela inteira do usuário.")
        if self.hidden and any(part.lower() in _CLIPBOARD for part in parts):
            raise ControlError("A área de transferência é a do usuário, e a tela invisível não mexe nela. Leia com `read` "
                               "e escreva com `type`.")
        combos = [win32_input.parse_combo(part) for part in parts]
        with self.acting("press_keys", f"teclas {keys}", keys=keys, repeat=repeat):
            root = self.target(window)["hwnd"]
            keyboard = self._keyboard(root)
            if not hands.listens(keyboard):
                raise NeedsFront("este programa só aceita teclas pelo teclado de verdade.")
            for _ in range(repeat):
                for vks in combos:
                    if vks == win32_input.parse_combo("alt+f4"):
                        system.window_action(root, "close")
                        continue
                    self._combo(keyboard, vks)
                    time.sleep(0.03)
            self.focus.settle(self.focus.anchor.point if self.focus.anchor else None, root,
                              self.focus.anchor.element if self.focus.anchor else None)
        return f"Pressionado: {keys}" + (f" (x{repeat})" if repeat > 1 else "") + "."

    # ---------------------------------------------------------------- imagem
    def picture(self, window: str = "", edge: int = 0) -> tuple[bytes, screen.Frame, dict]:
        """A imagem da janela em que se trabalha. As coordenadas seguintes valem para ela."""
        place = self.target(window)
        self.bring(place)
        image, (left, top, w, h) = hands.picture(place["hwnd"])
        size = screen._scaled_size(w, h, edge or min(self.IMAGE_EDGE, self.max_edge()))
        if size != image.size:
            image = image.resize(size, screen.Image.LANCZOS)
        monitor = 0 if self.hidden else next(
            (m["index"] for m in screen.list_monitors()[1:] if finder.on_monitor(place, m)), 0)
        frame = screen.Frame(monitor, left, top, w, h, *size)
        self._shot, self._shot_rect = (frame, place["hwnd"]), hands.rect_of(place["hwnd"])
        if not self.hidden:
            screen.use_frame(frame)
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=80)
        return out.getvalue(), frame, place

    def _where(self, element: uia.Element) -> str:
        if self.hidden and not self._shot:
            return "sem imagem ainda"
        spot = screen.to_image(*element.center, frame=self._frame(), max_edge=self.max_edge())
        return f"({spot[0]:.0f}, {spot[1]:.0f})" if spot else "fora da última imagem"

    def _still(self, frame, **limits) -> None:
        try:
            hwnd = self.target()["hwnd"]
            screen.wait_still(frame, grab=lambda: hands.picture(hwnd)[0], **limits)
        except (ControlError, hands.HandsError):
            pass

    def _front_window(self) -> int:
        return self.focus.anchor.hwnd if self.focus.anchor else 0

    # ------------------------------------------------------------- sequência
    def do(self, step: steps_mod.Step, frame, check: Callable[[], None]) -> str:
        try:
            return super().do(step, frame, check)
        except hands.HandsError as exc:
            raise ControlError(str(exc)) from exc
        except NeedsFront as exc:
            if self.hidden:
                raise ControlError(f"Não dá para fazer isto numa tela invisível: {exc}") from exc
            if self.strict or self.front is None:
                raise ControlError(f"Sem o mouse do usuário não dá: {exc} Repita o passo com where=\"frente\" se puder "
                                   "interrompê-lo.") from exc
            why = str(exc)
        anchor = self.focus.anchor
        if not step.window and anchor and step.x is None:
            step = step.model_copy(update={"window": str(anchor.hwnd)})
        self.used_front = True
        said = self.front.do(step, frame, check)
        if self.front.focus.anchor:
            now = self.front.focus.anchor
            self.focus.settle(hwnd=now.hwnd, element=now.element)
        return f"{said} (com o mouse do usuário: {why})"

    def run(self, steps: list[steps_mod.Step], check: Callable[[], None], budget: float = 180.0) -> tuple[bool, str]:
        self.used_front = False
        if self.front is not None and self.front.focus.anchor is not self.focus.anchor:
            self.focus.anchor, self._hand = self.front.focus.anchor, 0  # uma ação avulsa mudou o lugar do trabalho
        done = super().run(steps, check, budget)
        if self.front is not None and self.focus.anchor and not self.used_front:
            self.front.focus.adopt(self.focus.anchor)  # uma ação avulsa depois desta continua no mesmo lugar
        return done

