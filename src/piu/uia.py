"""Leitura da interface dos programas pela Automação de Interface do Windows (UI Automation).

É a mesma porta que os leitores de tela usam: em vez de uma imagem, o programa entrega a lista dos botões,
campos, links e textos, com nome, tipo e posição. Achar um botão assim leva centésimos de segundo e não
gasta uma captura de tela.

Nem todo programa participa (jogos, telas remotas e alguns programas antigos não). Quem usa este módulo
trata a falta de resposta como normal e segue pela imagem.

Todas as chamadas COM acontecem numa thread só. Um programa travado seguraria a chamada para sempre: cada
pedido tem um prazo, e a thread presa é abandonada e trocada por outra.
"""

from __future__ import annotations

import logging
import queue
import re
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable


logging.getLogger("comtypes").setLevel(logging.WARNING)  # na primeira vez ele narra cada módulo que gera


class UiaError(RuntimeError):
    """A interface do programa não pôde ser lida."""


class UiaTimeout(UiaError):
    """O programa não respondeu a tempo. Se era uma ação, ela pode ter acontecido."""


# Propriedades e padrões da UI Automation (valores fixos do Windows).
_RUNTIME_ID, _RECT, _PID, _TYPE, _NAME, _HAS_FOCUS, _FOCUSABLE, _ENABLED = (
    30000, 30001, 30002, 30003, 30005, 30008, 30009, 30010)
_AUTOMATION_ID, _CLASS, _HELP, _PASSWORD, _HWND, _OFFSCREEN, _VALUE, _READONLY = (
    30011, 30012, 30013, 30019, 30020, 30022, 30045, 30046)
_TOGGLE, _SELECTED, _EXPAND = 30086, 30079, 30070
_PATTERN_INVOKE, _PATTERN_VALUE, _PATTERN_SCROLL_ITEM, _PATTERN_SELECTION_ITEM, _PATTERN_TEXT = (
    10000, 10002, 10017, 10010, 10014)
_PATTERN_TOGGLE, _PATTERN_EXPAND, _PATTERN_SCROLL = 10015, 10005, 10004
_SCOPE_ELEMENT, _SCOPE_SUBTREE = 1, 7

# Tipo de controle -> (nome curto usado nas ferramentas, nome em português)
KINDS: dict[int, tuple[str, str]] = {
    50000: ("button", "botão"), 50002: ("checkbox", "caixa de seleção"), 50003: ("combobox", "lista suspensa"),
    50004: ("edit", "campo"), 50005: ("link", "link"), 50006: ("image", "imagem"), 50007: ("listitem", "item"),
    50008: ("list", "lista"), 50009: ("menu", "menu"), 50010: ("menubar", "barra de menus"),
    50011: ("menuitem", "item de menu"), 50013: ("radio", "opção"), 50015: ("slider", "controle deslizante"),
    50016: ("spinner", "número"), 50018: ("tabs", "guias"), 50019: ("tab", "guia"), 50020: ("text", "texto"),
    50023: ("tree", "árvore"), 50024: ("treeitem", "item da árvore"), 50025: ("custom", "elemento"),
    50026: ("group", "grupo"), 50028: ("grid", "tabela"), 50029: ("row", "linha"), 50030: ("document", "página"),
    50031: ("splitbutton", "botão"), 50032: ("window", "janela"), 50033: ("pane", "painel"),
    50034: ("header", "cabeçalho"), 50035: ("headeritem", "coluna"), 50036: ("table", "tabela"),
}
_BY_NAME = {name: code for code, (name, _pt) in KINDS.items()}
# O que dá para clicar ou preencher.
INTERACTIVE = {_BY_NAME[n] for n in ("button", "checkbox", "combobox", "edit", "link", "listitem", "menuitem", "radio",
                                     "slider", "spinner", "tab", "treeitem", "splitbutton", "headeritem")}
_READABLE = INTERACTIVE | {_BY_NAME[n] for n in ("text", "document", "image", "row", "custom", "group")}
PLAIN_TEXT = {_BY_NAME[n] for n in ("text", "group", "custom")}
_TEXT_ENTRY = {_BY_NAME[n] for n in ("edit", "combobox", "spinner", "document")}


@dataclass
class Element:
    """Um item da interface, com o que foi lido dele de uma vez. ``raw`` é o objeto COM, para agir nele."""

    kind: str
    label: str  # o tipo, em português
    name: str
    value: str
    rect: tuple[int, int, int, int]  # x, y, largura, altura em pixels físicos
    enabled: bool = True
    offscreen: bool = False
    focusable: bool = False
    focused: bool = False
    password: bool = False
    state: str = ""  # "marcado", "selecionado", "aberto"…
    automation_id: str = ""
    help: str = ""
    runtime_id: tuple = ()
    hwnd: int = 0
    pid: int = 0
    raw: Any = field(default=None, repr=False, compare=False)

    @property
    def center(self) -> tuple[int, int]:
        x, y, w, h = self.rect
        return x + w // 2, y + h // 2

    @property
    def visible(self) -> bool:
        return not self.offscreen and self.rect[2] > 0 and self.rect[3] > 0

    @property
    def editable(self) -> bool:
        return self.kind in ("edit", "combobox", "spinner") or (self.kind == "document" and self.focusable)

    def describe(self) -> str:
        """«campo “Mensagem”», para as respostas e os avisos."""
        name = self.name or self.help or self.automation_id
        return f"{self.label} “{shorten(name, 60)}”" if name else f"{self.label} sem nome"


def shorten(text: str, size: int = 80) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= size else text[: size - 1] + "…"


def fold(text: str) -> str:
    """Minúsculas, sem acentos nem espaços repetidos: "Configurações " e "configuracoes" ficam iguais."""
    text = unicodedata.normalize("NFKD", str(text or ""))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).casefold().split())


# ---------------------------------------------------------------- a thread COM ----


class _Worker:
    """Executa funções numa thread com COM inicializado. Uma chamada presa não prende as próximas."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: queue.Queue | None = None
        self._failed = ""

    def _run(self, jobs: queue.Queue) -> None:
        try:
            client = _Client()
        except Exception as exc:  # sem UI Automation neste Windows: todos os pedidos recebem o motivo
            self._failed = f"{type(exc).__name__}: {exc}"
            client = None
        while True:
            job = jobs.get()
            if job is None:
                return
            fn, box, done = job
            if client is None:
                box["error"] = UiaError(f"A UI Automation do Windows não abriu ({self._failed}).")
            else:
                try:
                    box["value"] = fn(client)
                except UiaError as exc:
                    box["error"] = exc
                except Exception as exc:  # COMError e afins: o programa fechou, travou ou negou o acesso
                    box["error"] = UiaError(f"O programa não respondeu à leitura da interface ({type(exc).__name__}).")
            done.set()

    def call(self, fn: Callable[["_Client"], Any], timeout: float) -> Any:
        with self._lock:
            if self._jobs is None:
                self._jobs = queue.Queue()
                threading.Thread(target=self._run, args=(self._jobs,), name="uia", daemon=True).start()
            jobs = self._jobs
        box: dict = {}
        done = threading.Event()
        jobs.put((fn, box, done))
        if not done.wait(timeout):
            with self._lock:
                if self._jobs is jobs:  # a thread está presa num programa travado: a próxima chamada abre outra
                    self._jobs = None
            jobs.put(None)
            raise UiaTimeout(f"O programa demorou mais de {timeout:.0f} s para responder à leitura da interface.")
        if "error" in box:
            raise box["error"]
        return box.get("value")


class _Client:
    """O cliente da UI Automation. Só existe dentro da thread do ``_Worker``."""

    def __init__(self) -> None:
        # O comtypes inicializa o COM ao ser importado, no modo que estiver em sys.coinit_flags. A Microsoft
        # pede o modo multithread (0) para clientes de UI Automation. O valor é devolvido em seguida, porque
        # a voz (pywin32) lê a mesma variável.
        missing = object()
        before = getattr(sys, "coinit_flags", missing)
        sys.coinit_flags = 0
        try:
            import comtypes
            import comtypes.client
        finally:
            if before is missing:
                del sys.coinit_flags
            else:
                sys.coinit_flags = before
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:
            pass  # esta thread já tem COM
        module = comtypes.client.GetModule("UIAutomationCore.dll")
        try:  # do Windows 8 em diante: aceita prazo por chamada
            self.api = comtypes.client.CreateObject(module.CUIAutomation8, interface=module.IUIAutomation2)
            self.api.ConnectionTimeout = 2000
            self.api.TransactionTimeout = 5000
            # Sem isto, cada ação tenta antes dar o foco ao elemento: toma a frente do usuário e, numa janela
            # de trás, espera 2 s à toa.
            self.api.AutoSetFocus = False
        except Exception:
            self.api = comtypes.client.CreateObject(module.CUIAutomation, interface=module.IUIAutomation)
        self.module = module
        self.cache = self.api.CreateCacheRequest()
        for prop in (_RUNTIME_ID, _RECT, _PID, _TYPE, _NAME, _HAS_FOCUS, _FOCUSABLE, _ENABLED, _AUTOMATION_ID, _HELP,
                     _PASSWORD, _HWND, _OFFSCREEN, _VALUE, _TOGGLE, _SELECTED, _EXPAND):
            self.cache.AddProperty(prop)

    def wrap(self, raw) -> Element:
        get = raw.GetCachedPropertyValue
        code = int(get(_TYPE) or 0)
        kind, label = KINDS.get(code, ("other", "elemento"))
        box = get(_RECT) or (0, 0, 0, 0)
        password = bool(get(_PASSWORD))
        state = []
        toggle = get(_TOGGLE) if kind in ("checkbox", "button", "menuitem", "radio") else None
        if kind == "checkbox":
            state.append({0: "desmarcada", 1: "marcada", 2: "parcial"}.get(toggle, ""))
        elif toggle == 1:
            state.append("ligado")
        if kind in ("tab", "listitem", "radio", "treeitem") and get(_SELECTED) is True:
            state.append("selecionado")
        if kind in ("combobox", "menuitem", "treeitem", "button") and get(_EXPAND) == 1:
            state.append("aberto")
        value = get(_VALUE)
        return Element(
            kind=kind, label=label, name=str(get(_NAME) or ""),
            value="" if password else str(value or "") if isinstance(value, str) else "",
            rect=tuple(int(round(v)) for v in box), enabled=bool(get(_ENABLED)), offscreen=bool(get(_OFFSCREEN)),
            focusable=bool(get(_FOCUSABLE)), focused=bool(get(_HAS_FOCUS)), password=password,
            state=", ".join(s for s in state if s), automation_id=str(get(_AUTOMATION_ID) or ""),
            help=str(get(_HELP) or ""), runtime_id=tuple(raw.GetRuntimeId() or ()), hwnd=int(get(_HWND) or 0),
            pid=int(get(_PID) or 0), raw=raw,
        )

    def pattern(self, raw, pattern_id: int, interface: str):
        unknown = raw.GetCurrentPattern(pattern_id)
        return unknown.QueryInterface(getattr(self.module, interface)) if unknown else None

    def condition(self, codes: set[int] | None, visible_only: bool):
        """Condição de busca: os tipos pedidos e, se quiser, só o que está à mostra."""
        api = self.api
        found = None
        for code in sorted(codes or ()):
            one = api.CreatePropertyCondition(_TYPE, code)
            found = one if found is None else api.CreateOrCondition(found, one)
        if visible_only:
            shown = api.CreatePropertyCondition(_OFFSCREEN, False)
            found = shown if found is None else api.CreateAndCondition(found, shown)
        return found if found is not None else api.CreateTrueCondition()


_worker = _Worker()


# -------------------------------------------------------------------- leitura ----


def focused(timeout: float = 1.5) -> Element | None:
    """O elemento que está com o foco do teclado."""
    def job(c: _Client):
        raw = c.api.GetFocusedElementBuildCache(c.cache)
        return c.wrap(raw) if raw else None

    return _worker.call(job, timeout)


def at_point(x: int, y: int, timeout: float = 1.5) -> Element | None:
    """O elemento que está num ponto da tela (pixels físicos)."""
    def job(c: _Client):
        from ctypes.wintypes import POINT

        raw = c.api.ElementFromPointBuildCache(POINT(int(x), int(y)), c.cache)
        return c.wrap(raw) if raw else None

    return _worker.call(job, timeout)


SPARSE = 25  # menos elementos que isto numa janela de navegador: a página ainda não foi montada
_awake: set[int] = set()


def elements(hwnd: int, kinds: set[int] | None = None, visible_only: bool = True, limit: int = 4000,
             timeout: float = 6.0, wake: bool = True) -> list[Element]:
    """Os elementos de uma janela, na ordem da interface. ``kinds`` vazio = tudo o que se lê ou se clica.
    ``wake`` falso: só o que já está montado, sem insistir com as páginas do Chromium."""
    found = _elements(hwnd, kinds, visible_only, limit, timeout)
    if wake and len(found) < SPARSE and hwnd not in _awake:
        # Programas feitos com o Chromium (navegadores, Electron) só montam a árvore da página quando alguém
        # pergunta por ela na janela interna. Pergunta e lê de novo.
        _awake.add(hwnd)
        inner = _web_children(hwnd)
        for _attempt in range(3 if inner else 0):
            for child in inner:
                try:
                    _elements(child, kinds, visible_only, limit, timeout)
                except UiaError:
                    pass
            found = _elements(hwnd, kinds, visible_only, limit, timeout)
            if len(found) >= SPARSE:
                break
            time.sleep(0.2)
    return found


def page(hwnd: int, timeout: float = 6.0) -> tuple[str, bool]:
    """A página aberta num navegador: o endereço dela ("" se ainda não há) e se já tem algo dentro."""
    def job(c: _Client):
        root = c.api.ElementFromHandle(hwnd)
        found = root.FindFirst(_SCOPE_SUBTREE, c.condition({_BY_NAME["document"]}, False)) if root else None
        if not found:
            return "", False
        value = c.pattern(found, _PATTERN_VALUE, "IUIAutomationValuePattern")
        inside = c.condition(INTERACTIVE - {_BY_NAME["document"]} | {_BY_NAME["text"], _BY_NAME["image"]}, False)
        return str(value.CurrentValue or "") if value else "", bool(found.FindFirst(_SCOPE_SUBTREE, inside))

    return _worker.call(job, timeout)


def _web_children(hwnd: int) -> list[int]:
    """As janelas internas em que o Chromium desenha as páginas."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(child, _lparam):
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(wintypes.HWND(child), name, 64)
        if name.value == "Chrome_RenderWidgetHostHWND":
            found.append(child)
        return True

    user32.EnumChildWindows(wintypes.HWND(hwnd), each, 0)
    return found


def _elements(hwnd: int, kinds: set[int] | None, visible_only: bool, limit: int, timeout: float) -> list[Element]:
    def job(c: _Client):
        root = c.api.ElementFromHandle(hwnd)
        if not root:
            raise UiaError("A janela não existe mais.")
        found = root.FindAllBuildCache(_SCOPE_SUBTREE, c.condition(kinds or _READABLE, visible_only), c.cache)
        alive = []
        for i in range(min(found.Length, limit)):
            try:
                alive.append(c.wrap(found.GetElement(i)))
            except Exception:
                continue  # sumiu da página entre a busca e a leitura
        return alive

    try:
        return _worker.call(job, timeout)
    except UiaTimeout:
        raise
    except UiaError:
        time.sleep(0.15)  # a janela mudava enquanto era lida
        return _worker.call(job, timeout)


def refresh(element: Element, timeout: float = 1.5) -> Element | None:
    """O mesmo elemento, relido agora. None se ele não existe mais."""
    def job(c: _Client):
        try:
            return c.wrap(element.raw.BuildUpdatedCache(c.cache))
        except Exception:
            return None

    try:
        return _worker.call(job, timeout)
    except UiaError:
        return None


def text_of(element: Element, limit: int = 20000, timeout: float = 3.0) -> str | None:
    """O texto de um campo ou documento. None quando o programa não o expõe."""
    def job(c: _Client):
        if element.password:
            return None

        def value() -> str | None:
            pattern = c.pattern(element.raw, _PATTERN_VALUE, "IUIAutomationValuePattern")
            return None if pattern is None else str(pattern.CurrentValue or "")[:limit]

        def text() -> str | None:
            pattern = c.pattern(element.raw, _PATTERN_TEXT, "IUIAutomationTextPattern")
            return None if pattern is None else str(pattern.DocumentRange.GetText(limit) or "")

        found = None
        # O "valor" de uma página é o endereço dela: num documento, o texto vem primeiro.
        for way in (text, value) if element.kind == "document" else (value, text):
            try:
                got = way()
            except Exception:
                continue
            if got and element.kind != "document":
                got = got.replace("\ufffc", "")  # um campo vazio do Chromium diz ter este caractere
            if got:
                return got
            found = got if found is None else found
        return found

    try:
        return _worker.call(job, timeout)
    except UiaError:
        return None


def filled(element: Element, timeout: float = 1.5) -> bool:
    """Há algo neste campo? Vale também para o de senha: só a resposta sai daqui, nunca o que está escrito."""
    def job(c: _Client) -> bool:
        pattern = c.pattern(element.raw, _PATTERN_VALUE, "IUIAutomationValuePattern")
        return bool(pattern and str(pattern.CurrentValue or "").strip("\ufffc"))

    try:
        return _worker.call(job, timeout)
    except UiaError:
        return False


# ----------------------------------------------------------------------- ação ----


def set_focus(element: Element, timeout: float = 2.0) -> bool:
    """Põe o cursor de texto no elemento, sem mexer no mouse."""
    def job(c: _Client):
        element.raw.SetFocus()
        return True

    try:
        return bool(_worker.call(job, timeout))
    except UiaError:
        return False


def scroll_into_view(element: Element, timeout: float = 2.0) -> bool:
    def job(c: _Client):
        pattern = c.pattern(element.raw, _PATTERN_SCROLL_ITEM, "IUIAutomationScrollItemPattern")
        if pattern is None:
            return False
        pattern.ScrollIntoView()
        return True

    try:
        return bool(_worker.call(job, timeout))
    except UiaError:
        return False


def activate(element: Element, timeout: float = 3.0) -> bool:
    """Aciona o elemento sem o mouse: seleciona uma guia ou um item, ou aperta um botão."""
    def job(c: _Client):
        if element.kind in ("tab", "listitem", "radio", "treeitem"):
            pattern = c.pattern(element.raw, _PATTERN_SELECTION_ITEM, "IUIAutomationSelectionItemPattern")
            if pattern is not None:
                pattern.Select()
                return True
        pattern = c.pattern(element.raw, _PATTERN_INVOKE, "IUIAutomationInvokePattern")
        if pattern is None:
            return False
        pattern.Invoke()
        return True

    try:
        return bool(_worker.call(job, timeout))
    except UiaError:
        return False


# ---------------------------------------------------------------------- busca ----

_WORDS = re.compile(r"\w+", re.UNICODE)
# Como as pessoas chamam cada tipo: "botão enviar", "o campo de mensagem", "aba do relatório".
_KIND_WORDS = {
    "botao": "button", "button": "button", "campo": "edit", "caixa": "edit", "textbox": "edit", "input": "edit",
    "edit": "edit", "link": "link", "aba": "tab", "guia": "tab", "tab": "tab", "menu": "menuitem", "item": "listitem",
    "opcao": "radio", "checkbox": "checkbox", "lista": "combobox", "texto": "text",
}
_NOISE = {"o", "a", "os", "as", "de", "do", "da", "dos", "das", "no", "na", "em", "um", "uma", "the", "of", "que", "e",
          "para", "com"}


def class_of(element: Element, timeout: float = 1.0) -> str:
    """A classe do elemento no programa dele. Vazio se ele sumiu ou não respondeu."""
    try:
        return str(_worker.call(lambda c: element.raw.GetCurrentPropertyValue(_CLASS), timeout) or "")
    except UiaError:
        return ""


def press(element: Element, timeout: float = 2.5) -> bool | None:
    """O clique esquerdo sem o mouse: aciona, marca, seleciona ou abre, conforme o que o elemento oferece.

    True = acionado. False = ele não oferece nada disso, e nada foi feito. None = o pedido saiu, mas o programa não
    confirmou (um botão que abre uma caixa de diálogo ou fecha a janela faz isso): não repita sem olhar antes.
    """
    ways = [(_PATTERN_INVOKE, "IUIAutomationInvokePattern", "Invoke"),
            (_PATTERN_TOGGLE, "IUIAutomationTogglePattern", "Toggle"),
            (_PATTERN_SELECTION_ITEM, "IUIAutomationSelectionItemPattern", "Select")]
    if element.kind in ("tab", "listitem", "radio", "treeitem"):
        ways.insert(0, ways.pop())
    elif element.kind == "combobox":
        ways = []

    def job(c: _Client):
        for code, interface, action in ways:
            pattern = c.pattern(element.raw, code, interface)
            if pattern is not None:
                getattr(pattern, action)()
                return True
        pattern = c.pattern(element.raw, _PATTERN_EXPAND, "IUIAutomationExpandCollapsePattern")
        if pattern is None or pattern.CurrentExpandCollapseState == 3:  # 3 = não tem o que abrir
            return False
        (pattern.Collapse if pattern.CurrentExpandCollapseState == 1 else pattern.Expand)()
        return True

    try:
        return bool(_worker.call(job, timeout))
    except UiaError:
        return None


def set_value(element: Element, text: str, timeout: float = 3.0) -> bool:
    """Troca o conteúdo de um campo de uma vez. False quando ele não aceita (nada foi feito)."""
    def job(c: _Client):
        pattern = c.pattern(element.raw, _PATTERN_VALUE, "IUIAutomationValuePattern")
        if pattern is None or element.password or pattern.CurrentIsReadOnly:
            return False
        pattern.SetValue(text)
        return True

    return bool(_worker.call(job, timeout))


def scroll(element: Element, direction: str, pages: float = 1.0, timeout: float = 2.0) -> bool:
    """Rola o elemento, ou o primeiro ancestral dele que rola, sem a roda do mouse."""
    def job(c: _Client):
        walker, raw = c.api.ControlViewWalker, element.raw
        for _ in range(12):
            if not raw:
                return False
            pattern = c.pattern(raw, _PATTERN_SCROLL, "IUIAutomationScrollPattern")
            wide = direction in ("left", "right")
            if pattern is not None and (pattern.CurrentHorizontallyScrollable if wide
                                        else pattern.CurrentVerticallyScrollable):
                step = 3 if direction in ("down", "right") else 0  # LargeIncrement ou LargeDecrement
                for _turn in range(max(1, round(pages))):
                    pattern.Scroll(step if wide else 2, 2 if wide else step)  # 2 = NoAmount
                return True
            raw = walker.GetParentElement(raw)
        return False

    try:
        return bool(_worker.call(job, timeout))
    except UiaError:
        return False


def split_query(query: str) -> tuple[str, str]:
    """Separa o tipo do nome: "botão Enviar" -> ("enviar", "button"). Sem tipo, o segundo vem vazio."""
    words = fold(query).split()
    if len(words) > 1 and words[0] in _KIND_WORDS:
        rest = words[1:]
        while len(rest) > 1 and rest[0] in _NOISE:
            rest = rest[1:]
        return " ".join(rest), _KIND_WORDS[words[0]]
    return " ".join(words), ""


def score(element: Element, wanted: str, kind: str = "") -> float:
    """O quanto o elemento combina com o texto procurado, de 0 a 1."""
    if not wanted:
        return 0.0
    best = 0.0
    for weight, text in ((1.0, element.name), (0.92, element.help), (0.85, element.automation_id),
                         (0.7, element.value[:200])):
        folded = fold(text)
        if not folded:
            continue
        if folded == wanted:
            found = 1.0
        elif folded.startswith(wanted):
            found = 0.9 - min(0.15, (len(folded) - len(wanted)) / 400)
        elif re.search(rf"\b{re.escape(wanted)}\b", folded):
            found = 0.82 - min(0.2, (len(folded) - len(wanted)) / 300)
        elif len(wanted) >= 4 and wanted in folded:
            found = 0.62 - min(0.2, (len(folded) - len(wanted)) / 300)
        else:
            words = _WORDS.findall(wanted)
            # No fim do nome, a palavra curta é o que distingue: "Página um", "opção A".
            asked = [w for i, w in enumerate(words) if w not in _NOISE or 0 < i == len(words) - 1]
            have = set(_WORDS.findall(folded))
            hits = sum(1 for w in asked if w in have or any(len(w) > 3 and h.startswith(w) for h in have))
            found = 0.6 * hits / len(asked) if asked and hits * 2 > len(asked) else 0.0
        best = max(best, found * weight)
    if not best:
        return 0.0
    if kind:
        same = element.kind == kind or (kind == "button" and element.kind == "splitbutton") \
            or (kind == "edit" and element.editable) or (kind == "menuitem" and element.kind == "button")
        best *= 1.0 if same else 0.55
    elif element.kind in ("text", "image", "group", "custom", "row"):
        best *= 0.9  # entre um botão e o texto dentro dele, o botão
    if not element.enabled:
        best *= 0.8
    return best


def rank(found: list[Element], query: str, kind: str = "", limit: int = 10, least: float = 0.3) -> list[Element]:
    """Os elementos que combinam com o texto, do melhor para o pior."""
    wanted, guessed = split_query(query)
    kind = kind or guessed
    scored = [(score(e, wanted, kind), i, e) for i, e in enumerate(found)]
    if kind and wanted:  # o tipo podia fazer parte do nome: um botão chamado "Menu principal"
        whole = fold(query)
        scored = [(max(s, score(e, whole)), i, e) for s, i, e in scored]
    good = sorted((item for item in scored if item[0] >= least), key=lambda item: (-item[0], item[1]))
    return [element for _score, _i, element in good[:limit]]


def find(hwnd: int, query: str, kind: str = "", limit: int = 10, visible_only: bool = True,
         timeout: float = 6.0) -> list[Element]:
    """Procura na janela o que combina com o texto ("Enviar", "campo Mensagem", "aba Relatório")."""
    return rank(elements(hwnd, visible_only=visible_only, timeout=timeout), query, kind, limit)
