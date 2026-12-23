"""As ações no computador, usadas pelas ferramentas avulsas e pelas sequências (`run_steps`).

Três ideias orientam este módulo:

* **Nome em vez de ponto.** Um botão é procurado pelo nome na interface do programa (``uia``), sem captura de
  tela. A imagem fica para o que não tem nome.
* **Esperar o que se quer, não um tempo fixo.** Clicar em “Salvar” espera o “Salvar” aparecer. Uma captura
  espera a tela parar de mudar.
* **Conferir o lugar antes de digitar.** O teclado só é usado depois de ``focus.Focus.claim``.
"""

from __future__ import annotations

import difflib
import re
import time
from dataclasses import replace
from typing import Callable, Optional

from . import finder, screen, steps as steps_mod, system, uia, win32_input
from .focus import Anchor, Focus, FocusError, _host_pids, _transient, owned_by, root_of, same_title, window_at

BUTTON_PT = {"left": "esquerdo", "right": "direito", "middle": "do meio"}
BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "vivaldi.exe", "brave.exe", "opera.exe", "arc.exe"}
# Atalhos que valem para o Windows inteiro: não dependem de onde está o cursor.
_GLOBAL_KEYS = ("win", "alt+tab", "ctrl+alt+", "ctrl+shift+esc", "volume", "media", "printscreen", "prtsc")


# O que um programa escreve enquanto trabalha: "Salvando…", "Carregando dados…", "Aguarde".
_BUSY = re.compile(r"(salvando|carregando|enviando|processando|atualizando|gerando|conectando|aguarde|saving|loading|"
                   r"sending|processing|updating|uploading|connecting|please wait)\b")
_ACTS = {"click", "type", "keys", "scroll", "drag"}


class ControlError(RuntimeError):
    """A ação não pôde ser feita como pedida. A mensagem diz o que fazer em seguida."""


KNOWN = (ControlError, FocusError, uia.UiaError, finder.FinderError, win32_input.InputError, screen.ScreenError,
         system.SystemError_)


def _squash(text: str) -> str:
    """Só letras e números, para comparar o digitado com o que o campo diz ter (aspas e espaços variam)."""
    return re.sub(r"[\W_]+", "", uia.fold(text))


def landed(typed: str, before: str | None, after: str | None) -> bool | None:
    """O texto digitado está no campo? None quando não dá para saber."""
    wanted = _squash(typed)[-48:]
    if not wanted or after is None:
        return None
    have = _squash(after)
    if wanted in have:
        return True
    if not have:
        return None  # muitos campos ricos não contam o que têm
    match = difflib.SequenceMatcher(None, wanted, have[-len(wanted) * 3:], autojunk=False)
    if sum(block.size for block in match.get_matching_blocks()) >= 0.8 * len(wanted):
        return True  # o corretor do programa mudou um detalhe
    return False if before is not None and _squash(before) == have else None


class Control:
    """O mouse, o teclado e as janelas, com a memória de onde a IA está trabalhando."""

    MAX_REFS = 3000

    def __init__(self, acting: Callable, max_edge: Callable[[], int], home: Callable[[], Optional[int]],
                 mascot_pid: Callable[[], int], stops: tuple = ()) -> None:
        self.stops = stops  # erros que interrompem tudo, mesmo num passo opcional: a pausa do usuário
        self.acting = acting  # contexto de uma ação: checa a pausa, registra e afasta os gestos
        self.max_edge = max_edge
        self.home = home  # monitor de referência: o do mascote, no chat dele
        self.focus = Focus(mascot_pid)
        self._refs: dict[str, uia.Element] = {}
        self._ref_windows: dict[str, int] = {}
        self._next_ref = 1
        self._seen: tuple[screen.Frame, float, list[dict]] | None = None  # as janelas na hora da captura
        self._behind = False  # a última imagem é de uma janela que pode estar atrás de outras
        self._steady: set[tuple[int, str]] = set()  # avisos que parecem espera, mas ficam na janela o tempo todo

    def saw(self, frame: screen.Frame, window: dict | None = None) -> None:
        """Guarda onde estava cada janela nesta captura: é com base nela que a IA vai escolher onde clicar.
        ``window``: a imagem é só dela, que pode estar atrás de outras."""
        self.focus.watch.start()
        self._behind = window is not None
        self._seen = (frame, time.monotonic(), [w for w in system.list_windows() if not w["minimized"]
                                                and (window is None or w["hwnd"] == window["hwnd"])])

    # --------------------------------------------------------------- janelas
    def _home_rect(self) -> dict | None:
        index = self.home()
        try:
            return screen.monitor_rect(index) if index else None
        except screen.ScreenError:
            return None

    def windows(self) -> list[dict]:
        """As janelas abertas, menos a do mascote."""
        return [w for w in system.list_windows() if not self.focus._ours(w["hwnd"])]

    def match(self, query: str) -> tuple[dict, list[dict]]:
        """A janela de que se fala e as outras que também serviriam."""
        windows = self.windows()
        text = str(query).strip()
        if text.isdigit():
            for w in windows:
                if w["hwnd"] == int(text):
                    return w, []
            raise ControlError(f"Nenhuma janela com hwnd {text}. Veja `window_list`.")
        ranked = finder.rank_windows(windows, text, self._home_rect())
        if not ranked:
            opened = "; ".join(f"“{uia.shorten(w['title'], 50)}”" for w in windows[:8]) or "nenhuma"
            raise ControlError(f"Nenhuma janela combina com {query!r}. Abertas: {opened}.")
        best = ranked[0][0]
        return ranked[0][1], [w for s, w in ranked[1:] if best - s < 0.1]

    def target(self, window: str = "") -> dict:
        """A janela em que agir: a pedida, a da última ação, a da frente ou a do monitor do mascote."""
        if window:
            return self.match(window)[0]
        windows = self.windows()
        anchor = self.focus.anchor
        if anchor:
            for w in windows:
                if w["hwnd"] == anchor.hwnd:
                    return w
        front = root_of(system.foreground_window())
        mine = _host_pids()
        candidates = [w for w in windows if w["pid"] not in mine and not w["minimized"]]
        for w in candidates:
            if w["hwnd"] == front:
                return w
        rect = self._home_rect()
        for w in candidates:
            if rect and finder.on_monitor(w, rect):
                return w
        if candidates:
            return candidates[0]
        raise ControlError("Não há nenhuma janela aberta em que agir.")

    def bring(self, window: dict) -> None:
        if root_of(system.foreground_window()) != window["hwnd"] and not system.focus_window(window["hwnd"]):
            raise ControlError(f"O Windows não deixou trazer “{uia.shorten(window['title'], 60)}” para a frente. "
                               "Clique nela pela barra de tarefas.")

    def tabs(self) -> list[tuple[dict, uia.Element]]:
        """As abas dos navegadores abertos, com a janela de cada uma."""
        found = []
        for w in self.windows():
            if w["process"].lower() in BROWSERS and not w["minimized"]:
                try:
                    found += [(w, tab) for tab in uia.elements(w["hwnd"], {50019}, visible_only=False, timeout=3)
                              if tab.name]
                except uia.UiaError:
                    continue
        return found

    FIRM = 0.66  # abaixo disto só parte do nome combinou com a janela: antes, vale procurar nas abas

    def tab_of(self, query: str) -> tuple[dict, uia.Element] | None:
        """A aba de navegador de que se fala, com a janela dela."""
        wanted = uia.split_query(query)[0]
        scored = sorted(((uia.score(tab, wanted, "tab"), i, w, tab) for i, (w, tab) in enumerate(self.tabs())),
                        key=lambda x: (-x[0], x[1]))
        return scored[0][2:] if scored and scored[0][0] >= 0.5 else None

    @staticmethod
    def shows(title: str, tab: str) -> bool:
        """A janela com este título está mostrando esta aba? O navegador acrescenta coisas dos dois lados."""
        def core(text: str) -> str:
            return re.sub(r"^\(\d+\+?\)\s*", "", uia.fold(text)).strip()

        page = core(re.split(r"\s[-—–]\s(?=[^-—–]*$)", title)[0])
        name = core(tab)
        return bool(page and name) and (page.startswith(name) or name.startswith(page))

    def _switch(self, window: dict, tab: uia.Element, press: Callable, click: Callable[[], object]) -> bool:
        """Abre a aba e confere. O Vivaldi responde que a trocou sem trocar: aí só um clique resolve."""
        hwnd = window["hwnd"]
        before = system._title(hwnd)
        if self.shows(before, tab.name):
            return True

        def opened(seconds: float) -> bool:
            until = time.monotonic() + seconds
            while (now := system._title(hwnd)) == before and not self.shows(now, tab.name):
                if time.monotonic() > until:
                    return False
                time.sleep(0.03)
            return True

        if press(tab) is not False and opened(0.7):
            return True
        click()
        return opened(1.5)

    def go(self, query: str) -> str:
        """Traz para a frente a janela pedida ou, se nenhuma combina, a aba do navegador com esse nome."""
        with self.acting("window_focus", f"ir para {query[:40]}", window=query):
            ranked = None if str(query).strip().isdigit() else finder.rank_windows(self.windows(), query,
                                                                                    self._home_rect())
            if ranked is None or (ranked and ranked[0][0] >= self.FIRM):
                window, others = self.match(query)
                self.bring(window)
                self.focus.settle(hwnd=window["hwnd"])
                note = f"Janela “{uia.shorten(window['title'], 80)}” em primeiro plano."
                if others:
                    note += " Também combinam: " + "; ".join(
                        f"“{uia.shorten(w['title'], 50)}” (hwnd {w['hwnd']})" for w in others[:4]) + "."
                return note
            found = self.tab_of(query)
            if found:
                window, tab = found
                self.bring(window)
                if not self._switch(window, tab, uia.activate, lambda: self._press(uia.refresh(tab) or tab)):
                    raise ControlError(f"A aba “{uia.shorten(tab.name, 60)}” não abriu. Olhe a janela com `screenshot`.")
                self.focus.settle(hwnd=window["hwnd"])
                return f"Aba “{uia.shorten(tab.name, 80)}” aberta na janela do {window['process']}."
            window, _others = self.match(query)  # uma combinação fraca ainda é melhor que nada; sem ela, o erro lista
            self.bring(window)
            self.focus.settle(hwnd=window["hwnd"])
            return f"Janela “{uia.shorten(window['title'], 80)}” em primeiro plano. Confira se é ela."

    def open(self, target: str, arguments: str = "", working_dir: str = "", new: bool = False,
             wait: float = 8.0) -> str:
        """Abre um programa, arquivo ou endereço e espera a janela. Programa já aberto vem para a frente."""
        target = target.strip().strip('"')
        with self.acting("app_launch", f"abrir {target[:40]}", target=target, arguments=arguments):
            what = target
            if not finder.is_direct(target):
                app = self._app(target)
                if app.target.startswith("https://") and not new and self._is_open(app.name):
                    return self.go(app.name)
                if not arguments and not new:
                    found = self._window_of(app)
                    if found:
                        self.bring(found)
                        self.focus.settle(hwnd=found["hwnd"])
                        return (f"{app.name} já estava aberto: trouxe “{uia.shorten(found['title'], 70)}” para a frente. "
                                "Use new=true para abrir outra janela.")
                what = app.target
            elif re.match(r"^(https?:|www\.)", target, re.I):
                self._prefer_browser_here()
            before = {w["hwnd"]: w["title"] for w in system.list_windows()}
            system.launch(what, arguments, working_dir)
            window = self._new_window(before, wait)
            if window is None:
                self.focus.settle()
                return f"Aberto: {target}. Nenhuma janela nova apareceu em {wait:.0f} s; olhe a tela."
            self.focus.settle(hwnd=window["hwnd"])
            return f"Aberto: {target}. Janela “{uia.shorten(window['title'], 80)}” em primeiro plano."

    @staticmethod
    def _app(name: str) -> finder.App:
        """O programa com esse nome ou, se ele não está instalado, o site do serviço."""
        try:
            return finder.resolve_app(name)
        except finder.FinderError:
            site = finder.site_of(name)
            if site is None:
                raise
            return finder.App(*site)

    def _is_open(self, site: str) -> bool:
        """O serviço já está aberto numa janela ou numa aba do navegador?"""
        ranked = finder.rank_windows(self.windows(), site)
        return bool(ranked and ranked[0][0] >= 0.6) or self.tab_of(site) is not None

    def _window_of(self, app: finder.App) -> dict | None:
        """A janela aberta deste programa, se houver: do programa, e não uma página que fala dele."""
        stem = uia.fold(re.sub(r"\.(exe|lnk)$", "", app.target.split("\\")[-1], flags=re.I))
        name = uia.fold(app.name)
        for w in self.windows():
            process = uia.fold(re.sub(r"\.exe$", "", w["process"], flags=re.I))
            title = uia.fold(w["title"])
            if process in (stem, name, name.replace(" ", "")) or (
                    w["process"].lower() not in BROWSERS and (title == name or title.endswith(f"- {name}"))):
                return w
        return None

    def _prefer_browser_here(self) -> None:
        """Com mais de uma janela do navegador, o endereço abre na última usada. Deixa a do monitor de quem
        pediu por último, para a página abrir na frente dessa pessoa."""
        rect = self._home_rect()
        windows = [w for w in self.windows() if w["process"].lower() in BROWSERS and not w["minimized"]]
        here = [w for w in windows if rect and finder.on_monitor(w, rect)]
        if len(windows) > 1 and here and windows[0]["hwnd"] != here[0]["hwnd"]:
            system.focus_window(here[0]["hwnd"])

    def _new_window(self, before: dict[int, str], wait: float) -> dict | None:
        until = time.monotonic() + wait
        while time.monotonic() < until:
            windows = self.windows()
            fresh = [w for w in windows if w["hwnd"] not in before]
            front = root_of(system.foreground_window())
            if fresh:
                time.sleep(0.25)  # a tela de abertura de alguns programas dá lugar à janela de verdade
                again = [w for w in self.windows() if w["hwnd"] not in before] or fresh
                return next((w for w in again if w["hwnd"] == root_of(system.foreground_window())), again[0])
            for w in windows:  # o endereço abriu numa aba de uma janela que já existia
                if w["hwnd"] == front and before.get(front) != w["title"]:
                    return w
            time.sleep(0.1)
        return None

    # ------------------------------------------------------------- elementos
    def remember(self, element: uia.Element, hwnd: int) -> str:
        for ref in reversed(list(self._refs)[-400:]):
            if self._ref_windows.get(ref) == hwnd and self._refs[ref].runtime_id == element.runtime_id:
                self._refs[ref] = element
                return ref
        ref = f"e{self._next_ref}"
        self._next_ref += 1
        self._refs[ref] = element
        self._ref_windows[ref] = hwnd
        while len(self._refs) > self.MAX_REFS:
            old = next(iter(self._refs))
            del self._refs[old]
            self._ref_windows.pop(old, None)
        return ref

    def line(self, element: uia.Element, hwnd: int) -> str:
        """«e12 botão “Enviar” [desativado]», para as listas."""
        extra = [element.state] if element.state else []
        if element.value and uia.fold(element.value) != uia.fold(element.name) and element.kind != "link":
            extra.append(f"contém “{uia.shorten(element.value, 60)}”")
        if element.password:
            extra.append("senha")
        if not element.enabled:
            extra.append("desativado")
        if element.offscreen:
            extra.append("fora da vista")
        return f"{self.remember(element, hwnd)} {element.describe()}" + (f" [{'; '.join(extra)}]" if extra else "")

    def by_ref(self, ref: str) -> tuple[uia.Element, int] | None:
        """O elemento de uma referência, relido. None se o texto não é uma referência."""
        key = ref.strip().strip("[]").lower()
        if not re.fullmatch(r"e\d+", key):
            return None
        if key not in self._refs:
            raise ControlError(f"A referência {key} não existe (as referências valem nesta conversa). Procure o "
                               "elemento de novo com `screen_find`.")
        fresh = uia.refresh(self._refs[key])
        if fresh is None:
            raise ControlError(f"O elemento {key} não existe mais: a tela mudou. Procure de novo com `screen_find`.")
        self._refs[key] = fresh
        return fresh, self._ref_windows[key]

    def locate(self, query: str, window: str = "", timeout: float = 6.0, field: bool = False) -> tuple[uia.Element, dict]:
        """O elemento de que se fala, esperando ele aparecer. ``field`` = um campo em que se digita."""
        known = self.by_ref(query)
        if known:
            element, hwnd = known
            place = next((w for w in system.list_windows() if w["hwnd"] == hwnd), None)
            if place is None:
                raise ControlError(f"A janela do elemento {query} foi fechada.")
            return element, place
        until = time.monotonic() + timeout
        failure = ""
        while True:
            place = self.target(window)  # a cada volta: a ação anterior pode ter aberto um diálogo
            try:
                everything = uia.elements(place["hwnd"])
                failure = ""
            except uia.UiaError as exc:
                everything, failure = [], str(exc)
            pool = [e for e in everything if e.editable] if field else everything
            kind = "edit" if field else ""
            found = uia.rank(pool, query, kind, limit=6, least=0.42)
            if found and found[0].enabled:
                self._refuse_doubt(query, found, kind, place["hwnd"])
                return found[0], place
            if time.monotonic() >= until:
                break
            time.sleep(0.2)
        if failure:
            raise ControlError(f"{failure} Use `screenshot` e clique pelas coordenadas.")
        if found:
            raise ControlError(f"{found[0].describe().capitalize()} está desativado.")
        name = f"“{uia.shorten(place['title'], 50)}”"
        if field:
            options = "; ".join(self.line(e, place["hwnd"]) for e in pool[:8])
            raise ControlError(f"Não achei o campo {query!r} na janela {name}. " + (
                f"Campos dela: {options}." if options else "Ela não mostra nenhum campo pelo nome: clique nele pela "
                                                           "imagem e digite sem `into`."))
        near = "; ".join(self.line(e, place["hwnd"]) for e in uia.rank(everything, query, limit=6, least=0.2))
        raise ControlError(f"Não achei {query!r} na janela {name} em {timeout:.0f} s." + (
            f" Parecidos: {near}." if near else " Veja o que há nela com `screen_read` ou `screenshot`."))

    def _refuse_doubt(self, query: str, found: list[uia.Element], kind: str, hwnd: int) -> None:
        """Dois candidatos igualmente bons em lugares diferentes: melhor perguntar que clicar no errado."""
        wanted, guessed = uia.split_query(query)
        kind = kind or guessed
        top = uia.score(found[0], wanted, kind)
        rivals = [e for e in found[1:] if top - uia.score(e, wanted, kind) < 0.02
                  and e.kind == found[0].kind and not self._overlap(e, found[0])]
        if rivals:
            options = "; ".join(f"{self.line(e, hwnd)} em {self._where(e)}" for e in [found[0], *rivals[:5]])
            raise ControlError(f"Há {len(rivals) + 1} elementos para {query!r}: {options}. Repita com a referência do "
                               "certo.")

    @staticmethod
    def _overlap(a: uia.Element, b: uia.Element) -> bool:
        ax, ay, aw, ah = a.rect
        x, y = b.center
        return ax <= x < ax + aw and ay <= y < ay + ah

    def _where(self, element: uia.Element) -> str:
        """A posição na última captura ou, fora dela, na tela."""
        px, py = element.center
        spot = screen.to_image(px, py, max_edge=self.max_edge())
        return f"({spot[0]:.0f}, {spot[1]:.0f})" if spot else "outro monitor"

    # ----------------------------------------------------------------- mouse
    def _press(self, element: uia.Element, button: str = "left", clicks: int = 1, modifiers: str = "") -> tuple[int, int]:
        """Clica no meio do elemento, já com a janela na frente."""
        x, y = element.center
        self._click_at(x, y, button, clicks, modifiers)
        return x, y

    @staticmethod
    def _click_at(x: int, y: int, button: str, clicks: int, modifiers: str) -> None:
        mods = win32_input.parse_combo(modifiers) if modifiers else []
        win32_input.move_to(x, y)
        time.sleep(0.03)
        try:
            for vk in mods:
                win32_input.key_down(vk)
            win32_input.click(button, clicks, at=(x, y))
        finally:
            for vk in reversed(mods):
                win32_input.key_up(vk)

    def _courtesy(self) -> None:
        """Se o usuário está no meio de uma palavra, espera um instante: o clique tira o foco dele."""
        until = time.monotonic() + 2.5
        while self.focus.watch.idle() < self.focus.QUIET and time.monotonic() < until:
            time.sleep(0.05)

    def _place(self, x: int, y: int, frame: screen.Frame) -> int:
        """A janela de um ponto escolhido na captura, já na frente. Devolve o hwnd dela (0 = nenhuma).

        O usuário pode ter posto outra janela por cima, ou trocado de aba, depois da captura: o clique
        cairia em outro lugar. A janela que estava ali volta para a frente; se não dá, a ação é recusada.
        """
        now = window_at(x, y)
        if self._seen and self._seen[0] == frame and (self._behind or self.focus.moved_since(self._seen[1])):
            def inside(w: dict) -> bool:
                left, top, width, height = w["rect"]
                return left <= x < left + width and top <= y < top + height

            was = next((w for w in self._seen[2] if inside(w)), None)
            if was and not (now != was["hwnd"] and (owned_by(now, was["hwnd"]) or _transient(now))):
                still = next((w for w in system.list_windows() if w["hwnd"] == was["hwnd"]), None)
                name = f"“{uia.shorten(was['title'], 60)}”"
                if still is None or still["minimized"] or still["rect"] != was["rect"]:
                    raise ControlError(f"O usuário mexeu nas janelas depois da sua captura: {name} não está mais naquele "
                                       "ponto. Não cliquei. Tire outra captura.")
                if now != was["hwnd"]:
                    self.focus._wait_quiet()
                    self.focus.borrow(root_of(system.foreground_window()))
                    self.bring(still)
                    time.sleep(0.05)
                    now = window_at(x, y)
                if now != was["hwnd"]:
                    raise ControlError(f"Outra janela está cobrindo {name} naquele ponto. Não cliquei. Tire outra "
                                       "captura.")
                if not same_title(still["title"], was["title"]):
                    self.focus._back_to_tab(Anchor(was["hwnd"], was["title"]))
                    if not same_title(system._title(was["hwnd"]), was["title"]):
                        raise ControlError(f"A janela {name} mudou de página depois da sua captura. Não cliquei. Tire "
                                           "outra captura.")
                return now
        # Clicar numa janela de trás pode só trazê-la para a frente, sem acionar nada. Traz antes.
        front = root_of(system.foreground_window())
        if now and now != front and not owned_by(now, front) and not _transient(now) \
                and any(w["hwnd"] == now for w in system.list_windows()):
            system.focus_window(now)
            time.sleep(0.05)
            if window_at(x, y) != now:
                raise ControlError("As janelas mudaram de lugar na hora do clique. Não cliquei. Tire outra captura.")
        return now

    def click(self, on: str = "", x: float | None = None, y: float | None = None, window: str = "",
              button: str = "left", clicks: int = 1, modifiers: str = "", timeout: float = 6.0,
              frame: screen.Frame | None = None) -> str:
        kind = {1: "Clique", 2: "Duplo clique", 3: "Triplo clique"}[clicks]
        if on:
            with self.acting("mouse_click", f"clique em {on[:40]}", on=on, window=window, button=button, clicks=clicks):
                element, place = self.locate(on, window, timeout)
                self._courtesy()
                self.bring(place)
                element = self._reveal(element, place)
                spot = self._press(element, button, clicks, modifiers)
                self.focus.settle(spot, place["hwnd"])
            return f"{kind} {BUTTON_PT[button]} em {element.describe()}."
        frame = frame or screen.current_frame(self.max_edge())
        target = screen.to_physical(x, y, self.max_edge(), frame=frame) if x is not None else None
        where = f"({x:.0f}, {y:.0f})" if x is not None else "posição atual"
        with self.acting("mouse_click", f"clique {BUTTON_PT[button]} em {where}", x=x, y=y, button=button,
                         clicks=clicks, modifiers=modifiers or None):
            self._courtesy()
            spot = target or win32_input.get_cursor_pos()
            hwnd = self._place(*spot, frame) if target else window_at(*spot)
            self._click_at(*spot, button, clicks, modifiers)
            self.focus.settle(spot, hwnd)
        return f"{kind} {BUTTON_PT[button]} em {where}."

    def _reveal(self, element: uia.Element, place: dict) -> uia.Element:
        """Rola até o elemento, se preciso, e confere que nada o cobre."""
        if not element.visible:
            uia.scroll_into_view(element)
            time.sleep(0.15)
            element = uia.refresh(element) or element
        if not element.visible:
            raise ControlError(f"{element.describe().capitalize()} está fora da vista. Role a janela até ele.")
        for _ in range(8):
            if window_at(*element.center) == place["hwnd"]:
                return element
            time.sleep(0.05)
        raise ControlError(f"Outra janela está cobrindo {element.describe()}. Olhe a tela com `screenshot`.")

    def move(self, on: str = "", x: float | None = None, y: float | None = None, window: str = "",
             timeout: float = 6.0, frame: screen.Frame | None = None) -> str:
        if on:
            element, _place = self.locate(on, window, timeout)
            point, where = element.center, element.describe()
        else:
            point, where = screen.to_physical(x, y, self.max_edge(), frame=frame), f"({x:.0f}, {y:.0f})"
        with self.acting("mouse_move", f"mover para {where}", x=x, y=y, on=on):
            win32_input.move_smooth(*point, duration=0.1)
        return f"Cursor em {where}."

    def drag(self, x: float, y: float, to_x: float, to_y: float, button: str = "left", duration: float = 0.6,
             frame: screen.Frame | None = None) -> str:
        frame = frame or screen.current_frame(self.max_edge())
        start = screen.to_physical(x, y, self.max_edge(), frame=frame)
        end = screen.to_physical(to_x, to_y, self.max_edge(), frame=frame)
        with self.acting("mouse_drag", f"arrastar ({x:.0f}, {y:.0f}) -> ({to_x:.0f}, {to_y:.0f})",
                         from_x=x, from_y=y, to_x=to_x, to_y=to_y, button=button):
            self._courtesy()
            hwnd = self._place(*start, frame)
            win32_input.move_to(*start)
            time.sleep(0.08)
            win32_input.button_down(button, at=start)
            try:
                time.sleep(0.08)
                win32_input.move_smooth(*end, duration=duration)
                time.sleep(0.08)
            finally:
                win32_input.button_up(button)
            self.focus.settle(start, hwnd)
        return f"Arrastado de ({x:.0f}, {y:.0f}) até ({to_x:.0f}, {to_y:.0f})."

    def scroll(self, direction: str, amount: int = 5, x: float | None = None, y: float | None = None, on: str = "",
               window: str = "", timeout: float = 6.0, frame: screen.Frame | None = None) -> str:
        spot = None
        if on:
            spot = self.locate(on, window, timeout)[0].center
        elif x is not None:
            spot = screen.to_physical(x, y, self.max_edge(), frame=frame)
        elif window:
            left, top, width, height = self.target(window)["rect"]
            spot = (left + width // 2, top + height // 2)
        sign = 1 if direction in ("up", "right") else -1
        with self.acting("mouse_scroll", f"rolar {direction} x{amount}", direction=direction, amount=amount, x=x, y=y):
            if spot:
                win32_input.move_to(*spot)
                time.sleep(0.03)
            for _ in range(amount):
                win32_input.wheel(sign * win32_input.WHEEL_DELTA, horizontal=direction in ("left", "right"))
                time.sleep(0.012)
        return f"Rolagem {direction}, {amount} passo(s)."

    # --------------------------------------------------------------- teclado
    def aim(self, into: str, window: str = "", timeout: float = 6.0) -> str:
        """Põe o cursor de texto num campo, pelo nome ou pela referência."""
        element, place = self.locate(into, window, timeout, field=True)
        self._courtesy()
        self.bring(place)
        now = None
        if uia.set_focus(element):
            for _ in range(8):
                try:
                    now = uia.focused()
                except uia.UiaError:
                    break
                if now is not None and now.runtime_id == element.runtime_id:
                    break
                time.sleep(0.03)
        if now is None or now.runtime_id != element.runtime_id:
            element = self._reveal(element, place)
            self._press(element)
            time.sleep(0.08)
        self.focus.settle(element.center, place["hwnd"])
        with self.focus._lock:
            if self.focus.anchor:
                self.focus.anchor = replace(self.focus.anchor, element=element)
        return element.describe()

    def _on_target(self, hwnd: int) -> None:
        """Conferido a cada bloco de texto: se a janela da frente mudou, para antes de continuar."""
        if root_of(system.foreground_window()) != hwnd:
            raise FocusError("A janela da frente mudou no meio da digitação: parei. Confira o que entrou no campo antes "
                             "de continuar.")

    def _field(self, hwnd: int) -> uia.Element | None:
        """O campo com o foco nesta janela. Logo depois de trocar de janela, o Windows ainda responde com o da outra."""
        for _ in range(12):
            _front, element = self.focus._current()
            if element is not None and (element.pid == system._pid(hwnd) or root_of(element.hwnd) == hwnd):
                return element if element.editable or element.kind == "document" else None
            time.sleep(0.03)
        return None

    def type(self, text: str, into: str = "", window: str = "", clear: bool = False, enter: bool = False,
             paste: bool = False, here: bool = False, timeout: float = 6.0) -> str:
        """Digita no campo certo. O Enter só sai se o texto entrou."""
        # O conteúdo digitado não vai para o registro: pode ser sensível.
        with self.acting("type_text", f"digitar {len(text)} caractere(s)", chars=len(text), paste=paste,
                         press_enter=enter, into=into or None):
            place = ""
            note = ""
            if into:
                place = self.aim(into, window, timeout)
            else:
                if window:
                    chosen = self.target(window)
                    if not (self.focus.anchor and self.focus.anchor.hwnd == chosen["hwnd"]):
                        self.bring(chosen)
                        self.focus.settle(hwnd=chosen["hwnd"])
                note = self.focus.claim(here)
            hwnd = root_of(system.foreground_window())
            field = self._field(hwnd) if enter and text else None
            if clear:
                win32_input.press_combo(win32_input.parse_combo("ctrl+a"), hold=0.01)
                win32_input.press_combo([win32_input.VK["delete"]], hold=0.01)
            before = uia.text_of(field, timeout=1.0) if field else None
            # Texto de várias linhas que termina com Enter é uma mensagem: pular linha não pode enviar.
            newline = "shift+enter" if enter and "\n" in text else "enter"
            if text and paste:
                self._paste(text)
            elif text:
                win32_input.type_text(text, newline=newline, guard=lambda: self._on_target(hwnd))
            sent = ""
            if enter:
                if text:
                    self._confirm(text, field, before, hwnd)
                self._on_target(hwnd)
                win32_input.press_combo([win32_input.VK["enter"]])
                sent = " + Enter"
            self.focus.settle(hwnd=hwnd)
        where = f" em {place}" if place else ""
        return (f"{note} " if note else "") + f"{len(text)} caractere(s) {'colados' if paste else 'digitados'}{where}{sent}."

    def _confirm(self, text: str, field: uia.Element | None, before: str | None, hwnd: int) -> None:
        """O texto chegou ao campo? Só então o Enter sai."""
        until = time.monotonic() + 0.6
        while True:
            self._on_target(hwnd)
            after = uia.text_of(field, timeout=1.0) if field else None
            ok = landed(text, before, after)
            if ok is not False:
                break
            if time.monotonic() > until:
                raise ControlError("O texto não apareceu no campo, então não teclei Enter. Confira com `screenshot` onde "
                                   "ele foi parar.")
            time.sleep(0.06)
        if ok is None:
            time.sleep(0.08)  # sem como ler o campo, só dá tempo de o programa receber as teclas

    @staticmethod
    def _paste(text: str) -> None:
        previous = None
        try:
            previous = system.clipboard_get()
        except system.SystemError_:
            pass
        system.clipboard_set(text)
        time.sleep(0.04)
        win32_input.press_combo(win32_input.parse_combo("ctrl+v"))
        time.sleep(0.25)
        if previous is not None:
            try:
                system.clipboard_set(previous)
            except system.SystemError_:
                pass

    def keys(self, keys: str, repeat: int = 1, hold: float = 0.03, here: bool = False, window: str = "") -> str:
        combos = [win32_input.parse_combo(part) for part in keys.split()]
        if not combos:
            raise ControlError("Informe ao menos uma tecla.")
        free = all(part.lower().startswith(_GLOBAL_KEYS) for part in keys.split())
        with self.acting("press_keys", f"teclas {keys}", keys=keys, repeat=repeat):
            note = ""
            if window:
                self.bring(self.target(window))
                self.focus.settle()
            if not free:
                note = self.focus.claim(here)
            for _ in range(repeat):
                for vks in combos:
                    win32_input.press_combo(vks, hold=hold)
                    time.sleep(0.03)
            self.focus.settle()
        return (f"{note} " if note else "") + f"Pressionado: {keys}" + (f" (x{repeat})" if repeat > 1 else "") + "."

    # --------------------------------------------------------------- leitura
    def find(self, query: str, window: str = "", kind: str = "", limit: int = 8) -> str:
        place = self.target(window)
        everything = uia.elements(place["hwnd"])
        found = uia.rank(everything, query, kind, limit=limit)
        if not found:
            hidden = uia.rank(uia.elements(place["hwnd"], visible_only=False), query, kind, limit=limit)
            found = hidden
        title = uia.shorten(place["title"], 60)
        if not found:
            why = ("A janela não mostra a interface dela (jogo, tela remota ou programa antigo)."
                   if len(everything) < 4 else f"Há {len(everything)} elementos, e nenhum combina.")
            return f"Nada parecido com {query!r} em “{title}”. {why} Use `screenshot` para ver a janela."
        lines = [f"Em “{title}” (hwnd {place['hwnd']}):"]
        lines += [f"{self.line(e, place['hwnd'])} em {self._where(e)}" for e in found]
        return "\n".join(lines)

    def read(self, window: str = "", what: str = "text", max_chars: int = 6000, end: bool = False) -> str:
        """O texto de uma janela, ou a lista do que dá para clicar nela."""
        place = self.target(window)
        head = f"“{uia.shorten(place['title'], 80)}” ({place['process']}, hwnd {place['hwnd']})"
        if what == "controls":
            found = [e for e in uia.elements(place["hwnd"], uia.INTERACTIVE) if e.visible and (e.name or e.editable)]
            lines = [self.line(e, place["hwnd"]) for e in found]
            text = "\n".join(lines[:250]) + (f"\n… e mais {len(lines) - 250}" if len(lines) > 250 else "")
            return f"{head}: {len(found)} elementos.\n{text}" if found else self._blind(head)
        text = self._page_text(place["hwnd"])
        if not text.strip():
            return self._blind(head)
        total = len(text)
        if total > max_chars:
            text = "…\n" + text[-max_chars:] if end else text[:max_chars] + "\n…"
            head += f", {'fim' if end else 'começo'} do texto: {max_chars} de {total} caracteres"
        return f"{head}:\n{text}"

    @staticmethod
    def _blind(head: str) -> str:
        return f"{head} não entrega o texto da interface. Leia pela imagem, com `screenshot` e `screen_zoom`."

    @staticmethod
    def _page_text(hwnd: int) -> str:
        everything = uia.elements(hwnd)
        pages = sorted((e for e in everything if e.kind == "document" or (e.kind == "edit" and e.rect[3] > 120)),
                       key=lambda e: -(e.rect[2] * e.rect[3]))
        best = ""
        for page in pages[:4]:
            text = uia.text_of(page, limit=200_000) or ""
            text = re.sub(r"[ \t\u00a0\ufffc]+", " ", text)
            text = re.sub(r"\s*\n\s*", "\n", text).strip()
            if len(text) > len(best):
                best = text
        if len(best) >= 60:
            return best
        lines: list[str] = []
        for e in everything:
            piece = e.name if e.kind != "edit" else f"{e.name}: {e.value}" if e.value else e.name
            piece = " ".join(piece.split())
            if piece and (not lines or piece not in lines[-1]):
                lines.append(piece)
        return "\n".join(lines) if len(lines) > 2 else best

    # ---------------------------------------------------------------- espera
    def wait_for(self, text: str = "", window: str = "", gone: bool = False, timeout: float = 15.0,
                 check: Callable[[], None] = lambda: None) -> str:
        """Espera um texto ou uma janela aparecer (ou sumir)."""
        start = time.monotonic()
        what = f"“{uia.shorten(text, 60)}”" if text else f"a janela “{uia.shorten(window, 60)}”"
        wanted = uia.fold(text)
        while True:
            check()
            there = False
            if text:
                try:
                    place = self.target(window)
                    there = wanted in uia.fold(place["title"]) or any(
                        wanted in uia.fold(e.name) or wanted in uia.fold(e.value)
                        for e in uia.elements(place["hwnd"], timeout=5))
                except (ControlError, uia.UiaError):
                    there = False
            else:
                ranked = finder.rank_windows(self.windows(), window, self._home_rect())
                there = bool(ranked) and ranked[0][0] >= 0.6
            spent = time.monotonic() - start
            if there != gone:
                return f"{what.capitalize() if not text else what} {'sumiu' if gone else 'apareceu'} em {spent:.1f} s."
            if spent >= timeout:
                raise ControlError(f"{what} não {'sumiu' if gone else 'apareceu'} em {timeout:.0f} s.")
            time.sleep(min(0.5, 0.15 + spent / 20))

    def _busy(self, hwnd: int) -> str:
        try:
            found = uia.elements(hwnd, uia.PLAIN_TEXT, timeout=1.0, wake=False)
        except uia.UiaError:
            return ""
        for element in found:
            if element.visible and len(element.name) <= 40 and _BUSY.match(uia.fold(element.name)) \
                    and (hwnd, element.name) not in self._steady:
                return element.name
        return ""

    def _front_window(self) -> int:
        return root_of(system.foreground_window())

    def ready(self, check: Callable[[], None] = lambda: None, timeout: float = 10.0) -> str:
        """Espera a janela terminar o que o passo anterior pediu, se ela avisa que está trabalhando."""
        hwnd = self._front_window()
        said = first = self._busy(hwnd) if hwnd else ""
        start = time.monotonic()
        while said:
            check()
            if time.monotonic() - start >= timeout:
                self._steady.add((hwnd, said))
                return ""
            time.sleep(0.15)
            said = self._busy(hwnd)
        return f"Esperei “{first}” terminar. " if first else ""

    # ------------------------------------------------------------- sequência
    def do(self, step: steps_mod.Step, frame: screen.Frame, check: Callable[[], None]) -> str:
        s = step
        if s.do == "focus":
            return self.go(s.window)
        if s.do == "open":
            return self.open(s.target, s.arguments, new=s.new)
        if s.do == "click":
            return self.click(s.on, s.x, s.y, s.window, s.button, s.clicks, s.modifiers, s.timeout, frame)
        if s.do == "type":
            if s.x is not None and not s.into:  # "clique aqui e digite", num passo só
                self.click(x=s.x, y=s.y, frame=frame)
                time.sleep(0.08)
            return self.type(s.text, s.into, s.window, s.clear, s.enter, s.paste, s.here, s.timeout)
        if s.do == "keys":
            return self.keys(s.keys, s.repeat, here=s.here, window=s.window)
        if s.do == "scroll":
            return self.scroll(s.direction, s.amount, s.x, s.y, s.on, s.window, s.timeout, frame)
        if s.do == "drag":
            return self.drag(s.x, s.y, s.to_x, s.to_y, s.button, frame=frame)
        if s.do == "move":
            return self.move(s.on, s.x, s.y, s.window, s.timeout, frame)
        if s.do == "wait":
            until = time.monotonic() + s.seconds
            while time.monotonic() < until:
                check()
                time.sleep(min(0.1, max(0.0, until - time.monotonic())))
            return f"Esperei {s.seconds:g} s."
        if s.do == "wait_for":
            return self.wait_for(s.text, s.window, s.gone, s.timeout, check)
        if s.do == "read":
            return self.read(s.window, s.what, s.max_chars, s.end)
        if s.do == "find":
            return self.find(s.text or s.on, s.window)
        if s.do == "login":
            return self.sign_in()
        if s.do == "code":
            return self.enter_code(s.into, max(s.timeout, 45.0))
        raise ControlError(f"Passo desconhecido: {s.do}")

    def sign_in(self) -> str:
        raise ControlError('Só entro com senha salva no navegador do Piu. Repita a sequência com where="contas".')

    def enter_code(self, into: str, wait: float) -> str:
        from . import signin

        return signin.enter_code(self, into, wait)

    def _frame(self) -> screen.Frame:
        return screen.current_frame(self.max_edge())

    def _still(self, frame: screen.Frame, **limits) -> None:
        screen.wait_still(frame, **limits)

    def run(self, steps: list[steps_mod.Step], check: Callable[[], None], budget: float = 180.0) -> tuple[bool, str]:
        """Executa os passos em ordem e para no primeiro problema. Devolve se deu certo e o relatório."""
        frame = self._frame()  # as coordenadas valem para a captura de antes da sequência
        begin, lines = time.monotonic(), []
        pressed = False  # um clique ou um Enter ainda pode estar sendo atendido pelo programa
        for number, step in enumerate(steps, 1):
            what = steps_mod.summary(step)
            try:
                check()
                if time.monotonic() - begin > budget:
                    raise ControlError(f"A sequência passou de {budget:.0f} s.")
                if step.do == "screenshot":  # a captura sai no fim, depois do último passo
                    self._still(frame)
                    continue
                waited = ""
                if pressed and step.do == "read":  # ler logo depois do clique traria a página de antes
                    self._still(frame, start=0.3, limit=1.5)
                if pressed and (step.do in _ACTS or step.do == "read"):
                    waited = self.ready(check)
                pressed = step.do in ("click", "keys") or (step.do == "type" and step.enter)
                said = waited + self.do(step, frame, check)
            except (*KNOWN, *self.stops) as exc:
                if step.optional and not isinstance(exc, self.stops):
                    lines.append(f"{number}. pulei: {what} ({exc})")
                    continue
                lines.append(f"{number}. FALHOU: {what}. {exc}")
                left = [f"{i}. {steps_mod.summary(s)}" for i, s in enumerate(steps[number:], number + 1)]
                if left:
                    lines.append("Não executados: " + "; ".join(left) + ".")
                return False, "\n".join(lines)
            lines.append(f"{number}. {said}")
        spent = time.monotonic() - begin
        return True, "\n".join(lines) + f"\nFeito em {spent:.1f} s."
